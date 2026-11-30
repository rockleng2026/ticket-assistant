"""抢票流程结构回归测试。

这些断言锁住今天实战踩出来的关键结构，改坏了要能立刻发现。
"""

from __future__ import annotations

from gpiao.platforms import build_recipe


def _steps(platform):
    return build_recipe(platform, "测试", "关键字").steps


def _actions(steps, phase=None, action=None):
    return [
        s
        for s in steps
        if (phase is None or s.get("phase") == phase)
        and (action is None or s.get("action") == action)
    ]


# --------------------------------------------------------------------------- #
# 大麦：停在票价页面，到点直接点「确定」
# --------------------------------------------------------------------------- #


def test_damai_arms_on_sku_panel():
    """大麦开抢前必须停在票价页面，不能停在详情页。"""
    steps = _steps("damai")
    pre = [s.get("action") for s in steps if s.get("phase") == "pre"]
    # 进票价页面：tap buy_button 之后必须有 wait sku_panel
    idx_tap = pre.index("tap")
    assert "wait" in pre[idx_tap:]
    assert any(s.get("target") == "sku_panel" for s in steps if s.get("phase") == "pre")


def test_damai_fire_targets_sku_confirm():
    """到点时点的是票价页面上的「确定/立即购买」，不是详情页的按钮。

    2026-11-30 实战教训：大麦开抢后的「确定」是 **canvas 绘制**的，
    a11y 树里根本没有这个文本节点 —— 纯文本查找一次都点不到（burst 点 0 次）。
    所以到点必须走「盲点坐标 + 设备端定时」。
    """
    steps = _steps("damai")
    fire = _actions(steps, phase="fire", action="blind_burst")
    assert len(fire) == 1, "fire 阶段应该有一个 blind_burst（零 UI 查询盲点）"
    assert fire[0]["target"] == "sku_confirm"
    assert fire[0]["until"] == "order_ready"
    assert fire[0].get("check_first") is True, "盲点前先确认没跳转，避免点到订单页的「提交订单」"


def test_damai_arms_device_timer_before_fire():
    """开抢前必须把「到点连点」下发到手机端（PC 端点一次要 ~57ms 往返）。"""
    steps = _steps("damai")
    timer = _actions(steps, phase="prep", action="device_timer")
    assert len(timer) == 1, "prep 阶段必须下发一次设备端定时器"
    assert timer[0]["target"] == "sku_confirm"
    # 定时器必须先于 fire 阶段存在
    phases = [s.get("phase") for s in steps]
    assert phases.index("prep") < len(phases) - 1 - phases[::-1].index("fire")


def test_damai_never_taps_continue_retry():
    """「继续尝试」点了会退回详情页 = 丢掉排队位置，绝不能点。

    在 fire 阶段（还在票价页/订单页）必须进 never_tap；
    post 阶段的 submit 是另一回事：那里点「继续尝试」是重试提交。
    """
    steps = _steps("damai")
    fire_bursts = _actions(steps, phase="fire", action="burst")
    assert fire_bursts
    for s in fire_bursts:
        never = set(s.get("never_tap", []))
        for b in s.get("blockers", []):
            if b == "继续尝试":
                assert b in never, "fire 阶段的「继续尝试」必须放进 never_tap"


def test_damai_post_stops_device_timer():
    """post 阶段要先停掉设备端定时器，别让它继续点到订单页上。"""
    steps = _steps("damai")
    acts = [s.get("action") for s in steps if s.get("phase") == "post"]
    assert acts and acts[0] == "stop_device_timer"


def test_damai_submit_has_blocker_and_bounded_retry():
    """「立即提交」必须处理限流弹窗，且重试有界+退避（否则触发验证码）。"""
    steps = _steps("damai")
    submit = [s for s in steps if s.get("target") == "submit_button"]
    assert len(submit) == 1
    s = submit[0]
    assert "继续尝试" in s.get("blockers", [])
    assert s.get("retry", 0) <= 8, "重试次数必须有界，否则会被判定为异常行为"
    assert s.get("backoff", 0) >= 1.0, "重试必须有退避，否则会触发风控验证码"


# --------------------------------------------------------------------------- #
# 美团
# --------------------------------------------------------------------------- #


def test_meituan_burst_uses_text_button():
    """美团的 burst 用详情页购买按钮（文本候选），不能盲点坐标。"""
    steps = _steps("meituan")
    fire = _actions(steps, phase="fire", action="burst")
    assert len(fire) == 1
    assert fire[0]["target"] == "buy_button"
    # 有文本候选时禁止坐标盲点
    assert fire[0].get("refresh_every", 0) > 0, "预售演出开售前要下拉刷新"


def test_meituan_post_has_attendee_and_pay():
    steps = _steps("meituan")
    acts = [s.get("action") for s in steps if s.get("phase") == "post"]
    assert "select_attendees" in acts
    assert "tap" in acts


def test_no_duplicate_steps():
    """同 phase + 同 action + 同 target 的步骤不应该重复（会导致重复点击）。

    dismiss 步骤例外：它们的 rules 不同（一个清通用弹层、一个清开售公告）。
    """
    for platform in ("meituan", "damai"):
        steps = _steps(platform)
        keys = [
            (s.get("phase"), s.get("action"), s.get("target"), s.get("until"))
            for s in steps
            if s.get("action") != "dismiss"
        ]
        dup = {k for k in keys if keys.count(k) > 1}
        assert not dup, f"{platform} 有重复步骤: {dup}"
