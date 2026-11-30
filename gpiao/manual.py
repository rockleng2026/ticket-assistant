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
import subprocess
import time
from pathlib import Path
from typing import Optional, Tuple

import uiautomator2 as u2

from .device import Device

ACT_DETAIL = ("projectdetail", "ProjectDetail")   # 演出详情页
ACT_SKU = ("NcovSkuActivity", "sku")               # 票价页
ACT_ORDER = ("OrderActivity", "newtradeorder")     # 下单页

DEFAULT_BUTTON = (798, 2613)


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


def run_manual_grab(
    at: str,
    serial: str = "b4ebadca",
    show: str = "",
    submit: bool = False,
    button: Tuple[int, int] = DEFAULT_BUTTON,
    sku_settle: float = 0.60,
    order_settle: float = 0.70,
    wait_ready: float = 0.0,
    dry_run: bool = False,
) -> int:
    d = u2.connect(serial)
    bx, by = button

    # ---------------- 就位检查 ----------------
    deadline = time.monotonic() + max(0.0, wait_ready)
    while True:
        act = _current_activity(d)
        if any(m.lower() in act.lower() for m in ACT_DETAIL):
            break
        if time.monotonic() > deadline:
            print("✗ 当前不在演出详情页")
            print(f"   现在的页面: {act}")
            print("\n请手动把手机打开到【演出首页（详情页）】，并选好城市/站次，然后重新运行。")
            print("（加 --wait-ready 60 可以让它等你操作）")
            return 2
        print(f"… 等待人工就位（当前 {act}）")
        time.sleep(2.0)

    title = _page_title(d)
    print(f"✓ 已就位：{title or '(标题读不到)'}")
    if show and show not in title:
        print(f"⚠ 标题里没有「{show}」，确认一下是不是这场演出！")

    # ---------------- 时钟换算 ----------------
    dev = Device.connect(serial=serial)
    skew = dev.clock_skew_ms()
    target = dt.datetime.strptime(at, "%Y-%m-%d %H:%M:%S").timestamp()
    target_dev_ms = int(target * 1000 + skew)
    print(f"\n开抢时刻 {at}   设备时钟偏差 {skew:+.0f} ms")
    plan = f"立即购票 -> {sku_settle:.2f}s -> 确定 -> {order_settle:.2f}s -> "
    plan += "立即提交" if submit else "（不点提交）"
    print(f"右下角坐标 ({bx},{by})   连点计划: {plan}")
    if dry_run:
        print("\n(dry-run：不下发脚本)")
        return 0

    # ---------------- 下发设备端连点脚本 ----------------
    log_path = "/data/local/tmp/manual-grab.log"
    script_path = "/data/local/tmp/manual-grab.sh"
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
        f'echo "$(date +%s%3N) t0-buy" >> {log_path}',
        f"input tap {bx} {by}",
        f"sleep {sku_settle:.3f}",
        f'echo "$(date +%s%3N) t1-confirm" >> {log_path}',
        f"input tap {bx} {by}",
    ]
    if submit:
        body += [
            f"sleep {order_settle:.3f}",
            f'echo "$(date +%s%3N) t2-submit" >> {log_path}',
            f"input tap {bx} {by}",
        ]
    body.append(f'echo "$(date +%s%3N) t-end" >> {log_path}')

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
    print(f"\n连点脚本已下发（目标 {target_dev_ms}）")

    # ---------------- 等它跑完并报告 ----------------
    time.sleep(max(0.0, target - time.time()) + 3.0)
    out = subprocess.run(["adb", "-s", serial, "shell", f"cat {log_path}"],
                         capture_output=True, text=True, timeout=15).stdout
    marks = {}
    for line in out.splitlines():
        p = line.split()
        if p and p[0].isdigit():
            marks[p[1]] = int(p[0])

    labels = {"t0-buy": "点「立即购票」", "t1-confirm": "点「确定」",
              "t2-submit": "点「立即提交」", "t-end": "脚本结束"}
    print("\n===== 时序（已换算到电脑时钟）=====")
    print(f"开抢时刻        {int(target * 1000)}")
    for k in ("t0-buy", "t1-confirm", "t2-submit", "t-end"):
        if k in marks:
            pc = int(marks[k] - skew)
            print(f"{labels[k]:16s} {pc}  偏差 {pc - int(target * 1000):+d} ms")
    print(f"结束页面        {_current_activity(d)}")
    if not submit:
        print("\n（没点「立即提交」—— 订单未生成，脚本按要求停在提交前）")
    return 0
