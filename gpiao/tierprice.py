"""标定时**自动读出每档价格**（逐档点一下，读底部 tv_price）。

为什么需要（2026-12-09 实测）：
    大麦的票档名（「看台380元」）是 **canvas 画的**，XML 读不到；
    图像识别（cv2 模板匹配）只在「模板覆盖了这个数字」且「3 位数」时准，
    8 档基本读不出来 —— 于是 `--tier-index 3` 对应多少钱只能靠人看图。

    ★ 但**底部**的价格 `tv_price` 是**真 TextView**，XML 里能读到！
      在购买页选中某档后，底部会显示该档价格（实测 text="480"）。

    所以：**标定时逐档点一下 -> 读底部 tv_price -> 得到「卡序 ↔ 价格」**。

代价与安全：
    * 点档位 = 改「去设置」的预约（这是大麦本身的行为）
    * 但本函数**最后会把预约点回原档**（原档 = 一开始底部显示的价格）
    * 整个过程几十秒，期间不要操作手机
"""

from __future__ import annotations

import re
import time
from typing import List, Optional, Tuple

from .uidump import dump_xml, nodes

# 底部价格节点
_PRICE_ID = "cn.damai:id/tv_price"


def read_selected_price(serial: str) -> Optional[str]:
    """读底部当前显示的价格（没有选中任何档时返回 None）。"""
    xml = dump_xml(serial)
    if not xml:
        return None
    for r, t, _b in nodes(xml):
        if r == "tv_price" or r.endswith("/tv_price"):
            txt = (t or "").strip()
            m = re.search(r"\d+(?:\.\d+)?", txt)
            if m:
                return m.group(0)
    return None


def _tap(serial: str, x: int, y: int) -> None:
    import subprocess
    subprocess.run(["adb", "-s", serial, "shell", "input", "tap", str(x), str(y)],
                   capture_output=True, timeout=15, check=False)


def auto_read_prices(serial: str, tiers: List[dict],
                     settle: float = 0.9,
                     verbose: bool = True) -> Tuple[List[Optional[str]], str]:
    """逐档点击，读出每档价格。

    :return: (每档价格列表, 结束后的恢复状态说明)
    """
    n = len(tiers)
    prices: List[Optional[str]] = [None] * n
    if not n:
        return prices, "没有档位"

    # 1) 记下大麦现在默认勾选的档（= 原档），最后要恢复
    orig = read_selected_price(serial)
    if verbose:
        print(f"  当前默认选中: {orig or '(无)'}")

    # 2) 逐档点，读价格
    prev = orig
    for i, t in enumerate(tiers):
        _tap(serial, int(t["x"]), int(t["y"]))
        time.sleep(settle)
        p = read_selected_price(serial)
        # ★ 有些档点下去没变化（渲染慢 / 点不动），读到的还是**上一个**的值。
        #   这种情况读一次不可靠 —— 再等一下重读，两次一样才算数。
        if p == prev and p is not None:
            time.sleep(settle)
            p2 = read_selected_price(serial)
            p = p2 if p2 != prev else p
        prices[i] = p
        if verbose:
            flag = "  (与上一档相同，可能没点中)" if (p == prev and p) else ""
            print(f"    #{i}  点({t['x']},{t['y']})  ->  ¥{p or '读不到'}{flag}")
        prev = p

    # 3) 恢复原档
    restored = ""
    if orig:
        target = None
        for i, p in enumerate(prices):
            if p == orig:
                target = i
                break
        if target is not None:
            t = tiers[target]
            _tap(serial, int(t["x"]), int(t["y"]))
            time.sleep(settle)
            now = read_selected_price(serial)
            restored = f"已恢复到原档 #{target}（¥{now or '?'}）"
            if verbose:
                print(f"  {restored}")
        else:
            restored = (f"⚠ 原档价格 ¥{orig} 不在这次读到的列表里，"
                        f"预约可能没恢复 —— 请手动检查「去设置」")
            if verbose:
                print(f"  {restored}")
    else:
        restored = "⚠ 一开始就没有默认选中的档，无法确定原档 —— 请手动检查「去设置」"
        if verbose:
            print(f"  {restored}")

    return prices, restored
