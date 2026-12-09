"""档位表「机型/设备匹配」校验的回归测试。

2026-12-09 用户要求：「新手机接入进行适配，**不要匹配错了**」。

要防的错：
  * 档位坐标是**按分辨率**的 —— 1080x2340 和 1264x2780 上同一个按钮差几十像素
  * 档位内容是**按场次**的 —— 不同演出档位数量/顺序都不同
  * 用错表 -> 点在空白区 -> 底部显示 ¥0 -> 点了 20 轮都进不了单
"""

from __future__ import annotations

import json

import pytest

from gpiao.tiersfile import (check_match, load_tiers_file, resolve_tiers_file,
                             tiers_file_for_model)


def _write(tmp_path, name, data):
    p = tmp_path / name
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return str(p)


def test_check_match_ok(tmp_path):
    p = _write(tmp_path, "t.json", {"serial": "b4ebadca", "model": "RMX5090",
                                    "tiers": []})
    data = load_tiers_file(p)
    assert check_match(data, "b4ebadca", "RMX5090") is None


def test_check_match_wrong_serial(tmp_path):
    p = _write(tmp_path, "t.json", {"serial": "XPL0220104002477",
                                    "model": "TAS-AN00", "tiers": []})
    data = load_tiers_file(p)
    msg = check_match(data, "b4ebadca", "RMX5090")
    assert msg, "不同设备必须报错"
    assert "XPL0220104002477" in msg and "b4ebadca" in msg


def test_check_match_wrong_model(tmp_path):
    p = _write(tmp_path, "t.json", {"model": "TAS-AN00", "tiers": []})
    data = load_tiers_file(p)
    msg = check_match(data, "b4ebadca", "RMX5090")
    assert msg, "不同机型必须报错"
    assert "TAS-AN00" in msg and "RMX5090" in msg


def test_resolve_explicit_matching(tmp_path):
    p = _write(tmp_path, "t.json", {"serial": "b4ebadca", "model": "RMX5090",
                                    "tiers": []})
    path, problem = resolve_tiers_file(p, "b4ebadca", "RMX5090")
    assert path == p
    assert problem is None


def test_resolve_explicit_mismatch_blocks(tmp_path):
    """用错表 -> 返回空路径 + 错误信息（调用方据此中止）。"""
    p = _write(tmp_path, "t.json", {"serial": "XPL0220104002477",
                                    "model": "TAS-AN00", "tiers": []})
    path, problem = resolve_tiers_file(p, "b4ebadca", "RMX5090")
    assert path == ""
    assert problem and "不能混用" in problem


def test_resolve_explicit_mismatch_force(tmp_path):
    """--force 时强行继续（但仍然警告）。"""
    p = _write(tmp_path, "t.json", {"serial": "XPL0220104002477",
                                    "model": "TAS-AN00", "tiers": []})
    path, problem = resolve_tiers_file(p, "b4ebadca", "RMX5090", force=True)
    assert path == p
    assert problem and "force" in problem


def test_resolve_missing_file():
    path, problem = resolve_tiers_file("不存在的.json", "x", "y")
    assert path == ""
    assert "不存在" in problem


def test_resolve_auto_by_model(tmp_path, monkeypatch):
    """不给 --tiers -> 按当前机型自动找。"""
    import gpiao.tiersfile as tf
    monkeypatch.setattr(tf, "TIERS_DIR", str(tmp_path))
    d = tmp_path / "tiers_RMX5090.json"
    d.write_text(json.dumps({"serial": "b4ebadca", "model": "RMX5090"}),
                 encoding="utf-8")
    path, problem = resolve_tiers_file("", "b4ebadca", "RMX5090")
    assert path.endswith("tiers_RMX5090.json")
    assert problem is None


def test_resolve_auto_not_calibrated(tmp_path, monkeypatch):
    """当前机型没标定过 -> 明确提示去标定。"""
    import gpiao.tiersfile as tf
    monkeypatch.setattr(tf, "TIERS_DIR", str(tmp_path))
    path, problem = resolve_tiers_file("", "b4ebadca", "RMX5090")
    assert path == ""
    assert "标定" in problem
