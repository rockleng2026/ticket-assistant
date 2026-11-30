"""大麦平台相关测试。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from gpiao.config import CST
from gpiao.platforms import build_recipe
from gpiao.task import Task, apply_params_to_recipe


def test_damai_template_valid():
    r = build_recipe("damai", "测试", "潘玮柏")
    assert r.app.package == "cn.damai"
    assert r.concert.quantity == 1
    # 大麦默认不生成订单
    assert r.submit_order is False
    assert r.auto_pay is False
    # 必须有详情页标志，否则"底部宽按钮"会在别的页面误匹配
    assert "detail_ready" in r.selectors
    # 购买按钮要有坐标兜底（canvas 绘制没有文本）
    buy = r.selectors["buy_button"]["candidates"]
    assert any("bottomWideButton" in c for c in buy)
    assert any("coord" in c for c in buy)


def test_damai_has_no_reservation_check_step():
    """不做「核对信息」这一步。

    2026-11-30 用户手动实战确认：真正预售开抢时，大麦的「去设置」预约
    已经把场次/票价/数量/观演人全部预填好，票价页上直接是选中态。
    核对既读不到（场次日期是 canvas 画的），又要把「去设置」H5 页
    来回拉一遍（~19s），白白吃掉开抢前的窗口。
    """
    r = build_recipe("damai", "测试", "潘玮柏")
    actions = [s.get("action") for s in r.steps]
    assert "check_reservation" not in actions
    # 也不能再等那个永远读不到的场次标记
    waits = [(s.get("action"), s.get("target")) for s in r.steps if s.get("action") == "wait"]
    assert ("wait", "session_marker") not in waits


def test_damai_fire_does_not_select_tier_or_quantity():
    """fire 阶段**不要**选档、也不要选数量。

    真正预售开抢时，大麦的「去设置」预约会把场次/票档/数量全部自动套好
    （票价页上直接是选中态 + 价格 + 张数），脚本只需要点右下角「确定」。
    自己点档位反而会**改掉预约里配好的票档**（弹出「预约修改成功啦」）。
    """
    r = build_recipe("damai", "测试", "潘玮柏")
    fire = [s for s in r.steps if s.get("phase") == "fire"]
    acts = [s.get("action") for s in fire]
    assert "select_tier_grid" not in acts
    assert "select_quantity" not in acts


def test_result_match_syncs_into_selectors():
    """搜索结果要用更精确的匹配串，避免点到搜索框里刚输入的字。

    兜底候选必须带 resource-id：大麦搜索框里也写着关键词，
    只按关键词匹配会命中输入框，点了永远进不了详情页。
    """
    recipe = build_recipe("damai", "测试", "潘玮柏")
    task = Task(
        id="t",
        name="测试",
        target={"keyword": "潘玮柏", "result_match": "MADLOVE:ULTRA", "city": "深圳"},
        params={"tier_priority": ["¥380"], "quantity": 1, "attendees": 1},
    )
    apply_params_to_recipe(recipe, task)
    assert recipe.concert.result_match == "MADLOVE:ULTRA"
    cands = recipe.selectors["result_show"]["candidates"]
    # 城市限定的候选排第一（且兼容 '·' 与 '•' 两种分隔符）
    assert "textMatches" in cands[0]
    assert "深圳" in cands[0]["textMatches"] and "潘玮柏" in cands[0]["textMatches"]
    # 其余候选必须限定在结果列表的 resource-id 上
    for c in cands[1:]:
        assert c.get("resourceId") == "cn.damai:id/tv_project_name", c


def test_damai_task_roundtrip(tmp_path: Path):
    task = Task(
        id="dm",
        name="潘玮柏(大麦)",
        platform="damai",
        schedule=__import__("gpiao.task", fromlist=["Schedule"]).Schedule(
            sale_at=dt.datetime(2026, 11, 27, 13, 22, tzinfo=CST)
        ),
        params={"tier_priority": ["¥380"], "quantity": 1, "attendees": 1},
    )
    from gpiao.task import save_task

    save_task(tmp_path, task)
    raw = json.loads((tmp_path / "tasks" / "dm.json").read_text(encoding="utf-8"))
    assert raw["platform"] == "damai"
    assert raw["schedule"]["sale_at"] == "2026-11-27 13:22:00"
