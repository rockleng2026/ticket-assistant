#!/usr/bin/env python
"""缩减流程：按固定坐标做一次「到点 → 选票 → 确认」的时序测量。

这个脚本**不做任何导航与校验**，只验证一件事：
从「到点」到「进入下单页」这一路，固定坐标点击到底要花多久。

前提：人工把手机停在**演出详情页**（城市/站次已选好）。

流程（全部是标定好的固定坐标）：
    T0        tap 右下角「立即购票」   -> 票价页
    T0+?      tap 内场 1688 那一档      -> 选中该票档
    T0+?      tap 右下角「确定」        -> 下单页（立即提交）

用法：
    python scripts/timed_click.py --at "2026-11-30 16:00:00" \\
        --detail-tap 798,2613 --tier-tap 136,1557 --confirm-tap 985,2619

输出是一张时序表：每一步的绝对时刻、相对目标时刻的偏差、相对 T0 的耗时。

实测结论（本机 RMX5090 / Android 16 / USB，1264x2780）：

  坐标（从**演出详情页**进入、票价页在顶部时标定）
      立即购票(详情页右下角)  798,2613
      内场 1688(票价页第5档)  136,1557
      确定(票价页右下角)      985,2619

  三种执行方式到「点确定」的耗时
      PC 端逐步发 adb      +1953 ms   （每步 ~100ms adb 往返 + 页面检测 ~860ms）
      设备端只负责 T0       —          （后续仍走 PC）
      设备端三步连点        +1482 ms   ★ 最快，零查询零往返

  设备时钟比电脑慢 ~710ms —— 下发给设备的 epoch 必须换算，
  否则整体晚一个时钟差。

  瓶颈不是点击速度，是**页面渲染**：票价页要 ~0.55s 才渲染完，
  下单页再 ~0.3s。所以固定等待给小了会点空。
"""

from __future__ import annotations

import argparse
import datetime as dt
import io
import re
import subprocess
import sys
import time
from pathlib import Path

import uiautomator2 as u2

# 页面特征（Activity 名）
ACT_DETAIL = ("projectdetail", "ProjectDetail")   # 演出详情页
ACT_SKU = ("NcovSkuActivity", "sku")               # 票价页
ACT_ORDER = ("OrderActivity", "newtradeorder")     # 下单页


def now_ms() -> int:
    return int(time.time() * 1000)


def parse_xy(text: str) -> tuple[int, int]:
    x, y = text.replace(" ", "").split(",")
    return int(x), int(y)


def tap(serial: str, x: int, y: int) -> tuple[int, int]:
    """一次点击（adb shell input tap）。

    返回 (发起时刻, 命令返回时刻)：
    真正落在屏幕上的时间在两者之间 —— adb 往返 ~57ms + input 启动 ~30ms，
    所以「发起时刻」才是这次点击的起点，「返回时刻」只是命令跑完了。
    """
    t0 = now_ms()
    subprocess.run(
        ["adb", "-s", serial, "shell", "input", "tap", str(x), str(y)],
        capture_output=True, timeout=10, check=False,
    )
    return t0, now_ms()


def current_activity(d: u2.Device) -> str:
    try:
        return d.app_current()["activity"] or ""
    except Exception:  # noqa: BLE001
        return ""


def wait_activity(d: u2.Device, marks: tuple[str, ...], timeout: float) -> tuple[bool, int]:
    """等到 Activity 命中任一特征；返回 (是否命中, 等待毫秒数)。"""
    t0 = time.perf_counter()
    while (time.perf_counter() - t0) * 1000 < timeout * 1000:
        act = current_activity(d)
        if any(m.lower() in act.lower() for m in marks):
            return True, int((time.perf_counter() - t0) * 1000)
        time.sleep(0.02)
    return False, int((time.perf_counter() - t0) * 1000)


def read_price(d: u2.Device) -> str:
    """读当前选中的票档价格（底部金额 / 数量行旁边的说明）。"""
    try:
        xml = d.dump_hierarchy()
    except Exception:  # noqa: BLE001
        return ""
    for rid in ("cn.damai:id/tv_select_price_detail", "cn.damai:id/tv_price"):
        for m in re.finditer(r"<node[^>]*>", xml):
            s = m.group(0)
            if f'resource-id="{rid}"' not in s:
                continue
            t = re.search(r'text="([^"]*)"', s)
            if not t:
                continue
            num = re.search(r"\d+(?:\.\d+)?", t.group(1))
            if num:
                return num.group(0)
    return ""


def main() -> int:
    ap = argparse.ArgumentParser(description="固定坐标的到点抢购时序测量")
    ap.add_argument("--at", required=True, help="目标时刻 YYYY-MM-DD HH:MM:SS")
    ap.add_argument("--serial", default="b4ebadca")
    ap.add_argument("--detail-tap", default="798,2613", help="详情页右下角「立即购票」")
    ap.add_argument("--tier-tap", default="136,1557", help="内场 1688 那一档")
    ap.add_argument("--confirm-tap", default="985,2619", help="票价页右下角「确定」")
    ap.add_argument("--lead", type=float, default=0.0, help="提前触发秒数")
    ap.add_argument("--settle", type=float, default=0.35, help="两步之间的固定等待秒")
    ap.add_argument("--timeout", type=float, default=20.0, help="等页面的超时秒")
    ap.add_argument("--device-timer", action="store_true",
                    help="T0 的点击交给手机自己执行（消除 adb 往返，落点更快）")
    ap.add_argument("--fast", action="store_true",
                    help="快速模式：不读价格验证、固定等待压到最短")
    ap.add_argument("--device-script", action="store_true",
                    help="三步连点全部下发到手机端执行（按键精灵形态，PC 端零查询）")
    ap.add_argument("--tier-settle", type=float, default=0.55,
                    help="设备端：点完立即购票后等多少秒再点票档（实测票价页需 ~0.55s）")
    ap.add_argument("--confirm-settle", type=float, default=0.60,
                    help="设备端：点完票档后等多少秒再点确定（实测需 ~0.6s）")
    args = ap.parse_args()

    serial = args.serial
    d = u2.connect(serial)
    detail = parse_xy(args.detail_tap)
    tier = parse_xy(args.tier_tap)
    confirm = parse_xy(args.confirm_tap)

    act = current_activity(d)
    print(f"设备: {serial}")
    print(f"当前页面: {act}")
    if any(m.lower() in act.lower() for m in ACT_DETAIL):
        print("✓ 停在演出详情页，可以直接开跑")
    else:
        print("⚠ 当前不在详情页 —— 请人工把页面停在演唱会首页（并选好城市/站次）")
        if any(m.lower() in act.lower() for m in ACT_SKU):
            print("   （现在在票价页，按一次返回键就能回详情页）")

    target = dt.datetime.strptime(args.at, "%Y-%m-%d %H:%M:%S").timestamp() - args.lead

    # 设备端脚本要用**设备自己的时钟**做基准：
    # 这台机器的设备时钟比电脑慢 ~700ms，直接把电脑的 epoch 传过去，
    # 触发点会整体晚一个时钟差。
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from gpiao.device import Device

    dev = Device.connect(serial=serial)
    skew = dev.clock_skew_ms()
    target_dev_ms = int(target * 1000 + skew)
    print(f"\n目标时刻 {args.at}（提前 {args.lead:.2f}s）")
    print(f"设备时钟偏差 {skew:+.0f} ms  ->  传给设备的目标 {target_dev_ms}")
    print(f"坐标: 立即购票{detail} / 票档{tier} / 确定{confirm}\n")

    # ---- 精等待：最后 40ms 忙等，避开 sleep 的调度抖动 ----
    while True:
        remain = target - time.time()
        if remain <= 0.0005:
            break
        if remain > 0.04:
            time.sleep(min(remain - 0.03, 0.5))
        else:
            time.sleep(0.0005)
    target_ms = now_ms()

    # ---- 模式 C：三步连点全部在设备端 ----
    if args.device_script:
        log_path = "/data/local/tmp/timed-click.log"
        script_path = "/data/local/tmp/timed-click.sh"
        body = [
            "#!/system/bin/sh",
            f"T={target_dev_ms}",
            # 末段自旋对齐：`sleep` 在 toybox 上过冲能到几十甚至几百毫秒，
            # 改成「差得远就睡、差得近就自旋」，落点能压到 ±10ms
            "while : ; do",
            "  N=$(date +%s%3N)",
            "  [ $N -ge $T ] && break",
            "  D=$((T-N))",
            "  if [ $D -gt 40 ]; then sleep 0.02; fi",
            "done",
            f'echo "$(date +%s%3N) t0-detail" >> {log_path}',
            f"input tap {detail[0]} {detail[1]}",
            f"sleep {args.tier_settle:.3f}",
            f'echo "$(date +%s%3N) t1-tier" >> {log_path}',
            f"input tap {tier[0]} {tier[1]}",
            f"sleep {args.confirm_settle:.3f}",
            f'echo "$(date +%s%3N) t2-confirm" >> {log_path}',
            f"input tap {confirm[0]} {confirm[1]}",
        ]
        local = str(Path(__file__).resolve().parent / "_timed_click_device.sh")
        io.open(local, "w", encoding="utf-8", newline="\n").write("\n".join(body) + "\n")
        subprocess.run(["adb", "-s", serial, "shell", f"rm -f {log_path}"],
                       capture_output=True, timeout=15, check=False)
        subprocess.run(["adb", "-s", serial, "push", local, script_path],
                       capture_output=True, timeout=20, check=False)
        subprocess.run(["adb", "-s", serial, "shell", f"chmod 755 {script_path}"],
                       capture_output=True, timeout=10, check=False)
        subprocess.run(["adb", "-s", serial, "shell",
                        f"nohup {script_path} >/dev/null 2>&1 &"],
                       capture_output=True, timeout=10, check=False)
        print(f"三步连点脚本已下发（目标 {target_dev_ms}）")
        print(f"  设备端流程: tap{detail} -> sleep {args.tier_settle} -> tap{tier}"
              f" -> sleep {args.confirm_settle} -> tap{confirm}")

        # 等脚本跑完
        time.sleep(max(0.0, target - time.time()) + 2.0)
        out = subprocess.run(["adb", "-s", serial, "shell", f"cat {log_path}"],
                             capture_output=True, text=True, timeout=15).stdout
        marks = {}
        for line in out.splitlines():
            p = line.split()
            if p and p[0].isdigit():
                marks[p[1]] = int(p[0])
        t0m = marks.get("t0-detail", 0)
        t1m = marks.get("t1-tier", 0)
        t2m = marks.get("t2-confirm", 0)
        # 设备端打的是**设备时钟**，换算回 PC 时刻再比
        def to_pc(dev_ms: int) -> int:
            return int(dev_ms - skew)

        p0, p1, p2 = to_pc(t0m), to_pc(t1m), to_pc(t2m)
        print("\n===== 设备端时序（已换算到 PC 时刻）=====")
        print(f"目标时刻        {int(target*1000)}")
        print(f"立即购票落点    {p0}  偏差 {p0 - int(target*1000):+d} ms")
        print(f"票档点击        {p1}  距上一步 {p1 - p0:+d} ms")
        print(f"确定点击        {p2}  距上一步 {p2 - p1:+d} ms")
        act = current_activity(d)
        print(f"结束页面        {act}")
        print(f"到点 -> 点确定  {p2 - int(target*1000):+d} ms")
        return 0

    # ---- T0：点「立即购票」 ----
    if args.device_timer:
        # 把 T0 的点击下发到**手机端**，手机用自己时钟睡到点再点：
        # 没有 adb 往返，落点从 T0+80ms 缩到 T0+30ms 上下。
        armed = dev.deploy_device_timer(
            target_epoch_ms=target_dev_ms,
            x=detail[0], y=detail[1], taps=1, interval=0.2, method="input",
        )
        print(f"设备端定时器已下发: {armed}（目标 {target_dev_ms}）")
        # 等到 T0（末段忙等，避免 sleep 粒度导致过冲）
        while True:
            remain = target - time.time()
            if remain <= 0.0005:
                break
            if remain > 0.04:
                time.sleep(min(remain - 0.03, 0.5))
            else:
                time.sleep(0.0005)
        t_fire = target_ms
        t_done = now_ms()
        print(f"[T0    ] {t_fire}  设备端点击「立即购票」{detail}   "
              f"发起偏差 {t_fire - target_ms:+d} ms")
    else:
        t_cmd, t_done = tap(serial, *detail)
        t_fire = t_cmd
        print(f"[T0    ] {t_cmd}  点「立即购票」{detail}   "
              f"发起偏差 {t_cmd - target_ms:+d} ms（命令返回 {t_done - target_ms:+d} ms）")

    ok, ms = wait_activity(d, ACT_SKU, args.timeout)
    t_sku = now_ms()
    print(f"[+{ms:5d}ms] {t_sku}  进入票价页 {'✓' if ok else '✗ 超时'}")

    if ok:
        time.sleep(args.settle)
        t_cmd2, _ = tap(serial, *tier)
        t_tier = t_cmd2
        if args.fast:
            print(f"[{t_tier - t_fire:5d}ms] {t_tier}  点票档 {tier}")
        else:
            print(f"[{t_tier - t_fire:5d}ms] {t_tier}  点票档 {tier}   "
                  f"读到价格 {read_price(d) or '（无）'}")

        time.sleep(args.settle)
        t_cmd3, _ = tap(serial, *confirm)
        t_conf = t_cmd3
        print(f"[{t_conf - t_fire:5d}ms] {t_conf}  点「确定」{confirm}")

        ok2, ms2 = wait_activity(d, ACT_ORDER, args.timeout)
        t_order = now_ms()
        print(f"[{t_order - t_fire:5d}ms] {t_order}  到达下单页 {'✓' if ok2 else '✗ 超时'}")

        print("\n===== 时序汇总 =====")
        print(f"目标时刻        {target_ms}")
        print(f"触发偏差(发起)  {t_fire - target_ms:+d} ms")
        print(f"  命令往返耗时   {t_done - t_fire:5d} ms   <- adb 往返+input 启动")
        print(f"到票价页        {t_sku - t_fire:5d} ms")
        print(f"到下单页(总计)  {t_order - t_fire:5d} ms")
    try:
        shot = d.screenshot("timed-click.png")
        print("\n证据:", shot or "")
    except Exception as exc:  # noqa: BLE001
        print(f"\n(截图失败: {exc})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
