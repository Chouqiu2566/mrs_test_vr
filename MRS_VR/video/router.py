"""Browser WebSocket transport for existing OAR3 H.264 streams."""

import asyncio
import os

from fastapi import APIRouter, WebSocket

from .oar3 import codec_from_sps, pack_browser_frame
from .receiver import Oar3Stream


PORTS = {"main": 5600, "left": 5601, "right": 5602, "stereo": 5603}


async def serve_video(websocket, stream):
    """Stop the OARH client promptly when the browser disconnects."""
    await stream.open()
    receive_task = asyncio.create_task(websocket.receive())
    frame_task = asyncio.create_task(stream.next_frame())
    config = None
    try:
        while True:
            done, _ = await asyncio.wait((receive_task, frame_task), return_when=asyncio.FIRST_COMPLETED)
            if receive_task in done:
                event = receive_task.result()
                if event["type"] == "websocket.disconnect":
                    break
                receive_task = asyncio.create_task(websocket.receive())
            if frame_task not in done:
                continue
            frame = frame_task.result()
            frame_task = asyncio.create_task(stream.next_frame())
            codec = codec_from_sps(frame.payload) if frame.keyframe else None
            new_config = (codec, frame.width, frame.height, frame.layout)
            if frame.keyframe and codec is not None and new_config != config:
                await websocket.send_json({"type": "config", "codec": codec,
                                           "width": frame.width, "height": frame.height,
                                           "layout": frame.layout})
                config = new_config
            if config is None or (frame.width, frame.height, frame.layout) != config[1:]:
                continue
            await websocket.send_bytes(pack_browser_frame(frame.payload, frame.keyframe,
                                                          frame.timestamp_ns))
    finally:
        for task in (receive_task, frame_task):
            task.cancel()
        await asyncio.gather(receive_task, frame_task, return_exceptions=True)
        await stream.close()


def create_video_router(*, host: str | None = None) -> APIRouter:
    router = APIRouter()
    video_host = host or os.environ.get("MRS_VR_VIDEO_HOST", "127.0.0.1")
    active_views = set()

    @router.websocket("/video/{view}")
    async def video_socket(websocket: WebSocket, view: str):
        if view not in PORTS:
            await websocket.close(code=1008)
            return
        headers = getattr(websocket, "headers", {})
        origin = headers.get("origin")
        if origin:
            scheme = "https" if websocket.url.scheme == "wss" else "http"
            if origin != f"{scheme}://{headers.get('host')}":
                await websocket.close(code=1008)
                return
        if view in active_views:
            await websocket.close(code=4409)
            return
        active_views.add(view)
        try:
            await websocket.accept()
            stream = Oar3Stream(video_host, PORTS[view])
            await serve_video(websocket, stream)
        finally:
            active_views.remove(view)

    return router
