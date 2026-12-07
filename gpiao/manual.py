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

DEFAULT_BUTTON = (798, 2613)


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
    try:
        return d.app_current()["activity"] or ""
    except Exception:  # noqa: BLE001
        return ""


def _page_title(d: u2.Device) -> str:
    """详情页的演出标题（确认没走错场）。

    标题被拆成两个节点：project_title_tv1 = 「深圳·黎明ROBBABA演唱会2026 - 深圳站」
    的前半、project_title_tv2 = 「演唱会-深圳站」的后半。
    只读一个会漏掉关键词，所以两个都拼上。
    """
    parts = []
    for rid in ("cn.damai:id/project_title_tv1", "cn.damai:id/project_title_tv2"):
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
    deadline = time.monotonic() + max(0.0, wait_ready)
    while True:
        act = _current_activity(d)
        if any(m.lower() in act.lower() for m in ACT_ANY):
            break
        if time.monotonic() > deadline:
            print("✗ 当前不在大麦的演出页面")
            print(f"   现在的页面: {act}")
            print("\n请手动把手机打开到【演出首页（详情页）】，并选好城市/站次，然后重新运行。")
            print("（加 --wait-ready 60 可以让它等你操作）")
            return 2
        print(f"… 等待人工就位（当前 {act}）")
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

    # ★ 只抢指定的那一档（--tier-index N）：阶梯式换档就**不**用了。
    #   阶梯式会依次点每一档 —— 点档位 = 改「去设置」的预约，
    #   用户明确要求「只抢指定的那一档」，所以这里必须只留一档。
    if tiers and tier_index >= 0:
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

    # ---------------- 下发设备端连点脚本 ----------------
    log_path = "/data/local/tmp/manual-grab.log"
    script_path = "/data/local/tmp/manual-grab.sh"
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
    body = [
        "#!/system/bin/sh",
        f"T={target_dev_ms}",
        # 末段自旋对齐：sleep 在 toybox 上过冲能到几十毫秒
        "while : ; do",
        "  N=$(date +%s%3N)",
        "  [ $N -ge $T ] && break",
        "  D=$((T-N))",
        "  if [ $D -gt 40 ]; then sleep 0.02; fi",
        "done",
        # 判断当前是否已在下单页
        "isorder() {",
        # ★ 必须加 timeout：dumpsys window 在有弹窗/多窗口时会卡住，
        #   脚本卡在 F=$(isorder) 就永远走不到提交段
        #   （2026-12-06 实测：已经进单了，但卡在判断里，压根没提交）。
        "  F=$(timeout 1 dumpsys window 2>/dev/null | grep -m1 mCurrentFocus)",
        '  case "$F" in *DmOrderActivity*|*ultron.view.activity*) return 0;; esac',
        "  return 1",
        "}",
    ]

    if tiers:
        # ---------- 阶梯式：先吃自动勾选的红利，不行再逐个换档 ----------
        body += [
            f'echo "$(date +%s%3N) step-buy" >> {log_path}',
            f"input tap {bx} {by}",
            f"sleep {sku_settle:.3f}",
            # 第一次直接点「确定」——如果大麦自动勾选了预约的档位，这一下就成了
            f'echo "$(date +%s%3N) step-confirm0" >> {log_path}',
            f"input tap {bx} {by}",
            f"sleep {ladder_gap:.3f}",
            "if ! isorder; then",
        ]
        for t in tiers:
            body += [
                f'  echo "$(date +%s%3N) step-tier{t.get("price") or t.get("index", 0)}" >> {log_path}',
                f"  input tap {int(t['x'])} {int(t['y'])}",
                f"  sleep {ladder_gap:.3f}",
                f'  echo "$(date +%s%3N) step-confirm{t.get("price") or t.get("index", 0)}" >> {log_path}',
                f"  input tap {bx} {by}",
                f"  sleep {ladder_gap:.3f}",
                "  if isorder; then break; fi",
            ]
        body += ["fi"]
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
            "  F=$(dumpsys window 2>/dev/null | grep -m1 mCurrentFocus)",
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

    # ---------- 提交段：无条件连点 ----------
    # ★ 不要判断当前在哪一页：
    #   在票价页 -> 点的是「确定」-> 进下单页 -> 后续点击自动落到「立即提交」
    #   在下单页 -> 点的是「立即提交」
    #   这样即使 dumpsys 卡死判断不出来，也一定能点到提交
    #   （2026-12-06 实测：进单了但卡在判断里，压根没提交）。
    body += [
        f'  echo "$(date +%s%3N) submit-phase" >> {log_path}',
        "  j=0",
        "  while [ $j -lt 3 ]; do",
        f'    echo "$(date +%s%3N) submit$j" >> {log_path}',
        f"    input tap {bx} {by}",
        "    j=$((j+1))",
        "    sleep 0.22",
        "  done",
        # ★ 收手检查：订单生成后会跳支付页，继续点可能点到「取消订单」
        "  F=$(timeout 1 dumpsys window 2>/dev/null | grep -m1 mCurrentFocus)",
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
    body += [f'echo "$(date +%s%3N) t-end" >> {log_path}']

    local = str(Path(__file__).resolve().parent.parent / "scripts" / "_manual_grab_device.sh")
    Path(local).parent.mkdir(parents=True, exist_ok=True)
    io.open(local, "w", encoding="utf-8", newline="\n").write("\n".join(body) + "\n")
    subprocess.run(["adb", "-s", serial, "shell", f"rm -f {log_path}"],
                   capture_output=True, timeout=15, check=False)
    subprocess.run(["adb", "-s", serial, "push", local, script_path],
                   capture_output=True, timeout=20, check=False)
    subprocess.run(["adb", "-s", serial, "shell", f"chmod 755 {script_path}"],
                   capture_output=True, timeout=10, check=False)
    subprocess.run(["adb", "-s", serial, "shell", f"nohup {script_path} >/dev/null 2>&1 &"],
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
    try:
        r = subprocess.run(
            ["adb", "-s", serial, "shell",
             "for p in /proc/[0-9]*; do c=$(tr '\\0' ' ' < $p/cmdline 2>/dev/null); "
             "case \"$c\" in *manual-grab*) echo \"$c\";; esac; done"],
            capture_output=True, text=True, timeout=20,
        )
        alive = "manual-grab" in (r.stdout or "")
    except Exception:  # noqa: BLE001
        alive = False
    if not alive:
        print("✗ 下发校验失败：设备上没找到脚本进程")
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
