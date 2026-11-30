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


def test_damai_arms_on_detail_page_not_sku_panel():
    """大麦开抢前必须停在**详情页**，不能停在票价页。

    2026-11-30 用户手动实战确认：大麦在开售瞬间会把票价页**自动弹回详情页**。
    停在票价页 = 被弹走（坐标失效）+ 库存快照过期。
    正确链路：详情页 →「立即购票」→ 票价页 →「确定」→ 下单页 →「立即提交」。
    """
    steps = _steps("damai")
    pre = [s for s in steps if s.get("phase") == "pre"]
    # pre 阶段不许有点进票价页的动作
    assert not any(
        s.get("action") == "tap" and s.get("target") == "buy_button" for s in pre
    ), "pre 阶段不能点「立即购票」进票价页"
    assert not any(s.get("target") == "sku_panel" for s in pre), "pre 阶段不该等票价页"
    # 但必须确认详情页上购买按钮就位
    assert any(s.get("action") == "wait" and s.get("target") == "buy_button" for s in pre)


def test_damai_fire_follows_real_chain():
    """fire 阶段必须按真实链路推进：等票价页 → 点确定 → 等下单页。"""
    steps = _steps("damai")
    fire = [s for s in steps if s.get("phase") == "fire"]
    targets = [(s.get("action"), s.get("target")) for s in fire]
    assert ("wait", "sku_panel") in targets, "fire 阶段要先等票价页出来"
    assert ("blind_burst", "sku_confirm") in targets, "要点右下角「确定」"
    assert ("wait", "order_ready") in targets, "还要等下单页出来"
    # 顺序不能乱
    order = [t for t in targets if t[0] in ("wait", "blind_burst")]
    assert order.index(("wait", "sku_panel")) < order.index(("blind_burst", "sku_confirm"))
    assert order.index(("blind_burst", "sku_confirm")) < order.index(("wait", "order_ready"))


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
    # 定时点的是**详情页右下角的「立即购票」**（大麦开售瞬间会把票价页弹回详情页）
    assert timer[0]["target"] == "buy_button"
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
    # 不做下拉刷新：开售瞬间页面自己会从「已预约」切到「立即购买」，
    # 刷新只会打断状态、浪费时间（用户确认是无效动作）
    assert fire[0].get("refresh_every", 0) == 0, "不要下拉刷新"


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


# --------------------------------------------------------------------------- #
# 2026-11-30 黎明实战回归：这些坑都是真金白银换来的
# --------------------------------------------------------------------------- #


def test_damai_identity_check_must_target_title_node():
    """城市校验必须限定在「演出标题」节点上。

    详情页顶部有「巡演场次」城市 tab（文字就是「深圳站」），
    不限定 resource-id 的话校验会匹配到那个 tab 而假阳性通过 ——
    实测因此停在「澳门站」上白等了一轮。
    """
    recipe = build_recipe("damai", "测试", "黎明ROBBABA", "深圳")
    for c in recipe.selectors["show_identity"]["candidates"]:
        assert c.get("resourceId"), f"城市校验候选必须限定 resource-id: {c}"


def test_damai_result_candidates_never_match_search_box():
    """搜索结果候选不能只按关键词匹配（会命中搜索框里的输入框）。"""
    recipe = build_recipe("damai", "测试", "黎明ROBBABA", "深圳")
    cands = recipe.selectors["result_show"]["candidates"]
    for c in cands[1:]:
        assert c.get("resourceId") == "cn.damai:id/tv_project_name", c


def test_damai_switches_tour_city_before_check():
    """详情页默认停在巡演列表第一个站次，必须主动切到目标城市。"""
    steps = _steps("damai")
    acts = [s.get("action") for s in steps if s.get("phase") == "pre"]
    assert "tap_city" in acts
    # 切城市必须在身份校验之前
    idx_city = acts.index("tap_city")
    assert "require" in acts[idx_city:]


def test_damai_device_timer_clicks_only_once():
    """设备端定时器只能点 1 刀。

    第 2 刀会落在票价页的票档上 —— 既会改掉「去设置」里的预约，
    又会弹出「预约修改成功啦」挡住票档页，后面选档和「确定」全点不动。
    """
    timer = _actions(_steps("damai"), phase="prep", action="device_timer")
    assert len(timer) == 1
    assert timer[0]["taps"] == 1, "多点会误改预约并弹窗挡住票档页"


def test_damai_fire_clears_popup_before_selecting_tier():
    """进票价页后要先清掉「预约修改成功啦」这类弹窗再选档。"""
    steps = _steps("damai")
    fire = [s for s in steps if s.get("phase") == "fire"]
    actions = [s.get("action") for s in fire]
    assert "dismiss" in actions
    assert actions.index("dismiss") < actions.index("select_tier_grid")


def test_damai_does_not_verify_reservation():
    """不做「核对信息」这一步：预约已由大麦自动套好，核对纯属浪费时间。"""
    steps = _steps("damai")
    assert not any(s.get("action") == "check_reservation" for s in steps)


def test_fatal_step_aborts_the_whole_run():
    """致命步骤失败必须中止整个流程。

    只是 break 的话，上膛失败后流程照样会跑到「等开售 → 触发」，
    在错误的位置上打出一个毫无意义的订单。
    """
    from gpiao.flow import FlowError, run_steps

    class _Recipe:
        submit_order = False
        auto_pay = False
        concert = None
        steps = []

    class _Ctx:
        recipe = _Recipe()
        trace = []
        results = []
        device = None

        def target(self, name):
            raise RuntimeError("boom")

    steps = [{"action": "wait", "target": "__nope__", "timeout": 0.1, "fatal": True}]
    try:
        run_steps(_Ctx(), steps, phase="pre")
    except FlowError:
        return
    except Exception:  # noqa: BLE001
        pass
    raise AssertionError("致命步骤失败时必须抛 FlowError 中止流程")
