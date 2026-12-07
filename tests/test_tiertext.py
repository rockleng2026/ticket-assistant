"""票档名/价格识别（视觉）的回归测试。

2026-12-07 用户反馈：`gpiao tiers` 输出的档位和页面对不上。
根因：**大麦的票档名是 canvas 画的，XML 里读不到** —— 实测 XML 里
      "看台" 出现 0 次、"元" 出现 0 次，只有 tag 能读到。
      所以脚本只给坐标，用户没法把 #0 对到「看台380元」。

解法：用 cv2 从截图里识别（纯本地，不依赖 OCR 引擎）。
      · 「元」= 宽扁块（相对数字宽明显更宽）
      · 售价 = 紧邻「元」左边的**等宽**数字组
      · 数字用**尺度不变**特征（投影 + 梯度方向直方图）做余弦匹配
"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from gpiao import tiertext  # noqa: E402


def _make_img(rows, w=1080):
    """造一张假截图：每行放一串「数字+元」的深色块。

    rows: [(x, y, "330")] —— 会在 x 处画 3 个宽 20 高 31 的数字块，
          紧接着一个宽 38 高 24 的「元」块。
    """
    h = max(y + 60 for _, y, _ in rows) + 20
    img = np.full((h, w, 3), 245, np.uint8)
    for x, y, digits in rows:
        for i, ch in enumerate(digits):
            _draw_digit(img, x + i * 24, y, ch)
        _draw_yuan(img, x + len(digits) * 24, y)
    return img


def _draw_digit(img, x, y, ch):
    """画一个粗略的「数字」：用 0-9 各自的简易笔画。

    ★ 「1」画得**窄**（真实字体里 1 只有 8 的 60% 宽），
      这样才能测出「宽度筛选会不会把 1 漏掉」。
    ★ 「1」必须**连通**（一根竖线），不然连通域会把它切成两块。
    """
    h = 31
    w = 12 if ch == "1" else 20
    if ch == "1":
        cv2.rectangle(img, (x + 4, y + 3), (x + 8, y + h - 4), (40, 40, 40), -1)
        return
    cv2.rectangle(img, (x + 1, y + 3), (x + w - 2, y + h - 4), (40, 40, 40), -1)
    if ch in "068":
        cv2.rectangle(img, (x + 5, y + 7), (x + w - 6, y + h - 8), (245, 245, 245), -1)
    if ch == "7":
        cv2.rectangle(img, (x + 4, y + 3), (x + w - 4, y + h - 4), (245, 245, 245), -1)
    if ch in "3579":
        cv2.rectangle(img, (x + 4, y + 12), (x + w - 4, y + h - 8), (245, 245, 245), -1)


def _draw_yuan(img, x, y):
    """画「元」：宽扁（38x24）。"""
    cv2.rectangle(img, (x, y + 4), (x + 38, y + 9), (40, 40, 40), -1)
    cv2.rectangle(img, (x + 6, y + 14), (x + 32, y + 19), (40, 40, 40), -1)
    cv2.rectangle(img, (x + 15, y + 9), (x + 21, y + 28), (40, 40, 40), -1)
    cv2.rectangle(img, (x + 22, y + 17), (x + 30, y + 26), (40, 40, 40), -1)


def test_find_price_segments_locates_yuan_and_digits():
    img = _make_img([(100, 100, "380")])
    crop = img[90:180, 60:400]
    seg = tiertext.find_price_segments(crop)
    assert seg is not None
    assert len(seg) == 3, "应该切出 3 个数字块"


def test_find_price_segments_handles_four_digits():
    """4 位数（1380）里的「1」比「8」窄很多，不能被宽度筛掉。"""
    img = _make_img([(100, 100, "1380")])
    crop = img[90:180, 60:460]
    seg = tiertext.find_price_segments(crop)
    assert seg is not None
    assert len(seg) == 4, f"应该切出 4 个数字块，实际 {len(seg) if seg else 0}"


def test_first_text_line_keeps_whole_crop():
    """first_text_line 不裁剪像素（行过滤交给 find_price_segments）。"""
    img = _make_img([(100, 100, "380")])
    crop = img[90:180, 60:400]
    assert tiertext.first_text_line(crop).shape == crop.shape


def test_read_tier_prices_returns_none_without_template():
    """没有模板库 -> 一律返回 None（不瞎猜）。"""
    img = _make_img([(100, 100, "380")])
    tiers = [{"x1": 60, "y1": 90, "x2": 400, "y2": 180}]
    got = tiertext.read_tier_prices(img, tiers, tpl={})
    assert got == [None]


def test_match_digits_rejects_ambiguous():
    """两个模板几乎一样 -> 认不出（返回 None），不给出可能错的答案。"""
    f = np.ones(tiertext.FEAT_DIM, np.float32)
    tpl = {"3": f.copy(), "8": f.copy() + 0.001}
    assert tiertext.match_digits([f], tpl) is None


def test_match_digits_accepts_clear_match():
    f = np.zeros(tiertext.FEAT_DIM, np.float32)
    f[:16] = 1.0
    other = np.zeros(tiertext.FEAT_DIM, np.float32)
    other[16:32] = 1.0
    tpl = {"3": f, "8": other}
    assert tiertext.match_digits([f], tpl) == "3"


def test_feature_is_scale_invariant():
    """特征必须对缩放不敏感（换机型 = 换分辨率）。"""
    img = _make_img([(100, 100, "380")])
    patch = img[100:131, 100:120].copy()
    big = cv2.resize(patch, (40, 62), interpolation=cv2.INTER_CUBIC)
    small = cv2.resize(patch, (10, 15), interpolation=cv2.INTER_AREA)
    a = tiertext._normalize(patch)
    b = tiertext._normalize(big)
    c = tiertext._normalize(small)
    assert tiertext._similarity(a, b) > 0.95
    assert tiertext._similarity(a, c) > 0.90


def test_templates_roundtrip(tmp_path, monkeypatch):
    """模板库能存能读（**按机型分文件**）。"""
    f = np.arange(tiertext.FEAT_DIM, dtype=np.float32)
    p = tmp_path / "digits.npz"
    monkeypatch.setattr(tiertext, "digit_templates_path", lambda model="": str(p))
    tiertext.save_digit_templates({"3": f})
    back = tiertext.load_digit_templates()
    assert "3" in back
    assert np.allclose(back["3"], f)


def test_templates_are_per_model(tmp_path, monkeypatch):
    """不同机型用不同模板文件（字体渲染不一样，混用会认错价格）。"""
    p = tmp_path / "digits.npz"
    monkeypatch.setattr(tiertext, "digit_templates_path",
                        lambda model="": str(p.with_name(f"digits_{model}.npz")))
    assert tiertext.digit_templates_path("TAS-AN00") != tiertext.digit_templates_path("RMX5090")
    f = np.ones(tiertext.FEAT_DIM, np.float32)
    tiertext.save_digit_templates({"8": f}, "RMX5090")
    assert "8" in tiertext.load_digit_templates("RMX5090")
    assert "8" not in tiertext.load_digit_templates("TAS-AN00")


def test_content_crop_excludes_right_side_tag():
    """票档名在卡片左半，右半是「可预约」之类的 tag —— 别把它裁进来。"""
    img = _make_img([(100, 100, "380")])
    tiers = [{"x1": 60, "y1": 90, "x2": 400, "y2": 180}]
    crop = tiertext.content_crop(img[:, :, 0], tiers[0])
    assert crop is not None
    # 裁剪宽度 = 卡片宽 * 0.62
    assert crop.shape[1] == int(340 * 0.62)
