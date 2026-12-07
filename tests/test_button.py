"""主按钮坐标自动标定的回归测试。

2026-12-07：多设备支持时发现按钮坐标写死成 RMX5090 的 (798,2613)，
换到 Mate30 就点偏了。现在改成从当前页面 XML 的 btn_buy_view 读。
"""

from __future__ import annotations

import pytest

from gpiao import button


XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes'?>
<hierarchy rotation="0">
<node index="0" text="" resource-id="cn.damai:id/layout_sku" bounds="[0,0][1080,2340]">
<node index="0" text="" resource-id="cn.damai:id/bottom_layout" bounds="[0,2158][1080,2235]">
<node index="0" text="" resource-id="cn.damai:id/btn_buy_view" bounds="[63,2184][1017,2235]" />
</node>
</node>
</hierarchy>
"""

XML_RMX = XML.replace("[63,2184][1017,2235]", "[356,2542][1190,2696]")


def test_button_from_xml():
    """从 XML 里读 btn_buy_view 的中心。"""
    assert button._from_xml(XML) == (540, 2209)


def test_button_from_xml_other_device():
    """坐标跟机型有关 —— 同一段 XML 换 bounds 就换坐标。"""
    assert button._from_xml(XML_RMX) == (773, 2619)


def test_button_none_when_not_found():
    """读不到就返回 None（让上层退回按分辨率换算）。"""
    assert button._from_xml("<hierarchy/>") is None


def test_scaled_button_is_approximation():
    """按分辨率换算只是近似，但至少是单调的。"""
    a = button.scaled_button(1264, 2780)
    b = button.scaled_button(1080, 2340)
    assert a == (798, 2613)
    assert b[0] < a[0] and b[1] < a[1]


def test_resolve_button_prefers_explicit(monkeypatch):
    monkeypatch.setattr(button, "calibrate_button", lambda s: (1, 2))
    assert button.resolve_button("x", "10,20") == (10, 20)


def test_resolve_button_prefers_xml(monkeypatch):
    monkeypatch.setattr(button, "calibrate_button", lambda s: (540, 2209))
    assert button.resolve_button("x") == (540, 2209)


def test_resolve_button_falls_back_to_scale(monkeypatch):
    monkeypatch.setattr(button, "calibrate_button", lambda s: None)
    assert button.resolve_button("x", "", 1080, 2340) == button.scaled_button(1080, 2340)
