"""开抢过程的**请求级观测**（不解密、不需要证书、不需要 root）。

原理：tcpdump 抓 443 端口的包。每个 HTTPS 请求都会先发一个 TLS ClientHello
（含 SNI），所以**即使加密，也能从包里数出「发起了几次连接/请求」和它们的
时间点**。配合 payload 长度还能区分大麦自己的 API 和图片/CDN。

用法：
    # 开抢前 1 分钟开始抓
    python scripts/observe_requests.py --at "2026-12-05 13:00:00" --duration 30

输出：
    · 每个 TLS ClientHello 的时间点与 SNI（= 发起了几次新连接）
    · 每秒包数/字节数曲线
    · 与「开抢时刻」的相对偏移
    · 结论：开抢瞬间到底发起了多少次请求

需要：手机有 tcpdump 权限（部分机型需 root；没有就用 PC 端抓 USB 流量
或改用 `adb shell dumpsys netstats` 看 App 的请求计数）。
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8")


def sh(cmd, timeout=30, binary=False):
    r = subprocess.run(cmd, shell=True, capture_output=True, timeout=timeout,
                       errors="ignore")
    return r.stdout if binary else (r.stdout or "").decode("utf-8", "ignore")


def main() -> int:
    ap = argparse.ArgumentParser(description="抓包观测抢票过程发了多少次请求")
    ap.add_argument("--at", default="", help="开抢时刻（用于对齐相对偏移）")
    ap.add_argument("--duration", type=float, default=30.0, help="抓包时长（秒）")
    ap.add_argument("--serial", default="b4ebadca")
    ap.add_argument("--pcap", default="", help="手机端已抓好的 pcap（/sdcard/xxx.pcap）")
    ap.add_argument("--out", default="", help="把抓到的包导出到这里（PC 端）")
    args = ap.parse_args()

    if args.pcap:
        # 已经有 pcap 了，直接分析
        text = sh(f'tcpdump -nn -tttt -r "{args.pcap}" 2>/dev/null || '
                  f'echo "__NO_TCPDUMP__"')
        if "__NO_TCPDUMP__" in text:
            print("✗ 需要 tcpdump（PC 端或手机端）")
            return 2
        analyze(text, args.at)
        return 0

    # 手机端抓包
    print(f"检查手机端 tcpdump…")
    has = sh(f'adb -s {args.serial} shell "which tcpdump"').strip()
    if not has:
        print("✗ 手机没有 tcpdump")
        print("   备选：")
        print("   1) PC 端抓 USB 流量（需要 USBPcap/Wireshark 抓网卡）")
        print("   2) adb shell dumpsys netstats --uid <大麦uid>  （只能看次数/字节）")
        print("   3) 用 mitmproxy 装证书做完整解密观测（需装 CA 到手机）")
        return 2

    pcap = "/sdcard/gpiao-observe.pcap"
    sh(f'adb -s {args.serial} shell "rm -f {pcap}"')
    print(f"开始抓包 {args.duration}s …")
    sh(f'adb -s {args.serial} shell '
       f'"tcpdump -i any -s 0 -w {pcap} tcp port 443 or tcp port 80" >/dev/null 2>&1 &"')
    time.sleep(args.duration)
    sh(f'adb -s {args.serial} shell "pkill -f tcpdump"')
    time.sleep(1.0)
    if args.out:
        subprocess.run(["adb", "-s", args.serial, "pull", pcap, args.out],
                       capture_output=True, timeout=120)
        print(f"pcap 已拉到 {args.out}")
        text = sh(f'tcpdump -nn -tttt -r "{args.out}" 2>/dev/null || echo "__NO__"')
        if "__NO__" not in text:
            analyze(text, args.at)
    else:
        text = sh(f'adb -s {args.serial} shell '
                   f'"tcpdump -nn -tttt -r {pcap} 2>/dev/null || echo __NO__"')
        if "__NO__" not in text:
            analyze(text, args.at)
    return 0


def analyze(text: str, at: str) -> None:
    import datetime as dt

    base = None
    if at:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                base = dt.datetime.strptime(at, fmt).timestamp()
                break
            except ValueError:
                continue

    # 每个 TLS ClientHello = 一次新的 HTTPS 连接
    hellos = []
    sni = Counter()
    per_sec = Counter()
    for line in text.splitlines():
        m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+)", line)
        if not m:
            continue
        ts = dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S.%f").timestamp()
        if "Flags [S]" in line and "ClientHello" not in line and "ClientHello" not in line:
            pass
        if "ClientHello" in line or "Client Hello" in line:
            hellos.append(ts)
        s = re.search(r"SNI: ([^,\s]+)", line)
        if s:
            sni[s.group(1)] += 1
        per_sec[int(ts)] += 1

    print(f"\n抓到的包行数: {len(text.splitlines())}")
    print(f"TLS ClientHello（= 发起的 HTTPS 连接）: {len(hellos)}")
    if sni:
        print("SNI 分布:")
        for k, v in sni.most_common(12):
            print(f"   {k:40s} {v}")
    if hellos and base:
        print(f"\n相对开抢时刻的 ClientHello（每个 = 一次请求发起）:")
        for ts in hellos:
            print(f"   {ts - base:+8.3f} s")
    if per_sec:
        print("\n每秒包数:")
        for ts in sorted(per_sec):
            off = f"{ts - base:+7.3f}s" if base else ""
            print(f"   {off:>14s}  {per_sec[ts]}")


if __name__ == "__main__":
    sys.exit(main())
