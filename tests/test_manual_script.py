"""1.0 `manual` 设备端脚本生成的回归测试。

2026-12-07 王赫野南京站两台设备都失败，根因两个：

**① 档位模式是「固定流水线」，不是状态机**
    老逻辑：点立即购票 -> 睡 0.6s -> 点确定 -> 点档位 -> 点确定 -> 提交。
    每步只点 1~2 次。开抢瞬间「详情页->票价页」实测要 500~2500ms，
    0.6s 时票价页还没渲染完 -> 点空 -> 后面全点空 -> 停在票价页
    （实测日志：T+700ms 点确定、T+939ms 点档位、T+1149ms 再点确定、
      T+1453ms 提交段连点 3 次、T+3984ms 就 t-end，全部点空）。

**② 进程检查自匹配**
    扫 `/proc/*/cmdline` 找 `*manual-grab*`，但**检查命令自己的 cmdline
    里就含 "manual-grab"** -> 永远匹配到自己 -> 检查永远是「通过」。
    RMX5090 上脚本压根没起来，PC 端却报「已下发并校验通过」，白等 24 分钟。
"""

from __future__ import annotations

import re

import pytest

from gpiao import manual

TIERS = [
    {"x": 83, "y": 1095, "price": "330", "index": 0},
    {"x": 83, "y": 1269, "price": "380", "index": 1},
    {"x": 83, "y": 1443, "price": "580", "index": 2},
    {"x": 83, "y": 1617, "price": "680", "index": 3},
]


def _gen(tiers=None, **kw):
    params = dict(
        tiers=tiers, bx=540, by=2209, target_dev_ms=1796731199279,
        log_path="/data/local/tmp/manual-grab.log", taps=20,
        tap_interval=0.05, sku_settle=0.60, ladder_gap=0.16,
        submit=True, refresh_before_confirm=True,
    )
    params.update(kw)
    return "\n".join(manual.build_device_script(**params))

def test_heartbeat_written_before_waiting():
    """脚本一启动就要写心跳 —— 用来区分「没起来」和「起来了但没触发」。"""
    s = _gen(TIERS)
    assert s.index("script-armed") < s.index("while : ; do")


def test_tier_mode_is_state_machine_not_pipeline():
    """档位模式必须是**循环**（按当前页面决策），不是一条固定流水线。"""
    s = _gen(TIERS)
    assert re.search(r"while \[ \$R -lt \d+ \]", s), "缺少轮次循环"
    assert "NcovSkuActivity" in s
    assert "DmOrderActivity" in s
    assert "rebuy" in s, "详情页要能重新点「立即购票」"


def test_tier_mode_tries_confirm_before_tier():
    """★ 指定单档时**不能**先点「确定」。

    大麦「去设置」里预约的是哪个档，「确定」就会用那个档 ——
    而用户要的是 --tier-index 指定的那一档。
    2026-12-07 22:30 实测：Mate30 进了 ¥880（预约的档）而不是指定的第 3 档。
    """
    s = _gen([TIERS[3]])          # 单档
    assert "confirm-auto" not in s, "单档模式不该先吃自动勾选的红利"
    assert "tier-$TX-$TY" in s


def test_ladder_mode_still_tries_auto_confirm():
    """阶梯式（多档降级）保留「先吃自动勾选红利」。"""
    s = _gen(TIERS)                # 多档
    assert "confirm-auto" in s
    assert s.index("confirm-auto") < s.index("tier-$TX-$TY")


def test_tier_mode_has_refresh_fallback():
    """档位模式也要有下拉刷新兜底（开售瞬间可能拿回开售前的数据）。"""
    s = _gen(TIERS)
    assert "refresh" in s
    assert "input swipe" in s


def test_tier_mode_retries_enough():
    """渲染慢也要多试几轮 —— 一轮不够（实测要 500~2500ms）。"""
    s = _gen(TIERS)
    m = re.search(r"while \[ \$R -lt (\d+) \]", s)
    assert m
    assert int(m.group(1)) >= 5, "重试轮数太少"


def test_only_selected_tier_is_used():
    """--tier-index 3 -> 脚本里只应有第 3 档的坐标。"""
    only = [TIERS[3]]
    s = _gen(only)
    assert "83:1617" in s
    for y in ("1095", "1269", "1443"):
        assert f"83:{y}" not in s, f"不该包含其它档位 y={y}"


def test_pure_rapid_mode_has_no_tier_loop():
    """不带 --tiers 时走纯连点，不该有档位循环。"""
    s = _gen(None)
    assert "script-armed" in s
    assert "tier-$TX" not in s


def test_submit_phase_always_present():
    """带 --submit 时必须有提交段。"""
    s = _gen(TIERS, submit=True)
    assert "submit-phase" in s
    assert "submitted-stop" in s


def test_no_submit_stops_before_submitting():
    """★ 不带 --submit 就**不能**点「立即提交」（不生成订单）。

    2026-12-07 修：老代码提交段是**无条件**加上的，`submit` 参数只用来
    打印文案 —— 结果「不带 --submit 也真下单」，跟文档完全不符。
    """
    s = _gen(TIERS, submit=False)
    assert "submit-phase" not in s, "不带 --submit 不该有提交段"
    assert "submitted-stop" not in s
    assert "stop-before-submit" in s
    # 提交段特有的 input tap 次数不该出现（刷新兜底那一次不算）
    assert s.count("submit-retry") == 0


def test_script_has_no_syntax_error():
    """★ 生成的脚本必须**语法正确**。

    2026-12-07 22:55/23:05/23:11 连着三次卡在 step-buy，
    原因是我编辑时把 case 分支复制了一份 ->
    `syntax error: unexpected ')'` -> **脚本第 40 行就退出了**，
    表现和「dumpsys 卡死」一模一样，白排查了三轮。
    """
    import os
    import shutil
    import subprocess
    import sys
    import tempfile

    if os.name == "nt":
        # Windows 上的 sh 是 WSL 别名，不可靠；
        # 真正的语法保险是**设备端 `sh -n` 自检**（部署前跑，语法错就不下发）
        pytest.skip("Windows 上没有可靠的 POSIX sh，改由设备端 sh -n 自检把关")

    sh = shutil.which("sh") or shutil.which("bash")
    if not sh:
        pytest.skip("没有 sh 可用")
    for tiers in (None, TIERS):
        s = _gen(tiers)
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False,
                                         encoding="utf-8", newline="\n") as f:
            f.write(s)
            path = f.name
        try:
            r = subprocess.run([sh, "-n", path], capture_output=True,
                               timeout=15)
            err = (r.stderr or b"").decode("utf-8", "replace").strip()
            assert r.returncode == 0, f"脚本语法错误: {err}"
        finally:
            os.unlink(path)


def test_case_branches_not_duplicated():
    """case 的模式分支不能重复（重复 -> syntax error）。"""
    s = _gen(TIERS)
    assert s.count("*NcovSkuActivity*|*sku*|*SeatActivity*)") == 1
    # 下单页分支出现在：主 case / isorder / 提交段收手检查
    assert s.count("*DmOrderActivity*|*ultron.view.activity*)") >= 2


def test_isorder_alias_exists():
    """纯连点模式的刷新兜底用 isorder，别名要留着。"""
    s = _gen(None)
    assert "isorder() {" in s
    assert "case \"$(act)\"" in s


def test_act_outputs_page_name_not_return_code():
    """★ act() 必须**输出页面名**，不能只返回码！

    2026-12-07 实测踩过：act() 写成「返回 0/1」，调用处 `F=$(act)`
    拿到的是 "0"/"1" -> case 永远匹配不到 *NcovSkuActivity* ->
    每次都走 rebuy 分支 -> **档位一次都没点过**（日志里全是 rebuy）。
    """
    s = _gen(TIERS)
    # act 里必须有 dumpsys 输出
    # ★ dumpsys activity top 虽然快（0.066s）但返回的是**后台** activity
    #   （实测拿到微信而不是当前页面）—— 不可用！
    assert "dumpsys activity top" not in s, "activity top 不可靠"
    assert "mCurrentFocus" in s, "要用 dumpsys window 的 mCurrentFocus"
    # act 里不能只有 case/return（那说明只返回码）
    act_body = s[s.index("act() {"):s.index("isorder() {")]
    assert "return 0" not in act_body, "act() 不该只返回码，要输出页面名"
    assert "return 1" not in act_body
    # 调用处用 F=$(act) 拿页面名
    assert "F=$(act)" in s


def test_act_is_fast():
    """act() 不能有固定的长 sleep —— 每轮都白等就抢不赢了。

    2026-12-09 实测：旧写法「后台跑 + sleep 0.55」= 每轮 0.55 秒；
    改成「等 done 标志，最多 0.2 秒」= 正常 0.07 秒返回。
    """
    s = _gen(TIERS)
    act_body = s[s.index("act() {"):s.index("isorder() {")]
    assert "sleep 0.55" not in act_body, "固定 0.55 秒太慢"
    assert "sleep 0.5" not in act_body
    assert "gpiao-act.done" in act_body, "应该等 done 标志（轮询式）"


def test_dump_is_background_and_compressed():
    """★ dump 必须**后台**跑 + 用 --compressed。

    2026-12-09 实测：uiautomator dump 要 2~5 秒（开抢窗口才 1~2 秒），
    --compressed 是 2.1 秒（文件 40KB -> 407 字节）。
    后台跑 = 主流程不等它，先用标定坐标点一轮。
    """
    s = _gen(TIERS)
    assert "uiautomator dump --compressed" in s
    assert "gpiao-p.done" in s
    idx = s.index("uiautomator dump --compressed")
    assert "&" in s[idx:idx + 200], "dump 应该后台跑"
    assert "scroll-top" not in s, "不需要 swipe 回顶部了（白花 400ms）"


def test_pure_rapid_mode_uses_act_with_timeout():
    """纯连点模式的页面判断也要走 act()（带 timeout，防 dumpsys 卡死）。"""
    s = _gen(None)
    assert "F=$(act)" in s
    assert "F=$(dumpsys window" not in s, "裸 dumpsys 会卡死（2026-12-06 实测）"


def test_probe_gets_everything_in_one_dump():
    """★ 一次 dump 要同时拿到：档位坐标 / 按钮坐标 / 当前选中价。

    2026-12-09 14:00 欧阳娜娜场实测：预约页 1 列 6 档，购买页变 3 列；
    同一个 btn_buy_view，预约页中心 (737,2619)、购买页中心 (985,2619)
    —— **x 差 248px**，用标定坐标点「确定」就是点空，盲点 20 轮都进不了单。
    所以两者都必须**实时取**，且**一次 dump 取完**（dump 要 1~2 秒，
    分开跑三次就是 3~6 秒，进单直接超时）。
    """
    s = _gen(TIERS)
    assert "uiautomator dump" in s
    assert "tv_price" in s, "要读底部价格来判断有没有选中"
    assert "btn_buy_view" in s, "要实时取主按钮坐标"
    # 一次 probe 输出 5 个值
    assert 'echo "$LX $LY $RBX $RBY $CURP"' in s


def test_selected_check_requires_target_price():
    """★ 只有**知道目标价**时才允许「跳过点档位」。

    档位表里没填价格时（TGTP 为空），大麦默认勾的是**别的档**，
    不能当成「已经选对了」-> 否则会点错档。
    """
    s = _gen(TIERS, target_price="480")
    assert 'TGTP="480"' in s
    assert '[ "$CURP" = "$TGTP" ]' in s
    assert '[ -n "$TGTP" ]' in s, "TGTP 为空时必须禁止跳过点档位"

    s2 = _gen(TIERS)          # 没传 target_price
    assert 'TGTP=""' in s2


def test_already_selected_skips_tier_tap():
    """已选中目标档 -> 只点「确定」，不再点档位（更快、且不改预约）。"""
    s = _gen(TIERS, target_price="480")
    assert "SEL_OK" in s
    assert "if [ $SEL_OK -eq 0 ]; then" in s
    assert "already-selected" in s


def test_button_coord_is_live():
    """主按钮坐标必须实时取（不同页面状态 bounds 不同）。"""
    s = _gen(TIERS)
    assert "RBX" in s and "RBY" in s
    assert "if [ -n \"$RBX\" ] && [ -n \"$RBY\" ]; then BX=$RBX; BY=$RBY; fi" in s
