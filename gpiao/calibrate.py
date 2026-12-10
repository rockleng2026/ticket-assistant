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
import re
from typing import List, Optional

from .uidump import dump_xml, last_error, nodes as _dump_nodes

import uiautomator2 as u2

from .device import Device, resolve_serial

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


def _screen_size(serial: str) -> Tuple[int, int]:
    """取设备真实分辨率。

    ★ 之前写死 1264x2780（RMX5090），换 Mate30（1080x2340）后滚动坐标全错。
    """
    out = _shell(serial, "wm size", timeout=10)
    m = re.search(r"(\d+)x(\d+)", out or "")
    if m:
        return int(m.group(1)), int(m.group(2))
    return 1264, 2780


def scroll_to_top(serial: str = "") -> None:
    """把票价页滚回顶部。

    **坐标依赖滚动位置**，所以标定和实点必须在同一个滚动状态下。
    统一约定：一切以「顶部」为准 —— 标定时先滚到顶，实际点击前也滚到顶。
    """
    serial = resolve_serial(serial)
    w, h = _screen_size(serial)
    for _ in range(8):
        _shell(serial, f"input swipe {w//2} {int(h*0.80)} {w//2} {int(h*0.25)} 200")
        time.sleep(0.35)
    time.sleep(1.0)


def list_tiers(serial: str = "", do_scroll: bool = False) -> dict:
    """列出票价页上的**每一张档位卡**：序号、坐标、标签、是否可售。

    关键结论（2026-12-04 欧阳娜娜实测）：
      * 档位价格是 canvas 画的，**读不到文本**
      * 但**有没有「缺货登记」标签是可靠的**：
        有 tag='缺货登记' -> 点不动、读不到价格
        没有 tag            -> **可售**（实测第 5 档价格 ¥1280）
      * 坐标用 resource-id=ll_perform_item 定位，稳定可复现（前提是同一滚动位置）

    **滚动位置约定**：坐标依赖滚动位置，而**刚进票价页时大麦默认在顶部**。
    所以标定和实点都必须在「刚进页面」这一刻做，**不要滚动**。
    实测同一场演出：滚到顶后坐标 y 差 372px。

    ★ 2026-12-07 22:45 实测踩过更狠的坑：标定时页面在顶部，
      **开抢时页面已经滚到别处**（大麦开售后刷新 + 脚本自己的下拉刷新
      都会改变滚动位置）-> 坐标全偏 -> 点在空白区 -> 底部 ¥0、
      「确定」是灰的 -> 点了 20 轮都进不了单。
      所以现在**实点时脚本会先 swipe 回顶部**，标定也统一用顶部基准。
      => 标定请加 `--scroll-top`（否则两边基准不一致）。

    ★ 2026-12-07：识别到 0 档时**不再装作没事**，而是回传原因
      （dump 失败 / 不在票价页 / 真没票档），由 cmd_tiers 打印出来。
    """
    serial = resolve_serial(serial)

    if do_scroll:
        scroll_to_top(serial)
        time.sleep(0.8)

    xml = dump_xml(serial)
    if not xml:
        return {
            "tiers": [], "scroll": "top" if do_scroll else "current",
            "error": f"UI dump 失败：{last_error() or '(无输出)'}",
        }

    ns = _dump_nodes(xml)
    price_top = 0
    for r, _t, b in ns:
        if r.endswith("tv_price_name"):
            price_top = b[1]
            break

    tiers = []
    for r, txt, b in ns:
        if r.endswith("ll_perform_item"):
            x1, y1, x2, y2 = b
            if price_top and y1 < price_top:
                continue          # 场次区的卡，跳过
            tiers.append({"x": x1 + 20, "y": (y1 + y2) // 2,
                          "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                          "tag": None, "tag_y": None, "sellable": True,
                          "price": None})
        elif r.endswith("tv_tag") and tiers:
            tiers[-1]["tag"] = txt
            tiers[-1]["tag_y"] = b[1]
            if "缺货" in txt or "不可售" in txt:
                tiers[-1]["sellable"] = False
            elif "可预约" in txt or "预约" in txt:
                # 「可预约」= 还没开售，这一档能不能买**还不知道**
                tiers[-1]["sellable"] = None

    for i, t in enumerate(tiers):
        t["index"] = i
        # 相对「票档」标题的偏移 —— 滚动位置变了也能重新定位
        if price_top:
            t["dy"] = t["y"] - price_top

    out: dict = {"tiers": tiers, "scroll": "top" if do_scroll else "current",
                 # 滚动基准：「票档」标题的 y（换机型/换滚动位置时的对照物）
                 "price_title_y": price_top}
    # ★ 记下**演出名** —— 档位表是**按场次**的（不同演出档位数量/顺序都不同）。
    #   2026-12-09 实测踩过：用刘若英的档位表去抢张韶涵 ->
    #   坐标全错、序号也对不上，脚本点了 20 轮都白点。
    #   抢票时拿 --show 的关键词跟它比对，不匹配就直接报错。
    show = _read_show_name(serial, ns)
    if show:
        out["show"] = show
    if not tiers:
        out["error"] = _why_no_tiers(serial, ns)
    return out


def _read_show_name(serial: str, ns=None) -> str:
    """读当前页面的演出名（详情页/票价页的标题）。"""
    if ns is None:
        ns = _dump_nodes(dump_xml(serial))
    parts = []
    for r, t, b in ns:
        if r in ("title_tv", "project_title_tv1", "project_title_tv2") and t:
            parts.append(t.strip())
        if parts:
            break
    return " ".join(p for p in parts if p)


def attach_prices(serial: str, tiers: List[dict]) -> List[dict]:
    """从截图读出每档的售价，填进 tiers[i]["price"]。

    票档名是 canvas 画的，XML 读不到，只能靠图像识别（见 tiertext.py）。
    读不到就留 None —— **绝不瞎猜价格**，猜错会点错档。
    """
    if not tiers:
        return tiers
    try:
        from .tiertext import _model_of, load_digit_templates, read_tier_prices, screenshot
    except Exception:  # noqa: BLE001
        return tiers
    img = screenshot(serial)
    if img is None:
        return tiers
    try:
        # 模板按机型分开（不同 ROM 字体渲染不一样，混用会认错）
        tpl = load_digit_templates(_model_of(serial))
        prices = read_tier_prices(img, tiers, tpl)
    except Exception:  # noqa: BLE001
        return tiers
    for t, p in zip(tiers, prices):
        t["price"] = p
    return tiers


def _why_no_tiers(serial: str, ns) -> str:
    """0 档时给出可执行的诊断。"""
    act = _shell(serial, "dumpsys window | grep -m1 mCurrentFocus", timeout=10)
    if any(k in act for k in ("NcovSkuActivity", "SeatActivity", "sku")):
        return ("在票价页但没识别到档位卡（ll_perform_item）—— "
                "大麦改版了？或者页面还在加载，稍等重试")
    if "damai" not in act.lower():
        return f"当前不在大麦里：{act or '(未知)'} —— 先手动打开到票价页"
    return f"当前页面不是票价页：{act or '(未知)'} —— 请手动点进「立即购票」到票价页再标定"


def calibrate(serial: str = "", scroll_top: bool = True) -> dict:
    serial = resolve_serial(serial)
    u = u2.connect(serial)
    dev = Device.connect(serial=serial)

    if scroll_top:
        # 滚回顶部，保证坐标可复现（用 adb，别用 u2 的 jsonrpc —— 会掉线）
        w, h = _screen_size(serial)
        # 从下往上拉 = 内容下移 = 回到顶部（原来写反了，往下拉会滚到底部）
        for _ in range(8):
            _shell(serial, f"input swipe {w//2} {int(h*0.80)} {w//2} {int(h*0.25)} 200")
            time.sleep(0.35)
        time.sleep(1.2)

    # ★ 只读不点！在大麦里「点击某个票档」= 修改「去设置」里的**预约**，
    #   为了读价格去逐档点击会把用户的预约票档改掉（实测把 ¥399 改成了 ¥929）。
    cards = _tier_cards(u)
    tiers = []
    print(f"票档卡片 {len(cards)} 张（只读不点，避免改动预约）")
    for idx, (x, y) in enumerate(cards):
        tiers.append({"price": "", "x": x, "y": y, "index": idx})
        print(f"  #{idx} ({x},{y})")

    cur = _read_price(u)
    if cur:
        print(f"当前底部金额 ¥{cur}")

    return {"tiers": tiers}


def save(path: str, data: dict) -> None:
    io.open(path, "w", encoding="utf-8", newline="\n").write(
        json.dumps(data, ensure_ascii=False, indent=2))
    print(f"已保存 -> {path}")
