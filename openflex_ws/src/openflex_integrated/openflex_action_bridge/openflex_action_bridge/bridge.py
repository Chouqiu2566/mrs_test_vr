"""Local HTTP/Unix bridge for predefined head gestures; run in the ROS workspace."""

from collections import OrderedDict
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
import json
import math
import os
from pathlib import Path
import socketserver
import stat
import threading
import time

import rclpy
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException
from rclpy.qos import qos_profile_sensor_data
from controller_manager_msgs.srv import ListControllers
from sensor_msgs.msg import JointState
from std_msgs.msg import Float64MultiArray


@dataclass
class Motion:
    request_id: str
    gesture: str
    segments: list
    started: float = field(default_factory=time.monotonic)
    done: threading.Event = field(default_factory=threading.Event)
    cancel: bool = False
    stable_since: float = 0.0
    error_since: float = 0.0
    next_waypoint: int = 0
    hold: tuple | None = None
    result: dict = field(default_factory=dict)


class HeadBridge(Node):
    def __init__(self):
        super().__init__("openflex_head_actions")
        defaults = {
            "socket_path": "", "controller": "head_forward_position_controller",
            "controller_service": "/controller_manager/list_controllers",
            "joint_state_topic": "/joint_states",
            "command_topic": "/head_forward_position_controller/commands",
            "yaw_joint": "openarmx_head_yaw_joint", "pitch_joint": "openarmx_head_pitch_joint",
            "yaw_min": -1.3, "yaw_max": 1.3, "pitch_min": -0.8, "pitch_max": 0.3,
            "nod_amplitude": 0.10, "shake_amplitude": 0.15,
            "max_speed": 0.45, "tolerance": 0.025,
        }
        self.cfg = {k: self.declare_parameter(k, v).value for k, v in defaults.items()}
        for key in ("yaw_min", "yaw_max", "pitch_min", "pitch_max", "nod_amplitude",
                    "shake_amplitude", "max_speed", "tolerance"):
            if not math.isfinite(self.cfg[key]):
                raise ValueError(f"Invalid parameter: {key}")
        if not (-1.5708 <= self.cfg["yaw_min"] < 0 < self.cfg["yaw_max"] <= 1.5708
                and -1.086 <= self.cfg["pitch_min"] < 0 < self.cfg["pitch_max"] <= 0.403
                and 0 < self.cfg["max_speed"] <= 0.5
                and 0 < self.cfg["tolerance"] <= 0.05
                and 2 * self.cfg["tolerance"] < self.cfg["nod_amplitude"] <= 0.2
                and 2 * self.cfg["tolerance"] < self.cfg["shake_amplitude"] <= 0.25):
            raise ValueError("Head limits, speed or gesture amplitude are invalid")
        self.lock = threading.RLock()
        self.pose = None
        self.speed = math.inf
        self.pose_time = 0.0
        self.controller_time = 0.0
        self.controller_active = False
        self.controller_future = None
        self.active = None
        self.history = OrderedDict()
        self.publisher = self.create_publisher(Float64MultiArray, self.cfg["command_topic"], 1)
        self.create_subscription(JointState, self.cfg["joint_state_topic"], self.on_joints,
                                 qos_profile_sensor_data)
        self.controller_client = self.create_client(ListControllers, self.cfg["controller_service"])
        self.create_timer(0.5, self.check_controller)
        self.create_timer(0.02, self.tick)

    def on_joints(self, msg):
        values = dict(zip(msg.name, msg.position))
        pose = tuple(values.get(self.cfg[key], math.nan) for key in ("yaw_joint", "pitch_joint"))
        if not all(math.isfinite(value) for value in pose):
            return
        now = time.monotonic()
        with self.lock:
            if self.pose is not None and now > self.pose_time:
                self.speed = max(abs(a - b) for a, b in zip(pose, self.pose)) / (now - self.pose_time)
            self.pose, self.pose_time = pose, now

    def check_controller(self):
        if self.controller_future is not None or not self.controller_client.service_is_ready():
            return
        self.controller_future = self.controller_client.call_async(ListControllers.Request())

        def received(future):
            with self.lock:
                self.controller_future = None
                try:
                    controllers = future.result().controller
                    self.controller_active = any(c.name == self.cfg["controller"] and c.state == "active"
                                                 for c in controllers)
                    self.controller_time = time.monotonic()
                except Exception:
                    self.controller_active = False
        self.controller_future.add_done_callback(received)

    def problem(self):
        now = time.monotonic()
        if self.pose is None or now - self.pose_time > 0.5:
            return ("未收到最新的头部状态。请打开机器人控制台，点击检查全部状态，"
                    "确认电机连接正常并启动整机控制后再试。")
        if not self.controller_active or now - self.controller_time > 2.0:
            return ("头部控制未就绪或状态无法确认。请在机器人控制台启动整机控制，"
                    "并确认头部控制器正常后再试。")
        if not self.in_limits(self.pose):
            return "头部当前位置超出允许范围，请在机器人控制台检查头部姿态与标定后再试。"
        # The slider panel publishes only on manual target changes; an idle panel
        # does not reserve head control. VR/VLA and unknown publishers still block.
        publishers = [info for info in self.get_publishers_info_by_topic(self.cfg["command_topic"])
                      if not (info.node_name == "openarmx_head_joint_slider_panel"
                              and info.node_namespace == "/")]
        if len(publishers) != 1:
            return "头部控制权未确认，请在机器人控制台停止其他头部控制、释放控制权后再试。"
        for info in publishers:
            if info.node_name != self.get_name() or info.node_namespace != self.get_namespace():
                return "头部正由其他程序控制，请在机器人控制台停止相应控制、释放控制权后再试。"
        return ""

    def in_limits(self, pose):
        return (self.cfg["yaw_min"] <= pose[0] <= self.cfg["yaw_max"]
                and self.cfg["pitch_min"] <= pose[1] <= self.cfg["pitch_max"])

    def status(self):
        with self.lock:
            detail = self.problem()
            return {"status": "ready" if not detail else "unavailable", "ready": not detail,
                    "detail": detail, "active_request": self.active.request_id if self.active else None,
                    "gestures": ["nod", "shake", "home"]}

    def submit(self, request_id, gesture):
        with self.lock:
            if request_id in self.history:
                item = self.history[request_id]
                if item.gesture != gesture:
                    raise ValueError("同一请求标识不能对应不同动作")
                return item
            problem = self.problem() or ("头部已有动作正在执行" if self.active else "")
            item = Motion(request_id, gesture, [])
            if not problem:
                yaw, pitch = self.pose
                points = {"home": [(0.0, 0.0)],
                          "nod": [(yaw, pitch - self.cfg["nod_amplitude"]), (yaw, pitch)] * 2,
                          "shake": [(yaw + self.cfg["shake_amplitude"], pitch),
                                    (yaw - self.cfg["shake_amplitude"], pitch),
                                    (yaw + 0.6 * self.cfg["shake_amplitude"], pitch),
                                    (yaw, pitch)]}[gesture]
                previous = self.pose
                for target in points:
                    if not self.in_limits(target):
                        problem = "动作将超出头部软件范围，请先回正头部"
                        break
                    # Quintic interpolation has a peak derivative of 1.875.
                    duration = max(0.40, 1.875 * max(abs(a - b) for a, b in zip(target, previous))
                                   / self.cfg["max_speed"])
                    item.segments.append((previous, target, duration))
                    previous = target
                if sum(s[2] for s in item.segments) > 12:
                    problem = "动作时长超出允许范围"
            self.history[request_id] = item
            while len(self.history) > 32:
                oldest = next(key for key, value in self.history.items() if value is not self.active)
                del self.history[oldest]
            if problem:
                self.finish(item, "rejected", problem)
            else:
                self.active = item
            return item

    def cancel(self, request_id):
        with self.lock:
            item = self.history.get(request_id) if request_id else self.active
            if item is not None and not item.done.is_set():
                item.cancel = True
            return item

    def finish(self, item, status, detail):
        item.result = {"status": status, "request_id": item.request_id,
                       "gesture": item.gesture, "detail": detail}
        if self.active is item:
            self.active = None
        item.done.set()

    def publish(self, target):
        msg = Float64MultiArray()
        msg.data = list(target)
        self.publisher.publish(msg)

    def tick(self):
        with self.lock:
            item = self.active
            if item is None:
                return
            problem = self.problem()
            if problem:
                self.finish(item, "failed", problem + "；已停止下发，未确认本体停稳")
                return
            now = time.monotonic()
            if item.cancel and item.hold is None:
                item.hold = self.pose
                item.started = now
                item.stable_since = 0.0
            target = item.hold
            if target is None:
                if item.next_waypoint < len(item.segments):
                    waypoint = item.segments[item.next_waypoint][1]
                    if max(abs(a - b) for a, b in zip(waypoint, self.pose)) <= self.cfg["tolerance"]:
                        item.next_waypoint += 1
                elapsed = now - item.started
                for start, end, duration in item.segments:
                    if elapsed <= duration:
                        u = max(0.0, elapsed / duration)
                        blend = 10 * u**3 - 15 * u**4 + 6 * u**5
                        target = tuple(a + (b - a) * blend for a, b in zip(start, end))
                        break
                    elapsed -= duration
                else:
                    target = item.segments[-1][1]
                if max(abs(a - b) for a, b in zip(target, self.pose)) > 0.25:
                    item.error_since = item.error_since or now
                    if now - item.error_since > 0.4:
                        self.publish(self.pose)
                        self.finish(item, "failed", "关节未跟随动作，已请求保持；未确认动作完成")
                        return
                else:
                    item.error_since = 0.0
            self.publish(target)
            duration = 0 if item.hold is not None else sum(s[2] for s in item.segments)
            if now - item.started < duration:
                return
            at_target = (max(abs(a - b) for a, b in zip(target, self.pose)) <= self.cfg["tolerance"]
                         and self.speed <= 0.05
                         and (item.hold is not None or item.next_waypoint == len(item.segments)))
            item.stable_since = (item.stable_since or now) if at_target else 0.0
            if item.stable_since and now - item.stable_since >= 0.25:
                self.finish(item, "cancelled" if item.cancel else "completed",
                            "头部动作已取消并保持" if item.cancel else "头部动作已完成")
            elif now - item.started > duration + 2:
                self.publish(self.pose)
                self.finish(item, "failed", "未确认头部到位，已请求保持；不能声称动作完成")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, payload, code=200):
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if self.path != "/status":
            self.reply({"status": "rejected", "detail": "Unknown endpoint"}, 404)
            return
        self.reply(self.server.node.status())

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1024:
                raise ValueError("Invalid request size")
            self.connection.settimeout(3)
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Expected JSON object")
            request_id = payload.get("request_id")
            if request_id is not None and (not isinstance(request_id, str) or not 1 <= len(request_id) <= 128):
                raise ValueError("Invalid request ID")
            if self.path == "/actions":
                if (set(payload) != {"request_id", "gesture"} or request_id is None
                        or payload["gesture"] not in ("nod", "shake", "home")):
                    raise ValueError("Unsupported head gesture")
                item = self.server.node.submit(request_id, payload["gesture"])
                wait = 16
            elif self.path == "/cancel":
                if set(payload) != {"request_id"}:
                    raise ValueError("Invalid cancel request")
                item = self.server.node.cancel(request_id)
                wait = 3
                if item is None:
                    self.reply({"status": "not_running", "detail": "没有对应的头部动作；不代表整机停止"})
                    return
            else:
                self.reply({"status": "rejected", "detail": "Unknown endpoint"}, 404)
                return
            if item.done.wait(wait):
                self.reply(item.result)
            else:
                self.server.node.cancel(item.request_id)
                self.reply({"status": "unknown", "request_id": item.request_id,
                            "gesture": item.gesture, "detail": "结果未确认，已请求取消"})
        except (ValueError, TypeError, OSError) as exc:
            self.reply({"status": "rejected", "detail": str(exc)}, 400)


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def main(args=None):
    rclpy.init(args=args)
    node = None
    server = None
    path = None
    try:
        node = HeadBridge()
        path = Path(node.cfg["socket_path"])
        if not node.cfg["socket_path"] or not path.is_absolute():
            raise ValueError("socket_path must be configured as an absolute path")
        parent = path.parent.stat()
        if parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) & 0o077:
            raise ValueError("socket_path parent must be a private directory owned by this user")
        if path.exists():
            raise ValueError("socket_path already exists; check the old bridge before restarting")
        server = Server(str(path), Handler)
        server.node = node
        os.chmod(path, 0o600)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        node.get_logger().info("Head-action bridge started; no movement until a request is received")
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        if node is not None:
            with node.lock:
                if node.active is not None:
                    # Only request a hold when state and exclusive control are still valid.
                    if rclpy.ok() and not node.problem():
                        node.publish(node.pose)
                    node.finish(node.active, "failed", "动作服务退出，未确认本体停稳")
        if server is not None:
            server.shutdown()
            server.server_close()
            path.unlink(missing_ok=True)
        if node is not None:
            node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
