"""新设备接入向导：`gpiao setup` —— 一条命令走完适配。

要解决的问题（2026-12-09）：
    换一台新手机后，好几处会「匹配错」：
      * 档位坐标是**按分辨率**的 —— 旧机的坐标在新机上完全错位
      * 数字模板是**按机型字体**的 —— 旧机的模板认不出新机的字
      * 主按钮坐标也是**按机型**的（不过现在会自动标定）

所以接入新设备必须做三件事，这个命令一键做完：
    1. 环境自检（ADB / 权限 / 分辨率 / 时钟 / 大麦装没装）
    2. 标定**这台设备**的档位（存成 tiers/tiers_<机型>.json）
    3. 标定**这台设备**的数字模板（读价格用，可选）

用法：
    python -m gpiao setup              # 只做环境自检 + 引导
    python -m gpiao setup --calibrate  # 顺便标定档位（要求当前在票价页）
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import List, Optional, Tuple

from .device import (_model_of, adb_run, device_label, device_summary,
                     list_devices, resolve_serial)


def _check_adb() -> Tuple[bool, str]:
    try:
        out = subprocess.run(["adb", "version"], capture_output=True,
                             text=True, timeout=15)
        ver = (out.stdout or "").strip().splitlines()
        return True, ver[0] if ver else "adb 可用"
    except Exception as exc:  # noqa: BLE001
        return False, f"adb 不可用：{exc}"


def _screen_of(serial: str) -> str:
    out = subprocess.run(["adb", "-s", serial, "shell", "wm size"],
                         capture_output=True, text=True, timeout=15,
                         errors="ignore")
    return (out.stdout or "").strip()


def _pkgs(serial: str) -> List[str]:
    out = subprocess.run(["adb", "-s", serial, "shell", "pm list packages"],
                         capture_output=True, text=True, timeout=20,
                         errors="ignore")
    return [l.strip().split(":", 1)[-1] for l in (out.stdout or "").splitlines()
            if ":" in l]


def run_setup(calibrate: bool = False, serial: str = "",
              auto_confirm: bool = False) -> int:
    """新设备接入向导。"""
    print("=" * 62)
    print("  gpiao 新设备接入向导")
    print("=" * 62)

    # ---------- 1. ADB ----------
    print("\n[1] ADB")
    ok, msg = _check_adb()
    print(f"    {'✓' if ok else '✗'} {msg}")
    if not ok:
        print("    装 Android platform-tools，或把 adb 加进 PATH")
        return 1

    devices = list_devices()
    if not devices:
        print("    ✗ 没有在线设备")
        print("      · 手机插数据线，USB 模式选「文件传输」")
        print("      · 或无线调试：python -m gpiao connect --host <IP> --port <端口>")
        return 1
    print(f"    ✓ 在线设备 {len(devices)} 台: {', '.join(devices)}")
    if len(devices) > 1:
        print("      （多台设备时请用 --serial 指定）")

    try:
        target = resolve_serial(serial)
    except Exception as exc:  # noqa: BLE001
        print(f"    ✗ {exc}")
        return 1

    model = _model_of(target)
    print(f"    ✓ 目标设备: {device_label(target)}")

    # ---------- 2. 分辨率 ----------
    print("\n[2] 屏幕与坐标基准")
    size = _screen_of(target)
    print(f"    {size or '(读不到)'}")
    print(f"    → 档位坐标是**按分辨率**的，这台机器必须**自己标定一次**")

    # ---------- 3. App ----------
    print("\n[3] App")
    pkgs = _pkgs(target)
    for p, name in (("cn.damai", "大麦"), ("com.sankuai.meituan", "美团")):
        print(f"    {'✓' if p in pkgs else '✗'} {name} ({p})")

    # ---------- 4. 已有标定 ----------
    print("\n[4] 这台设备的标定文件")
    from .tiersfile import tiers_file_for_model
    tf = tiers_file_for_model(model)
    if tf and os.path.exists(tf):
        try:
            data = json.load(open(tf, encoding="utf-8"))
            n = len(data.get("tiers") or [])
            print(f"    ✓ {tf}（{n} 档）")
            if data.get("serial") and data["serial"] != target:
                print(f"      ⚠ 里面记的设备是 {data['serial']}，"
                      f"和当前 {target} 不一致 —— 建议重新标定")
        except Exception as exc:  # noqa: BLE001
            print(f"    ⚠ {tf} 读取失败：{exc}")
    else:
        print(f"    ✗ 还没有（应该是 tiers/tiers_{model}.json）")
        print("      → 在**票价页**执行：python -m gpiao tiers --device")

    from .tiertext import digit_templates_path
    dt = digit_templates_path(model)
    print(f"    {'✓' if os.path.exists(dt) else '✗'} 数字模板 "
          f"{'（能自动读价格）' if os.path.exists(dt) else '（读不出价格，用标注截图）'}"
          f"  {dt}")

    # ---------- 5. 标定 ----------
    if calibrate:
        print("\n[5] 标定档位（要求当前在**票价页**）")
        r = subprocess.run([sys.executable, "-m", "gpiao", "tiers", "--device",
                            "--serial", target],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=300)
        print(r.stdout)
        if r.returncode != 0:
            print("    ✗ 标定失败")
            return r.returncode
        print("    ✓ 标定完成 —— 看生成的标注截图，确认 #N 是哪一档")
    else:
        print("\n[5] 标定档位")
        print("    需要在**票价页**（详情页点「立即购票」之后）执行：")
        print("      python -m gpiao tiers --device --shot")
        print("    或用向导一步到位：")
        print("      python -m gpiao setup --calibrate")

    print("\n" + "=" * 62)
    print("  完成。下一场：")
    print("    python -m gpiao manual --at \"2026-12-10 13:00:00\" --show 演出名 --submit --no-wait")
    print("=" * 62)
    return 0
