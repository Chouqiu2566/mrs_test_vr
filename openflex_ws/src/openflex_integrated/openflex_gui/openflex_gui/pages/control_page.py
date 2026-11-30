"""UI builder for one OpenFleX control-center page."""
from __future__ import annotations

import array
import json
import math
import os
import re
import shlex
import struct
import subprocess
import tempfile
import wave
from pathlib import Path

from PySide6.QtCore import QProcess, QTimer
from PySide6.QtWidgets import QComboBox, QSlider

from ..constants import SENSOR_CAMERA_PROFILES, ARENA_CAPTURE_API_PORT
from ..main_window import (
    ArenaControlPanel,
    ArenaRuntimeController,
    PAGE_SENSORS,
    QCheckBox,
    QFont,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
    Qt,
    StatusDot,
)


# ── 语音控制：PulseAudio 设备 / 提示音 / 电平 ────────────────────
VOICE_RECEIVER_SCRIPT = "/home/1024201092WYH/openflex_all/openflex_ws/src/openflex_vla/openflex_voice_receiver.py"
VOICE_RECEIVER_PYTHON = "/usr/bin/python3"  # 系统 python 才有 pyusb (xvf_host) + sherpa + edge_tts

# ── 语音助手（大模型对话版）──────────────────────────────────────
VOICE_ASSISTANT_SCRIPT = "/home/1024201092WYH/respeaker_fw/voice_assistant.py"
VOICE_CMD_FILE = "/tmp/openflex_voice_cmd.json"
# 语音助手每轮「听到→回复→动作」的只读回显文件（GUI 轮询显示，不消费）
VOICE_LAST_FILE = "/tmp/openflex_voice_last.json"
# 运行许可文件：启动时创建并每 2 秒刷新 mtime，助手靠它判断该不该继续跑
VOICE_ENABLE_FILE = "/tmp/openflex_voice_enable"

# ── 动作示教录制 ──
MOTION_RECORDER_SCRIPT = "/home/1024201092WYH/respeaker_fw/motion_recorder_daemon.py"
MOTIONS_DIR = "/home/1024201092WYH/respeaker_fw/motions"
MOTION_INDEX_FILE = os.path.join(MOTIONS_DIR, "index.json")
MOTION_TMP_FILE = "/tmp/motion_rec_tmp.json"
MOTION_ARM_JOINTS = 7
# 示教动作回放速度（助手读取）
MOTION_SPEED_FILE = "/tmp/motion_playback_speed"
# 外部急停信号（助手 0.5 秒轮询一次）
ESTOP_FILE = "/tmp/openflex_estop"
# 独立回放脚本（GUI 直接调用，不依赖语音助手）
MOTION_PLAYER_SCRIPT = "/home/1024201092WYH/respeaker_fw/motion_player.py"
XVF_HOST_SCRIPT = os.path.expanduser("~/respeaker_44mm_firmware/xvf_host.py")
VOICE_LLM_HEALTH = "http://127.0.0.1:8765/health"
XVF_HOST_PYTHON = "/usr/bin/python3"
LED_EFFECTS = [
    ("关闭", 0), ("呼吸", 1), ("彩虹", 2),
    ("单色", 3), ("跟随说话方向", 4), ("环形", 5),
]
LED_ACTION_MODES = {
    "led_off": 0, "led_breath": 1, "led_rainbow": 2,
    "led_single": 3, "led_doa": 4, "led_ring": 5,
}


def _xvf_exec(win, args):
    """调用 xvf_host.py 控制麦克风阵列（LED / DOA 等）"""
    import subprocess as _sp
    if not os.path.isfile(XVF_HOST_SCRIPT):
        win._log_err(f'XVF3800 控制脚本不存在：{XVF_HOST_SCRIPT}')
        return False
    try:
        # xvf_host.py 依赖 pyusb，系统 python3 已装；gr00t16 环境没有
        r = _sp.run([XVF_HOST_PYTHON, XVF_HOST_SCRIPT] + [str(a) for a in args],
                    capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            win._log_err(f'XVF3800 命令失败：{(r.stderr or r.stdout).strip()[:200]}')
            return False
        return True
    except Exception as exc:  # noqa: BLE001
        win._log_err(f'XVF3800 命令异常：{exc}')
        return False


def _voice_set_led(win, mode, label=None):
    """设置 LED 灯效模式"""
    if _xvf_exec(win, ["LED_EFFECT", "--values", mode]):
        win._log(f'麦克风阵列灯效已设为「{label or mode}」')


def _voice_set_led_brightness(win, value):
    if _xvf_exec(win, ["LED_BRIGHTNESS", "--values", int(value)]):
        win._log(f'麦克风阵列灯亮度已设为 {int(value)}')


def _voice_set_led_color(win, rgb):
    """设置灯环颜色（十六进制传参，跟 xvf_host 的格式一致）。"""
    if _xvf_exec(win, ["LED_COLOR", "--values", "0x%06X" % int(rgb)]):
        win._log(f'灯环颜色已设为 0x{int(rgb):06X}')


def _read_led_color(win):
    """读回当前灯色（0xRRGGBB）。读不到返回 None。"""
    import re as _re
    try:
        r = subprocess.run([XVF_HOST_PYTHON, XVF_HOST_SCRIPT, "LED_COLOR"],
                           capture_output=True, text=True, timeout=10)
        m = _re.search(r"LED_COLOR:\s*\[(0[xX][0-9a-fA-F]+|\d+)\]", r.stdout or "")
        if m:
            return int(m.group(1), 0)
    except Exception:  # noqa: BLE001
        pass
    return None


def _read_led_effect(win):
    """读回当前灯效模式（0~5）。读不到返回 None。"""
    import re as _re
    try:
        r = subprocess.run([XVF_HOST_PYTHON, XVF_HOST_SCRIPT, "LED_EFFECT"],
                           capture_output=True, text=True, timeout=10)
        m = _re.search(r"LED_EFFECT:\s*\[(\d+)\]", r.stdout or "")
        if m:
            return int(m.group(1))
    except Exception:  # noqa: BLE001
        pass
    return None


def _read_led_brightness(win):
    """读回 LED_BRIGHTNESS（1~100）。读不到返回 None。"""
    import re as _re
    try:
        r = subprocess.run([XVF_HOST_PYTHON, XVF_HOST_SCRIPT, "LED_BRIGHTNESS"],
                           capture_output=True, text=True, timeout=10)
        m = _re.search(r"LED_BRIGHTNESS:\s*\[(\d+)\]", r.stdout or "")
        if m:
            return int(m.group(1))
    except Exception:  # noqa: BLE001
        pass
    return None


def _voice_led_scale(win, factor):
    """调灯环亮度，按当前模式走不同通道。

    这个固件里两个参数分工不同（实测）：
      - 单色模式：亮灭由 LED_COLOR 的 RGB 值决定，LED_BRIGHTNESS 不起作用
      - 呼吸/彩虹/DOA/环形：颜色由固件自己算，亮度由 LED_BRIGHTNESS 决定
    之前 LED_BRIGHTNESS 被留在 3，导致所有动态灯效几乎不亮、只有单色能看见。
    """
    cur_mode = _read_led_effect(win)
    if cur_mode == 3:
        cur = _read_led_color(win)
        if cur is None:
            win._log_err('读不到当前灯色，无法调整亮度')
            return
        r = int(min(255, max(0, ((cur >> 16) & 0xFF) * factor)))
        g = int(min(255, max(0, ((cur >> 8) & 0xFF) * factor)))
        b = int(min(255, max(0, (cur & 0xFF) * factor)))
        rgb = (r << 16) | (g << 8) | b
        if _xvf_exec(win, ["LED_COLOR", "--values", "0x%06X" % rgb]):
            win._log(f'单色亮度 {factor:.0%} → 0x{rgb:06X}')
    else:
        cur = _read_led_brightness(win)
        if cur is None:
            cur = 100
        nb = int(min(100, max(1, cur * factor)))
        if _xvf_exec(win, ["LED_BRIGHTNESS", "--values", nb]):
            win._log(f'动态灯效亮度 → {nb}')


def _voice_execute_action(win, action, text=""):
    """执行语音指令（由大模型识别出的 action）"""
    action = (action or "").strip()
    if not action or action == "none":
        return
    win._log("=" * 50)
    win._log(f'语音指令：{text or "(无)"} → {action}')
    if action in LED_ACTION_MODES:
        mode = LED_ACTION_MODES[action]
        combo = getattr(win, "voice_led_combo", None)
        if combo is not None:
            for i in range(combo.count()):
                if combo.itemData(i) == mode:
                    combo.setCurrentIndex(i)
                    break
        _voice_set_led(win, mode, action)
        return
    if action == "led_bright":
        _voice_set_led_brightness(win, 100); return
    if action == "led_dim":
        _voice_set_led_brightness(win, 25); return
    handlers = {
        # 整机 / CAN / VR
        "enable_can": "_on_enable_can",
        "disable_can": "_on_disable_can",
        "bringup_start": "_on_start_bringup",
        "bringup_stop": "_on_stop_bringup",
        "vr_start": "_on_start_vr",
        "vr_stop": "_on_stop_vr",
        "status": "_on_check_status",
        # 传感启动页
        "camera_start": "_on_start_camera_viewer",
        "camera_stop": "_on_stop_camera_viewer",
        "lidar_start": "_on_start_lidar_viewer",
        "lidar_stop": "_on_stop_lidar_viewer",
        "tactile_start": "_on_start_tactile",
        "tactile_stop": "_on_stop_tactile",
        "video_start": "_on_start_video",
        "video_stop": "_on_stop_video",
        "locate_start": "_on_start_fast_lio",
        "locate_stop": "_on_stop_fast_lio",
        # 数据采集页
        "collect_start": "_on_start_data_collection",
        "collect_stop": "_on_stop_data_collection",
        "shutdown_all": "_on_shutdown_all",
        # 模型推理页
        "infer_start": "_on_start_simulation_inference",
        "infer_pause": "_on_pause_simulation_inference",
        "infer_resume": "_on_resume_simulation_inference",
        "infer_stop": "_on_stop_simulation_inference",
        "infer_takeover": "_on_inference_human_takeover",
        # 模型训练页
        "train_start": "_start_training",
        "train_stop": "_stop_training",
        "train_env": "_check_training_environment",
    }
    name = handlers.get(action)
    if not name:
        win._log_err(f'未知语音指令：{action}'); return
    fn = getattr(win, name, None)
    if fn is None:
        win._log_err(f'控制台未实现该方法：{name}'); return
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        win._log_err(f'执行语音指令失败：{exc}')


def _voice_enable_touch(win):
    """语音运行许可心跳：GUI 每 2 秒刷新一次，助手据此判断是否该继续运行。

    进程退出/GUI 关掉后不再刷新，助手 10 秒内自行退出 ——
    保证「没点启动按钮就不会响应唤醒」。
    """
    import time as _time
    proc = getattr(win, '_proc_voice', None)
    if proc is None or proc.processId() == 0:
        timer = getattr(win, '_voice_enable_timer', None)
        if timer is not None:
            timer.stop()
        try:
            os.remove(VOICE_ENABLE_FILE)
        except OSError:
            pass
        return
    try:
        now = _time.time()
        if os.path.exists(VOICE_ENABLE_FILE):
            os.utime(VOICE_ENABLE_FILE, (now, now))
        else:
            with open(VOICE_ENABLE_FILE, 'w', encoding='utf-8') as f:
                f.write(str(now))
    except OSError:
        pass


def _voice_poll_last(win):
    """把语音助手每轮的结果「听到→回复→动作」显示到控制台日志区。

    只读 /tmp/openflex_voice_last.json（助手用原子写不断覆盖），按时间戳去重，
    不删除文件、不影响指令执行链路。只在真正发生对话时显示三行。
    """
    import json as _json
    if not os.path.isfile(VOICE_LAST_FILE):
        return
    try:
        with open(VOICE_LAST_FILE, encoding="utf-8") as f:
            rec = _json.load(f)
    except Exception:
        return
    key = '%s|%s|%s' % (rec.get('t'), rec.get('text'), rec.get('action'))
    if key == getattr(win, '_voice_last_key', None):
        return
    win._voice_last_key = key
    text = rec.get('text') or ''
    if not text.strip():
        return
    reply = rec.get('reply') or ''
    action = rec.get('action') or 'none'
    win._log(f'🎤 听到：{text}')
    win._log(f'🤖 回复：{reply or "(无)"}')
    win._log(f'⚙ 动作：{action if action != "none" else "无（仅对话）"}')


def _motion_safe_key(name):
    """把动作名转成安全文件名。"""
    keep = []
    for ch in name:
        keep.append(ch if (ch.isalnum() or ch in "-_") else "_")
    key = "".join(keep).strip("_")
    return key or "motion"


def _motion_save(win, name, phrases):
    """把 /tmp 里录好的轨迹存进动作库，并更新 index.json。

    动作库格式与 ~/respeaker_fw/motion_lib.py 保持一致：
      index.json = {key: {name, file, arm, duration, phrases}}
      动作文件   = {name, arm, duration, phrases, keyframes:[{t, joints, gripper}]}
    """
    if not os.path.isfile(MOTION_TMP_FILE):
        win._log_err('没有录制数据（%s 不存在）' % MOTION_TMP_FILE)
        return None
    try:
        with open(MOTION_TMP_FILE, encoding='utf-8') as f:
            payload = json.load(f)
    except Exception as exc:  # noqa: BLE001
        win._log_err(f'读取录制数据失败：{exc}')
        return None

    kfs = payload.get('keyframes') or []
    if not kfs:
        win._log_err('录制数据为空')
        return None

    # 自动选活动幅度更大的那条手臂
    arm = 'left'
    spans = {}
    for side in ('left', 'right'):
        vals = [k[side]['joints'] for k in kfs if side in k]
        if vals:
            spans[side] = sum(max(v[i] for v in vals) - min(v[i] for v in vals)
                              for i in range(MOTION_ARM_JOINTS))
    if spans:
        arm = max(spans, key=spans.get)

    frames = [{'t': round(k['t'], 4), 'joints': k[arm]['joints'],
               'gripper': k[arm]['gripper']} for k in kfs if arm in k]
    if not frames:
        win._log_err(f'{arm} 手臂没有录到数据')
        return None

    os.makedirs(MOTIONS_DIR, exist_ok=True)
    try:
        with open(MOTION_INDEX_FILE, encoding='utf-8') as f:
            index = json.load(f)
        if not isinstance(index, dict):
            index = {}
    except Exception:  # noqa: BLE001
        index = {}

    key = _motion_safe_key(name)
    base, n = key, 2
    while key in index:
        key = f'{base}_{n}'
        n += 1

    data = {'name': name, 'arm': arm, 'duration': round(frames[-1]['t'], 3),
            'phrases': phrases, 'keyframes': frames}
    path = os.path.join(MOTIONS_DIR, key + '.json')
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        index[key] = {'name': name, 'file': key + '.json', 'arm': arm,
                      'duration': data['duration'], 'phrases': phrases}
        with open(MOTION_INDEX_FILE, 'w', encoding='utf-8') as f:
            json.dump(index, f, ensure_ascii=False, indent=1)
    except Exception as exc:  # noqa: BLE001
        win._log_err(f'保存动作失败：{exc}')
        return None

    win._log_ok(f'动作已保存：{name}（{arm} 臂，{len(frames)} 关键帧，'
                f'{data["duration"]:.1f}s）→ {path}')
    win._log(f'触发词：{"、".join(phrases)}')
    try:
        win._motion_refresh_list()      # 新动作立刻出现在「动作回放」下拉里
    except Exception:  # noqa: BLE001
        pass
    return key


def _motion_proc_output(win):
    """读录制器输出；收到 SAVED 就弹对话框命名并入库。"""
    proc = getattr(win, '_motion_proc', None)
    if proc is None:
        return
    data = bytes(proc.readAllStandardOutput()).decode(errors='replace')
    for line in data.splitlines():
        line = line.strip()
        if line.startswith('SAVED'):
            parts = line.split()
            frames = int(parts[2]) if len(parts) > 2 else 0
            secs = float(parts[3]) if len(parts) > 3 else 0.0
            win._log(f'录制完成：{frames} 帧，{secs:.1f} 秒')
            _motion_prompt_save(win)
        elif line == 'EMPTY':
            win._log_err('没录到数据（手臂没动，或整机控制没启动）')
            win._motion_set_buttons(idle=True)
        elif line == 'READY':
            pass


def _motion_prompt_save(win):
    """弹两个对话框：动作名称 + 触发词，然后存入动作库。"""
    from PySide6.QtWidgets import QInputDialog

    name, ok = QInputDialog.getText(win, '保存动作', '动作名称（例如：挥手）：')
    if not ok or not name.strip():
        win._log('已取消保存动作')
        win._motion_set_buttons(idle=True)
        return
    name = name.strip()

    default_phrases = name + '，' + name + '一下'
    text, ok2 = QInputDialog.getText(
        win, '语音触发词',
        '用哪些说法可以触发这个动作？（用中文逗号或英文逗号分隔）',
        text=default_phrases)
    if not ok2 or not text.strip():
        phrases = [name]
    else:
        phrases = [p.strip() for p in text.replace('，', ',').split(',') if p.strip()]
        if not phrases:
            phrases = [name]

    _motion_save(win, name, phrases)
    win._motion_set_buttons(idle=True)


def _voice_poll_cmd(win):
    """轮询语音助手的输出：每轮结果只读显示 + 控制指令消费执行"""
    import json as _json
    _voice_poll_last(win)
    if not os.path.isfile(VOICE_CMD_FILE):
        return
    try:
        with open(VOICE_CMD_FILE, encoding="utf-8") as f:
            rec = _json.load(f)
    except Exception:
        return
    try:
        os.remove(VOICE_CMD_FILE)
    except OSError:
        pass
    _voice_execute_action(win, rec.get("action", ""), rec.get("text", ""))


def _llm_alive(timeout=1.5):
    import urllib.request as _ur
    try:
        with _ur.urlopen(VOICE_LLM_HEALTH, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False
_TEST_TONE_PATH = None


def _pactl_devices(kind):
    """枚举 PulseAudio 设备：kind='sources'（输入）或 'sinks'（输出）。

    返回 [(显示名, 设备名), ...]；设备名可直接用于 parec --device / paplay -d。
    输入侧过滤掉 monitor 源（那是输出回环，不是麦克风）。
    """
    try:
        out = subprocess.run(
            ['pactl', 'list', kind], capture_output=True, text=True, timeout=5,
            # 强制英文输出，避免 zh_CN 本地化把 Name:/Description: 变成中文导致解析失败
            env={**os.environ, 'LC_ALL': 'C'},
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    devices = []
    name = desc = None
    for raw in out.splitlines():
        line = raw.strip()
        if line.startswith('Name: '):
            name = line[len('Name: '):]
        elif line.startswith('Description: '):
            desc = line[len('Description: '):]
        elif line == '':
            if name and not (kind == 'sources' and name.endswith('.monitor')):
                devices.append((desc or name, name))
            name = desc = None
    if name and not (kind == 'sources' and name.endswith('.monitor')):
        devices.append((desc or name, name))
    return devices


def _pactl_get_volume(kind, name):
    """读取设备当前音量百分比；失败返回 None。"""
    try:
        out = subprocess.run(
            ['pactl', f'get-{kind[:-1]}-volume', name],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r'(\d+)%', out)
    return int(match.group(1)) if match else None


def _pactl_set_volume(kind, name, pct):
    """设置设备音量（百分比）。"""
    try:
        subprocess.run(
            ['pactl', f'set-{kind[:-1]}-volume', name, f'{int(pct)}%'],
            capture_output=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _test_tone_path():
    """生成一个 1.5s 880Hz 提示音 WAV，返回路径（缓存复用）。

    用 1.5s 而不是更短：PulseAudio 挂起(SUSPENDED)的 sink 唤醒要 ~0.5-1s，
    太短的音会在设备还没出声前就播完，导致「输出测试无效」。
    """
    global _TEST_TONE_PATH
    if _TEST_TONE_PATH and os.path.exists(_TEST_TONE_PATH):
        return _TEST_TONE_PATH
    path = os.path.join(tempfile.gettempdir(), 'openflex_test_tone.wav')
    rate = 44100
    frames = int(rate * 1.5)
    try:
        with wave.open(path, 'wb') as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(rate)
            data = bytearray()
            for i in range(frames):
                value = int(0.9 * 32767 * math.sin(2 * math.pi * 880.0 * i / rate))
                data += struct.pack('<h', value)
            writer.writeframes(bytes(data))
    except OSError:
        return path
    _TEST_TONE_PATH = path
    return path


def _rms_s16le(data):
    """16kHz 单声道 s16le 原始字节的 RMS 电平。"""
    if not data:
        return 0.0
    samples = array.array('h')
    samples.frombytes(data[:len(data) - (len(data) % 2)])
    if not samples:
        return 0.0
    count = len(samples)
    mean = sum(samples) / count
    variance = sum((x - mean) ** 2 for x in samples) / count
    return variance ** 0.5


def build(self) -> QWidget:
    page = QWidget()
    page.setObjectName('controlPage')
    root = QVBoxLayout(page)
    root.setContentsMargins(28, 24, 28, 28)
    root.setSpacing(18)

    title = QLabel('整机控制')
    title.setObjectName('pageTitle')
    title.setFont(QFont('Sans', 22, QFont.Bold))
    subtitle = QLabel('按启动顺序完成 CAN、执行器检查，再启动整机控制。')
    subtitle.setObjectName('pageSubtitle')
    self.control_page_title = title
    self.control_page_subtitle = subtitle
    root.addWidget(title)
    root.addWidget(subtitle)

    self.simulation_control_panel = self._build_simulation_control_panel()
    root.addWidget(self.simulation_control_panel, 1)

    local_machine_profile = self.simulation_targets['local']
    active_machine_profile = self.simulation_targets.get(
        self.simulation_target_combo.currentData(), local_machine_profile
    )
    configured_arena_root = str(active_machine_profile.get('arena_repo_root', '')).strip()
    configured_path = Path(configured_arena_root).expanduser()
    arena_repo_root = configured_arena_root
    if (
        configured_path.is_dir()
        and not (configured_path / 'scripts' / 'teleop_vr_openflex.py').is_file()
        and (configured_path / 'arena_benchmark' / 'scripts' / 'teleop_vr_openflex.py').is_file()
    ):
        arena_repo_root = str(configured_path / 'arena_benchmark')
    arena_python_path = active_machine_profile.get('arena_python_path', '')
    if not str(arena_python_path).strip() and arena_repo_root:
        candidate_python = Path(arena_repo_root).expanduser() / '.venv' / 'bin' / 'python'
        if candidate_python.is_file():
            arena_python_path = str(candidate_python)
    local_configured_root = str(local_machine_profile.get('arena_repo_root', '')).strip()
    local_path = Path(local_configured_root).expanduser()
    local_catalog_root = local_path / 'arena_benchmark' if (
        local_path.is_dir()
        and (local_path / 'arena_benchmark' / 'configs').is_dir()
    ) else local_path
    self.arena_control_panel = ArenaControlPanel(
        arena_repo_root,
        arena_python_path,
        catalog_repo_root=str(local_catalog_root),
        catalog_additional_roots=(
            str(local_catalog_root / 'configs'),
        ),
        parent=self,
    )
    # Graceful shutdown endpoint; for remote targets the SSH -L tunnel makes the
    # remote loopback port reachable at this same local address.
    self.arena_kit_runner.set_app_stop_url(
        f"http://127.0.0.1:{ARENA_CAPTURE_API_PORT}/api/v1/session/stop"
    )
    self.arena_runtime_controller = ArenaRuntimeController(
        repo_path_getter=lambda: self.arena_control_panel.repo_root,
        python_path_getter=lambda: self.arena_control_panel.python_path,
        settings=self.settings,
        kit_runner=self.arena_kit_runner,
        ros_runner=self.arena_ros_runner,
        openflex_setup_path=lambda: self.simulation_targets['local']['underlay_setup'],
        ros_setup_getter=lambda: self.simulation_targets['local']['ros_setup'],
        ros_domain_id_getter=lambda: self.ros_domain_id,
        log=self._append_simulation_log,
        refresh_buttons=self._refresh_simulation_task_buttons,
        task_yaml_path_getter=lambda: self.arena_control_panel.selected_task_yaml_path,
        scene_yaml_path_getter=lambda: self.arena_control_panel.selected_scene_yaml_path,
        task_id_getter=lambda: self.arena_control_panel.selected_native_task_id,
        scene_id_getter=lambda: self.arena_control_panel.selected_scene_id,
        random_seed_getter=lambda: self.arena_control_panel.random_seed,
        episodes_getter=lambda: self.arena_control_panel.episode_count_spin.value(),
        session_metadata_path_getter=lambda: (
            str(Path(self.simulation_targets.get(
                self.simulation_target_combo.currentData(), {}
            ).get('arena_hdf5_root', '') or 'outputs/datasets') / 'session.json')
        ),
        enable_cameras_getter=lambda: (
            any(self.sim_camera_controls[key]['enabled'].isChecked()
                for key in self.sim_camera_controls)
            if hasattr(self, 'sim_camera_controls') else True
        ),
        record_image_hz_getter=lambda: (
            float(SENSOR_CAMERA_PROFILES.get(
                self.sim_camera_profile.currentData(), {}
            ).get('fps', 15.0))
            if hasattr(self, 'sim_camera_profile') and self.sim_camera_profile.currentData()
            else 15.0
        ),
        synthetic_vr_getter=lambda: self._arena_synthetic_input(),
        machine_profile_getter=lambda: self.simulation_targets.get(
            self.simulation_target_combo.currentData(), {}
        ),
        local_repo_path_getter=lambda: self.arena_control_panel.repo_root,
        yaml_catalog_root_getter=lambda: self.arena_control_panel.catalog_environments_root,
        headless_getter=lambda: self.sim_headless_check.isChecked(),
        webrtc_getter=lambda: self.sim_webrtc_check.isChecked(),
        render_hz_getter=lambda: self.sim_render_spin.value(),
        physics_hz_getter=lambda: self.sim_physics_spin.value(),
        record_dir_getter=lambda: self.simulation_targets.get(
            self.simulation_target_combo.currentData(), {}
        ).get('arena_hdf5_root', '') or None,
        data_mode_getter=lambda: self.data_mode_combo.currentData(),
        lidar_enabled_getter=lambda: self.sim_sensor_configuration_controls[
            'lidar'
        ]['enabled'].isChecked(),
        client_address_getter=lambda: self.simulation_targets.get(
            self.simulation_target_combo.currentData(), {}
        ).get('arena_client_address') or self.simulation_targets.get(
            self.simulation_target_combo.currentData(), {}
        ).get('sim_client_address', ''),
        reset_randomization_getter=lambda: self.arena_control_panel.reset_randomization,
        runtime_state_changed=lambda component, state: self._on_arena_task_state_changed(
            'Arena Kit' if component == 'kit' else 'Arena ROS 桥', state
        ),
    )
    self.arena_control_panel.start_all_button.clicked.connect(self._on_arena_start_all)
    self.arena_control_panel.classic_sim_import_button.clicked.connect(
        self._on_arena_import_to_classic_sim
    )
    self.arena_control_panel.start_kit_button.clicked.connect(self._on_arena_start_kit)
    self.arena_control_panel.start_ros_button.clicked.connect(self._on_arena_start_ros)
    self.arena_control_panel.stop_kit_button.clicked.connect(self._on_arena_stop_kit)
    self.arena_control_panel.stop_ros_button.clicked.connect(self._on_arena_stop_ros)
    self.arena_control_panel.stop_all_button.clicked.connect(self._on_arena_stop_all)
    self.arena_control_panel.seed_mode_combo.currentIndexChanged.connect(
        lambda _index: self._on_arena_scene_task_changed()
    )
    self.arena_control_panel.seed_spin.valueChanged.connect(
        lambda _value: self._on_arena_scene_task_changed()
    )
    self.arena_control_panel.episode_count_spin.valueChanged.connect(
        lambda _value: self._on_arena_scene_task_changed()
    )
    # Compatibility aliases keep the existing runner and UI tests stable.
    self.arena_repo_edit = self.arena_control_panel.repo_path_edit
    self.arena_python_edit = self.arena_control_panel.python_path_edit
    self.btn_arena_browse = self.arena_control_panel.browse_button
    self.arena_kit_status = self.arena_control_panel.kit_status
    self.arena_ros_status = self.arena_control_panel.ros_status
    self.btn_arena_start_all = self.arena_control_panel.start_all_button
    self.btn_arena_start_kit = self.arena_control_panel.start_kit_button
    self.btn_arena_start_ros = self.arena_control_panel.start_ros_button
    self.btn_arena_stop_all = self.arena_control_panel.stop_all_button
    # ArenaControlPanel 的子面板已经分散到各个页面：
    # - configuration_panel: 在仿真配置页面（或机器配置对话框，待确认）
    # - selection_panel: 在任务配置页面
    # - launch_panel: 未使用，其功能已被数据采集页面的自定义启动控件替代
    # - episode_count_spin: 从selection_panel移到数据采集页面
    # sensor_panel 已彻底删除，相机状态改走每路相机控件聚合
    # 所以不需要在整机控制页面显示整个 arena_control_panel
    # 但保留对象引用，因为其他地方需要访问其属性和控件
    #
    # 关键：必须先隐藏再处理子面板，避免在子面板reparent过程中短暂显示
    self.arena_control_panel.setVisible(False)
    self.arena_control_panel.hide()

    self.simulation_log_panel, self.simulation_log_view, _ = self._build_log_panel(
        '仿真运行日志', 'simulationLogCard', 'simulationLog',
        '当前运行模式的启动输出、错误和进程状态会显示在这里。',
    )
    root.addWidget(self.simulation_log_panel, 1)

    splitter = QSplitter(Qt.Horizontal)
    splitter.setChildrenCollapsible(False)
    self.control_splitter = splitter
    self._control_layout_vertical = False
    root.addWidget(splitter, 1)

    workflow = QFrame()
    workflow.setObjectName('controlWorkflow')
    # 整机控制流程卡片随左列一起收窄。
    workflow.setMinimumWidth(360)
    workflow_layout = QVBoxLayout(workflow)
    workflow_layout.setContentsMargins(0, 0, 0, 0)
    workflow_layout.setSpacing(0)

    workflow_header = QFrame()
    workflow_header.setObjectName('panelHeader')
    workflow_header_layout = QHBoxLayout(workflow_header)
    workflow_header_layout.setContentsMargins(20, 17, 20, 16)
    workflow_header_layout.setSpacing(12)
    workflow_title_layout = QVBoxLayout()
    workflow_title_layout.setContentsMargins(0, 0, 0, 0)
    workflow_title_layout.setSpacing(5)
    workflow_title = QLabel('整机控制')
    workflow_title.setObjectName('panelTitle')
    workflow_title.setFont(QFont('Sans', 15, QFont.Bold))
    workflow_copy = QLabel('按顺序准备底层接口、执行器和控制器')
    workflow_copy.setObjectName('panelCopy')
    workflow_title_layout.addWidget(workflow_title)
    workflow_title_layout.addWidget(workflow_copy)
    workflow_header_layout.addLayout(workflow_title_layout)
    workflow_header_layout.addStretch(1)
    workflow_layout.addWidget(workflow_header)

    self.dot_can = StatusDot()
    self.btn_enable_can = self._button('启用全部 CAN', 'primary')
    self.btn_enable_can.clicked.connect(self._on_enable_can)
    self.btn_disable_can = self._button('禁用全部', 'danger')
    self.btn_disable_can.clicked.connect(self._on_disable_can)
    workflow_layout.addWidget(self._build_control_step(
        '1', 'CAN 总线', '先启用并确认 can0–can5 接口', self.dot_can,
        (self.btn_enable_can, self.btn_disable_can),
        {'idle': '待启动', 'running': '通道在线', 'error': '接口异常'},
    ))

    self.dot_status = StatusDot()
    self.btn_status = self._button('检查全部状态', 'secondary')
    self.btn_status.clicked.connect(self._on_check_status)
    workflow_layout.addWidget(self._build_control_step(
        '2', '电机状态', '检查全部控制器、节点和电机反馈', self.dot_status,
        (self.btn_status,),
        {'idle': '待检查', 'running': '检查中', 'error': '状态异常'},
    ))

    self.dot_bringup = StatusDot()
    self.btn_bringup_start = self._button('启动整机控制', 'primary')
    self.btn_bringup_start.clicked.connect(self._on_start_bringup)
    self.btn_hand_mode = self._button('夹爪', 'secondary')
    self.btn_hand_mode.setObjectName('handModeButton')
    self.btn_hand_mode.setCheckable(True)
    self.btn_hand_mode.setToolTip('切换为灵巧手模式')
    self.btn_hand_mode.toggled.connect(self._on_hand_mode_toggled)
    workflow_header_layout.addWidget(self.btn_hand_mode, 0, Qt.AlignTop)
    self.btn_bringup_stop = self._button('停止整机', 'danger')
    self.btn_bringup_stop.setEnabled(False)
    self.btn_bringup_stop.clicked.connect(self._on_stop_bringup)
    self.btn_bringup_vr_start = self._button('启动整机+VR控制', 'primary')
    self.btn_bringup_vr_start.setToolTip('启动整机控制和 VR 操作；不包含相机图传')
    self.btn_bringup_vr_start.clicked.connect(self._on_start_bringup_vr)
    self.btn_bringup_vr_stop = self._button('停止整机+VR控制', 'danger')
    self.btn_bringup_vr_stop.setEnabled(False)
    self.btn_bringup_vr_stop.clicked.connect(self._on_stop_bringup_vr)
    workflow_layout.addWidget(self._build_control_step(
        '3', '启动整机控制', '加载全部控制器并进入可操作状态', self.dot_bringup,
        (
            self.btn_bringup_start,
            self.btn_bringup_stop,
            self.btn_bringup_vr_start,
            self.btn_bringup_vr_stop,
        ),
        {'idle': '待启动', 'running': '运行中', 'error': '启动异常'},
        primary=True,
    ))
    # Keep the workflow card at its content height; spare column space
    # belongs below the cards so the VR panel stays directly underneath.

    left_column = QFrame()
    left_column.setObjectName('controlLeftColumn')
# 左列（整机控制流程 + VR/语音卡片）收窄，把空间让给右侧运行诊断。
    left_column.setMinimumWidth(470)
    left_column_layout = QVBoxLayout(left_column)
    left_column_layout.setContentsMargins(0, 0, 0, 0)
    left_column_layout.setSpacing(12)
    left_column_layout.addWidget(workflow)

    right_column = QFrame()
    right_column.setObjectName('controlRightColumn')
# 运行诊断列保持原宽度，左列收窄后由 splitter 自动补足。
    right_column.setMinimumWidth(360)
    right_column_layout = QVBoxLayout(right_column)
    right_column_layout.setContentsMargins(0, 0, 0, 0)
    right_column_layout.setSpacing(0)

    vr_card = QFrame()
    vr_card.setObjectName('vrCard')
    vr_layout = QVBoxLayout(vr_card)
    vr_layout.setContentsMargins(18, 17, 18, 18)
    vr_layout.setSpacing(9)
    vr_kicker = QLabel('OPENXR')
    vr_kicker.setObjectName('kicker')
    vr_title = QLabel('VR 遥操作')
    vr_title.setObjectName('cardTitle')
    vr_copy = QLabel('控制双臂、头部、升降台与可选底盘。')
    vr_copy.setObjectName('cardCopy')
    vr_copy.setWordWrap(True)
    self.dot_vr = StatusDot()
    vr_status_row = QHBoxLayout()
    vr_status = QLabel()
    vr_status.setObjectName('statusText')
    self.dot_vr.bind_status_label(vr_status, {
        'idle': '设备待启动',
        'running': '运行中',
        'error': '连接异常',
    })
    vr_status_row.addWidget(self.dot_vr)
    vr_status_row.addWidget(vr_status)
    vr_status_row.addStretch(1)
    self.chk_vr_chassis = QCheckBox('VR 控制底盘速度')
    self.chk_vr_chassis.setChecked(True)
    self.chk_vr_chassis.setToolTip('勾选后使用 VR 发来的底盘线速度/角速度上限')
    self.btn_vr_start = self._button('启动 VR', 'primary')
    self.btn_vr_start.clicked.connect(self._on_start_vr)
    self.btn_vr_stop = self._button('停止', 'secondary')
    self.btn_vr_stop.setEnabled(False)
    self.btn_vr_stop.clicked.connect(self._on_stop_vr)
    btn_video_settings = self._button('图传设置', 'secondary')
    btn_video_settings.setObjectName('videoSettingsButton')
    btn_video_settings.clicked.connect(lambda: self._set_page(PAGE_SENSORS))
    self.btn_vr_web = self._button('启动网页服务', 'primary')
    self.btn_vr_web.setObjectName('vrWebServiceButton')
    self.btn_vr_web.setToolTip('启动 WebXR 网页服务，并在 VR 头显中打开当前局域网地址')
    self.btn_vr_web.clicked.connect(self._on_start_vr_web)
    self.btn_vr_web_stop = self._button('停止网页服务', 'danger')
    self.btn_vr_web_stop.setObjectName('vrWebServiceStopButton')
    self.btn_vr_web_stop.setToolTip('停止 WebXR 网页服务')
    self.btn_vr_web_stop.setEnabled(False)
    self.btn_vr_web_stop.clicked.connect(self._on_stop_vr_web)
    # 按钮分两行排布，避免卡片变窄后按钮文字被挤压看不清。
    for _vr_btn in (
        self.btn_vr_start, self.btn_vr_stop, self.btn_vr_web,
        self.btn_vr_web_stop, btn_video_settings,
    ):
        _vr_btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    vr_actions = QHBoxLayout()
    vr_actions.setSpacing(8)
    vr_actions.addWidget(self.btn_vr_start, 1)
    vr_actions.addWidget(self.btn_vr_stop, 1)
    vr_actions.addWidget(btn_video_settings, 1)
    vr_web_actions = QHBoxLayout()
    vr_web_actions.setSpacing(8)
    vr_web_actions.addWidget(self.btn_vr_web, 1)
    vr_web_actions.addWidget(self.btn_vr_web_stop, 1)
    vr_layout.addWidget(vr_kicker)
    vr_layout.addWidget(vr_title)
    vr_layout.addWidget(vr_copy)
    vr_layout.addLayout(vr_status_row)
    vr_layout.addWidget(self.chk_vr_chassis)
    vr_layout.addLayout(vr_actions)
    vr_layout.addLayout(vr_web_actions)
    vr_card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
    left_column_layout.addWidget(vr_card)

    # ── 语音控制 ──────────────────────────────────────────────
    self._proc_voice = None

    def _build_voice_device_row(kind):
        combo = QComboBox()
        combo.setMinimumHeight(34)
        test_btn = self._button('测试', 'secondary')
        volume = QSlider(Qt.Horizontal)
        volume.setRange(0, 100)
        volume.setMinimumWidth(100)

        for desc, name in _pactl_devices(kind):
            combo.addItem(desc, name)
        if combo.count() == 0:
            combo.addItem('未检测到设备', '')
        # 多路麦克风/扬声器描述常常同名（如都是 "Family 17h ... HD Audio Controller"），
        # 在悬浮提示里显示设备名，便于区分具体是哪一个。
        for index in range(combo.count()):
            combo.setItemData(index, combo.itemData(index) or '', Qt.ToolTipRole)

        def _sync_volume():
            name = combo.currentData()
            if not name:
                volume.setEnabled(False)
                test_btn.setEnabled(False)
                return
            value = _pactl_get_volume(kind, name)
            if value is not None:
                volume.blockSignals(True)
                volume.setValue(value)
                volume.blockSignals(False)
            volume.setToolTip(f'音量 {volume.value()}%')

        def _on_volume_changed(value):
            name = combo.currentData()
            if name:
                _pactl_set_volume(kind, name, value)
                volume.setToolTip(f'音量 {value}%')

        def _on_test():
            name = combo.currentData()
            if not name:
                self._log_err(f'未选择{"输出" if kind == "sinks" else "输入"}设备')
                return
            if kind == 'sinks':
                _pactl_set_volume('sinks', name, volume.value())
                subprocess.run(['paplay', '-d', name, _test_tone_path()],
                               capture_output=True, timeout=8)
                self._log(f'输出设备测试：已向「{combo.currentText()}」播放提示音')
            else:
                _pactl_set_volume('sources', name, volume.value())
                try:
                    result = subprocess.run(
                        ['timeout', '1.2', 'parec', '--device', name,
                         '--format=s16le', '--rate=16000', '--channels=1'],
                        capture_output=True, timeout=6,
                    )
                    rms = _rms_s16le(result.stdout or b'')
                    if rms < 80:
                        level = '偏小，可能听不清'
                    elif rms > 1500:
                        level = '偏大，可能削波'
                    else:
                        level = '正常，可识别语音'
                    self._log(f'输入设备测试：RMS={int(rms)}（{level}）')
                except (OSError, subprocess.SubprocessError) as exc:
                    self._log_err(f'输入设备测试失败：{exc}')

        combo.currentIndexChanged.connect(lambda _index: _sync_volume())
        volume.valueChanged.connect(_on_volume_changed)
        test_btn.clicked.connect(_on_test)
        _sync_volume()
        return combo, test_btn, volume

    def _add_voice_device_row(layout, label_text, combo, test_btn, volume):
        head = QHBoxLayout()
        head.setSpacing(8)
        label = QLabel(label_text)
        label.setObjectName('cardCopy')
        label.setMinimumWidth(56)
        head.addWidget(label)
        head.addWidget(combo, 1)
        layout.addLayout(head)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        controls.addWidget(test_btn)
        vol_label = QLabel('音量')
        vol_label.setObjectName('cardCopy')
        controls.addWidget(vol_label)
        controls.addWidget(volume, 1)
        layout.addLayout(controls)

    def _on_voice_start():
        if self._deployment_blocks_action('打开语音控制'):
            return
        src = self.voice_input_combo.currentData()
        if not src:
            self._log_err('未检测到输入设备（麦克风），无法打开语音控制')
            self.dot_voice.set_state('error')
            return
        if not os.path.isfile(VOICE_ASSISTANT_SCRIPT):
            self._log_err(f'语音助手脚本不存在：{VOICE_ASSISTANT_SCRIPT}')
            self.dot_voice.set_state('error')
            return
        if not _llm_alive():
            self._log_err('大模型服务未启动（127.0.0.1:8765），'
                          '请先执行：systemctl --user start xvf3800-llm')
            self.dot_voice.set_state('error')
            return
        sink = self.voice_output_combo.currentData()
        if sink:
            subprocess.run(['pactl', 'set-default-sink', sink],
                           capture_output=True, timeout=5)
        self._log('=' * 50)
        self._log('打开语音控制...')
        # 先无条件建立运行许可（此刻 _proc_voice 还没赋值，不能走心跳函数，
        # 否则会被判成「进程未运行」而把刚写的许可删掉，助手启动即退出）
        import time as _time
        try:
            with open(VOICE_ENABLE_FILE, 'w', encoding='utf-8') as f:
                f.write(str(_time.time()))
        except OSError:
            pass
        if getattr(self, '_voice_enable_timer', None) is None:
            self._voice_enable_timer = QTimer(self)
            self._voice_enable_timer.setInterval(2000)
            self._voice_enable_timer.timeout.connect(
                lambda: _voice_enable_touch(self))
        self._voice_enable_timer.start()
        cmd = (f'{VOICE_RECEIVER_PYTHON} {VOICE_ASSISTANT_SCRIPT} '
               f'--mic-device {shlex.quote(src)} --log /tmp/openflex_voice.jsonl')
        self._proc_voice = self._launch_process(
            cmd, self.dot_voice, self.btn_voice_start, self.btn_voice_stop, '语音控制')

    def _on_voice_stop():
        # 撤销运行许可：助手收到的是 SIGINT，同时心跳断掉作为兜底
        if getattr(self, '_voice_enable_timer', None) is not None:
            self._voice_enable_timer.stop()
        try:
            os.remove(VOICE_ENABLE_FILE)
        except OSError:
            pass
        self._stop_process(self._proc_voice, self.dot_voice,
                           self.btn_voice_start, self.btn_voice_stop, '语音控制')

    voice_card = QFrame()
    voice_card.setObjectName('voiceCard')
    voice_layout = QVBoxLayout(voice_card)
    voice_layout.setContentsMargins(18, 17, 18, 18)
    voice_layout.setSpacing(9)

    voice_kicker = QLabel('VOICE')
    voice_kicker.setObjectName('kicker')
    voice_title = QLabel('语音控制')
    voice_title.setObjectName('cardTitle')
    voice_copy = QLabel('麦克风识别、语音回复与设备音量。')
    voice_copy.setObjectName('cardCopy')
    voice_copy.setWordWrap(True)

    self.dot_voice = StatusDot()
    voice_status_row = QHBoxLayout()
    voice_status = QLabel()
    voice_status.setObjectName('statusText')
    self.dot_voice.bind_status_label(voice_status, {
        'idle': '设备待启动',
        'running': '运行中',
        'error': '连接异常',
    })
    voice_status_row.addWidget(self.dot_voice)
    voice_status_row.addWidget(voice_status)
    voice_status_row.addStretch(1)

    self.btn_voice_start = self._button('启动语音控制', 'primary')
    self.btn_voice_start.clicked.connect(_on_voice_start)
    self.btn_voice_stop = self._button('停止', 'danger')
    self.btn_voice_stop.setEnabled(False)
    self.btn_voice_stop.clicked.connect(_on_voice_stop)
    voice_actions = QHBoxLayout()
    voice_actions.addWidget(self.btn_voice_start)
    voice_actions.addWidget(self.btn_voice_stop)
    voice_actions.addStretch(1)

    self.voice_output_combo, self.btn_voice_output_test, self.voice_output_volume = \
        _build_voice_device_row('sinks')
    self.voice_input_combo, self.btn_voice_input_test, self.voice_input_volume = \
        _build_voice_device_row('sources')

    voice_layout.addWidget(voice_kicker)
    voice_layout.addWidget(voice_title)
    voice_layout.addWidget(voice_copy)
    voice_layout.addLayout(voice_status_row)
    voice_layout.addLayout(voice_actions)
    _add_voice_device_row(voice_layout, '输出设备', self.voice_output_combo,
                          self.btn_voice_output_test, self.voice_output_volume)
    _add_voice_device_row(voice_layout, '输入设备', self.voice_input_combo,
                          self.btn_voice_input_test, self.voice_input_volume)

    # ── 麦克风阵列灯效（ReSpeaker XVF3800）──
    led_label = QLabel('灯效')
    led_label.setObjectName('cardCopy')
    led_label.setMinimumWidth(56)
    self.voice_led_combo = QComboBox()
    self.voice_led_combo.setMinimumWidth(110)
    for _name, _mode in LED_EFFECTS:
        self.voice_led_combo.addItem(_name, _mode)
    self.btn_voice_led_apply = self._button('应用', 'secondary')
    self.btn_voice_led_bright = self._button('提亮', 'secondary')
    self.btn_voice_led_dim = self._button('调暗', 'secondary')

    led_row1 = QHBoxLayout()
    led_row1.setSpacing(6)
    led_row1.addWidget(led_label)
    led_row1.addWidget(self.voice_led_combo, 1)
    led_row1.addWidget(self.btn_voice_led_apply)
    led_row1.addWidget(self.btn_voice_led_bright)
    led_row1.addWidget(self.btn_voice_led_dim)
    voice_layout.addLayout(led_row1)

    led_color_label = QLabel('颜色')
    led_color_label.setObjectName('cardCopy')
    led_color_label.setMinimumWidth(56)
    self.voice_led_color_combo = QComboBox()
    self.voice_led_color_combo.setMinimumWidth(110)
    for _txt, _rgb in (('白', 0xFFFFFF), ('暖白', 0xFFCC88), ('红', 0xFF0000),
                       ('绿', 0x00FF00), ('蓝', 0x0066FF), ('青', 0x00FFFF),
                       ('紫', 0xFF00FF), ('黄', 0xFFAA00)):
        self.voice_led_color_combo.addItem(_txt, _rgb)
    self.btn_voice_led_color = self._button('应用色', 'secondary')

    led_row2 = QHBoxLayout()
    led_row2.setSpacing(6)
    led_row2.addWidget(led_color_label)
    led_row2.addWidget(self.voice_led_color_combo, 1)
    led_row2.addWidget(self.btn_voice_led_color)
    led_row2.addStretch(1)
    voice_layout.addLayout(led_row2)

    def _on_led_apply():
        _voice_set_led(self, self.voice_led_combo.currentData(),
                       self.voice_led_combo.currentText())

    def _on_led_color():
        # 颜色只在「单色」模式下才看得见，所以先切模式再设色
        rgb = self.voice_led_color_combo.currentData()
        _voice_set_led(self, 3, '单色')
        _voice_set_led_color(self, rgb)
        self._log(f'灯环颜色已设为 {self.voice_led_color_combo.currentText()}')

    self.btn_voice_led_apply.clicked.connect(_on_led_apply)
    self.btn_voice_led_color.clicked.connect(_on_led_color)
    self.btn_voice_led_bright.clicked.connect(lambda: _voice_led_scale(self, 1.6))
    self.btn_voice_led_dim.clicked.connect(lambda: _voice_led_scale(self, 0.5))

    # 从硬件读回当前灯效，让下拉反映真实状态（语音助手改过灯之后也能对上）
    def _sync_led_combo():
        mode = _read_led_effect(self)
        if mode is None:
            return
        idx = self.voice_led_combo.findData(mode)
        if idx >= 0 and idx != self.voice_led_combo.currentIndex():
            self.voice_led_combo.blockSignals(True)
            self.voice_led_combo.setCurrentIndex(idx)
            self.voice_led_combo.blockSignals(False)

    self._sync_led_combo = _sync_led_combo
    _sync_led_combo()
    if getattr(self, '_led_sync_timer', None) is None:
        self._led_sync_timer = QTimer(self)
        self._led_sync_timer.setInterval(4000)
        self._led_sync_timer.timeout.connect(_sync_led_combo)
        self._led_sync_timer.start()

    # ── 动作示教：录制 / 保存 ──
    # ── 动作示教卡片（从语音控制卡片里独立出来）──
    motion_card = QFrame()
    motion_card.setObjectName('voiceCard')
    motion_layout = QVBoxLayout(motion_card)
    motion_layout.setContentsMargins(18, 17, 18, 18)
    motion_layout.setSpacing(9)

    motion_kicker = QLabel('MOTION')
    motion_kicker.setObjectName('kicker')
    motion_title = QLabel('动作示教与回放')
    motion_title.setObjectName('cardTitle')
    motion_copy = QLabel('用 VR 录一段动作，之后可用语音触发或直接回放。')
    motion_copy.setObjectName('cardCopy')
    motion_copy.setWordWrap(True)
    motion_layout.addWidget(motion_kicker)
    motion_layout.addWidget(motion_title)
    motion_layout.addWidget(motion_copy)

    motion_head = QHBoxLayout()
    motion_head.setSpacing(8)
    motion_label = QLabel('动作示教')
    motion_label.setObjectName('cardCopy')
    motion_label.setMinimumWidth(56)
    self.btn_motion_start = self._button('开始录制', 'primary')
    self.btn_motion_stop = self._button('结束录制', 'secondary')
    self.btn_motion_stop.setEnabled(False)

    speed_label = QLabel('速度')
    speed_label.setObjectName('cardCopy')
    self.motion_speed_combo = QComboBox()
    for _txt, _val in (('0.5x', 0.5), ('0.75x', 0.75), ('1.0x', 1.0),
                       ('1.25x', 1.25), ('1.5x', 1.5), ('2.0x', 2.0)):
        self.motion_speed_combo.addItem(_txt, _val)
    self.motion_speed_combo.setCurrentIndex(2)      # 默认 1.0x

    def _write_motion_speed(val):
        try:
            with open(MOTION_SPEED_FILE, 'w', encoding='utf-8') as f:
                f.write(str(float(val)))
        except OSError:
            pass

    self.motion_speed_combo.currentIndexChanged.connect(
        lambda i: _write_motion_speed(self.motion_speed_combo.itemData(i)))
    _write_motion_speed(1.0)                         # 启动时落一次默认值

    motion_head.addWidget(motion_label)
    motion_head.addWidget(self.btn_motion_start)
    motion_head.addWidget(self.btn_motion_stop)
    motion_head.addStretch(1)
    motion_layout.addLayout(motion_head)

    # ── 动作回放（含速度、急停）──
    self.btn_estop = self._button('紧急停止', 'danger')

    def _on_estop():
        try:
            with open(ESTOP_FILE, 'w', encoding='utf-8') as f:
                f.write('1')
        except OSError as exc:
            self._log_err(f'发送急停信号失败：{exc}')
            return
        self._log_err('已发送紧急停止信号（语音助手会在 0.5 秒内刹停）')

    self.btn_estop.clicked.connect(_on_estop)

    play_row = QHBoxLayout()
    play_row.setSpacing(8)
    play_label = QLabel('动作回放')
    play_label.setObjectName('cardCopy')
    play_label.setMinimumWidth(56)
    self.motion_pick_combo = QComboBox()
    self.motion_pick_combo.setMinimumWidth(90)
    self.btn_motion_play = self._button('回放', 'primary')
    self.btn_motion_play_stop = self._button('停止回放', 'secondary')
    self.btn_motion_play_stop.setEnabled(False)
    self.btn_motion_delete = self._button('删除', 'danger')
    play_row.addWidget(play_label)
    play_row.addWidget(self.motion_pick_combo)
    play_row.addWidget(self.btn_motion_play)
    play_row.addWidget(self.btn_motion_play_stop)
    play_row.addWidget(self.btn_motion_delete)
    play_row.addStretch(1)
    motion_layout.addLayout(play_row)

    play_row2 = QHBoxLayout()
    play_row2.setSpacing(8)
    speed_spacer = QLabel('')
    speed_spacer.setMinimumWidth(56)
    self.motion_speed_combo.setMinimumWidth(80)
    play_row2.addWidget(speed_spacer)
    play_row2.addWidget(speed_label)
    play_row2.addWidget(self.motion_speed_combo)
    play_row2.addStretch(1)
    play_row2.addWidget(self.btn_estop)
    motion_layout.addLayout(play_row2)

    def _motion_refresh_list():
        try:
            with open(MOTION_INDEX_FILE, encoding='utf-8') as f:
                idx = json.load(f)
            if not isinstance(idx, dict):
                idx = {}
        except Exception:  # noqa: BLE001
            idx = {}
        cur = self.motion_pick_combo.currentData()
        self.motion_pick_combo.blockSignals(True)
        self.motion_pick_combo.clear()
        for key, meta in idx.items():
            self.motion_pick_combo.addItem(meta.get('name', key), key)
        self.motion_pick_combo.blockSignals(False)
        if cur:
            i = self.motion_pick_combo.findData(cur)
            if i >= 0:
                self.motion_pick_combo.setCurrentIndex(i)

    self._motion_refresh_list = _motion_refresh_list
    _motion_refresh_list()

    def _motion_play_set_buttons(playing):
        self.btn_motion_play.setEnabled(not playing)
        self.btn_motion_play_stop.setEnabled(playing)

    self._motion_play_set_buttons = _motion_play_set_buttons

    def _on_motion_play():
        key = self.motion_pick_combo.currentData()
        if not key:
            self._log_err('动作库是空的，先录一条动作')
            return
        proc = getattr(self, '_motion_play_proc', None)
        if proc is not None and proc.state() != QProcess.NotRunning:
            self._log('上一个回放还没结束')
            return
        if not os.path.isfile(MOTION_PLAYER_SCRIPT):
            self._log_err(f'回放脚本不存在：{MOTION_PLAYER_SCRIPT}')
            return
        speed = self.motion_speed_combo.currentData() or 1.0
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.setProcessEnvironment(self._ros_process_environment())

        def _out():
            text = bytes(proc.readAllStandardOutput()).decode(errors='replace').strip()
            if text:
                self._log(text)

        def _done(code, status):
            _motion_play_set_buttons(False)
            self._log(f'回放结束（退出码 {code}）')

        proc.readyReadStandardOutput.connect(_out)
        proc.finished.connect(_done)
        proc.start(VOICE_RECEIVER_PYTHON,
                   [MOTION_PLAYER_SCRIPT, '--name', key, '--speed', str(speed)])
        if not proc.waitForStarted(5000):
            self._log_err('回放进程启动失败')
            return
        self._motion_play_proc = proc
        _motion_play_set_buttons(True)
        self._log(f'回放「{self.motion_pick_combo.currentText()}」 {speed}x')

    def _on_motion_play_stop():
        proc = getattr(self, '_motion_play_proc', None)
        if proc is not None and proc.state() != QProcess.NotRunning:
            proc.terminate()          # 脚本收到 SIGTERM 会把速度归零再退出
            self._log('已请求停止回放')
        _motion_play_set_buttons(False)

    self.btn_motion_play.clicked.connect(_on_motion_play)
    self.btn_motion_play_stop.clicked.connect(_on_motion_play_stop)

    def _on_motion_delete():
        key = self.motion_pick_combo.currentData()
        if not key:
            self._log_err('没有选中任何动作')
            return
        name = self.motion_pick_combo.currentText()
        from PySide6.QtWidgets import QMessageBox
        ret = QMessageBox.question(
            self, '删除动作', f'确定删除动作「{name}」吗？此操作不可撤销。',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ret != QMessageBox.Yes:
            return
        try:
            with open(MOTION_INDEX_FILE, encoding='utf-8') as f:
                idx = json.load(f)
            if not isinstance(idx, dict):
                idx = {}
        except Exception:  # noqa: BLE001
            idx = {}
        meta = idx.pop(key, None)
        if meta is None:
            self._log_err(f'索引里找不到 {key}')
            return
        path = os.path.join(MOTIONS_DIR, meta.get('file', key + '.json'))
        try:
            os.remove(path)
        except OSError:
            pass
        try:
            with open(MOTION_INDEX_FILE, 'w', encoding='utf-8') as f:
                json.dump(idx, f, ensure_ascii=False, indent=1)
        except Exception as exc:  # noqa: BLE001
            self._log_err(f'更新动作索引失败：{exc}')
            return
        self._log_ok(f'已删除动作「{name}」')
        _motion_refresh_list()

    self.btn_motion_delete.clicked.connect(_on_motion_delete)

    def _motion_set_buttons(idle=True):
        self.btn_motion_start.setEnabled(idle)
        self.btn_motion_stop.setEnabled(not idle)

    self._motion_set_buttons = _motion_set_buttons

    def _motion_ensure_proc():
        """拿到常驻录制器进程，没起就起一个。"""
        proc = getattr(self, '_motion_proc', None)
        if proc is not None and proc.state() != QProcess.NotRunning:
            return proc
        if not os.path.isfile(MOTION_RECORDER_SCRIPT):
            self._log_err(f'录制脚本不存在：{MOTION_RECORDER_SCRIPT}')
            return None
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.setProcessEnvironment(self._ros_process_environment())
        proc.readyReadStandardOutput.connect(lambda: _motion_proc_output(self))
        proc.start(VOICE_RECEIVER_PYTHON, [MOTION_RECORDER_SCRIPT])
        if not proc.waitForStarted(5000):
            self._log_err('录制器启动失败')
            return None
        self._motion_proc = proc
        proc.waitForReadyRead(4000)   # 等 READY（订阅 /joint_states 就绪）
        return proc

    def _on_motion_start():
        proc = _motion_ensure_proc()
        if proc is None:
            return
        proc.write(b'start\n')
        _motion_set_buttons(idle=False)
        self._log('=' * 50)
        self._log('开始录制动作：请在 VR 里做一遍动作，做完点「结束录制」')

    def _on_motion_stop():
        proc = getattr(self, '_motion_proc', None)
        if proc is None or proc.state() == QProcess.NotRunning:
            _motion_set_buttons(idle=True)
            return
        self._log('结束录制，正在整理数据…')
        proc.write(b'stop\n')

    self.btn_motion_start.clicked.connect(_on_motion_start)
    self.btn_motion_stop.clicked.connect(_on_motion_stop)

    # ── 自动选中 ReSpeaker 麦克风与 USB 音箱 ──
    def _auto_pick(combo, keywords, label):
        for i in range(combo.count()):
            blob = (str(combo.itemData(i) or '') + str(combo.itemText(i) or ''))
            blob = blob.replace(' ', '').replace('_', '').replace('-', '').lower()
            if '.monitor' in blob:
                continue
            if any(k in blob for k in keywords):
                combo.setCurrentIndex(i)
                self._log(f'已自动选择{label}：{combo.currentText()}')
                return
        self._log_err(f'未自动找到{label}，请手动选择')

    _auto_pick(self.voice_input_combo, ('respeaker', 'xvf3800', 'seeed'), '输入设备')
    _auto_pick(self.voice_output_combo, ('usb2.0device', 'usb20device'), '输出设备')

    # ── 语音指令轮询（大模型识别出的控制意图）──
    if getattr(self, '_voice_cmd_timer', None) is None:
        self._voice_cmd_timer = QTimer(self)
        self._voice_cmd_timer.setInterval(500)
        self._voice_cmd_timer.timeout.connect(lambda: _voice_poll_cmd(self))
        self._voice_cmd_timer.start()

    left_column_layout.addWidget(voice_card)
    voice_card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)

    motion_card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
    left_column_layout.addWidget(motion_card)

    # VR / 语音卡片按内容高度显示，剩余空间全部放在下方，
    # 卡片之间保留间距：VR 卡片在前，语音控制卡片紧随其下。
    left_column_layout.addStretch(1)
    self._control_left_layout = left_column_layout
    self._control_left_stretch_item = left_column_layout.takeAt(
        left_column_layout.count() - 1
    )
    left_column_layout.addItem(self._control_left_stretch_item)
    self._control_left_stretch_added = True

    self.btn_control_layout = QToolButton()
    self.btn_control_layout.setObjectName('controlLayoutToggle')
    self.btn_control_layout.setFixedSize(34, 30)
    self.btn_control_layout.setToolButtonStyle(Qt.ToolButtonIconOnly)
    self.btn_control_layout.clicked.connect(self._toggle_control_layout)
    log_card, self.log_view, _ = self._build_log_panel(
        '运行诊断', 'runtimeLogCard', 'runtimeLog',
        '整机控制与运行诊断输出将在这里显示。',
        title_name='logTitle', extra_header_widget=self.btn_control_layout,
    )
    right_column_layout.addWidget(log_card, 1)
    splitter.addWidget(left_column)
    splitter.addWidget(right_column)
    splitter.setStretchFactor(0, 1)
    splitter.setStretchFactor(1, 1)
    self._apply_control_layout(False)
    return page
