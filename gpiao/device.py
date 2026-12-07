"""设备层：统一模拟器与真机的连接、准备与常用操作。

支持两类设备：
  * 模拟器（雷电 / MuMu / 官方 AVD）：ADB 走 127.0.0.1:5555 这类本地端口
  * 真机：ADB 无线调试（adb pair + adb connect <手机IP>:5555）

两种设备走完全相同的上层 API，切换只需改配方里的 device.connect。
"""

from __future__ import annotations
import logging
import os
import re
import subprocess
import tempfile
import time

from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Tuple

import uiautomator2 as u2

from .logging_setup import RunRecorder

DEFAULT_CONNECT_CANDIDATES = [
    "127.0.0.1:5555",  # 雷电 / MuMu / 通用
    "127.0.0.1:5557",
    "127.0.0.1:62001",  # 夜神
    "emulator-5554",  # 官方 AVD
]

# 记住上次用的设备 —— 多台设备轮流插时，「不指定 --serial」也能接着上次那台用
LAST_DEVICE_FILE = Path(__file__).resolve().parent.parent / ".gpiao-last-device"


class DeviceError(Exception):
    """设备不可用。"""


def adb_run(*args: str, timeout: int = 30) -> str:
    """执行 adb 命令并返回 stdout。"""
    try:
        proc = subprocess.run(
            ["adb", *args],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:  # pragma: no cover
        raise DeviceError("找不到 adb 可执行文件，请确认 ANDROID_HOME/platform-tools 在 PATH 中") from exc
    out = proc.stdout.decode("utf-8", "ignore").strip()
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "ignore").strip()
        raise DeviceError(f"adb {' '.join(args)} 失败: {err or out}")
    return out


def list_devices() -> List[str]:
    out = adb_run("devices")
    devices = []
    for line in out.splitlines()[1:]:
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devices.append(parts[0])
    return devices


def adb_connect(target: str) -> None:
    """adb connect <host:port>，失败时抛出 DeviceError。"""
    out = adb_run("connect", target)
    if "connected to" not in out and "already connected" not in out:
        raise DeviceError(f"连接 {target} 失败: {out}")


def ensure_device() -> List[str]:
    """确保有设备在线，返回在线设备列表。

    ADB 偶尔会「掉线」（USB 闲置后、或 adb server 状态异常）。
    抢票这种一次性机会，掉线等于直接输，所以这里做一次自愈：
    没有任何设备时重启 adb server 再试。
    """
    devices = list_devices()
    if devices:
        return devices
    log = logging.getLogger("gpiao.device")
    log.warning("没有检测到设备，尝试重启 adb server 自愈")
    try:
        subprocess.run(["adb", "kill-server"], capture_output=True, timeout=20, check=False)
        time.sleep(2)
        subprocess.run(["adb", "start-server"], capture_output=True, timeout=20, check=False)
        time.sleep(3)
    except Exception:  # noqa: BLE001
        pass
    devices = list_devices()
    if devices:
        log.warning("adb server 重启后设备恢复: %s", devices)
    return devices


# --------------------------------------------------------------------------- #
# 设备选择：多设备支持
# --------------------------------------------------------------------------- #

def _read_last_device() -> str:
    try:
        return LAST_DEVICE_FILE.read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        return ""


def _write_last_device(serial: str) -> None:
    try:
        LAST_DEVICE_FILE.parent.mkdir(parents=True, exist_ok=True)
        LAST_DEVICE_FILE.write_text(serial, encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _model_of(serial: str) -> str:
    """取设备型号（RMX5090 / TAS-AN00 ...），取不到就返回空串。"""
    try:
        out = subprocess.run(
            ["adb", "-s", serial, "shell", "getprop", "ro.product.model"],
            capture_output=True, text=True, timeout=10, check=False,
            errors="ignore",
        ).stdout
        return (out or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _norm(s: str) -> str:
    """归一化：忽略大小写、下划线、短横线、空格。

    型号写法五花八门：TAS-AN00 / TAS_AN00 / tas an00 都指同一台。
    """
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def resolve_serial(serial: Optional[str] = None, *, quiet: bool = False) -> str:
    """决定这次用哪台设备。

    ★ 之前 `--serial` 默认写死 "b4ebadca"（RMX5090），换一台设备插上就
      直接连那台不存在的机器 -> "device not online" / "设备未插入"。
      现在改成**按实际在线设备自动选**：

    规则：
      1. 显式给了 serial -> 用它，但必须在线；不在线时给出**可执行的**提示
      2. 只插了 1 台     -> 用它
      3. 插了多台         -> 优先用「上次用的那台」（.gpiao-last-device）
      4. 还是定不下来     -> 报错并列出所有在线设备，让用户加 --serial

    `--serial` 也可以填**型号**（TAS-AN00 / RMX5090），比背序列号方便。
    """
    devices = ensure_device()

    if serial:
        if serial in devices:
            _write_last_device(serial)
            return serial
        # 允许按型号指定（--serial Mate30 / TAS-AN00 这种更好记）
        want = _norm(serial)
        for d in devices:
            if want in _norm(d) or want in _norm(_model_of(d)):
                _write_last_device(d)
                return d
        # 指定的设备不在线，但**只有一台在线** -> 就用它
        # （常见场景：档位表是旧设备标定的，现在只插了另一台）
        if len(devices) == 1:
            print(f"⚠ 指定的设备 {serial} 不在线，改用唯一在线的 {devices[0]}")
            return devices[0]
        raise DeviceError(
            f"设备 {serial} 不在线。\n"
            f"  当前在线: {', '.join(devices) if devices else '(无)'}\n"
            f"  换设备插上后重试，或用 --serial <序列号> 指定。"
        )

    if not devices:
        raise DeviceError(
            "没有检测到任何 ADB 设备。\n"
            "  · 手机插上数据线，USB 模式选「文件传输」\n"
            "  · 或无线调试：python -m gpiao connect --host <手机IP> --port <端口>\n"
            "  · 看看 `python -m gpiao doctor` 的诊断信息"
        )

    if len(devices) == 1:
        _write_last_device(devices[0])
        return devices[0]

    last = _read_last_device()
    if last in devices:
        return last

    detail = "".join(f"\n    {d}  ({_model_of(d) or '未知型号'})" for d in devices)
    raise DeviceError(
        f"有 {len(devices)} 台设备在线，无法自动判断用哪台：{detail}\n"
        f"  请用 --serial <序列号> 指定其中一台。"
    )


def device_label(serial: str) -> str:
    """「序列号 (型号)」形式的设备标识，给日志用。"""
    model = _model_of(serial)
    return f"{serial} ({model})" if model else serial



@dataclass
class ScreenInfo:
    width: int
    height: int
    density: int = 0

    @property
    def size(self) -> Tuple[int, int]:
        return self.width, self.height


def shell_text(d, cmd: str) -> str:
    """uiautomator2 3.x 的 shell() 返回 ShellResponse，统一取 .output。"""
    resp = d.shell(cmd)
    out = getattr(resp, "output", None)
    if out is None:
        out = str(resp)
    return (out or "").strip()


class Device:
    """uiautomator2 的薄封装，附加本项目需要的运维能力。"""

    def __init__(self, d, recorder: Optional[RunRecorder] = None):
        self._d = d
        self.recorder = recorder
        self._fast_tap_is_adb = True
        self._tap_bench: Dict[str, float] = {}

    # ---------------- 连接 ----------------

    @classmethod
    def connect(
        cls,
        serial: Optional[str] = None,
        connect_to: Optional[str] = None,
        recorder: Optional[RunRecorder] = None,
    ) -> "Device":
        target = serial
        if connect_to:
            adb_connect(connect_to)
            target = connect_to
        if not target:
            devices = ensure_device()
            if not devices:
                raise DeviceError(
                    "没有检测到任何 ADB 设备。请先启动模拟器，或用 `gpiao doctor` 查看诊断信息。"
                )
            # 真机（网络设备 serial 带 ':'）优先于本地模拟器
            net = [d for d in devices if ":" in d]
            target = net[0] if net else devices[0]
        try:
            d = u2.connect(target)
            d.info  # 触发一次真实通信，暴露连接问题
        except Exception as exc:  # noqa: BLE001
            # u2 抛的是 ConnectError("device X not online")，直接冒出去会变成
            # 一坨 traceback，用户看不懂。转成能照做的提示。
            raise DeviceError(
                f"连接设备 {target} 失败: {exc}\n"
                f"  当前在线: {', '.join(list_devices()) or '(无)'}\n"
                f"  确认这台设备插好了、已授权 USB 调试。"
            ) from exc
        return cls(d, recorder=recorder)

    @property
    def serial(self) -> str:
        return getattr(self._d, "serial", "unknown")

    @property
    def u2(self):
        """裸 uiautomator2 设备对象（高级用法）。"""
        return self._d

    def __call__(self, **kwargs):
        """代理到 uiautomator2 的选择器构造：d(text='购买')。"""
        return self._d(**kwargs)

    def xpath(self, expr: str):
        return self._d.xpath(expr)

    # ---------------- 基础信息 ----------------

    def screen(self) -> ScreenInfo:
        w, h = self._d.window_size()
        density = 0
        try:
            raw = shell_text(self._d, "wm density")
            density = int(raw.split(":")[-1].strip())
        except Exception:  # noqa: BLE001
            pass
        return ScreenInfo(width=w, height=h, density=density)

    def device_epoch(self) -> float:
        """设备自身的时间戳，用于和电脑对时。"""
        return float(shell_text(self._d, "date +%s"))

    def clock_skew(self) -> float:
        """设备时间 - 电脑时间（秒）。正数表示设备慢。"""
        return self.device_epoch() - time.time()

    def device_epoch_ms(self) -> float:
        """设备端的毫秒时间戳。"""
        out = shell_text(self._d, "date +%s%3N").strip()
        try:
            return float(out)
        except ValueError:
            return float(self.device_epoch()) * 1000.0

    def clock_skew_ms(self) -> float:
        """设备时钟 - 电脑时钟（毫秒），已补偿 adb 往返延迟。

        重要：设备端脚本必须用**换算过的**目标时刻，
        否则会整体偏移一个时钟差（实测这台机器设备比电脑慢 ~700ms，
        直接把电脑的 epoch 传给设备，触发点会晚 700ms）。
        """
        t0 = time.time()
        dev = self.device_epoch_ms()
        t1 = time.time()
        # 设备取时间的时刻落在往返区间的中点附近
        return dev - (t0 + t1) / 2.0 * 1000.0

    def package_installed(self, package: str) -> bool:
        out = shell_text(self._d, f"pm list packages {package}")
        return package in out

    # ---------------- 环境准备 ----------------

    def prepare(self) -> None:
        """关闭动画、保持常亮、清理后台——显著提升点击与页面切换速度。"""
        cmds = [
            "settings put global window_animation_scale 0",
            "settings put global transition_animation_scale 0",
            "settings put global animator_duration_scale 0",
            "svc power stayon true",
            "settings put system screen_off_timeout 2147483647",
        ]
        for cmd in cmds:
            try:
                self._d.shell(cmd)
            except Exception:  # noqa: BLE001
                pass
        try:
            self._d.set_fastinput_ime(True)
        except Exception:  # noqa: BLE001
            pass

    def wake_up(self, bring_home: bool = False) -> None:
        """点亮屏幕。

        ★ 不要再按 Home：会把 App 切到桌面，上膛位置（详情页）就没了，
        后面到点点的其实是桌面图标。
        2026-11-30 实测：prep 阶段的 wake 动作把大麦按回桌面，
        结果设备端定时器点在了手机桌面的「相机」上。
        """
        try:
            if not self._d.info.get("screenOn"):
                self._d.screen_on()
                time.sleep(0.6)
        except Exception:  # noqa: BLE001
            pass
        if bring_home:
            try:
                self._d.press("home")
                time.sleep(0.3)
            except Exception:  # noqa: BLE001
                pass

    # ---------------- 锁屏 ----------------

    def keyguard_showing(self) -> bool:
        """当前是否被锁屏（PIN/指纹/图案）挡住。"""
        try:
            out = shell_text(self._d, "dumpsys window")
        except Exception:  # noqa: BLE001
            return False
        for line in out.splitlines():
            if "isKeyguardShowing=true" in line or "mShowingLockscreen=true" in line:
                return True
        return False

    def unlock(self) -> bool:
        """尝试自动解锁。

        * 屏幕没亮先点亮
        * `wm dismiss-keyguard`（无密码锁屏可以）
        * 向上滑动（滑开非安全锁屏）
        有 PIN/指纹的安全锁屏无法自动解锁，返回 False。
        """
        try:
            if not self._d.info.get("screenOn"):
                self._d.screen_on()
                time.sleep(0.8)
        except Exception:  # noqa: BLE001
            pass
        for cmd in ("wm dismiss-keyguard", "input keyevent 224"):
            try:
                subprocess.run(
                    ["adb", "-s", self.serial, "shell", *cmd.split()],
                    capture_output=True,
                    timeout=8,
                    check=False,
                )
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.8)
            if not self.keyguard_showing():
                return True
        # 再试着滑一下（非安全锁屏）
        try:
            w, h = self.screen().size
            self._d.swipe(w // 2, int(h * 0.85), w // 2, int(h * 0.25), 0.25)
            time.sleep(1.0)
        except Exception:  # noqa: BLE001
            pass
        return not self.keyguard_showing()

    def set_lock_screen(self, enabled: bool) -> Tuple[str, bool]:
        """开关系统锁屏。返回 (命令输出, 实际是否已生效)。

        注意（Android 官方说明）：
            "If the lock screen is secure, this has no immediate effect.
             I.e. this can only change between Swipe and None."
        也就是**设备设了 PIN/图案/指纹时，关不掉系统锁屏**。
        这种情况下真正的护栏是：
            - screen_off_timeout 设成最大值（屏幕永不熄灭 → keyguard 永不弹出）
            - stay_on_while_plugged_in=1（充电时常亮）
            - 开跑前自检发现被锁屏挡住就中止并提示手动解锁
        """
        cmd = ["adb", "-s", self.serial, "shell", "locksettings", "set-disabled",
               "false" if enabled else "true"]
        proc = subprocess.run(cmd, capture_output=True, timeout=15, check=False)
        out = (proc.stdout.decode("utf-8", "ignore") + proc.stderr.decode("utf-8", "ignore")).strip()
        state = self.lock_screen_disabled()
        return out, state

    def lock_screen_disabled(self) -> bool:
        """系统锁屏是否已被真正关闭。"""
        try:
            out = shell_text(self._d, "locksettings get-disabled")
            return out.strip().lower() == "true"
        except Exception:  # noqa: BLE001
            return False

    # ---------------- App 操作 ----------------

    def app_start(self, package: str, activity: Optional[str] = None) -> None:
        self._d.app_start(package, activity=activity, stop=False)

    def app_stop(self, package: str) -> None:
        try:
            self._d.app_stop(package)
        except Exception:  # noqa: BLE001
            pass

    def app_current(self) -> Tuple[str, str]:
        info = self._d.app_current()
        return info.get("package", ""), info.get("activity", "")

    def open_deep_link(self, url: str) -> None:
        try:
            self._d.shell(f"am start -a android.intent.action.VIEW -d '{url}'")
        except Exception as exc:  # noqa: BLE001
            raise DeviceError(f"打开深度链接失败: {exc}") from exc

    def press(self, key: str) -> None:
        self._d.press(key)

    def click(self, x: int, y: int) -> None:
        self._d.click(x, y)

    def tap(self, x: int, y: int, method: str = "auto") -> None:
        """点击。method=auto 时用实测更快的通道。

        真机实测（RMX5090 / USB）：
          adb shell input tap  ≈ 70ms
          atx-agent JSON-RPC  ≈ 167ms
        所以到点连点默认走 adb shell。
        """
        if method == "u2":
            self._d.click(x, y)
            return
        if method == "adb" or self._fast_tap_is_adb:
            self._adb_tap(x, y)
            return
        self._d.click(x, y)

    def _adb_tap(self, x: int, y: int) -> None:
        try:
            subprocess.run(
                ["adb", "-s", self.serial, "shell", "input", "tap", str(x), str(y)],
                capture_output=True,
                timeout=5,
                check=False,
            )
        except Exception:  # noqa: BLE001
            self._d.click(x, y)

    def benchmark_tap(self) -> str:
        """实测两种点击通道的延迟，返回更快的那种（"adb" / "u2"）。"""
        import time

        samples = {"adb": [], "u2": []}
        for _ in range(3):
            t0 = time.perf_counter()
            self._adb_tap(100, 100)
            samples["adb"].append(time.perf_counter() - t0)
            t0 = time.perf_counter()
            try:
                self._d.click(100, 100)
            except Exception:  # noqa: BLE001
                pass
            samples["u2"].append(time.perf_counter() - t0)
        adb_avg = sum(samples["adb"]) / len(samples["adb"])
        u2_avg = sum(samples["u2"]) / len(samples["u2"])
        self._tap_bench = {"adb": adb_avg * 1000, "u2": u2_avg * 1000}
        self._fast_tap_is_adb = adb_avg <= u2_avg
        return "adb" if self._fast_tap_is_adb else "u2"

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: float = 0.3) -> None:
        self._d.swipe(x1, y1, x2, y2, duration)

    # ------------------------------------------------------------------
    # 设备端执行：把「到点连点」下沉到手机自己算时间
    # ------------------------------------------------------------------

    def touch_event_device(self) -> Optional[str]:
        """找出触摸屏的 evdev 设备（/dev/input/eventN）。

        `getevent -pl` 会列出每个输入设备及其能力，触摸屏是带
        ABS_MT_POSITION_X 的那个。找到它就能用 sendevent 直接写触控
        事件，绕过 `input tap` 的 JVM 启动开销。
        """
        try:
            out = subprocess.run(
                ["adb", "-s", self.serial, "shell", "getevent", "-pl"],
                capture_output=True,
                timeout=15,
                check=False,
                text=True,
                errors="ignore",
            ).stdout
        except Exception:  # noqa: BLE001
            return None

        dev = None
        for line in out.splitlines():
            m = re.search(r"add device \d+:\s*(\S+)", line)
            if m:
                dev = m.group(1)
                continue
            if "ABS_MT_POSITION_X" in line and dev:
                return dev
        return None

    def sendevent_tap(self, x: int, y: int, dev: Optional[str] = None,
                      hold: float = 0.03, slot: int = 0) -> bool:
        """用 evdev 直接写一次点击（比 `input tap` 快一个数量级）。

        触摸序列（MT protocol B）：
            EV_ABS ABS_MT_POSITION_X  (3 53)
            EV_ABS ABS_MT_POSITION_Y  (3 54)
            EV_SYN SYN_REPORT         (0 0 0)
            EV_KEY BTN_TOUCH down     (1 330 1)
            EV_KEY BTN_TOUCH up       (1 330 0)
        """
        if dev is None:
            dev = self.touch_event_device()
        if not dev:
            return False
        cmds = [
            f"sendevent {dev} 3 53 {int(x)}",
            f"sendevent {dev} 3 54 {int(y)}",
            f"sendevent {dev} 0 0 0",
            f"sendevent {dev} 1 330 1",
            f"sleep {hold}",
            f"sendevent {dev} 1 330 0",
            f"sendevent {dev} 0 0 0",
        ]
        script = "; ".join(cmds)
        try:
            r = subprocess.run(
                ["adb", "-s", self.serial, "shell", script],
                capture_output=True,
                timeout=10,
                check=False,
            )
            return r.returncode == 0
        except Exception:  # noqa: BLE001
            return False

    def deploy_device_timer(
        self,
        target_epoch_ms: int,
        x: int,
        y: int,
        taps: int = 8,
        interval: float = 0.12,
        method: str = "input",
        script_path: str = "/data/local/tmp/gpiao-timer.sh",
        log_path: str = "/data/local/tmp/gpiao-timer.log",
    ) -> bool:
        """把「睡到点 → 连点」脚本下发到设备端，由**手机自己**计时触发。

        为什么必须这么做：PC 端每次点击都要走一次 adb 往返（~70ms），
        还要承担 USB 抖动、进程被杀、工具超时等风险。而开抢窗口只有
        几秒 —— 一旦 PC 侧出任何岔子，这一轮就废了。

        下发一次之后，PC 端可以完全退出链路，手机到点自己连点。
        """
        dev = self.touch_event_device() if method == "sendevent" else None
        if method == "sendevent" and not dev:
            method = "input"
        if method == "sendevent" and dev:
            # 非 root 机器上 shell 写 /dev/input 会被 SELinux 挡住
            writable = subprocess.run(
                ["adb", "-s", self.serial, "shell", f"test -w {dev} && echo yes || echo no"],
                capture_output=True, text=True, timeout=10, check=False,
            ).stdout.strip()
            if "yes" not in writable:
                method = "input"

        # 目标时刻用**设备自己的时钟**来对齐：PC 端把 epoch 毫秒传下去，
        # 手机在脚本里算差值再睡 —— 这样 adb 推送耗时、USB 抖动都不会
        # 影响落点精度（设备端 date 有毫秒精度）。
        lines = [
            "#!/system/bin/sh",
            f"T={int(target_epoch_ms)}",
            "N=$(date +%s%3N)",
            "D=$((T-N))",
            "if [ $D -gt 0 ]; then",
            "  SEC=$((D/1000)); MS=$((D%1000))",
            "  sleep $SEC.$MS",
            "fi",
        ]
        for _ in range(max(1, int(taps))):
            lines.append(f'echo "$(date +%s%3N) tap" >> {log_path}')
            if method == "sendevent" and dev:
                lines += [
                    f"sendevent {dev} 3 53 {int(x)}",
                    f"sendevent {dev} 3 54 {int(y)}",
                    f"sendevent {dev} 0 0 0",
                    f"sendevent {dev} 1 330 1",
                    "sleep 0.03",
                    f"sendevent {dev} 1 330 0",
                    f"sendevent {dev} 0 0 0",
                    f"sleep {interval:.3f}",
                ]
            else:
                lines += [
                    f"input tap {int(x)} {int(y)}",
                    f"sleep {interval:.3f}",
                ]
        script = "\n".join(lines) + "\n"

        try:
            with open(os.path.join(tempfile.gettempdir(), "gpiao-timer.sh"), "w",
                      encoding="utf-8", newline="\n") as f:
                f.write(script)
            subprocess.run(
                ["adb", "-s", self.serial, "push",
                 os.path.join(tempfile.gettempdir(), "gpiao-timer.sh"), script_path],
                capture_output=True, timeout=20, check=False,
            )
            subprocess.run(
                ["adb", "-s", self.serial, "shell", f"chmod 755 {script_path}"],
                capture_output=True, timeout=10, check=False,
            )
            subprocess.run(
                ["adb", "-s", self.serial, "shell",
                 f"nohup {script_path} >/data/local/tmp/gpiao-timer.log 2>&1 &"],
                capture_output=True, timeout=10, check=False,
            )
            self._timer_method = method
            self._timer_dev = dev
            return True
        except Exception:  # noqa: BLE001
            return False

    def type_text(self, text: str) -> None:
        self._d.send_keys(text)

    # ---------------- 证据 ----------------

    def screenshot(self, prefix: str = "shot") -> Optional[Any]:
        if not self.recorder:
            return None
        return self.recorder.screenshot(self._d, prefix)

    def dump(self, prefix: str = "dump") -> Optional[Any]:
        if not self.recorder:
            return None
        return self.recorder.dump(self._d, prefix)

    def event(self, name: str, **fields) -> None:
        if self.recorder:
            self.recorder.event(name, **fields)


def pick_device(serial: Optional[str], connect_to: Optional[str]) -> Optional[str]:
    """在多个候选中挑一个在线设备。"""
    if serial:
        return serial
    if connect_to:
        return connect_to
    devices = list_devices()
    if not devices:
        return None
    for candidate in DEFAULT_CONNECT_CANDIDATES:
        if candidate in devices:
            return candidate
    return devices[0]


_ANDROID_VERSION_RE = re.compile(r"(\d+)\.(\d+)")


def device_summary() -> List[Dict[str, Any]]:
    """汇总所有在线设备的型号/版本信息，供 doctor 使用。"""
    out = []
    for serial in list_devices():
        try:
            props = adb_run("-s", serial, "shell", "getprop")
        except DeviceError:
            continue
        mapping = {}
        for line in props.splitlines():
            # getprop 输出格式:  [ro.product.model]: [PJJ110]
            if "]" in line:
                key, _, value = line.partition("]:")
                mapping[key.lstrip("[").strip()] = value.strip().lstrip("[").rstrip("]").strip()
            elif ":" in line:
                key, _, value = line.partition(":")
                mapping[key.strip()] = value.strip()
        out.append(
            {
                "serial": serial,
                "model": mapping.get("ro.product.model", "?"),
                "brand": mapping.get("ro.product.brand", "?"),
                "android": mapping.get("ro.build.version.release", "?"),
                "sdk": mapping.get("ro.build.version.sdk", "?"),
                "abi": mapping.get("ro.product.cpu.abi", "?"),
            }
        )
    return out
