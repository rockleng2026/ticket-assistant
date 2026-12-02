"""档位标定：把票价页上每一档的坐标和价格读出来，存成 JSON。

用法（在**开抢前**或任何时候，只要停在票价页）：
    python -m gpiao manual --calibrate --out tiers.json

产出（示例）：
    {"tiers": [{"price": "380", "x": 136, "y": 1430},
               {"price": "500", "x": 136, "y": 1629}, ...]}

注意：坐标依赖票价页的**滚动位置**，标定时要保证页面在顶部
（脚本会先滚回顶再标）。开抢后布局一致，坐标可直接复用。
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import time
from pathlib import Path
from typing import List, Optional

import uiautomator2 as u2

from .device import Device

SKU_PRICE_ID = "cn.damai:id/tv_price"
SKU_DETAIL_ID = "cn.damai:id/tv_select_price_detail"


def _shell(serial: str, cmd: str, timeout: int = 20) -> str:
    r = subprocess.run(["adb", "-s", serial, "shell", cmd],
                       capture_output=True, text=True, timeout=timeout, errors="ignore")
    return (r.stdout or "").strip()


def _read_price(u: u2.Device) -> Optional[str]:
    """当前选中的票档价格。

    底部 tv_price 的 bounds 可能是 [0,0][0,0]（几何读不到），
    所以直接按 resource-id 取 text。
    """
    try:
        xml = u.dump_hierarchy()
    except Exception:  # noqa: BLE001
        return None
    for rid in (SKU_DETAIL_ID, SKU_PRICE_ID):
        for m in re.finditer(r"<node[^>]*>", xml):
            s = m.group(0)
            if f'resource-id="{rid}"' not in s:
                continue
            t = re.search(r'text="([^"]*)"', s)
            if not t:
                continue
            num = re.search(r"\d+(?:\.\d+)?", t.group(1))
            if num:
                return num.group(0)
    return None


def _tier_cards(u: u2.Device) -> List[tuple[int, int]]:
    """票档区每一张卡片（按 resource-id=ll_perform_item 定位）。"""
    try:
        xml = u.dump_hierarchy()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for m in re.finditer(r"<node[^>]*>", xml):
        s = m.group(0)
        rid = re.search(r'resource-id="([^"]*)"', s)
        if not rid or not rid.group(1).endswith("ll_perform_item"):
            continue
        b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', s)
        if not b:
            continue
        x1, y1, x2, y2 = map(int, b.groups())
        out.append((x1, (y1 + y2) // 2))
    return out


def calibrate(serial: str = "b4ebadca", scroll_top: bool = True) -> dict:
    u = u2.connect(serial)
    dev = Device.connect(serial=serial)

    if scroll_top:
        # 滚回顶部，保证坐标可复现（用 adb，别用 u2 的 jsonrpc —— 会掉线）
        w, h = 1264, 2780
        for _ in range(6):
            _shell(serial, f"input swipe {w//2} {int(h*0.28)} {w//2} {int(h*0.80)} 220")
            time.sleep(0.4)
        time.sleep(1.2)

    cards = _tier_cards(u)
    tiers = []
    print(f"票档卡片 {len(cards)} 张，逐档读价…")
    for (x, y) in cards:
        dev.tap(x, y)
        time.sleep(0.9)
        price = _read_price(u)
        if not price:
            continue
        # 价格只认一次有效（选中态的金额会变），去重
        if any(t["price"] == price for t in tiers):
            continue
        tiers.append({"price": price, "x": x, "y": y})
        print(f"  ({x},{y}) -> ¥{price}")

    # 恢复「未选中」状态？标定会留下最后一档选中，先取消它
    # （大麦点已选中的档会取消选择）
    if tiers:
        last = tiers[-1]
        dev.tap(last["x"], last["y"])
        time.sleep(0.8)
        print(f"已取消选中最后一档 ¥{last['price']}")

    return {"tiers": tiers}


def save(path: str, data: dict) -> None:
    io.open(path, "w", encoding="utf-8", newline="\n").write(
        json.dumps(data, ensure_ascii=False, indent=2))
    print(f"已保存 -> {path}")
