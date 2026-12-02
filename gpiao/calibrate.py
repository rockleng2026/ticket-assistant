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
    """票档区每一张卡片（按 resource-id=ll_perform_item 定位）。

    注意：页面顶部还有**场次**卡片也是 ll_perform_item，要用「票档」标题
    (tv_price_name) 的 y 坐标把场次区排除掉，否则会把场次当票档。
    """
    try:
        xml = u.dump_hierarchy()
    except Exception:  # noqa: BLE001
        return []
    price_top = 0
    for m in re.finditer(r"<node[^>]*>", xml):
        s = m.group(0)
        rid = re.search(r'resource-id="([^"]*)"', s)
        b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', s)
        if rid and rid.group(1).endswith("tv_price_name") and b:
            price_top = int(b.group(2))
            break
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
        if price_top and y1 < price_top:
            continue          # 场次区的卡，跳过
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
    last_price = ""
    for idx, (x, y) in enumerate(cards):
        dev.tap(x, y)
        time.sleep(0.9)
        price = _read_price(u)
        if price and price != last_price and price != "0":
            last_price = price
            tiers.append({"price": price, "x": x, "y": y, "index": idx})
            print(f"  #{idx} ({x},{y}) -> ¥{price}")
        else:
            # 预约态没有价格文本（票档是 canvas 画的），但**位置**照样能用：
            # 大麦的票档按价格从低到高排列，位置即顺序。
            tiers.append({"price": "", "x": x, "y": y, "index": idx})
            print(f"  #{idx} ({x},{y}) -> 价格读不到（canvas 绘制），记位置")

    # 标定会留下最后一档选中，点回第一档（更接近用户原本的预约档位）
    if tiers:
        first = tiers[0]
        dev.tap(first["x"], first["y"])
        time.sleep(0.8)
        print(f"已把选中状态复位到第 1 档")

    return {"tiers": tiers}


def save(path: str, data: dict) -> None:
    io.open(path, "w", encoding="utf-8", newline="\n").write(
        json.dumps(data, ensure_ascii=False, indent=2))
    print(f"已保存 -> {path}")
