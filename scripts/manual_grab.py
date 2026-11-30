#!/usr/bin/env python
"""人工就位 + 到点抢票：**只做固定坐标点击**，不做任何导航与校验。

用法（两步）：

  1. 人工把手机打开到**演出首页（详情页）**，并选好城市/站次。
     这一步不要用搜索 —— 搜索慢、还会选错场次。

  2. 运行本脚本，等它到点自动点击：
        python scripts/manual_grab.py --at "2026-12-01 11:00:00" \\
            --show 周传雄 --submit

流程（全在手机端执行，PC 端零查询零往返）：
    T0      点右下角「立即购票」  -> 票价页
    T0+?    点右下角「确定」      -> 下单页（场次/票档/数量/观演人由大麦预约自动套好）
    T0+?    点右下角「立即提交」  -> 生成订单（--submit 才点，否则停在提交前）

如果脚本发现手机**不在演出详情页**，会直接告诉你，并等你手动就位后再开跑。
"""

from __future__ import annotations

import argparse
import datetime as dt
import io
import subprocess
import sys
import time
from pathlib import Path

import uiautomator2 as u2

ACT_DETAIL = ("projectdetail", "ProjectDetail")   # 演出详情页
ACT_SKU = ("NcovSkuActivity", "sku")               # 票价页
ACT_ORDER = ("OrderActivity", "newtradeorder")     # 下单页


def now_ms() -> int:
    return int(time.time() * 1000)


def current_activity(d: u2.Device) -> str:
    try:
        return d.app_current()["activity"] or ""
    except Exception:  # noqa: BLE001
        return ""


def page_title(d: u2.Device) -> str:
    """详情页的演出标题（确认是目标演出）。"""
    for rid in ("cn.damai:id/project_title_tv1", "cn.damai:id/project_title_tv2"):
        try:
            nodes = d(resourceId=rid)
            if nodes.count:
                return (nodes[0].get_text() or "").strip()
        except Exception:  # noqa: BLE001
            continue
    return ""


def wait_activity(d: u2.Device, marks: tuple[str, ...], timeout: float) -> tuple[bool, int]:
    t0 = time.perf_counter()
    while (time.perf_counter() - t0) * 1000 < timeout * 1000:
        act = current_activity(d)
        if any(m.lower() in act.lower() for m in marks):
            return True, int((time.perf_counter() - t0) * 1000)
        time.sleep(0.02)
    return False, int((time.perf_counter() - t0) * 1000)


def main() -> int:
    ap = argparse.ArgumentParser(description="人工就位 + 固定坐标到点抢票")
    ap.add_argument("--at", required=True, help="开抢时刻 YYYY-MM-DD HH:MM:SS")
    ap.add_argument("--serial", default="b4ebadca")
    ap.add_argument("--show", default="", help="演出名关键词，用来确认页面没走错")
    ap.add_argument("--submit", action="store_true",
                    help="最后一步也点「立即提交」（会真的生成订单）")
    ap.add_argument("--button", default="798,2613",
                    help="右下角主按钮坐标（三个页面通用）")
    ap.add_argument("--sku-settle", type=float, default=0.60,
                    help="点完立即购票后等多少秒再点「确定」")
    ap.add_argument("--order-settle", type=float, default=0.70,
                    help="点完确定后等多少秒再点「立即提交」")
    ap.add_argument("--wait-ready", type=float, default=0.0,
                    help="如果手机不在详情页，最多等这么久（秒）等人手动就位")
    args = ap.parse_args()

    serial = args.serial
    d = u2.connect(serial)
    bx, by = (int(v) for v in args.button.split(","))

    # ---------- 就位检查 ----------
    deadline = time.monotonic() + max(0.0, args.wait_ready)
    while True:
        act = current_activity(d)
        if any(m.lower() in act.lower() for m in ACT_DETAIL):
            break
        if time.monotonic() > deadline:
            print("✗ 当前不在演出详情页")
            print(f"   现在的页面: {act}")
            print("\n请手动把手机打开到【演出首页（详情页）】，并选好城市/站次，")
            print("然后重新运行本脚本（也可以加 --wait-ready 60 让它等你操作）。")
            return 2
        print(f"… 等待人工就位（当前 {act}）")
        time.sleep(2.0)

    title = page_title(d)
    print(f"✓ 已就位：{title or '(标题读不到)'}")
    if args.show and args.show not in title:
        print(f"⚠ 标题里没有「{args.show}」，确认一下是不是这场演出！")

    # ---------- 时钟换算 ----------
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from gpiao.device import Device

    dev = Device.connect(serial=serial)
    skew = dev.clock_skew_ms()
    target = dt.datetime.strptime(args.at, "%Y-%m-%d %H:%M:%S").timestamp()
    target_dev_ms = int(target * 1000 + skew)
    print(f"\n开抢时刻 {args.at}   设备时钟偏差 {skew:+.0f} ms")
    print(f"右下角坐标 ({bx},{by})   连点计划: 立即购票 -> {args.sku_settle}s -> "
          f"确定 -> {args.order_settle}s -> " + ("立即提交" if args.submit else "（不点提交）"))

    # ---------- 下发设备端三连点脚本 ----------
    log_path = "/data/local/tmp/manual-grab.log"
    script_path = "/data/local/tmp/manual-grab.sh"
    body = [
        "#!/system/bin/sh",
        f"T={target_dev_ms}",
        # 末段自旋对齐（sleep 在 toybox 上过冲能到几十毫秒）
        "while : ; do",
        "  N=$(date +%s%3N)",
        "  [ $N -ge $T ] && break",
        "  D=$((T-N))",
        "  if [ $D -gt 40 ]; then sleep 0.02; fi",
        "done",
        f'echo "$(date +%s%3N) t0-buy" >> {log_path}',
        f"input tap {bx} {by}",
        f"sleep {args.sku_settle:.3f}",
        f'echo "$(date +%s%3N) t1-confirm" >> {log_path}',
        f"input tap {bx} {by}",
    ]
    if args.submit:
        body += [
            f"sleep {args.order_settle:.3f}",
            f'echo "$(date +%s%3N) t2-submit" >> {log_path}',
            f"input tap {bx} {by}",
        ]
    body.append(f'echo "$(date +%s%3N) t-end" >> {log_path}')

    local = str(Path(__file__).resolve().parent / "_manual_grab_device.sh")
    io.open(local, "w", encoding="utf-8", newline="\n").write("\n".join(body) + "\n")
    subprocess.run(["adb", "-s", serial, "shell", f"rm -f {log_path}"],
                   capture_output=True, timeout=15, check=False)
    subprocess.run(["adb", "-s", serial, "push", local, script_path],
                   capture_output=True, timeout=20, check=False)
    subprocess.run(["adb", "-s", serial, "shell", f"chmod 755 {script_path}"],
                   capture_output=True, timeout=10, check=False)
    subprocess.run(["adb", "-s", serial, "shell", f"nohup {script_path} >/dev/null 2>&1 &"],
                   capture_output=True, timeout=10, check=False)
    print(f"\n三连点脚本已下发（目标 {target_dev_ms}）")

    # ---------- 等它跑完并报告 ----------
    time.sleep(max(0.0, target - time.time()) + 3.0)
    out = subprocess.run(["adb", "-s", serial, "shell", f"cat {log_path}"],
                         capture_output=True, text=True, timeout=15).stdout
    marks = {}
    for line in out.splitlines():
        p = line.split()
        if p and p[0].isdigit():
            marks[p[1]] = int(p[0])

    def to_pc(dev_ms: int) -> int:
        return int(dev_ms - skew)

    labels = {"t0-buy": "点「立即购票」", "t1-confirm": "点「确定」",
              "t2-submit": "点「立即提交」", "t-end": "脚本结束"}
    print("\n===== 时序（已换算到电脑时钟）=====")
    print(f"开抢时刻        {int(target * 1000)}")
    for k in ("t0-buy", "t1-confirm", "t2-submit", "t-end"):
        if k in marks:
            pc = to_pc(marks[k])
            print(f"{labels[k]:16s} {pc}  偏差 {pc - int(target*1000):+d} ms")
    print(f"结束页面        {current_activity(d)}")
    if not args.submit:
        print("\n（没点「立即提交」—— 订单未生成，脚本按要求停在提交前）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
