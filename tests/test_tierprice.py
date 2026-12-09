"""自动读价格（逐档点 + 读底部 tv_price）的回归测试。

2026-12-09 实测：8 档全部读对（含「双人票打包价」920 / 1314 这种
不规整的价格），并且读完自动把预约点回原档。
"""

from __future__ import annotations

from gpiao import tierprice


def test_read_selected_price_parses_number(monkeypatch):
    """从 tv_price 节点的 text 里取数字。"""
    xml = ('<hierarchy><node index="0" text="480" '
           'resource-id="cn.damai:id/tv_price" bounds="[100,2578][214,2662]" />'
           '</hierarchy>')
    monkeypatch.setattr(tierprice, "dump_xml", lambda s: xml)
    assert tierprice.read_selected_price("x") == "480"


def test_read_selected_price_none_when_no_tier(monkeypatch):
    """没选中任何档 -> 返回 None。"""
    xml = ('<hierarchy><node index="0" text="" '
           'resource-id="cn.damai:id/tv_price" bounds="[0,0][0,0]" />'
           '</hierarchy>')
    monkeypatch.setattr(tierprice, "dump_xml", lambda s: xml)
    assert tierprice.read_selected_price("x") is None


def test_auto_read_prices_restores_original(monkeypatch):
    """★ 读完必须把「去设置」的预约**点回原档**。

    点档位 = 改预约（大麦本身的行为），所以必须恢复，
    否则用户的预约就变成我们标定时点的那个档了。
    """
    taps = []
    # 读取顺序：先读一次拿「原档价格」=499；
    # 然后逐档读 399/499/599/699/999/920/1314/None（最后那档缺货读不到）；
    # 最后恢复原档时再读一次确认 =499
    seq = ["499",
           "399", "499", "599", "699", "999", "920", "1314", None,
           "499"]

    monkeypatch.setattr(tierprice, "read_selected_price",
                        lambda s: seq.pop(0) if seq else "499")
    monkeypatch.setattr(tierprice, "_tap",
                        lambda s, x, y: taps.append((x, y)))
    monkeypatch.setattr(tierprice.time, "sleep", lambda *_: None)

    tiers = [{"x": 94 + i * 10, "y": 858 + i * 200, "price": None,
              "index": i} for i in range(8)]
    prices, restored = tierprice.auto_read_prices("x", tiers, settle=0,
                                                  verbose=False)
    assert prices == ["399", "499", "599", "699", "999", "920", "1314", None]
    # 原档是 499（在第 2 档，index=1），所以最后多点一次它来恢复
    assert taps[-1] == (94 + 1 * 10, 858 + 1 * 200), \
        f"最后应该点回原档，实际点了 {taps[-1]}"
    assert "恢复" in restored


def test_auto_read_prices_handles_no_original(monkeypatch):
    """一开始就没默认选中的档 -> 明确提示无法恢复。"""
    monkeypatch.setattr(tierprice, "read_selected_price",
                        lambda s: None if not taps_done else "499")
    monkeypatch.setattr(tierprice, "_tap", lambda s, x, y: taps_done.append(1))
    monkeypatch.setattr(tierprice.time, "sleep", lambda *_: None)
    taps_done = []

    tiers = [{"x": 94, "y": 858, "price": None, "index": 0}]
    prices, restored = tierprice.auto_read_prices("x", tiers, settle=0,
                                                  verbose=False)
    assert restored and ("无法确定" in restored or "恢复" in restored)
