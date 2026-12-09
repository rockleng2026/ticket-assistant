"""抢票时**校验档位表和设备是否匹配** —— 防止用错档位表点错档。

背景（2026-12-09 实测踩过）：
    1) 档位表的坐标是**按机型**的（分辨率不同 -> 坐标完全不同）
    2) 同理，**档位表的内容**也是按场次的（不同演出档位数量/顺序不同）
    3) 用错表 -> 点在空白区 -> 底部显示 ¥0 -> 点了 20 轮都进不了单
    （2026-12-09 刘若英场：用了上一场潘玮柏的表，虽然实时取坐标兜住了，
      但 --tier-index 2 指向的档位是「看台999元」（缺货）而不是用户想的档）

所以这里做三件事：
    * 给了 --tiers -> 校验它是不是**当前这台设备**标定的，不符就报错
    * 没给 --tiers -> 自动找**当前机型**的标定文件
    * 找不到 -> 明确告诉用户要先标定
"""

from __future__ import annotations

import io
import json
import os
from typing import Optional, Tuple

TIERS_DIR = "tiers"


def load_tiers_file(path: str) -> dict:
    with io.open(path, encoding="utf-8") as f:
        return json.load(f)


def tiers_file_for_model(model: str) -> Optional[str]:
    """按机型找标定文件（tiers/tiers_<机型>.json）。"""
    if not model:
        return None
    safe = "".join(c for c in model if c.isalnum() or c in "-_")[:40]
    p = os.path.join(TIERS_DIR, f"tiers_{safe}.json")
    return p if os.path.exists(p) else None


def check_match(data: dict, serial: str, model: str) -> Optional[str]:
    """检查档位表是不是当前设备标定的。返回**问题描述**（没问题返回 None）。"""
    f_serial = data.get("serial")
    f_model = data.get("model")
    if f_serial and serial and f_serial != serial:
        return (f"档位表是设备 {f_serial} 标定的，当前设备是 {serial}"
                f"{'（' + f_model + '）' if f_model else ''} —— 坐标完全不同，不能混用")
    if f_model and model and f_model != model:
        return (f"档位表是机型 {f_model} 标定的，当前设备机型是 {model}"
                f" —— 坐标完全不同，不能混用")
    return None


def resolve_tiers_file(explicit: str, serial: str, model: str,
                       force: bool = False) -> Tuple[str, Optional[str]]:
    """决定用哪份档位表。

    返回 (档位表路径 or "", 警告/错误信息)。
    """
    if explicit:
        if not os.path.exists(explicit):
            return "", f"档位表不存在: {explicit}"
        try:
            data = load_tiers_file(explicit)
        except Exception as exc:  # noqa: BLE001
            return "", f"档位表读取失败: {exc}"
        problem = check_match(data, serial, model)
        if problem and not force:
            return "", problem
        if problem and force:
            return explicit, f"⚠ {problem}（--force 强行继续）"
        return explicit, None

    # 没给 -> 按当前机型自动找
    auto = tiers_file_for_model(model)
    if auto:
        return auto, None
    return "", (f"当前机型 {model} 还没有标定过票档。"
                f"请在**票价页**执行：python -m gpiao tiers --device")
