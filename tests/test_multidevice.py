"""多设备支持 + 「档位数 0」的回归测试。

2026-12-07 用户报了两个问题：
  1. `gpiao tiers --out tiers.json` 打印「档位数: 0」，但设备其实在票价页
  2. 换成 Mate30 插上后跑同一条命令，报「设备未插入」

根因：
  1. `uiautomator dump` 偶发失败（Broken pipe），dump_xml 静默返回空串
     -> 上层看到 0 档却**没有任何报错**，以为页面上真没票档
  2. `--serial` 默认值写死 "b4ebadca"（RMX5090），换设备后连的是
     那台**不存在的**机器；而且 u2 的 ConnectError 没被捕获 -> traceback
"""

from __future__ import annotations

import pytest

from gpiao import device as dev_mod
from gpiao.device import DeviceError, resolve_serial


@pytest.fixture(autouse=True)
def _clean_last_device(tmp_path, monkeypatch):
    """每次测试用独立的「上次设备」文件，别污染真实状态。"""
    f = tmp_path / ".gpiao-last-device"
    monkeypatch.setattr(dev_mod, "LAST_DEVICE_FILE", f)
    monkeypatch.setattr(dev_mod, "_model_of", lambda s: {
        "b4ebadca": "RMX5090", "XPL0220104002477": "TAS-AN00"}.get(s, ""))
    yield


# --------------------------------------------------------------------------- #
# 问题 2：多设备
# --------------------------------------------------------------------------- #

def test_resolve_serial_single_device_auto(monkeypatch):
    """只插一台 -> 自动用它，不需要 --serial。"""
    monkeypatch.setattr(dev_mod, "ensure_device", lambda: ["b4ebadca"])
    assert resolve_serial("") == "b4ebadca"


def test_resolve_serial_none_online_raises(monkeypatch):
    """一台都没有 -> 报错要说清楚怎么修。"""
    monkeypatch.setattr(dev_mod, "ensure_device", lambda: [])
    with pytest.raises(DeviceError) as e:
        resolve_serial("")
    assert "没有检测到" in str(e.value)


def test_resolve_serial_multiple_ambiguous(monkeypatch):
    """插了多台且没历史 -> 报错并列出所有设备。"""
    monkeypatch.setattr(dev_mod, "ensure_device",
                        lambda: ["b4ebadca", "XPL0220104002477"])
    with pytest.raises(DeviceError) as e:
        resolve_serial("")
    msg = str(e.value)
    assert "b4ebadca" in msg and "XPL0220104002477" in msg
    assert "--serial" in msg


def test_resolve_serial_uses_last_used(monkeypatch):
    """多台在线 -> 记住上次那台，插着就继续用它。"""
    monkeypatch.setattr(dev_mod, "ensure_device",
                        lambda: ["b4ebadca", "XPL0220104002477"])
    dev_mod._write_last_device("XPL0220104002477")
    assert resolve_serial("") == "XPL0220104002477"


def test_resolve_serial_stale_last_used_falls_back_to_error(monkeypatch):
    """历史那台已拔掉 -> 不能瞎猜，报错列出在线设备。"""
    monkeypatch.setattr(dev_mod, "ensure_device",
                        lambda: ["b4ebadca", "XPL0220104002477"])
    dev_mod._write_last_device("OFFLINE-DEVICE")
    with pytest.raises(DeviceError):
        resolve_serial("")


def test_resolve_serial_explicit_offline_gives_hint(monkeypatch):
    """显式指定但不在线，且**有多台在线** -> 报错要列出在线设备。

    （只有一台在线时改成「就用它」并警告 —— 常见场景：档位表是旧设备标定的。）
    """
    monkeypatch.setattr(dev_mod, "ensure_device",
                        lambda: ["b4ebadca", "OTHER-DEVICE"])
    with pytest.raises(DeviceError) as e:
        resolve_serial("XPL0220104002477")
    msg = str(e.value)
    assert "XPL0220104002477" in msg
    assert "b4ebadca" in msg, "要告诉用户现在哪台是在线的"


def test_resolve_serial_offline_falls_back_to_only_online(monkeypatch):
    """指定的设备不在线，但只有一台在线 -> 就用它（并警告）。"""
    monkeypatch.setattr(dev_mod, "ensure_device", lambda: ["b4ebadca"])
    assert resolve_serial("XPL0220104002477") == "b4ebadca"


def test_resolve_serial_by_model_name(monkeypatch):
    """可以用型号代替难记的序列号：--serial TAS-AN00。"""
    monkeypatch.setattr(dev_mod, "ensure_device",
                        lambda: ["b4ebadca", "XPL0220104002477"])
    assert resolve_serial("TAS-AN00") == "XPL0220104002477"


def test_resolve_serial_model_name_ignores_separators(monkeypatch):
    """型号写法五花八门：TAS-AN00 / TAS_AN00 / tas an00 都得认。"""
    monkeypatch.setattr(dev_mod, "ensure_device", lambda: ["XPL0220104002477"])
    for spelling in ("TAS-AN00", "TAS_AN00", "tas an00", "TASAN00"):
        assert resolve_serial(spelling) == "XPL0220104002477", spelling


# --------------------------------------------------------------------------- #
# 问题 1：档位数 0 不能静默
# --------------------------------------------------------------------------- #

def test_dump_xml_retries_then_reports_error(monkeypatch):
    """dump 失败要重试；全失败时 last_error() 要有内容，不能静默返回空串。"""
    from gpiao import uidump

    calls = {"n": 0}

    def fake_run(serial, cmd, timeout):
        calls["n"] += 1
        return "Failed to write while dumping service window: Broken pipe"

    monkeypatch.setattr(uidump, "_run", fake_run)
    out = uidump.dump_xml("b4ebadca", retries=3, retry_delay=0)
    assert out == ""
    # 每次尝试 = dump 一次 + cat 一次
    assert calls["n"] == 6, "3 次尝试，每次 dump+cat 各一次"
    assert "Broken pipe" in uidump.last_error()


def test_dump_xml_succeeds_on_retry(monkeypatch):
    """第一次失败、第二次成功 -> 必须拿到 XML。"""
    from gpiao import uidump

    calls = {"n": 0}

    def fake_run(serial, cmd, timeout):
        calls["n"] += 1
        if calls["n"] == 1:
            return "ERROR: could not get idle state."
        return "<hierarchy><node resource-id='cn.damai:id/ll_perform_item'/></hierarchy>"

    monkeypatch.setattr(uidump, "_run", fake_run)
    out = uidump.dump_xml("b4ebadca", retries=3, retry_delay=0)
    assert "<node" in out
    assert calls["n"] == 2


def test_list_tiers_reports_error_instead_of_silent_zero(monkeypatch):
    """识别不到档位时，data 里必须带 error 说明原因。"""
    from gpiao import calibrate

    monkeypatch.setattr(calibrate, "resolve_serial", lambda s: s or "b4ebadca")
    monkeypatch.setattr(calibrate, "dump_xml", lambda serial, **kw: "")
    monkeypatch.setattr(calibrate, "last_error", lambda: "Broken pipe")

    data = calibrate.list_tiers(serial="b4ebadca")
    assert data["tiers"] == []
    assert data.get("error"), "0 档时必须有诊断信息，不能装作没事"
    assert "dump" in data["error"].lower()


def test_list_tiers_not_on_sku_page_says_so(monkeypatch):
    """不在票价页 -> 诊断要指名当前页面。"""
    from gpiao import calibrate

    xml = ("<hierarchy><node resource-id='cn.damai:id/title_tv' "
           "bounds='[0,0][100,100]'/></hierarchy>")

    monkeypatch.setattr(calibrate, "resolve_serial", lambda s: s or "b4ebadca")
    monkeypatch.setattr(calibrate, "dump_xml", lambda serial, **kw: xml)
    monkeypatch.setattr(
        calibrate, "_shell",
        lambda serial, cmd, timeout=20: "mCurrentFocus=Window{... cn.damai/.homepage.MainActivity}")

    data = calibrate.list_tiers(serial="b4ebadca")
    assert data["tiers"] == []
    assert "票价页" in data["error"]


def test_list_tiers_finds_sellable_tiers(monkeypatch):
    """正常情况：识别出档位并标出可售/缺货。"""
    from gpiao import calibrate

    xml = (
        '<hierarchy>'
        '<node resource-id="cn.damai:id/tv_price_name" bounds="[0,680][100,746]">'
        '<node resource-id="cn.damai:id/ll_perform_item" bounds="[74,774][607,942]">'
        '<node resource-id="cn.damai:id/tv_tag" text="缺货登记" bounds="[383,829][565,885]"/></node>'
        '<node resource-id="cn.damai:id/ll_perform_item" bounds="[74,974][1009,1142]"/>'
        '</hierarchy>'
    )
    monkeypatch.setattr(calibrate, "resolve_serial", lambda s: s or "b4ebadca")
    monkeypatch.setattr(calibrate, "dump_xml", lambda serial, **kw: xml)

    data = calibrate.list_tiers(serial="b4ebadca")
    assert len(data["tiers"]) == 2
    assert data["tiers"][0]["sellable"] is False
    assert data["tiers"][1]["sellable"] is True
    assert "error" not in data


def test_screen_size_uses_real_device_not_hardcoded(monkeypatch):
    """分辨率必须问设备要 —— 写死 1264x2780 会让 Mate30 全错。"""
    from gpiao import calibrate

    monkeypatch.setattr(calibrate, "_shell",
                        lambda serial, cmd, timeout=20: "Physical size: 1080x2340")
    assert calibrate._screen_size("XPL0220104002477") == (1080, 2340)
