"""给票档标定结果生成**标注截图** —— 让用户一眼看清「#N 是哪一档」。

为什么需要这个（2026-12-09 实测）：
    大麦的票档名（「看台499元」）是 **canvas 画的**，uiautomator 的 XML 里
    读不到（实测「看台」「元」出现 0 次），所以程序**拿不到价格**。
    而 OCR（tesseract / easyocr）装不上或要联网下模型，不可靠。

    但用户真正需要的不是「程序知道价格」，而是
    **「我指定 --tier-index 2 时，点的是不是 ¥999 那一档」**。
    —— 一张画了序号的截图就完全解决了，零依赖、100% 准。

用法：
    python -m gpiao tiers --out tiers.json --shot
    -> 生成 tiers_<机型>.png，每档画红框 + 序号
"""

from __future__ import annotations

import os
from typing import List, Optional

import numpy as np

try:
    import cv2
except Exception:  # noqa: BLE001
    cv2 = None  # type: ignore[assignment]

# 标注配色（BGR）
COLOR_BOX = (60, 60, 235)      # 红
COLOR_TEXT = (60, 60, 235)
COLOR_OK = (90, 190, 60)       # 绿：可售
COLOR_SOLD = (150, 150, 150)   # 灰：缺货


def annotate(img: np.ndarray, tiers: List[dict], out_path: str) -> Optional[str]:
    """给截图画上档位序号，存成 out_path。返回 out_path（失败返回 None）。"""
    if cv2 is None or img is None or not tiers:
        return None
    vis = img.copy()
    H, W = vis.shape[:2]

    for t in tiers:
        x1 = int(t.get("x1", 0))
        y1 = int(t.get("y1", 0))
        x2 = int(t.get("x2", 0))
        y2 = int(t.get("y2", 0))
        if x2 <= x1 or y2 <= y1:
            continue
        sellable = t.get("sellable")
        color = COLOR_OK if sellable else (
            COLOR_SOLD if sellable is False else COLOR_BOX)
        cv2.rectangle(vis, (x1, y1), (x2, y2), color, 3)

        idx = t.get("index", 0)
        label = f"#{idx}"
        price = t.get("price")
        if price:
            # ★ cv2 的 putText 不支持中文/全角符号（¥ 会变乱码），用 ASCII
            label += f" {price}"
        # 序号画在框的左上角
        tx, ty = max(0, x1), max(24, y1)
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.9, 2)
        cv2.rectangle(vis, (tx, ty - th - 8), (tx + tw + 10, ty + 4),
                      color, -1)
        cv2.putText(vis, label, (tx + 5, ty - 6),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)

    # 顶部标题条
    # ★ cv2 的 putText **不支持中文**（会画成 ????），
    #   所以这里用纯 ASCII（价格 ¥ 也可能显示异常，一并避开）。
    title = "TICKET TIERS  # = index  |  green=sellable  red=sold-out  gray=pending"
    (tw, th), _ = cv2.getTextSize(title, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
    cv2.rectangle(vis, (0, 0), (W, th + 20), (40, 40, 40), -1)
    cv2.putText(vis, title, (12, th + 8),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)

    try:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        cv2.imwrite(out_path, vis)
        return out_path
    except Exception:  # noqa: BLE001
        return None


def annotate_to_file(img: np.ndarray, tiers: List[dict], path: str) -> Optional[str]:
    return annotate(img, tiers, path)
