"""标定「右下角主按钮」的坐标（立即购票 / 确定 / 立即提交）。

为什么要自动标定：
    大麦三页的主按钮在**同一个位置**（右下角），但坐标**跟机型有关**：
        RMX5090 (1264x2780) -> (798, 2613)
        Mate 30  (1080x2340) -> (682, 2205)
    早先靠分辨率比例换算（`gpiao scale`）只是**近似**，
    而且写死的默认值换台机器就错。

怎么标定：
    票价页 XML 里 `btn_buy_view` 就是底部主按钮的容器，
    它的 bounds 中心就是按钮中心 —— 直接读，不用猜。
    详情页/下单页的主按钮 resource-id 不同（见 BUTTON_IDS），
    找不到就退回「按分辨率比例换算」。

坐标基准：
    按钮位置**不随页面滚动变化**（它固定在屏幕底部），
    所以在**任何一页**标定出来的坐标都能通用。
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from .uidump import dump_xml, nodes

# 各页面的主按钮 resource-id（按优先级）
BUTTON_IDS = (
    "btn_buy_view",            # 票价页「确定」
    "btn_buy_bottom_div",      # 下单页「立即提交」的外层
    "buy_confirm",             # 详情页「立即购票」
    "btn_buy",
)


def _from_xml(xml: str) -> Optional[Tuple[int, int]]:
    ns = nodes(xml)
    for rid in BUTTON_IDS:
        for r, _t, b in ns:
            if r == rid and b[2] > b[0] and b[3] > b[1]:
                return ((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
    # 兜底：任何名字里带 btn_buy / buy_ 的可点容器
    for r, _t, b in ns:
        if ("btn_buy" in r or "buy_confirm" in r) and b[2] > b[0] and b[3] > b[1]:
            if b[1] > 1000 or b[3] - b[1] < 400:   # 底部区域
                return ((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
    return None


def calibrate_button(serial: str) -> Optional[Tuple[int, int]]:
    """从当前页面读出主按钮中心坐标（读不到返回 None）。"""
    xml = dump_xml(serial)
    if not xml:
        return None
    return _from_xml(xml)


def scaled_button(width: int, height: int) -> Tuple[int, int]:
    """按分辨率比例换算主按钮坐标（近似，作为兜底）。

    基准：RMX5090 1264x2780 上的 (798, 2613)。
    """
    return (int(round(798 * width / 1264)), int(round(2613 * height / 2780)))


def resolve_button(serial: str, explicit: str = "",
                   width: int = 0, height: int = 0) -> Tuple[int, int]:
    """决定用哪个按钮坐标。

    优先级：
      1. 用户显式给了 --button
      2. 从当前页面 XML 读（最准）
      3. 按分辨率比例换算（近似兜底）
    """
    if explicit:
        x, y = (int(v) for v in explicit.replace(" ", "").split(","))
        return (x, y)
    pos = calibrate_button(serial)
    if pos:
        return pos
    if width and height:
        return scaled_button(width, height)
    return (798, 2613)
