"""档位「试探标定」：建立 价格 ↔ 位置 的映射，且**可恢复原预约**。

问题：大麦的票价是 canvas 画的，**预约态读不到价格**（「可预约」标签旁没有
价格文字），所以标定时不知道「预约的 ¥680」对应第几个卡片。

解法（用户实测经验：开售前后的档位位置基本一致）：
  1. 逐个点档位 -> 读「去设置」里的票档价格 -> 建立 价格→坐标 映射
  2. 全部试完后，**点回最初那个档**，把「去设置」的预约恢复原样

安全性：
  - 每一步都记录「去设置」当前显示的票档价格，异常随时可停
  - 最后一定回到起点档（起点是在「去设置」里读到的原始档位）
  - 若中途被打断，预约会停在某一档 —— 手工改回即可（Step 3 里可改）

用法：
    python scripts/probe_tiers.py --out tiers.json
"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import uiautomator2 as u2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from gpiao.calibrate import _tier_cards  # noqa: E402

SERIAL = "b4ebadca"


def sh(cmd: str, timeout: int = 25) -> str:
    r = subprocess.run(["adb", "-s", SERIAL, "shell", cmd],
                       capture_output=True, text=True, timeout=timeout, errors="ignore")
    return (r.stdout or "").strip()


def tap(x: int, y: int) -> None:
    sh(f"input tap {x} {y}")


def act() -> str:
    out = sh("dumpsys window | grep -m1 mCurrentFocus")
    m = re.search(r"cn\.damai/(\S+?)}", out)
    return m.group(1) if m else out


def find_rid(suffix: str, tries: int = 6) -> Optional[Tuple[int, int, int, int]]:
    for _ in range(tries):
        try:
            h = sh("uiautomator dump /dev/tty")
            for m in re.finditer(r"<node[^>]*>", h):
                s = m.group(0)
                rid = re.search(r'resource-id="([^"]*)"', s)
                b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', s)
                if rid and rid.group(1).endswith(suffix) and b:
                    return tuple(map(int, b.groups()))
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.8)
    return None


def read_setinfo_tier() -> str:
    """读「去设置」里当前显示的票档价格（返回 '' 表示读不到）。"""
    b = find_rid("goto_setinfo_btn_text")
    if not b:
        return ""
    tap((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
    time.sleep(5.0)
    out = sh("uiautomator dump /dev/tty")
    price = ""
    for m in re.finditer(r"<node[^>]*>", out):
        t = re.search(r'text="([^"]*)"', m.group(0))
        if t and t.group(1).startswith("票档："):
            price = t.group(1)
            break
    # 回详情页
    for _ in range(4):
        if "projectdetail" in act().lower():
            break
        sh("input keyevent 4")
        time.sleep(1.6)
    return price


def main() -> int:
    ap = argparse.ArgumentParser(description="试探标定：建立 价格↔坐标 映射并恢复预约")
    ap.add_argument("--out", default="tiers.json")
    ap.add_argument("--restore", action="store_true", default=True,
                    help="试完后点回原档（默认开）")
    args = ap.parse_args()

    u = u2.connect(SERIAL)
    if "sku" not in act().lower():
        print(f"✗ 当前不在票价页（{act()}），请先进到票价页再跑本脚本")
        return 2

    cards = _tier_cards(u)
    if not cards:
        print("✗ 没找到票档卡片")
        return 2
    print(f"票档卡片 {len(cards)} 张")

    origin = read_setinfo_tier()
    print(f"原始预约票档：{origin!r}")
    origin_price = ""
    m = re.search(r"(\d+)", origin or "")
    if m:
        origin_price = m.group(1)

    # 回到票价页
    tap(798, 2613)
    time.sleep(4)
    if "sku" not in act().lower():
        for _ in range(4):
            if "sku" in act().lower():
                break
            sh("input keyevent 4")
            time.sleep(1.6)
            tap(798, 2613)
            time.sleep(3)

    mapping: List[Dict[str, Any]] = []
    try:
        for idx, (x, y) in enumerate(cards):
            tap(x, y)
            time.sleep(1.2)
            price_txt = read_setinfo_tier()
            num = ""
            mm = re.search(r"(\d+)", price_txt or "")
            if mm:
                num = mm.group(1)
            print(f"  #{idx} ({x},{y}) -> {price_txt!r}")
            mapping.append({"index": idx, "x": x, "y": y, "price": num})
            # 回到票价页
            if "sku" not in act().lower():
                tap(798, 2613)
                time.sleep(3.5)
    finally:
        if args.restore:
            print(f"\n恢复原档 {origin!r} …")
            # 找到价格 == 原始价格的档位并点回去
            target = None
            for t in mapping:
                if t["price"] and origin_price and t["price"] == origin_price:
                    target = t
                    break
            if target:
                if "sku" not in act().lower():
                    tap(798, 2613)
                    time.sleep(3.5)
                tap(target["x"], target["y"])
                time.sleep(1.5)
                now = read_setinfo_tier()
                print(f"  恢复后：{now!r}  {'✓' if now == origin else '⚠ 不一致，请手工核对'}")
            else:
                print(f"  ⚠ 没找到原档（{origin!r}），请手工核对「去设置」里的票档")

    out = {"tiers": mapping}
    io.open(args.out, "w", encoding="utf-8", newline="\n").write(
        json.dumps(out, ensure_ascii=False, indent=2))
    print(f"\n已保存 -> {args.out}")
    print("价格->坐标映射:")
    for t in mapping:
        print(f"  ¥{t['price'] or '?':>6s}  ({t['x']},{t['y']})  #{t['index']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
