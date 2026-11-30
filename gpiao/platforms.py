"""平台模板：任务创建时按平台生成配方。

* meituan —— 美团 App（猫眼演出供给），已完整标定
* damai   —— 大麦 App，脚手架（控件需要用 `gpiao record` 标定后才能真正抢）
"""

from __future__ import annotations

from typing import Any, Dict

from .config import CST, Recipe


def _meituan_recipe(task_name: str, keyword: str, city: str = "") -> Dict[str, Any]:
    return {
        "name": task_name,
        "platform": "meituan",
        "app": {
            "package": "com.sankuai.meituan",
            "main_activity": "com.meituan.android.pt.homepage.activity.MainActivity",
        },
        "concert": {
            "name": task_name,
            "search_keyword": keyword,
            "session": None,
            "tier_priority": ["¥680"],
            "quantity": 1,
            "attendees": 1,
        },
        "sale": {
            "at": "2026-01-01 12:00:00",
            "lead_seconds": 0.5,
            "burst_seconds": 8.0,
            "tap_interval_ms": 180,
            "timezone": "+08:00",
        },
        "device": {"connect": None, "serial": None, "auto_prepare": True},
        "stop_before_payment": True,
        "submit_order": False,
        "auto_pay": False,
        "selectors": {
            # 首页金刚区（注意是 content-desc，不是 text）
            "home_show": {"candidates": [{"descContains": "电影演出"}, {"text": "电影演出"}]},
            "tab_concert": {"candidates": [{"text": "演唱会"}, {"textContains": "演唱会"}]},
            "search_box": {
                "candidates": [
                    {"textContains": "搜索明星"},
                    {"descContains": "搜索"},
                    {"textContains": "搜索演出"},
                ]
            },
            # 搜索结果里的演出名（关键字匹配，别写死全名）
            "result_show": {"candidates": [{"textContains": keyword}]},
            # 城市/站点 tab（深圳站）
            "city_tab": {"candidates": [{"text": "深圳站"}, {"text": "深圳"}]},
            # 底部购买按钮：开售前「已 预 约」，开售后变「立即购票」
            "buy_button": {
                "candidates": [
                    {"text": "立即购票"},
                    {"text": "立即购买"},
                    {"text": "去抢票"},
                    {"textNorm": "已预约"},
                    {"textNorm": "预约"},
                    {"textContains": "购票"},
                    {"coord": [0.5585, 0.9414]},
                ],
                "aliases": ["立即购票", "立即购买", "去抢票", "马上抢", "预约", "即将开售"],
            },
            # 购票面板标志
            "ticket_ready": {
                "candidates": [
                    {"text": "选择票档"},
                    {"text": "请选择票档"},
                    {"text": "确认"},
                    {"text": "提交订单"},
                ]
            },
            "session_item": {"candidates": [{"textContains": "19:"}, {"textContains": "19:00"}]},
            # 订单页标志。必须用**只在订单页出现**的文案：
            # 「总计」「需选择」在票档面板里也有，用它们会误判成已到订单页，
            # 导致「确认」还没生效就进入下一步。
            "order_ready": {
                "candidates": [
                    {"text": "实名观演人"},
                    {"text": "取票方式"},
                    {"text": "立即支付"},
                    {"textContains": "支付成功后"},
                ]
            },
            # 支付页标志（立即支付之后）
            "payment_ready": {
                "candidates": [
                    {"textContains": "支付方式"},
                    {"textContains": "月付交易"},
                    {"textContains": "交易剩余时间"},
                    {"text": "美团支付"},
                ]
            },
            "tier": {"candidates": [{"text": "¥680"}, {"text": "￥680"}, {"text": "680"}]},
            # 数量 +/- 是无文本 ImageView，只能按屏幕比例坐标定位
            "qty_plus": {
                "candidates": [
                    {"descContains": "增加"},
                    {"text": "＋"},
                    {"text": "+"},
                    {"coord": [0.9019, 0.8777]},
                ]
            },
            "confirm_button": {"candidates": [{"text": "确认"}, {"text": "提交订单"}]},
            "pay_button": {"candidates": [{"text": "立即支付"}, {"text": "立即付款"}]},
            "pay_confirm": {
                "candidates": [
                    {"textContains": "月付交易"},
                    {"textContains": "确认支付"},
                    {"textContains": "立即支付"},
                    {"bottomButton": True},
                ]
            },
            "logged_out_marker": {
                "candidates": [{"textContains": "去登录"}, {"textContains": "登录后"}]
            },
        },
        "steps": [
            {"action": "wake", "phase": "pre"},
            {"action": "launch", "phase": "pre", "settle": 5.0},
            {
                "action": "dismiss",
                "phase": "pre",
                "rules": [
                    {"back_when": "登录体验完整功能", "timeout": 3, "settle": 1.5},
                    {"back_when": "欢迎登录美团", "timeout": 3, "settle": 1.5},
                    {"text": "允许", "timeout": 3, "settle": 1.0, "optional": True},
                    {"text": "同意", "timeout": 3, "settle": 1.5, "optional": True},
                    {"text": "以后再说", "timeout": 2, "settle": 1.0, "optional": True},
                ],
            },
            {"action": "wait", "phase": "pre", "target": "home_show", "timeout": 25},
            {"action": "tap", "phase": "pre", "target": "home_show", "settle": 6.0},
            {"action": "wait", "phase": "pre", "target": "tab_concert", "timeout": 20},
            {"action": "tap", "phase": "pre", "target": "tab_concert", "settle": 6.0},
            {"action": "wait", "phase": "pre", "target": "search_box", "timeout": 20},
            {"action": "search_submit", "phase": "pre", "text": keyword, "settle": 5.0},
            {"action": "wait", "phase": "pre", "target": "result_show", "timeout": 20},
            {"action": "tap", "phase": "pre", "target": "result_show", "settle": 8.0},
            {
                "action": "tap",
                "phase": "pre",
                "target": "city_tab",
                "settle": 4.0,
                "optional": True,
            },
            # 开票公告 / 票务须知：正文默认截断，先点末尾的「展开」箭头
            {
                "action": "dismiss",
                "phase": "pre",
                "rules": [
                    {
                        "text": "我已阅读并同意",
                        "expand": [90, 130, 60, 180],
                        "timeout": 50,
                        "settle": 2.5,
                        "optional": True,
                    },
                    {"text": "知道了", "timeout": 15, "settle": 2.5, "optional": True},
                ],
            },
            # 详情页滚动位置残留会让底部按钮坐标偏移，必须回顶
            {"action": "scroll_top", "phase": "pre", "times": 12, "settle": 0.35},
            {"action": "wait", "phase": "pre", "target": "buy_button", "timeout": 25},
            {
                "action": "require",
                "phase": "pre",
                "target": "logged_out_marker",
                "expect": "absent",
                "message": "设备未登录美团，请先在 App 内手动登录",
            },
            {"action": "dump", "phase": "pre", "prefix": "armed"},
            # 到点连点
            {
                "action": "burst",
                "phase": "fire",
                "target": "buy_button",
                "until": "ticket_ready",
                "mode": "auto",
                "window": 8.0,
                "interval_ms": 120,
                "check_every_ms": 150,
                # 预售演出开售前没有购买按钮，要下拉刷新才会出现
                "refresh_every": 6,
                "blockers": ["我已阅读并同意", "知道了"],
            },
            # 抢到后（热路径）
            {
                "action": "loop",
                "phase": "post",
                "until": "order_ready",
                "max_rounds": 3,
                "budget": 12,
                "steps": [
                    {
                        "action": "select_tier",
                        "priority": ["¥380", "¥480"],
                        "wait": 0.8,
                        "settle": 0.15,
                        "stable_wait": 0.35,
                        "total_budget": 4.0,
                        "optional": True,
                    },
                    {
                        "action": "select_quantity",
                        "plus_target": "qty_plus",
                        "current": 1,
                        "settle": 0.12,
                        "optional": True,
                    },
                    {
                        "action": "tap",
                        "target": "confirm_button",
                        "until": "order_ready",
                        "until_timeout": 2.5,
                        "retry": 2,
                        "settle": 0.1,
                        "optional": True,
                    },
                ],
            },
            {
                "action": "select_attendees",
                "phase": "post",
                "entry": "需选择",
                "confirm": "确认选择",
                "optional": True,
            },
            {
                "action": "tap",
                "phase": "post",
                "target": "pay_button",
                "until": "payment_ready",
                "until_timeout": 6.0,
                "settle": 0.1,
                "requires_submit": True,
                "optional": True,
            },
            {
                "action": "tap",
                "phase": "post",
                "target": "pay_confirm",
                "settle": 3.0,
                "requires_pay": True,
                "optional": True,
            },
            {
                "action": "stop",
                "phase": "post",
                "message": "已生成订单并进入支付页，请核对金额与观演人信息后手动支付",
            },
        ],
    }


def _damai_recipe(task_name: str, keyword: str, city: str = "") -> Dict[str, Any]:
    """大麦模板。

    大麦的「预约」机制是抢票的关键：
      在详情页点「去设置」，把 **实名观演人 / 场次 / 票档 / 票张数** 全选好，
      开抢后大麦会「在场次票档页面自动勾选预约的票档」——
      也就是说**开抢瞬间只需要点一下底部那个按钮**，选票选人全是大麦自己做的。

    所以大麦的脚本比美团简单得多，也快得多：
      pre  —— 导航到详情页、核对预约信息、回顶、定位购买按钮
      fire —— 连点底部购买按钮（坐标，canvas 绘制没有文本）
      post —— 等订单页，提交订单

    预约信息（观演人/票档/票张数）建议人工在「去设置」里配好，
    因为每次任务的人都不一样，而且那是 H5 页面。
    """
    return {
        "name": task_name,
        "platform": "damai",
        "app": {
            "package": "cn.damai",
            "main_activity": ".homepage.MainActivity",
        },
        "concert": {
            "name": task_name,
            "search_keyword": keyword,
            "tier_priority": ["¥380"],
            "quantity": 1,
            "attendees": 1,
        },
        "sale": {
            "at": "2026-01-01 12:00:00",
            "lead_seconds": 0.5,
            "burst_seconds": 8.0,
            "tap_interval_ms": 120,
            "timezone": "+08:00",
            # 「临战准备」提前量：开抢前 8 秒做最后准备
            "prep_lead_seconds": 8.0,
        },
        "device": {"connect": None, "serial": None, "auto_prepare": True},
        "stop_before_payment": True,
        "submit_order": False,
        "auto_pay": False,
        "selectors": {
            # 首页顶部的搜索框（是 ViewGroup + 内部 TextView）
            "search_entry": {
                "candidates": [
                    {"text": "搜索"},
                    {"textContains": "记录音乐现场"},
                    {"descContains": "搜索"},
                ]
            },
            # 搜索结果里的演出名（可用 result_match 更精确）
            # 同名巡演会有多个城市，搜索结果按「在售优先」排，
            # 目标城市必须排在候选最前，否则会点进别的场次
            "result_show": {
                "candidates": (
                    [{"textContains": f"{city}·{keyword}"}] if city else []
                )
                + [
                    {"textContains": keyword},
                    {"textContains": "巡回演唱会"},
                ]
            },
            # 演出身份：详情页标题形如「深圳·2026-2027周传雄…巡回演唱会-深圳站」
            "show_identity": {
                "candidates": (
                    [
                        {"textContains": f"{city}·{keyword}"},
                        {"textContains": f"{city}·"},
                        {"textContains": f"{city}站"},
                    ]
                    if city
                    else []
                )
            },
            # 详情页标志（用来确认真的进到了演出详情页）
            "detail_ready": {
                "candidates": [
                    {"text": "去设置"},
                    {"text": "添加到日历"},
                    {"textContains": "预售"},
                    {"textContains": "抢票加速"},
                    {"textContains": "实名制"},
                ]
            },
            # 详情页的购买按钮：canvas 绘制，没有 text 也没有 clickable，
            # 只能用「底部最宽的大按钮」或坐标来认。
            "buy_button": {
                "candidates": [
                    {"text": "立即购买"},
                    {"text": "立即抢购"},
                    {"textNorm": "已预约"},
                    {"bottomWideButton": True},
                    {"coord": [0.6313, 0.9399]},
                ],
                "aliases": ["立即购买", "立即抢购", "去预约", "已预约"],
            },
            # 场次确认（同一个演出可能有多个场次，必须核对是不是要的那场）
            "session_marker": {
                "candidates": [
                    {"textContains": "1月16日场次"},
                    {"textContains": "2027-01-16"},
                    {"textContains": "01-16"},
                ]
            },
            # 票档面板标志：必须是**面板独有**的文案，
            # 详情页也会出现「票档」字样，用它判断会误判成已进面板、一次都不点
            "sku_panel": {
                "candidates": [
                    {"text": "选择票档"},
                    {"text": "请选择票档"},
                    {"textContains": "每笔订单限购"},
                    # 大麦票价页面专属
                    {"textContains": "场次时间均为演出当地时间"},
                    {"textContains": "预约想看票档"},
                ]
            },
            # 票价页面上的「确定 / 立即购买」——开售前是画出来的按钮（无文本），
            # 所以开售前不会被误点；开售后才有文本，立刻能点
            "sku_confirm_text": {
                "candidates": [
                    {"text": "确定"},
                    {"text": "立即购买"},
                    {"text": "立即下单"},
                    {"text": "提交订单"},
                ]
            },
            # 购买面板标志（点完「立即购票」会进选票档页）
            "ticket_ready": {
                "candidates": [
                    {"text": "票档"},
                    {"text": "场次"},
                    {"textContains": "每笔订单限购"},
                    {"textContains": "确认购买"},
                ]
            },
            # 订单页标志
            "order_ready": {
                "candidates": [
                    {"text": "确认购买"},
                    {"text": "立即提交"},
                    {"text": "实名观演人"},
                    {"textContains": "支付方式"},
                    {"textContains": "配送方式"},
                ]
            },
            # 选票档页右下角的「确定」（canvas 绘制，没有文本）
            "sku_confirm": {
                # 大麦开抢后的「确定」是 canvas 绘制的，a11y 树里查不到这个文本，
                # 只能靠标定坐标盲点 —— 所以这里显式声明允许坐标兜底
                "blind_ok": True,
                "candidates": [
                    {"text": "确定"},
                    {"bottomRightButton": True},
                    {"coord": [0.7790, 0.9421]},
                ]
            },
            # 订单页的「立即提交」—— 会真正生成订单
            "submit_button": {
                "candidates": [
                    {"text": "立即提交"},
                    {"text": "提交订单"},
                    {"textContains": "提交"},
                ]
            },
            # 选票档页的票档（canvas 绘制，用坐标兜底：第一行第 1/2 个）
            "tier": {"candidates": [{"text": "¥380"}, {"text": "380"}, {"coord": [0.1946, 0.4410]}]},
            "qty_plus": {
                "candidates": [
                    {"qtyPlus": True},
                    {"descContains": "增加"},
                    {"text": "+"},
                    {"coord": [0.8861, 0.8644]},
                ]
            },
            "confirm_button": {"candidates": [{"text": "确定"}, {"text": "提交订单"}]},
            "pay_button": {"candidates": [{"text": "立即提交"}, {"text": "提交订单"}, {"text": "立即支付"}]},
            # 「去设置」里的预约信息（核对用）
            "reservation_entry": {"candidates": [{"text": "去设置"}]},
            "reservation_info": {
                "candidates": [
                    {"textContains": "票张数"},
                    {"textContains": "票档"},
                ]
            },
            "logged_out_marker": {
                "candidates": [{"textContains": "登录"}, {"textContains": "我的-未登录"}]
            },
        },
        "steps": [
            {"action": "wake", "phase": "pre"},
            {"action": "launch", "phase": "pre", "settle": 6.0},
            # 首页搜索：先等首页加载完，否则点「搜索」会点空
            {"action": "wait", "phase": "pre", "target": "search_entry", "timeout": 20},
            {"action": "tap", "phase": "pre", "target": "search_entry", "settle": 2.5},
            {
                "action": "search_submit",
                "phase": "pre",
                "text": keyword,
                "box_hint": "话剧音乐剧都在这哦",
                "fallback_hint": "搜索",
                "settle": 5.0,
            },
            {"action": "wait", "phase": "pre", "target": "result_show", "timeout": 20},
            {"action": "tap", "phase": "pre", "target": "result_show", "settle": 8.0},
            # 售票公告「重要提示」弹窗
            {
                "action": "dismiss",
                "phase": "pre",
                "rules": [
                    {
                        "text": "确认并知晓",
                        "timeout": 8,
                        "settle": 2.0,
                        "optional": True,
                    },
                    {"text": "我知道了", "timeout": 5, "settle": 1.5, "optional": True},
                ],
            },
            # 确认真的进到了详情页（否则「底部宽按钮」会误匹配到别的横幅）
            {"action": "wait", "phase": "pre", "target": "detail_ready", "timeout": 20},
            # 核对场次（多场次的演出必须确认是用户要的那场）
            {
                "action": "require",
                "phase": "pre",
                "target": "show_identity",
                "expect": "present",
                "fatal": True,
                "message": "不是目标场次（城市/站点不符），已中止上膛",
            },
            {"action": "wait", "phase": "pre", "target": "session_marker", "timeout": 8},
            {
                "action": "require",
                "phase": "pre",
                "target": "session_marker",
                "expect": "present",
                "message": "页面上没找到场次标识（canvas 绘制），以「去设置」里的场次为准",
            },
            # 核对大麦的「预约」信息（观演人/票档/票张数）
            {
                "action": "check_reservation",
                "phase": "pre",
                "tier": "¥380",
                "quantity": 2,
                "optional": True,
            },
            # ★ 关键：开抢前就进到「票价页面」并停在这里。
            #   开抢后票档/数量/观演人都由大麦的预约机制自动套用，
            #   到点只需要点「确定」→ 订单页 → 立即提交，
            #   比「详情页 → 再点立即购票 → 进票价页」少一跳、少两次盲选。
            {"action": "tap", "phase": "pre", "target": "buy_button", "settle": 4.0, "optional": True},
            # 确认进的是票价页（详情页也有「票档」字样，不能用它判断）
            {"action": "wait", "phase": "pre", "target": "sku_panel", "timeout": 20},
            {"action": "scroll_top", "phase": "pre", "times": 6, "settle": 0.3},
            {
                "action": "require",
                "phase": "pre",
                "target": "logged_out_marker",
                "expect": "absent",
                "message": "大麦未登录，请先在 App 内登录",
            },
            {"action": "dump", "phase": "pre", "prefix": "armed"},
            # ============ 临战准备（开抢前 8 秒）============
            # 1) 保活：屏幕常亮 + App 在前台（息屏/后台会让 App 冻结网络与定时器，
            #    大麦的「开抢后自动勾选」就靠 App 自己的定时器）
            {"action": "wake", "phase": "prep"},
            # 2) 把「到点连点」下发到**手机端**：手机自己算准开抢时刻自己连点。
            #    实测首次落点 +12ms，而 PC 端点一次要 ~57ms 往返 + ~30ms input 启动。
            #    下发之后 PC 端可以完全退出链路，USB 抖动/进程被杀都不影响这一轮。
            {
                "action": "device_timer",
                "phase": "prep",
                "target": "sku_confirm",
                "taps": 8,
                "interval_ms": 140,
                "method": "input",
            },
            {"action": "dump", "phase": "prep", "prefix": "armed-late"},
            # ============ 到点触发 ============
            # 到点：在票价页面上盲点「确定」（票档、数量、观演人此时已被大麦的
            #   预约机制自动套好，不用再操作）。
            #   这里只做「补刀」：先确认没跳转，避免点到订单页的「提交订单」。
            {
                "action": "blind_burst",
                "phase": "fire",
                "target": "sku_confirm",
                "times": 4,
                "interval_ms": 200,
                "until": "order_ready",
                "check_first": True,
                "check_every": 2,
            },
            # 大麦限流弹窗：「继续尝试」**不能点**（点了退回详情页 = 丢掉排队位置）
            {
                "action": "burst",
                "phase": "fire",
                "target": "sku_confirm",
                "until": "order_ready",
                "mode": "auto",
                "window": 3.0,
                "interval_ms": 150,
                "check_every_ms": 150,
                "blockers": ["我已阅读并同意", "知道了"],
                "never_tap": ["继续尝试"],
                "optional": True,
            },
            # 先停掉设备端还在跑的定时器，别让它继续点到订单页上
            {"action": "stop_device_timer", "phase": "post"},
            # 大麦的订单页也要逐个勾选实名观演人（CheckBox 节点，带 checked 属性）
            {
                "action": "select_attendees",
                "phase": "post",
                "entry": "实名观演人",
                "confirm": "确认选择",
                "optional": True,
            },
            # 「立即提交」会真正生成订单 —— 提交前必须核对价格
            {
                "action": "tap",
                "phase": "post",
                "target": "submit_button",
                "verify_price": "¥380",
                "settle": 1.5,
                "requires_submit": True,
                # 大麦限流时弹「抢票人数太多啦，继续尝试别放弃」，
                # 必须点「继续尝试」再提交，否则订单不会生成。
                # 但**必须有界 + 退避**：无脑连打会被判定异常行为、触发验证码拦截。
                "blockers": ["继续尝试"],
                "retry": 5,
                "backoff": 2.0,
                "optional": True,
            },
            {"action": "stop", "phase": "post", "message": "已生成订单，请手动完成支付"},
        ],
    }


PLATFORMS = {
    "meituan": _meituan_recipe,
    "damai": _damai_recipe,
}


def build_recipe(platform: str, task_name: str, keyword: str, city: str = "") -> Recipe:
    fn = PLATFORMS.get(platform)
    if fn is None:
        raise ValueError(f"暂不支持的平台: {platform}（可用: {', '.join(PLATFORMS)}）")
    return Recipe.from_dict(fn(task_name, keyword, city))
