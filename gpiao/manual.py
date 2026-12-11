"""人工就位 + 到点抢票：只做固定坐标点击，不做任何导航。

这是最省事、最可控的一条路：
  1. 人工把手机打开到**演出首页（详情页）**，选好城市/站次（**不要用搜索** ——
     搜索慢、还会选错场次）
  2. 跑 `gpiao manual --at "2026-12-01 11:00:00" --show 周传雄 --submit`

流程（全在手机端执行，PC 端零查询零往返）：
    T0      点右下角「立即购票」  -> 票价页
    T0+?    点右下角「确定」      -> 下单页
    T0+?    点右下角「立即提交」  -> 生成订单（--submit 才点）

为什么不需要选票档：大麦的「去设置」预约会把场次/票档/数量在开售瞬间
自动套好，票价页上直接就是选中态 —— 脚本只管点右下角即可。
（反过来，自己点档位会**改掉**预约里配好的票档。）

为什么坐标能三页通用（实测标定）：
    详情页「立即购票」  [368,2534][1229,2693]
    票价页「确定」      [ 74,2542][1190,2696]
    下单页「立即提交」  [735,2543][1190,2697]
    -> 统一落在 (798,2613)
"""

from __future__ import annotations

import datetime as dt
import io
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import uiautomator2 as u2

from .device import Device, resolve_serial
from .trigger import compute_target_ms, describe

ACT_DETAIL = ("projectdetail", "ProjectDetail")   # 演出详情页
ACT_SKU = ("NcovSkuActivity", "sku")               # 票价页
# ★ 只认真正的下单页 DmOrderActivity（详情页 activity 含 "newtradeorder"，
#   早先用 *order* 匹配会把详情页误判成下单页 -> 脚本第 1 刀就 break）
ACT_ORDER = ("DmOrderActivity", "ultron.view.activity")
# 连点模式下，这三个页面的右下角都是「主按钮」，从哪个页面开始都能接着点
ACT_ANY = ACT_DETAIL + ACT_SKU + ACT_ORDER
# ★ 只要 activity 属于 cn.damai 包，就说明**人在大麦里**（首页/搜索/我的 等）。
#   2026-12-10 实测踩到：自动拉回前台后落在 cn.damai/.homepage.MainActivity，
#   而 ACT_ANY 里没有首页 -> 还是判「不在大麦」直接退出。
ACT_DAMAI = ("cn.damai",)

DEFAULT_BUTTON = (798, 2613)


def _where_of(act: str) -> str:
    """把 activity 名翻成中文页面名（给提示用）。"""
    low = (act or "").lower()
    if any(m.lower() in low for m in ACT_DETAIL):
        return "详情页"
    if any(m.lower() in low for m in ACT_SKU):
        return "票价页"
    if any(m.lower() in low for m in ACT_ORDER):
        return "下单页"
    if "cn.damai" in low:
        return "首页"
    return "其它页面"


def _nav_to_show(d: u2.Device, show: str) -> bool:
    """用大麦的搜索框自己找到这场演出并打开详情页。

    2026-12-10 实测：用户被微信弹窗带离详情页后，脚本拉回大麦只能到首页，
    首页没有「立即购票」按钮 -> 任务没法设置。
    大麦的搜索历史里常常就有刚看过的演出（实测「李健」「李健深圳演唱会」）
    —— 点它比打字快得多，也不容易打错字。
    """
    try:
        # 1) 如果**不在搜索页**，先点搜索框进搜索页
        if "search" not in (_current_activity(d) or "").lower():
            box = d(resourceId="cn.damai:id/homepage_header_search")
            if box.count == 0:
                box = d(resourceId="cn.damai:id/homepage_header_search_layout")
            if box.count == 0:
                return False
            box[0].click()
            time.sleep(2.5)

        # 2) 先试**历史搜索**（最省事：不用打字）
        for _ in range(2):
            for node in d(text=show):
                try:
                    node.click()
                    time.sleep(3.0)
                    if _on_show_page(d, show):
                        return True
                except Exception:  # noqa: BLE001
                    continue
            break

        # 3) 历史没有 -> 自己打字搜
        et = d(resourceId="cn.damai:id/header_search_v2_input")
        if et.count == 0:
            et = d(resourceId="cn.damai:id/search_edit_text")
        if et.count == 0:
            et = d(className="android.widget.EditText")
        if et.count:
            try:
                et[0].set_text(show)
            except Exception:  # noqa: BLE001
                return False
            time.sleep(1.0)
            d.shell("input keyevent KEYCODE_ENTER")
            time.sleep(3.0)

        # 4) 在结果里找匹配项并点开
        for _ in range(3):
            for node in d(textContains=show):
                try:
                    node.click()
                    time.sleep(3.0)
                    if _on_show_page(d, show):
                        return True
                except Exception:  # noqa: BLE001
                    continue
            d.shell("input keyevent KEYCODE_BACK")
            time.sleep(1.5)
        return False
    except Exception:  # noqa: BLE001
        return False


def _dismiss_popups(d: u2.Device) -> int:
    """关掉大麦的各种弹窗（重要通知 / 实名制观演 / 隐私政策…）。

    ★ 2026-12-11 Mate30 实测：详情页上盖着
      「【宁波站新开观演席位通知】」和「实名制观演」两个弹窗，
      **挡住了「立即购票」按钮** —— 坐标虽然对，点上去只点到弹窗。
      而且弹窗的「确认并知悉」在屏幕中间，跟右下角按钮不重叠，
      所以光点右下角是点不掉的。
    """
    labels = ("确认并知悉", "我知道了", "知道了", "同意并继续", "同意", "继续", "取消")
    n = 0
    for _ in range(6):
        x = d.dump_hierarchy()
        # 只找**弹窗里**的按钮（id 带 dialog / theme_dialog）
        btn = None
        for m in re.finditer(r'<node[^>]*?>', x):
            s = m.group(0)
            t = re.search(r'text="([^"]*)"', s)
            rid = re.search(r'resource-id="([^"]*)"', s)
            if not (t and rid):
                continue
            if "dialog" not in rid.group(1).lower():
                continue
            txt = t.group(1).strip()
            if txt and len(txt) < 20 and 'tip_content' not in rid.group(1):
                btn = (txt, s)
                break
        if not btn:
            break
        # 优先点已知文案
        target = None
        for lab in labels:
            for m in re.finditer(r'<node[^>]*?>', x):
                s = m.group(0)
                t = re.search(r'text="([^"]*)"', s)
                rid = re.search(r'resource-id="([^"]*)"', s)
                b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', s)
                if not (t and rid and b):
                    continue
                if t.group(1).strip() != lab:
                    continue
                if "dialog" not in rid.group(1).lower():
                    continue
                x1, y1, x2, y2 = map(int, b.groups())
                target = ((x1 + x2) // 2, (y1 + y2) // 2)
                break
            if target:
                break
        if not target:
            break
        try:
            d.click(*target)
        except Exception:  # noqa: BLE001
            break
        n += 1
        time.sleep(1.2)
    return n


def _on_show_page(d: u2.Device, show: str) -> bool:
    """现在是不是在演出详情页（activity 对 + 标题里有演出名）。"""
    act = _current_activity(d)
    if not any(m.lower() in act.lower() for m in ACT_ANY):
        return False
    if show:
        title = _page_title(d)
        if title and show not in title:
            return False
    return True


CST = dt.timezone(dt.timedelta(hours=8))


def _parse_at(at: str) -> float:
    """解析开抢时刻，返回 epoch 秒。

    支持：
        "2026-12-02 12:00:00"
        "2026-12-02 12:00"
        "12-02 12:00:00"      # 省略年份 -> 用今年
        "12-02 12:00"         # 如果已经过去 -> 自动顺延到明年/下一场
    统一按**本机时区**（北京时间）解释。
    """
    s = at.strip()
    now = dt.datetime.now(CST)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                "%m-%d %H:%M:%S", "%m-%d %H:%M"):
        try:
            t = dt.datetime.strptime(s, fmt)
        except ValueError:
            continue
        if fmt.startswith("%m"):
            t = t.replace(year=now.year)
            # 已经过去的时刻 -> 顺延到明年（宁可等下一场，也不要打错时间）
            if t.timestamp() < now.timestamp() - 5:
                t = t.replace(year=now.year + 1)
        return t.timestamp()
    raise ValueError(f"无法解析开抢时刻: {at!r}")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _current_activity(d: u2.Device) -> str:
    """当前前台 activity。

    ★ 2026-12-10 实测踩坑：`dumpsys window | grep mCurrentFocus` 会**被浮窗抢走**。
      微信/QQ 的弹窗（com.tencent.mm/.ui.LauncherUI、.ui.ConversationList）
      一盖上来，mCurrentFocus 就变成微信 —— 但大麦的 activity 才是真正在跑的那个。
      结果：用户明明停在张韶涵详情页，脚本却说「不在大麦的演出页面」。

    现在用**多个来源交叉验证**，只要有任一指向大麦就算在大麦：
      1) dumpsys activity activities | grep topResumedActivity  <- 最准（浮窗不算）
      2) dumpsys activity activities | grep mResumedActivity
      3) dumpsys window | grep mFocusedApp
      4) u2 的 app_current()                                    <- 兜底
    """
    for cmd in (
        "dumpsys activity activities | grep -m1 -E 'topResumedActivity|mResumedActivity'",
        "dumpsys window | grep -m1 mFocusedApp",
        "dumpsys window | grep -m1 mCurrentFocus",
    ):
        try:
            r = d.shell(cmd, timeout=10)
            txt = (r.output or "").strip()
        except Exception:  # noqa: BLE001
            continue
        if not txt:
            continue
        if "cn.damai" in txt:
            # 抽 activity 名：ActivityRecord{... u0 cn.damai/xxx.yyy t123}
            name = txt.split("cn.damai/")[-1].split()[0] if "cn.damai/" in txt else txt
            return f"cn.damai/{name}"
    try:
        act = d.app_current()["activity"] or ""
    except Exception:  # noqa: BLE001
        act = ""
    return act


def _page_title(d: u2.Device) -> str:
    """详情页的演出标题（确认没走错场）。

    标题被拆成两个节点：project_title_tv1 = 「深圳·黎明ROBBABA演唱会2026 - 深圳站」
    的前半、project_title_tv2 = 「演唱会-深圳站」的后半。
    只读一个会漏掉关键词，所以两个都拼上。

    ★ 2026-12-11 实测：不同版本大麦的标题 id **不一样**：
      RMX5090（旧版）: project_title_tv1 / project_title_tv2
      Mate30 （新版）: info_v2_title_tv1 / info_v2_title_tv2
    只认旧的 -> Mate30 上永远读到空标题（「(标题读不到)」），
    也就没法校验「是不是这场演出」。这里把两种都试。
    """
    ids = (
        "cn.damai:id/project_title_tv1", "cn.damai:id/project_title_tv2",
        "cn.damai:id/info_v2_title_tv1", "cn.damai:id/info_v2_title_tv2",
    )
    parts = []
    for rid in ids:
        try:
            nodes = d(resourceId=rid)
            for i in range(nodes.count):
                t = (nodes[i].get_text() or "").strip()
                if t and t not in parts:
                    parts.append(t)
        except Exception:  # noqa: BLE001
            continue
    return " ".join(parts)


def _wait_activity(d: u2.Device, marks: Tuple[str, ...], timeout: float) -> Tuple[bool, int]:
    t0 = time.perf_counter()
    while (time.perf_counter() - t0) * 1000 < timeout * 1000:
        act = _current_activity(d)
        if any(m.lower() in act.lower() for m in marks):
            return True, int((time.perf_counter() - t0) * 1000)
        time.sleep(0.02)
    return False, int((time.perf_counter() - t0) * 1000)


def _text_exists(dev, txt: str) -> bool:
    try:
        return dev.u2(textContains=txt).exists
    except Exception:  # noqa: BLE001
        return False


def _tap_text(dev, txt: str) -> None:
    try:
        dev.u2(textContains=txt).click()
    except Exception:  # noqa: BLE001
        pass


def _act_name(dev) -> str:
    """当前 Activity 名。"""
    try:
        return dev.app_current()[1] or ""
    except Exception:  # noqa: BLE001
        return ""


def _device_online(serial: str) -> bool:
    """adb 层面确认设备在线（避免 u2.connect 无限等待）。"""
    try:
        r = subprocess.run(["adb", "devices"], capture_output=True, text=True,
                           timeout=15, errors="ignore")
        for line in (r.stdout or "").splitlines():
            if line.strip().startswith(serial):
                return line.strip().endswith("device")
    except Exception:  # noqa: BLE001
        pass
    return False


def check_deployed(serial: str = "") -> int:
    """检查设备端连点脚本是否就位 + 打印连点日志。

    用途：
      * 部署完、拔线前 —— 确认脚本在跑、目标时刻对
      * 开抢后重新连上电脑 —— 看连了多少刀、走到哪一步
    """
    serial = resolve_serial(serial)

    def _sh(cmd: str) -> str:
        r = subprocess.run(["adb", "-s", serial, "shell", cmd],
                           capture_output=True, text=True, timeout=25, errors="ignore")
        return (r.stdout or "").strip()

    print("=== 设备端脚本 ===")
    head = _sh("head -3 /data/local/tmp/manual-grab.sh")
    print(head or "  (没有脚本)")
    m = re.search(r"^T=(\d+)", head, re.M)
    if m:
        target_dev = int(m.group(1))
        now = int(_sh("date +%s%3N") or 0)
        t = dt.datetime.fromtimestamp(target_dev / 1000, CST)
        print(f"  目标时刻 {t:%Y-%m-%d %H:%M:%S}   距触发 {(target_dev - now)/1000:.0f}s")

    print("\n=== 脚本进程 ===")
    procs = _sh(
        "for p in /proc/[0-9]*; do c=$(tr '\\0' ' ' < $p/cmdline 2>/dev/null); "
        "case \"$c\" in *manual-grab*) echo \"  $c\";; esac; done"
    )
    print(procs or "  (没在跑 —— 已执行完，或被系统清掉了)")

    print("\n=== 连点日志 ===")
    log = _sh("cat /data/local/tmp/manual-grab.log")
    lines = [l for l in log.splitlines() if l.strip()]
    if not lines:
        print("  (还没有连点记录)")
    else:
        for l in lines[:10]:
            print("   ", l)
        if len(lines) > 16:
            print("    ...")
        for l in lines[-10:]:
            print("   ", l)
    return 0


def _resolve_restore_activity(d: u2.Device, act: str) -> str:
    """算出「跑偏时用来精确恢复」的 activity 名。

    ★ 2026-12-11 实测（Mate30）：
        am start -n cn.damai/...ProjectDetailActivity  -> **精确回到这场演出的详情页** ✓
        am start --activity-clear-top ...               -> 只剩大麦首页 ✗
        am start --activity-reorder-to-front 首页        -> 只剩大麦首页 ✗
      大麦的详情页和首页在**同一个 Task** 里，am start 会把它带到前台。

    所以：部署时人在详情页/票价页/下单页 -> 记下它；人在首页 -> 记下也没用
    （首页恢复回去也没有「立即购票」），这时返回空字符串，设备端会退回拉大麦首页。
    """
    if not act:
        return ""
    # act 形如 "cn.damai/.trade.newtradeorder.ui.projectdetail.ui.activity.ProjectDetailActivity"
    if "cn.damai" not in act:
        return ""
    if any(m.lower() in act.lower() for m in ACT_DETAIL + ACT_SKU + ACT_ORDER):
        return act
    return ""


def _count_running_scripts(serial: str) -> int:
    """设备上有几个连点脚本在跑（用于提示「重新部署会替换旧的」）。"""
    try:
        r = subprocess.run(
            ["adb", "-s", serial, "shell",
             "for p in /proc/[0-9]*; do c=$(tr '\\0' ' ' < $p/cmdline 2>/dev/null); "
             "case \"$c\" in */data/local/tmp/manual-grab.sh*) echo x;; esac; done | wc -l"],
            capture_output=True, text=True, timeout=20,
        )
        lines = (r.stdout or "0").strip().splitlines()
        return int(lines[-1].strip()) if lines and lines[-1].strip().isdigit() else 0
    except Exception:  # noqa: BLE001
        return 0


def run_manual_grab(
    at: str,
    serial: str = "",
    show: str = "",
    submit: bool = False,
    button: Optional[Tuple[int, int]] = None,
    sku_settle: float = 0.60,
    order_settle: float = 0.70,
    wait_ready: float = 0.0,
    dry_run: bool = False,
    taps: int = 20,
    tap_interval: float = 0.05,
    tiers: Optional[List[Dict[str, Any]]] = None,
    tier_index: int = -1,
    tier_price: str = "",
    ladder_gap: float = 0.16,
    args_tiers_file: str = "",
    no_wait: bool = False,
    lead: float = 0.05,
    refresh_before_confirm: bool = True,
    retry_on_limit: bool = True,
    retry_window: float = 20.0,
) -> int:
    # u2.connect 在设备离线时会**无限等待**（实测能挂几十分钟），
    # 所以先做一次 adb 在线预检，不在线就快速失败并给出可执行的提示。
    serial = resolve_serial(serial)
    if not _device_online(serial):
        print("✗ 设备不在线，adb devices 看不到它")
        print("   插好数据线 / adb connect <ip>:5555 / adb reconnect")
        return 4

    d = u2.connect(serial)

    # ---------------- 就位检查 ----------------
    # ★ 自动恢复至少给 1 轮机会（即使 wait_ready=0）：
    #   2026-12-11 实测在**搜索页**时直接报「不在大麦」就退出了 ——
    #   而搜索页是可以自动搜出这场演出的，只差一步。
    deadline = time.monotonic() + max(float(wait_ready), 45.0)
    # ★ 2026-12-10 实测踩坑：微信/QQ 的弹窗一盖上来就判「不在大麦」，
    #   用户明明停在张韶涵详情页，脚本却直接退出 -> 任务没设成功。
    #   现在改成：**先自己把大麦拉回前台**再复检（不影响用户的场次状态，
    #   大麦会回到它自己的当前页面），还是不行才报错。
    #
    # ★ 2026-12-11 改成**多轮重试**：
    #   之前只有一轮「拉回大麦 -> BACK -> 搜索」，中间任何一步失败就直接报错。
    #   实测：在**搜索页**时 BACK 会退到首页，再 BACK 就退出大麦了 ——
    #   一轮走不完就放弃，用户明明开着大麦却报「不在大麦」。
    #   现在每轮都重新判断当前页，选**最合适**的动作，循环到 deadline。
    tried_nav = False
    popped = False
    while True:
        act = _current_activity(d)
        low = act.lower()
        in_damai = any(m.lower() in low for m in ACT_DAMAI)
        # 要真的能开抢，还得是**详情页/票价页/下单页**（首页没「立即购票」）
        if any(m.lower() in low for m in ACT_ANY):
            # ★ 弹窗会**挡住「立即购票」按钮**（坐标对，点上去只点到弹窗）。
            #   大麦的弹窗是独立 activity/窗口，不影响 activity 判定，
            #   所以要在就位之后**主动关掉**。
            if not popped:
                popped = True
                try:
                    k = _dismiss_popups(d)
                except Exception:  # noqa: BLE001
                    k = 0
                if k:
                    print(f"✓ 已关掉 {k} 个大麦弹窗（否则会挡住「立即购票」）")
            break
        if time.monotonic() > deadline:
            print(f"   现在的页面: {act}")
            print("\n请手动把手机打开到【演出首页（详情页）】，并选好城市/站次，然后重新运行。")
            print("（加 --wait-ready 60 可以让它等你操作）")
            return 2

        if in_damai:
            # 在大麦里但不是详情页。
            # ★ 搜索页要**用搜索**而不是 BACK（BACK 会退出大麦）：
            #   实测在 SearchActivity 上 BACK -> 首页 -> BACK -> 退出大麦，
            #   越退越远，永远回不到详情页。
            if "search" in low:
                print("… 在大麦的搜索页，直接搜演出名…")
                if show and _nav_to_show(d, show):
                    act = _current_activity(d)
                    if any(m.lower() in act.lower() for m in ACT_ANY):
                        print(f"✓ 已自动打开「{show}」的详情页")
                        break
            else:
                # 先试后退（能回到详情页最好）
                print(f"… 在大麦的{_where_of(act)}，返回上一页找演出详情页…")
                try:
                    d.shell("input keyevent KEYCODE_BACK", timeout=10)
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(2.0)
                act = _current_activity(d)
                if any(m.lower() in act.lower() for m in ACT_ANY):
                    print("✓ 已回到演出详情页")
                    break
            # 还是不行 -> 用搜索框直接找这场演出
            if show and not tried_nav:
                tried_nav = True
                if _nav_to_show(d, show):
                    act = _current_activity(d)
                    if any(m.lower() in act.lower() for m in ACT_ANY):
                        print(f"✓ 已自动打开「{show}」的详情页")
                        break
        else:
            # 完全不在大麦 -> 拉回大麦
            print(f"… 当前不在大麦（{act}），自动把大麦拉回前台…")
            try:
                d.shell("am start -n cn.damai/.homepage.MainActivity", timeout=15)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(2.5)
            act = _current_activity(d)
            if any(m.lower() in act.lower() for m in ACT_ANY):
                print("✓ 已自动拉回大麦")
                break
            # 拉回后是首页 -> 直接用搜索框找
            if show and not tried_nav:
                tried_nav = True
                if _nav_to_show(d, show):
                    act = _current_activity(d)
                    if any(m.lower() in act.lower() for m in ACT_ANY):
                        print(f"✓ 已自动打开「{show}」的详情页")
                        break
        print(f"… 等待就位（当前 {act}）")
        time.sleep(2.0)

    # 主按钮坐标：跟机型有关，自动从页面 XML 读（读不到按分辨率换算）
    if button is None:
        from .button import resolve_button
        from .calibrate import _screen_size
        try:
            w, h = _screen_size(serial)
        except Exception:  # noqa: BLE001
            w = h = 0
        button = resolve_button(serial, "", w, h)
        print(f"主按钮坐标 {button}（自动标定）")
    else:
        print(f"主按钮坐标 {button}（手动指定）")
    bx, by = button

    where = "详情页"
    if any(m.lower() in act.lower() for m in ACT_SKU):
        where = "票价页"
    elif any(m.lower() in act.lower() for m in ACT_ORDER):
        where = "下单页"

    title = _page_title(d)
    print(f"✓ 已就位（{where}）：{title or '(标题读不到)'}")
    if show and where == "详情页" and title and show not in title:
        print(f"⚠ 标题里没有「{show}」，确认一下是不是这场演出！")

    # ---------------- 时钟换算 ----------------
    if tiers is None and args_tiers_file:
        try:
            data = json.loads(io.open(args_tiers_file, encoding="utf-8").read())
            tiers = data.get("tiers") or []
            print(f"档位表: {args_tiers_file} -> "
                  f"{[t['price'] for t in tiers]}")
            if not tiers:
                print("⚠ 档位表是空的 -> 不会自动换档！"
                      "档位缺货时会一直点空（先跑 gpiao calibrate 标定）")
        except Exception as exc:  # noqa: BLE001
            print(f"⚠ 档位表读取失败: {exc}")

    # ★ 只抢指定的那一档（--tier-index N 或 --tier-price P）：阶梯式换档就**不**用了。
    #   阶梯式会依次点每一档 —— 点档位 = 改「去设置」的预约，
    #   用户明确要求「只抢指定的那一档」，所以这里必须只留一档。
    if tiers and tier_price:
        # 按**价格**选档（最稳）：不受序号/排布变化影响
        hit = [t for t in tiers if str(t.get("price") or "") == str(tier_price)]
        if not hit:
            have = [t.get("price") for t in tiers if t.get("price")]
            print(f"✗ 档位表里没有 ¥{tier_price} 这一档")
            print(f"   表里的价格: {have}")
            return 2
        if len(hit) > 1:
            print(f"⚠ ¥{tier_price} 有 {len(hit)} 档，取第一个")
        only = hit[0]
        tier_index = int(only.get("index", 0))
        print(f"只抢 ¥{tier_price}（表内 #{tier_index}）"
              f" @ ({only['x']},{only['y']})")
        tag = str(only.get("tag") or "")
        if "缺货" in tag or "不可售" in tag or "售罄" in tag:
            print(f"⚠ 这一档标着「{tag}」，点了也点不动（会白费几刀）")
        tiers = [only]
    elif tiers and tier_index >= 0:
        if tier_index >= len(tiers):
            print(f"✗ 档位表只有 {len(tiers)} 档，没有第 {tier_index} 档")
            return 2
        only = tiers[tier_index]
        price = only.get("price")
        label = f"¥{price}" if price else f"第{tier_index + 1}档"
        print(f"只抢第 {tier_index} 档（{label}）"
              f" @ ({only['x']},{only['y']})  tag={only.get('tag')!r}")
        tag = str(only.get("tag") or "")
        if "缺货" in tag or "不可售" in tag or "售罄" in tag:
            print(f"⚠ 这一档标着「{tag}」，点了也点不动（会白费几刀）")
        tiers = [only]

    dev = Device.connect(serial=serial)
    skew = dev.clock_skew_ms()
    target = _parse_at(at)
    # ★ 提前量：点「立即购票」会**立刻**向服务器发 sku 请求，
    #   服务器响应回来才渲染出票价页。所以要在开售**之前**一点点把请求发出去，
    #   让它正好在开售瞬间到达 —— 页面一出来就是可售态，
    #   而不是拿到「还没开售」的旧数据（页面显示缺货/无票，还得再刷一次）。
    #   公式与 2.0（grab2）共用 trigger.py，保证两个引擎行为一致。
    target_dev_ms = compute_target_ms(target, skew, lead)
    print(f"\n开抢时刻 {at}   {describe(target, skew, lead)}")
    if tiers:
        def _tag(t):
            p = t.get("price") or ""
            return f"档位¥{p}" if p else f"第{t.get('index', 0)+1}档"

        if len(tiers) == 1:
            plan = (f"只点指定档位 {_tag(tiers[0])} -> 确定 -> 提交"
                    f"（不换档）")
        else:
            plan = (f"阶梯式：立即购票 -> 确定 -> "
                    f"{' -> '.join(_tag(t) + ' -> 确定' for t in tiers)}"
                    f"（每步用 dumpsys 判页面）")
    else:
        plan = (f"连点右下角 {taps} 次（间隔 {tap_interval:.2f}s）"
                f" -> 立即购票/确定/立即提交")
    plan += "；到下单页后收手（不提交）" if not submit else "；一路点到提交成功"
    print(f"右下角坐标 ({bx},{by})   连点计划: {plan}")
    if dry_run:
        print("\n(dry-run：不下发脚本)")
        return 0

    # ★ 提醒：设备上已经有脚本在跑的话，这次部署会**替换**它
    #   （2026-12-09 16:00 实测：重新部署把旧脚本杀了 -> 旧的那场直接没触发）
    n = _count_running_scripts(serial)
    if n:
        print(f"⚠ 设备上已有 {n} 个连点脚本在跑 —— 本次部署会**替换**它们"
              f"（旧的那场将不会触发）")

    # ---------------- 下发设备端连点脚本 ----------------
    log_path = "/data/local/tmp/manual-grab.log"
    script_path = "/data/local/tmp/manual-grab.sh"
    # ★ 记下**部署时所在的 activity** —— 设备端脚本在开抢前发现手机
    #   不在大麦时，用它精确恢复回这场演出的详情页
    #   （2026-12-11 实测：am start -n <ProjectDetailActivity> 能精确回到详情页，
    #     而 am start 首页 只能回到首页，首页没有「立即购票」按钮）。
    restore_activity = _resolve_restore_activity(d, _current_activity(d))
    if restore_activity:
        print(f"✓ 记住当前页（跑偏时自动回到这里）：{restore_activity}")
    body = build_device_script(
        tiers=tiers, bx=bx, by=by, target_dev_ms=target_dev_ms,
        log_path=log_path, taps=taps, tap_interval=tap_interval,
        sku_settle=sku_settle, ladder_gap=ladder_gap, submit=submit,
        refresh_before_confirm=refresh_before_confirm,
        target_price=_target_price_of(tiers),
        restore_activity=restore_activity,
    )

    local = str(Path(__file__).resolve().parent.parent / "scripts" / "_manual_grab_device.sh")

    Path(local).parent.mkdir(parents=True, exist_ok=True)
    io.open(local, "w", encoding="utf-8", newline="\n").write("\n".join(body) + "\n")
    # ★ 先杀掉**旧脚本进程**再下发。
    #   重复部署（改了时间/档位后重跑）时旧进程还在跑，
    #   两个脚本同时点 -> 日志交错、t-end 出现多次（2026-12-07 实测）。
    #   ⚠ 2026-12-09 16:00 实测踩过：16:00 部署完，16:03 又部署一次
    #     -> 旧的被杀 -> **16:00 那场直接没触发**（进程都没等到触发点）。
    #     所以这里要把「杀掉了几个旧进程」告诉用户，别以为是 bug。
    try:
        r = subprocess.run(
            ["adb", "-s", serial, "shell",
             "for p in /proc/[0-9]*; do c=$(tr '\\0' ' ' < $p/cmdline 2>/dev/null); "
             "case \"$c\" in */data/local/tmp/manual-grab.sh*) echo x;; esac; done | wc -l"],
            capture_output=True, text=True, timeout=20,
        )
        old = (r.stdout or "0").strip().splitlines()
        old = old[-1].strip() if old else "0"
    except Exception:  # noqa: BLE001
        old = "?"
    subprocess.run(["adb", "-s", serial, "shell", "pkill -f manual-grab.sh"],
                   capture_output=True, timeout=15, check=False)
    time.sleep(0.5)
    if old not in ("0", "?", ""):
        print(f"⚠ 已停掉 {old} 个旧的连点脚本（重新部署会替换它们）")
    subprocess.run(["adb", "-s", serial, "shell", f"rm -f {log_path}"],
                   capture_output=True, timeout=15, check=False)
    subprocess.run(["adb", "-s", serial, "push", local, script_path],
                   capture_output=True, timeout=20, check=False)
    subprocess.run(["adb", "-s", serial, "shell", f"chmod 755 {script_path}"],
                   capture_output=True, timeout=10, check=False)

    # ★★ 下发前**语法自检**：`sh -n` 只解析不执行。
    #   2026-12-07 22:55/23:05/23:11 连着三次卡在 step-buy，
    #   原因是我编辑代码时把 case 分支复制了一份 ->
    #   `syntax error: unexpected ')'` -> **脚本第 40 行就退出了**，
    #   一直误以为是 dumpsys 卡死（改了三次 act()）。
    #   这个自检能在下发前就抓到任何语法错误。
    try:
        r = subprocess.run(
            ["adb", "-s", serial, "shell", f"sh -n {script_path}"],
            capture_output=True, text=True, timeout=15,
        )
        err = ((r.stdout or "") + (r.stderr or "")).strip()
    except Exception:  # noqa: BLE001
        err = ""
    if err:
        print("✗ 设备端脚本**语法错误**，已中止（不部署，免得白等）")
        print(f"   {err}")
        print(f"   本地文件: {local}")
        return 3

    # ★★★ 启动方式：**必须用 setsid + 关闭 stdin**（2026-12-11 实测踩坑）：
    #   老写法 `nohup {script} >/dev/null 2>&1 &` 的进程**起来就死**（0 次心跳）。
    #   原因：`adb shell` 的父 shell 退出时，adbd 会把它启动的后台子进程一起收掉
    #   —— nohup 只挡 SIGHUP，挡不住 adbd 的进程组清理。
    #   实测四种写法（心跳 5 秒一次，拔线后看还剩几行）：
    #     nohup x.sh &                         -> 0 行  ❌ 立刻死
    #     nohup setsid x.sh < /dev/null &      -> 0 行  ❌ 立刻死
    #     setsid nohup x.sh < /dev/null &      -> 1 行  ⚠️ 勉强
    #     setsid x.sh < /dev/null >/dev/null 2>&1 &  -> 5 行  ✓ 活着
    #   setsid 新建 session，进程组独立，adbd 收不掉它；</dev/null 是关键
    #   （否则 stdin 指向已关闭的管道，脚本读 stdin 会收到 SIGPIPE）。
    subprocess.run(
        ["adb", "-s", serial, "shell",
         f"setsid {script_path} </dev/null >/dev/null 2>&1 &"],
        capture_output=True, timeout=10, check=False)

    # ★ 下发后必须**读回验证**：目标时刻、坐标、连点次数
    #   （2026-12-02 手算 epoch 差 18 小时，10:00 那一刻什么都没点）
    got = ""
    try:
        r = subprocess.run(["adb", "-s", serial, "shell", f"head -3 {script_path}"],
                           capture_output=True, text=True, timeout=15)
        got = (r.stdout or "")
    except Exception:  # noqa: BLE001
        pass
    m = re.search(r"^T=(\d+)", got, re.M)
    if not m or int(m.group(1)) != target_dev_ms:
        print("✗ 下发校验失败：设备上的目标时刻不对")
        print(f"   期望 {target_dev_ms}  设备上 {m.group(1) if m else '读不到'}")
        return 3

    # 进程是否真的起来了（Android 的 ps -A 不带命令行，得扫 /proc）
    #
    # ★ 2026-12-07 修：老写法是扫 `/proc/*/cmdline` 找 `*manual-grab*`，
    #   但**这条检查命令自己的 cmdline 里就含 "manual-grab"** ->
    #   永远匹配到自己 -> 检查**永远是「通过」**。
    #   结果 2026-12-07 RMX5090 上脚本压根没起来，PC 端却报
    #   「已下发并校验通过」，白等了 24 分钟。
    #   现在改成：只认**精确的脚本路径**，并排除掉自己这条命令。
    try:
        r = subprocess.run(
            ["adb", "-s", serial, "shell",
             "for p in /proc/[0-9]*; do c=$(tr '\\0' ' ' < $p/cmdline 2>/dev/null); "
             f'case "$c" in *{script_path}*) echo "$c";; esac; done'],
            capture_output=True, text=True, timeout=20,
        )
        alive = script_path in (r.stdout or "")
    except Exception:  # noqa: BLE001
        alive = False
    if not alive:
        print("✗ 下发校验失败：设备上没找到脚本进程")
        print(f"   期望进程 cmdline 里含: {script_path}")
        print("   手机可能息屏/锁屏、或 adb 连接不稳 —— 重新插线后再试")
        return 3

    # ★ 心跳校验：脚本一启动就会写 "script-armed" 这一行。
    #   没有它就说明脚本**根本没起来**（哪怕进程检查过了）。
    try:
        r = subprocess.run(
            ["adb", "-s", serial, "shell", f"cat {log_path}"],
            capture_output=True, text=True, timeout=15,
        )
        has_heartbeat = "script-armed" in (r.stdout or "")
    except Exception:  # noqa: BLE001
        has_heartbeat = False
    if not has_heartbeat:
        print("✗ 下发校验失败：脚本没写心跳（script-armed）—— 脚本没真正跑起来")
        print(f"   日志内容: {(r.stdout or '').strip()[:200] or '(空)'}")
        return 3
    if f"input tap {bx} {by}" not in got and bx:  # 坐标不在前 3 行就算了，另行校验
        pass
    print(f"\n连点脚本已下发并校验通过（设备端目标 {target_dev_ms}，"
          f"距触发 {(target_dev_ms - dev.device_epoch_ms())/1000:.1f}s）")
    print("★ 现在可以把数据线拔了、手机单独放着 —— 脚本在设备端自己计时自己点，")
    print("  开抢时**不需要**电脑。唯一要求：别重启手机、别让手机息屏（已开 stayon）。")
    print("  开抢后想看结果：重新连上电脑执行  gpiao manual --check")

    # ---------------- 触发后的「限流重试」----------------
    # 大麦限流时会弹「抢票人数太多啦」，点掉后**退回详情页**。
    # 这时候如果就此收手，就等于放弃了这一次排队 —— 必须**原地再点一次**
    # 「立即购票」重新发 sku 请求、重新排队。
    if retry_on_limit and not no_wait:
        # ★ 必须**等到触发时刻之后**再开始盯！
        #   否则开抢前就会不停点「立即购票」，把页面状态搞乱、
        #   还可能提前把自己打出限流。
        wait_to = target - 0.15
        while time.time() < wait_to:
            time.sleep(0.1)
        print(f"\n(限流重试已开，{time.strftime('%H:%M:%S')} 起盯)")
        end = time.time() + float(retry_window)
        last_act = ""
        while time.time() < end:
            time.sleep(0.22)
            try:
                cur = _act_name(dev)
            except Exception:  # noqa: BLE001
                continue

            # 1) 弹窗挡路 -> 点掉它（「抢票人数太多啦 / 继续尝试」）
            for txt in ("抢票人数", "继续尝试", "人数太多"):
                try:
                    if _text_exists(dev, txt):
                        print(f"  [{time.strftime('%H:%M:%S')}] 限流弹窗 -> 点掉")
                        _tap_text(dev, txt)
                        time.sleep(0.4)
                        break
                except Exception:  # noqa: BLE001
                    pass

            if cur == last_act:
                continue
            last_act = cur
            if "projectdetail" in cur.lower():
                # 2) 回到详情页 -> 重新点「立即购票」，再排一次队
                print(f"  [{time.strftime('%H:%M:%S')}] 回到详情页，重新点「立即购票」")
                try:
                    dev.tap(bx, by)
                except Exception:  # noqa: BLE001
                    pass
            elif "order" in cur.lower():
                print(f"  [{time.strftime('%H:%M:%S')}] 到达下单页")
                break

    # ---------------- 等它跑完并报告 ----------------
    if no_wait:
        # 部署完立刻返回：开抢时不需要电脑陪着
        print("(--no-wait：已部署，不等待触发。开抢时手机自己点；"
              "开抢后连回电脑执行 gpiao manual --check 看结果)")
        return 0
    time.sleep(max(0.0, target - time.time()) + 3.0)
    out = subprocess.run(["adb", "-s", serial, "shell", f"cat {log_path}"],
                         capture_output=True, text=True, timeout=15).stdout
    marks = {}
    for line in out.splitlines():
        p = line.split()
        if p and p[0].isdigit():
            marks[p[1]] = int(p[0])

    print("\n===== 时序（已换算到电脑时钟）=====")
    print(f"开抢时刻        {int(target * 1000)}")
    base = int(target * 1000)
    for key in sorted(marks, key=lambda k: marks[k]):
        pc = int(marks[key] - skew)
        if key.startswith("tap") and key[3:].isdigit():
            n = int(key[3:])
            name = {0: "第1刀 立即购票/确定", 1: "第2刀 确定/提交"}.get(
                n, f"第{n+1}刀")
        elif key == "reached-order":
            name = "★ 到达下单页"
        elif key == "t-end":
            name = "脚本结束"
        else:
            name = key
        print(f"{name:18s} {pc}  偏差 {pc - base:+d} ms")
    print(f"结束页面        {_current_activity(d)}")
    if not submit:
        print("\n（没点「立即提交」—— 订单未生成，脚本按要求停在提交前）")
    return 0


# --------------------------------------------------------------------------- #
# 设备端脚本生成
# --------------------------------------------------------------------------- #

# ★ 核心：三个页面的主按钮在**同一个位置**（右下角），所以
#   从 T0 开始对这一个坐标**一路连点**就行：
#     点「立即购票」-> 票价页 -> 点「确定」-> 下单页 -> 点「立即提交」
#   页面一变，按钮就变了，连点自动就打到下一个按钮上。
#
#   为什么要连点而不是等固定时间：票价页/下单页是 H5+canvas 渲染，
#   渲染完成的时刻不确定（实测 0.6s 不够，会点空）。
#   连点保证「渲染好的那一瞬间」一定能点到。
#
#   连点会跨过「立即提交」—— 所以脚本自己盯一下当前 Activity：
#   到了下单页，没开 --submit 就收手（停在提交前）；
#   开了 --submit 就继续点，命中「立即提交」。
def _device_tier_coord_cmd(index: int, axis: str = "x") -> str:
    """生成设备端 shell 命令：取**当前**票价页第 index 个票档卡的实时中心坐标。

    为什么要在设备端实时取：
        标定是**开抢前**做的，开抢后大麦会重排票价页（档位卡片高度、
        顺序、标签都可能变）-> 标定的坐标就偏了。
        2026-12-07 23:21 实测：两台都点到 7 轮都没进单，
        就是因为坐标偏了（底部 ¥0、「确定」是灰的）。

    实现（纯 shell，全部用 cut 切分 —— **不用 sed 正则**，多层转义必炸）：
        uiautomator dump -> 文件
        sed -n '/tv_price_name/,$p'  取从「票档」标题开始的全部
            （票档区的卡在标题之后，场次区的在之前 -> 天然排除场次区）
        grep -o 取出每个 ll_perform_item 的 bounds 片段
        sed -n 'N p'  取第 N 个
        cut -d'[' -f2/-f3  + cut -d',' -f1/-f2  切出 x1/y1/x2/y2

    ⚠ uiautomator dump 要 1~2 秒，所以**只在进票价页时做一次**。
    """
    dump = "uiautomator dump /data/local/tmp/gpiao-tiers.xml >/dev/null 2>&1; "
    # 从票档标题之后开始，取第 index+2 个 ll_perform_item 的 bounds 片段
    # （+2 是因为**场次区的第一张卡也落在「票档」标题之后**（xml 顺序里
    #   场次区容器 project_detail_perform_flowlayout 在前，
    #   但它里面的卡和票档区的卡在 xml 里是**交替**的）——
    #   实测设备端取第 1 个得到的是场次卡，所以票档第 1 个要取第 2 个）
    extract = (
        "B=$(sed -n '/tv_price_name/,$p' /data/local/tmp/gpiao-tiers.xml "
        "| grep -o 'll_perform_item[^>]*bounds=\"[^\"]*\"' "
        f"| sed -n '{index + 2}p')"
    )
    # 切出四个数
    # ★ cut 出来还带着 "406]" 这样的尾巴（] 和 "），
    #   直接进 $(( )) 会报 "unexpected ']'"。
    #   用 `tr -dc '0-9'` **只保留数字**，一次清干净。
    cut = (
        "X1=$(echo \"$B\" | cut -d'[' -f2 | cut -d',' -f1 | tr -dc '0-9'); "
        "Y1=$(echo \"$B\" | cut -d'[' -f2 | cut -d',' -f2 | tr -dc '0-9'); "
        "X2=$(echo \"$B\" | cut -d'[' -f3 | cut -d',' -f1 | tr -dc '0-9'); "
        "Y2=$(echo \"$B\" | cut -d'[' -f3 | cut -d',' -f2 | tr -dc '0-9')"
    )
    if axis == "y":
        # ★ 不能写 $(( (Y1+Y2)/2 )) —— adb shell 会把 ')' 当命令结束符
        #   （实测报 "406]: unexpected ']'"）。用中间变量避开。
        calc = "CY=$((Y1+Y2)); echo $((CY/2))"
    else:
        # x 取左边 + 20（点卡片左侧，避开右边的 tag）
        calc = "echo $((X1+20))"
    return dump + extract + "; " + cut + "; " + calc


def _device_tier_coord_cmd_dyn(axis: str = "x") -> str:
    """设备端实时取坐标的命令（**档位序号用设备端变量 $TI**）。

    `$TI` 是当前循环处理的档位序号（0 起，票档区里的序号）。
    好处：阶梯式多档时，每档都能各自实时定位，不用在 PC 端展开多条命令。
    """
    dump = "uiautomator dump /data/local/tmp/gpiao-tiers.xml >/dev/null 2>&1; "
    # 取票档区第 ($TI+2) 个 ll_perform_item 的 bounds
    # （+2：场次区的第一张卡也落在「票档」标题之后，见 _device_tier_coord_cmd）
    extract = (
        "N=$((TI+2)); "
        "B=$(sed -n '/tv_price_name/,$p' /data/local/tmp/gpiao-tiers.xml "
        "| grep -o 'll_perform_item[^>]*bounds=\"[^\"]*\"' "
        "| sed -n \"${N}p\")"
    )
    cut = (
        "X1=$(echo \"$B\" | cut -d'[' -f2 | cut -d',' -f1 | tr -dc '0-9'); "
        "Y1=$(echo \"$B\" | cut -d'[' -f2 | cut -d',' -f2 | tr -dc '0-9'); "
        "X2=$(echo \"$B\" | cut -d'[' -f3 | cut -d',' -f1 | tr -dc '0-9'); "
        "Y2=$(echo \"$B\" | cut -d'[' -f3 | cut -d',' -f2 | tr -dc '0-9')"
    )
    if axis == "y":
        calc = "CY=$((Y1+Y2)); echo $((CY/2))"
    else:
        calc = "echo $((X1+20))"
    return dump + extract + "; " + cut + "; " + calc


def _device_button_coord_cmd(axis: str = "x") -> str:
    """设备端实时取**主按钮**（btn_buy_view）的中心坐标。

    ★ 为什么必须实时取（2026-12-09 14:00 欧阳娜娜场实测）：
        「详情页/票价页/下单页共用右下角」这个说法**只在同一页面状态下成立**。
        实测同一个 resource-id=btn_buy_view：
            预约页（13:50 标定）:  中心 (737, 2619)
            正式票价页（14:00 开抢）: bounds (780,2542)-(1190,2696) -> 中心 (985, 2619)
        **x 差 248px** —— 用标定的坐标点「确定」= 点空 -> 永远进不了单。
        所以按钮坐标也必须**现场 dump 一次**再点。
    """
    dump = "uiautomator dump /data/local/tmp/gpiao-btn.xml >/dev/null 2>&1; "
    extract = (
        "BB=$(grep -o 'resource-id=\"cn.damai:id/btn_buy_view\"[^>]*bounds=\"[^\"]*\"' "
        "/data/local/tmp/gpiao-btn.xml | head -1)"
    )
    cut = (
        "BX1=$(echo \"$BB\" | cut -d'[' -f2 | cut -d',' -f1 | tr -dc '0-9'); "
        "BY1=$(echo \"$BB\" | cut -d'[' -f2 | cut -d',' -f2 | tr -dc '0-9'); "
        "BX2=$(echo \"$BB\" | cut -d'[' -f3 | cut -d',' -f1 | tr -dc '0-9'); "
        "BY2=$(echo \"$BB\" | cut -d'[' -f3 | cut -d',' -f2 | tr -dc '0-9')"
    )
    if axis == "y":
        calc = "BCY=$((BY1+BY2)); echo $((BCY/2))"
    else:
        calc = "BCX=$((BX1+BX2)); echo $((BCX/2))"
    return dump + extract + "; " + cut + "; " + calc


def _device_probe_cmd(target_price: str = "") -> str:
    """设备端**读已 dump 的 xml**，输出 `LX LY RBX RBY CURP`。

    ★ 不自己 dump —— dump 已经在后台跑好了（2~5 秒），
      这里只是**解析**（毫秒级）。dump 是抢票的生死线，
      绝不能在这里再同步跑一次。

    输出的含义：
      LX LY  : 目标票档的实时坐标（票档区第 $TI 档）
      RBX RBY: 主按钮（确定 / 立即提交）的实时中心坐标
      CURP   : 底部当前价格文本（**空 = 没选中任何档**）
    """
    f = "/data/local/tmp/gpiao-p.xml"
    return f"""N=$((TI+2))
B=$(sed -n '/tv_price_name/,$p' {f} | grep -o 'll_perform_item[^>]*bounds="[^"]*"' | sed -n "${{N}}p")
X1=$(echo "$B" | cut -d'[' -f2 | cut -d',' -f1 | tr -dc '0-9')
Y1=$(echo "$B" | cut -d'[' -f2 | cut -d',' -f2 | tr -dc '0-9')
X2=$(echo "$B" | cut -d'[' -f3 | cut -d',' -f1 | tr -dc '0-9')
Y2=$(echo "$B" | cut -d'[' -f3 | cut -d',' -f2 | tr -dc '0-9')
LX=$((X1+20))
SY=$((Y1+Y2)); LY=$((SY/2))
BB=$(grep -o 'resource-id="cn.damai:id/btn_buy_view"[^>]*bounds="[^"]*"' {f} | head -1)
UX1=$(echo "$BB" | cut -d'[' -f2 | cut -d',' -f1 | tr -dc '0-9')
UY1=$(echo "$BB" | cut -d'[' -f2 | cut -d',' -f2 | tr -dc '0-9')
UX2=$(echo "$BB" | cut -d'[' -f3 | cut -d',' -f1 | tr -dc '0-9')
UY2=$(echo "$BB" | cut -d'[' -f3 | cut -d',' -f2 | tr -dc '0-9')
SX=$((UX1+UX2)); RBX=$((SX/2))
SY2=$((UY1+UY2)); RBY=$((SY2/2))
CURP=$(grep -o 'text="[^"]*"[^>]*resource-id="cn.damai:id/tv_price"' {f} | grep -v 'text=""' | head -1 | cut -d'"' -f2)
echo "$LX $LY $RBX $RBY $CURP\""""


def _target_price_of(tiers: Optional[List[Dict[str, Any]]]) -> str:
    """取目标档的价格（字符串），取不到返回空串。

    用途：设备端靠它判断「底部当前显示的价格 == 我要的那档吗」——
    相等说明大麦已经自动勾选对了，不用再点档位（更快、且不改预约）。
    """
    if not tiers:
        return ""
    p = tiers[0].get("price")
    return str(p) if p else ""


def build_device_script(
    tiers: Optional[List[Dict[str, Any]]],
    bx: int,
    by: int,
    target_dev_ms: int,
    log_path: str = "/data/local/tmp/manual-grab.log",
    taps: int = 20,
    tap_interval: float = 0.05,
    sku_settle: float = 0.60,
    ladder_gap: float = 0.16,
    submit: bool = False,
    refresh_before_confirm: bool = True,
    target_price: str = "",
    restore_activity: str = "",
) -> List[str]:
    """生成设备端脚本的行。

    抽出来是为了**能单测**（2026-12-07 王赫野场失败后加的）。

    :param target_price: 目标档的价格（如 "480"）。用于在设备端判断
        「当前底部显示的价格是不是就是我要的那档」——
        已知且相等 -> 说明大麦已经自动勾选对了 -> 不用点档位，直接点确定。
    """
    body = [
        "#!/system/bin/sh",
        f"T={target_dev_ms}",
        # ★ 心跳：脚本**一启动**就写一行。
        #   之前只在真正执行时写日志，导致「脚本没起来」和「脚本起来了但没触发」
        #   分不开（2026-12-07 RMX5090 就是这样白等的）。
        #   有这行，`cat manual-grab.log` 一眼就能看出脚本到底起没起。
        f'echo "$(date +%s%3N) script-armed" >> {log_path}',
        # ★★ 等待触发：**分段心跳**，不要一次长 sleep，也不要全程自旋！
        #   2026-12-09 13:00 实测：RMX5090 脚本**在等待期间就死了**
        #   （日志只有 script-armed，没有 fired；进程也没了）。
        #   原因：老写法每 20ms fork 一次 `date`，等 24 分钟 = **7.2 万次 fork**
        #   -> Android 的进程管理把它杀了（lmkd / cgroup 限制）。
        #   修法：先 `sleep` 到离目标 ~300ms，再自旋对齐（只 fork 十几次）。
        #   精度：sleep 过冲实测几十 ms（12-06 记录），自旋段补回来。
        #
        # ★★★ 2026-12-11 再改：**分段 sleep（每段 <= 30 秒）**。
        #   原因：手机放着不管会进 Doze（深度休眠），此时进程会被
        #   **冻结**（cgroup freezer）—— 表现就是「进程还在但不再推进」。
        #   2026-12-11 RMX5090 实测：armed 后 414 秒都没到点，
        #   而更早的 Mate30（USB 全程连着）是正常触发的。
        #   分段 sleep 每次最多 30 秒就醒一次，Doze 冻结不了它。
        "N=$(date +%s%3N)",
        "D=$((T-N))",
        "while [ $D -gt 400 ]; do",
        "  S=$((D/1000))",
        "  if [ $S -gt 30 ]; then S=30; fi",
        "  [ $S -gt 0 ] && sleep $S",
        "  N=$(date +%s%3N)",
        "  D=$((T-N))",
        "done",
        # 末段自旋对齐：sleep 在 toybox 上过冲能到几十毫秒
        "while : ; do",
        "  N=$(date +%s%3N)",
        "  [ $N -ge $T ] && break",
        "  D=$((T-N))",
        "  if [ $D -gt 40 ]; then sleep 0.02; fi",
        "done",
        # ★ act() 必须**输出页面名**（stdout），不能只返回码！
        #   之前写成「返回 0/1」+ 调用处 `F=$(act)` —— F 拿到的是 "0"/"1"，
        #   case 永远匹配不到 *NcovSkuActivity*，于是每次都走 rebuy 分支
        #   （2026-12-07 实测：日志里全是 rebuy，档位一次都没点过）。
        "act() {",
        # ★★ 速度（2026-12-09 实测，这是抢票的生死线）：
        #   uiautomator dump 要 2~5 秒 —— 开抢窗口才 1~2 秒，等不起。
        #   页面判断只要知道「现在在哪个 Activity」。
        #   ★ 试过 dumpsys activity top（0.066 秒，最快）—— 但它返回的是
        #     **后台** activity（实测拿到微信而不是当前页面），不可用！
        #   用 dumpsys window | grep mCurrentFocus（0.098 秒，可靠）。
        #   旧写法「后台跑 + 固定 sleep 0.55」= 每轮白等 0.55 秒。
        #   现在改成「后台跑 + 等 done 标志（最多 0.3 秒）」：
        #     正常 0.1 秒返回，dumpsys 卡死时 0.3 秒返回。
        #
        # ★★ 2026-12-10 实测再踩一次：mCurrentFocus **会被浮窗抢走**！
        #   微信/QQ 的弹窗（com.tencent.mm/.ui.LauncherUI、.ui.ConversationList）
        #   一盖上来，mCurrentFocus 就变成微信 —— 可大麦其实还在前台跑，
        #   于是脚本判成「不在大麦页面」，就退出了（用户明明停在详情页！）。
        #   修：**三个来源一起查**，只要有任一指向大麦就算大麦；
        #     topResumedActivity 最准（它只认 resumed 的 activity，浮窗不算）。
        "  rm -f /data/local/tmp/gpiao-act.done",
        "  ( { dumpsys activity activities 2>/dev/null | grep -m1 -E 'topResumedActivity|mResumedActivity';"
        "      dumpsys window 2>/dev/null | grep -m1 -E 'mFocusedApp|mCurrentFocus'; } "
        "    > /data/local/tmp/gpiao-act.txt 2>/dev/null; "
        "    touch /data/local/tmp/gpiao-act.done ) &",
        "  i=0",
        "  while [ ! -f /data/local/tmp/gpiao-act.done ] && [ $i -lt 30 ]; do",
        "    sleep 0.01",
        "    i=$((i+1))",
        "  done",
        "  cat /data/local/tmp/gpiao-act.txt 2>/dev/null",
        "}",
        # isorder 只问「是不是下单页」，返回码语义（纯连点模式的刷新兜底用它）
        "isorder() {",
        '  case "$(act)" in *DmOrderActivity*|*ultron.view.activity*) return 0;; esac',
        "  return 1",
        "}",
        # ★★★ 开抢前的**自检 + 自动恢复**（2026-12-11 李健场实测踩到）：
        #   脚本在等待期间（用户把手机放桌上、去干别的），
        #   手机可能已经：
        #     - 回到桌面（华为/小米 launcher）        <- 实测就是这种
        #     - 息屏 / 锁屏
        #     - 停在通知栏（NotificationShade）
        #   这时候 `input tap` 全打在**无关的东西**上 —— 20 次点击全废，
        #   而日志看起来「一切正常」（fired、tap0..tap19 都在）。
        #   2026-12-11 Mate30 实测：开抢时手机在**华为桌面**，
        #   大麦任务栈 visible=false -> 20 次点击全打在桌面图标上。
        #
        # 修：开抢瞬间先做三件事（都很快，不吃开抢窗口）：
        #   ① 唤醒屏幕 + 解锁（KEYCODE_WAKEUP / dismiss-keyguard）
        #   ② 收掉通知栏（cmd statusbar collapse）
        #   ③ 检查当前 activity，**不在大麦就把大麦拉回前台**
        "input keyevent KEYCODE_WAKEUP 2>/dev/null",
        "wm dismiss-keyguard 2>/dev/null",
        "cmd statusbar collapse 2>/dev/null",
        f'echo "$(date +%s%3N) fired" >> {log_path}',
        # ③ 自检 + 拉回大麦
        "PRE=$(act)",
        f'echo "$(date +%s%3N) precheck $PRE" >> {log_path}',
        'case "$PRE" in',
        "  *cn.damai*)",
        "    ;;",
        "  *)",
        # 不在大麦 -> **精确恢复**到部署时的那个 activity。
        #   ★ 用 `am start -n <当前activity>` 而不是 `am start 首页`：
        #     实测（2026-12-11 Mate30）：
        #       am start -n .../ProjectDetailActivity  -> 精确回到**这场演出**的详情页 ✓
        #       am start --activity-clear-top ...       -> 只剩大麦首页 ✗
        #       am start --activity-reorder-to-front 首页 -> 只剩大麦首页 ✗
        #   大麦的详情页在同一个 Task 里，am start 会把它带到前台。
        f'    echo "$(date +%s%3N) restore-damai" >> {log_path}',
        f"    am start -n {restore_activity} 2>/dev/null" if restore_activity
        else "    am start -n cn.damai/.homepage.MainActivity 2>/dev/null",
        "    sleep 0.6",
        # ★ 通知栏（NotificationShade）会盖住整个屏幕 —— 拉回大麦后要再收一次：
        #   拉回前的 collapse 可能因为屏幕还没唤醒而无效。
        "    cmd statusbar collapse 2>/dev/null",
        "    sleep 0.2",
        "    ;;",
        "esac",
    ]

    if tiers:
        # ---------- 档位模式：状态机 + 重试 ----------
        # ★ 2026-12-07 修（Mate30 王赫野场实测失败）：
        #   老逻辑是**固定流水线**：点立即购票 -> 睡 0.6s -> 点确定 ->
        #   点档位 -> 点确定 -> 提交。每步只点 1~2 次。
        #   而开抢瞬间「详情页->票价页」实测要 500~2500ms（大麦服务端拥塞），
        #   0.6s 时票价页还没渲染完 -> 「确定」点空 -> 后面全点空 ->
        #   整条链走完就放弃（实测 T0+3.98s 就 t-end，停在票价页）。
        #
        #   改成**状态机循环**（和 2.0 grab2 一样的思路）：
        #     每轮看当前页面，在哪页就点那页该点的地方，
        #     没进单就继续下一轮，直到进单或轮数用完。
        #   票价页没渲染完 -> 这一轮点空，下一轮还在票价页 -> 继续点，
        #   渲染好的那一刻必然命中。
        #
        #   档位顺序：先吃大麦自动勾选的红利（不点档位直接点确定），
        #   不行再按 --tier-index 指定的档位来。
        # 每档的「序号:标定x:标定y」，循环里按序号实时取坐标
        tier_list = " ".join(
            f"{int(t.get('index', i))}:{int(t['x'])}:{int(t['y'])}"
            for i, t in enumerate(tiers)
        )
        # 每档给多少轮机会（渲染慢 + 抢手都要）。
        # ★ 至少 5 轮 —— 实测「详情页->票价页」要 500~2500ms，
        #   2~3 轮可能全点空（2026-12-07 Mate30 就是 3 轮全空）。
        per_tier = max(5, int(round(20.0 / max(len(tiers), 1))))
        # 只有**阶梯式**（多档）才先吃自动勾选的红利：
        #   指定单档时先点确定 = 用「去设置」里预约的档，不是用户要的那档。
        ladder = len(tiers) > 1
        body += [
            f'echo "$(date +%s%3N) step-buy" >> {log_path}',
            f"input tap {bx} {by}",
            "ORDERED=0",
            "SCROLLED=0",
            "SEL_OK=0",
            "USEDP=0",
            f'TGTP="{target_price}"',
            "for TP in " + tier_list + "; do",
            "  [ $ORDERED -eq 1 ] && break",
            "  TI=${TP%%:*}",
            "  REST=${TP#*:}",
            "  TX=${REST%%:*}",
            "  TY=${REST##*:}",
            "  R=0",
            f"  while [ $R -lt {per_tier} ]; do",
            "    R=$((R+1))",
            "    F=$(act)",
            '    case "$F" in',
            "      *DmOrderActivity*|*ultron.view.activity*)",
            "        ORDERED=1",
            f'        echo "$(date +%s%3N) reached-order" >> {log_path}',
            "        break",
            "        ;;",
            # 在票价页：先点目标档位，再点「确定」
            # ★ 2026-12-07 修：**不要先点「确定」吃自动勾选的红利**。
            #   大麦「去设置」里预约的是哪个档，「确定」就会用那个档 ——
            #   而用户要的是 --tier-index 指定的那一档。
            #   22:30 实测：Mate30 进了 ¥880（预约的档）而不是指定的第 3 档。
            #   （RMX5090 进了正确的 ¥680，只是因为它预约的档恰好不可售。）
            #   只有**阶梯式**（多档降级）才先吃红利 —— 那时第一档本来就该试自动勾选。
        ]
        if ladder:
            body += [
                f'        echo "$(date +%s%3N) confirm-auto r$R" >> {log_path}',
                f"        input tap {bx} {by}",
                "        sleep 0.16",
                "        F=$(act)",
                '        case "$F" in',
                "          *DmOrderActivity*|*ultron.view.activity*)",
                "            ORDERED=1",
                f'            echo "$(date +%s%3N) reached-order r$R" >> {log_path}',
                "            break",
                "            ;;",
                "        esac",
            ]
        body += [
            # ★★ **实时取坐标**（第一次进票价页时启动一次后台 dump）★★
            #   2026-12-07 23:21 实测踩过：标定是**开抢前**做的，
            #   开抢后大麦会重排票价页 -> 标定的坐标全偏 ->
            #   点在空白区 -> 底部 ¥0、「确定」是灰的 -> 点了 7 轮都没进单。
            #
            # ★★ 速度（2026-12-09，用户反馈「太慢，紧俏的票早被抢完」）：
            #   uiautomator dump 要 2~5 秒（开抢窗口才 1~2 秒）。
            #   所以：**后台**跑 dump，主流程不等它 ——
            #     第 1 轮：直接用**标定坐标**点（布局没变就是对的）
            #     后面轮次：dump 出来了就用**实时坐标**（布局变了也能救）
            #   另外**不再 swipe 回顶部** —— dump 给的就是当前滚动位置的坐标，
            #   回顶部纯属白花 400ms + 多等一次渲染。
            "      *NcovSkuActivity*|*sku*|*SeatActivity*)",
            "        if [ $SCROLLED -eq 0 ]; then",
            "          SCROLLED=1",
            # ★ --compressed：实测 4.6s -> 2.1s，文件 40KB -> 407 字节
            "          rm -f /data/local/tmp/gpiao-p.done",
            "          ( uiautomator dump --compressed /data/local/tmp/gpiao-p.xml "
            ">/dev/null 2>&1; touch /data/local/tmp/gpiao-p.done ) &",
            "        fi",
            # dump 好了就用实时坐标（档位 + 按钮 + 当前选中价）
            "        if [ -f /data/local/tmp/gpiao-p.done ] && [ $USEDP -eq 0 ]; then",
            "          USEDP=1",
            # probe 是**多行** shell 代码 —— 必须用 \n 连接成一行，
            # 否则 $( ) 里出现换行会变成语法错误。
            "          P=$(" + _device_probe_cmd().replace("\n", "; ") + ")",
            "          LX=$(echo $P | cut -d' ' -f1)",
            "          LY=$(echo $P | cut -d' ' -f2)",
            "          RBX=$(echo $P | cut -d' ' -f3)",
            "          RBY=$(echo $P | cut -d' ' -f4)",
            "          CURP=$(echo $P | cut -d' ' -f5)",
            f'          echo "$(date +%s%3N) probe $LX,$LY btn=$RBX,$RBY cur=$CURP" >> {log_path}',
            '          if [ -n "$LX" ] && [ -n "$LY" ]; then TX=$LX; TY=$LY; fi',
            '          if [ -n "$RBX" ] && [ -n "$RBY" ]; then BX=$RBX; BY=$RBY; fi',
            # ★★ 判断「有没有选中」：
            #    CURP 非空 = 有档被选中（底部显示了价格）
            #    ★ TGTP 必须非空才允许「跳过点档位」——
            #      否则大麦默认勾的是**别的档**也会被当成选对了 -> 用错档。
            '          if [ -n "$TGTP" ] && [ -n "$CURP" ] && [ "$CURP" = "$TGTP" ]; then',
            "            SEL_OK=1",
            '            echo "$(date +%s%3N) already-selected $CURP" >> {log_path}',
            "          fi",
            "        fi",
            # ★ 决策：已经选中了目标档 -> 只点「确定」；否则先点档位再点确定
            '        if [ $SEL_OK -eq 0 ]; then',
            f'          echo "$(date +%s%3N) tier-$TX-$TY r$R" >> {log_path}',
            f"          input tap $TX $TY",
            "          sleep 0.20",
            "        fi",
            f'        echo "$(date +%s%3N) confirm r$R" >> {log_path}',
            f"        input tap $BX $BY",
            "        ;;",
            # 详情页/其它/**F 为空（dumpsys 没返回）**：
            #   点「立即购票」（被弹回详情页时重新排队）。
            #   ★ F 为空时也**点档位**：三页的右下角是同一个坐标，
            #     盲点右下角不会出错；而档位坐标在非票价页是空白区，无害。
            #     这样即使 dumpsys 拿不到页面名，流程也能往前走。
            "      *)",
            f'        echo "$(date +%s%3N) rebuy r$R" >> {log_path}',
            f"        input tap {bx} {by}",
            "        ;;",
            "    esac",
            "    sleep 0.08",
            "  done",
            "done",
        ]
        if refresh_before_confirm:
            # ★ 档位模式也要有下拉刷新兜底：
            #   开售瞬间大麦的 sku 接口可能还返回**开售前**的数据
            #   （页面是「预约想看场次/票档」形态、**没有选中态**，
            #    「确定」点了没用）。下拉刷新让 App 重新拉库存。
            #   2026-12-07 Mate30 王赫野实测：停在票价页不动，
            #   很可能就是这个原因（拿回的是预约态数据）。
            body += [
                "if [ $ORDERED -eq 0 ]; then",
                f'  echo "$(date +%s%3N) refresh" >> {log_path}',
                # 从下往上滑 = 触发下拉刷新
                f"  input swipe {int(bx)} {int(by * 0.86)} {int(bx)} {int(by * 0.47)} 260",
                "  sleep 0.9",
                f'  echo "$(date +%s%3N) confirm-after-refresh" >> {log_path}',
                f"  input tap {bx} {by}",
                "  sleep 0.35",
                "fi",
            ]
    else:
        # ---------- 纯连点：一个坐标一路点到底 ----------
        # ★ 分段式：按当前 Activity 决定这一刀该点什么。
        #
        #   纯连点的致命缺陷：详情页的「立即购票」和票价页的「确定」
        #   在**同一个坐标**，连点会在两页之间反复横跳，每跳一次
        #   票价页的自动勾选就被重置 -> 「确定」一直无效，
        #   直到某一刀恰好撞上「勾选已完成 + 页面正停在票价页」才进单
        #   （2026-12-04 汪苏泷实测：进单时刻 +2530ms，就是这么撞上的）。
        #
        #   改成看 Activity 决策：
        #     在票价页 -> 点「确定」（密集，勾选一完成立刻命中）
        #     在详情页 -> 点「立即购票」（重新进票价页）
        #     在下单页 -> 跳出，进入提交阶段
        body += [
            "i=0",
            "while [ $i -lt %d ]; do" % int(taps),
            f'  echo "$(date +%s%3N) tap$i" >> {log_path}',
            "  F=$(act)",
            '  case "$F" in',
            "    *DmOrderActivity*|*ultron.view.activity*)",
            "      break",
            "      ;;",
            "    *NcovSkuActivity*|*sku*|*SeatActivity*)",
            f"      input tap {bx} {by}",
            "      ;;",
            "    *)",
            f"      input tap {bx} {by}",
            "      ;;",
            "  esac",
            "  i=$((i+1))",
            f"  sleep {tap_interval:.3f}",
            "done",
        ]
        if refresh_before_confirm:
            # ★ 开售后**刷新一次票价页**。
            #   大麦的 sku 接口在开售瞬间可能还返回开售前的数据
            #   （页面是「预约想看场次/票档」形态、没有选中态），
            #   下拉刷新让 App 重新拉一次库存 —— 这时才是开售后的数据，
            #   大麦也才会自动勾上预约的场次/票档/数量。
            body += [
                "if ! isorder; then",
                f'  echo "$(date +%s%3N) refresh" >> {log_path}',
                # 从下往上滑 = 触发下拉刷新
                "  input swipe 632 2200 632 1100 260",
                "  sleep 0.9",
                f'  echo "$(date +%s%3N) confirm-after-refresh" >> {log_path}',
                f"  input tap {bx} {by}",
                "  sleep 0.35",
                "fi",
            ]

    # ---------- 提交段 ----------
    # ★ 没加 --submit 就**不点「立即提交」**（不生成订单）。
    #   2026-12-07 修：老代码提交段是**无条件**加上的，
    #   `submit` 参数只用来打印文案 —— 结果「不带 --submit 也真下单」，
    #   跟文档里「停在提交前」完全不符（文档和代码不一致 = 会误下单）。
    #
    #   带 --submit 时的逻辑：**不要判断当前在哪一页**：
    #     在票价页 -> 点的是「确定」-> 进下单页 -> 后续点击自动落到「立即提交」
    #     在下单页 -> 点的是「立即提交」
    #     这样即使 dumpsys 卡死判断不出来，也一定能点到提交
    #     （2026-12-06 实测：进单了但卡在判断里，压根没提交）。
    if submit:
        body += [
            f'echo "$(date +%s%3N) submit-phase" >> {log_path}',
            "  j=0",
            "  while [ $j -lt 3 ]; do",
            f'    echo "$(date +%s%3N) submit$j" >> {log_path}',
            f"    input tap {bx} {by}",
            "    j=$((j+1))",
            "    sleep 0.22",
            "  done",
            # ★ 收手检查：订单生成后会跳支付页，继续点可能点到「取消订单」
            #   （用 act() 而不是裸 dumpsys —— 开售瞬间 dumpsys 会卡死）
            '  F="$(act)"',
            '  case "$F" in',
            "    *DmOrderActivity*|*ultron.view.activity*|*PayActivity*|*OrderDetail*)",
            f'      echo "$(date +%s%3N) submitted-stop" >> {log_path}',
            "      ;;",
            "    *)",
            f'      echo "$(date +%s%3N) submit-retry" >> {log_path}',
            "      j=0",
            "      while [ $j -lt 5 ]; do",
            f'        echo "$(date +%s%3N) submit$j" >> {log_path}',
            f"        input tap {bx} {by}",
            "        j=$((j+1))",
            "        sleep 0.25",
            "      done",
            "      ;;",
            "  esac",
        ]
    else:
        body += [
            f'echo "$(date +%s%3N) stop-before-submit" >> {log_path}',
            "  # 没有 --submit -> 停在「立即提交」之前，不生成订单",
        ]
    body += [f'echo "$(date +%s%3N) t-end" >> {log_path}']
    return body
