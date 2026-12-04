"""用 /proc/net/tcp 观测 App 的 HTTPS 请求次数（无需 root / 无需证书 / 不解密）。

原理：HTTP/1.1 + TLS 下，**每一次 HTTPS 请求都是一条新的 TCP 连接**
（要么新建、要么复用 keep-alive）。连接建立/关闭的时刻可以从
/proc/net/tcp 的状态和时间戳推出来 —— 于是「开抢瞬间到底发起了几次请求」
就成了可测量的数字。

/proc/net/tcp 是全局可读的，不需要 root。

用法：
    # 开抢前开始采样
    python scripts/observe_conns.py --at "2026-12-05 13:00:00" --duration 40
    # 或者实时看（不带 --at）
    python scripts/observe_conns.py --duration 20
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict

CST = dt.timezone(dt.timedelta(hours=8))
PORT_443 = 443


def sh(cmd, timeout=20):
    r = subprocess.run(["adb", "-s", "b4ebadca", "shell", cmd],
                       capture_output=True, text=True, timeout=timeout, errors="ignore")
    return (r.stdout or "")


def hex_ip(h: str, v6: bool = False) -> str:
    """"0100007F" -> "127.0.0.1"

    /proc/net/tcp 是 IPv4（4 字节，小端）；
    /proc/net/tcp6 是 IPv6（16 字节），其中 IPv4-mapped 的地址
    放在后 4 字节，同样是小端。
    """
    try:
        b = bytes.fromhex(h)
        if v6:
            b = b[-4:] if len(b) >= 4 else b
            if len(b) < 4:
                return "v6:" + h
        return ".".join(str(x) for x in reversed(b))
    except Exception:  # noqa: BLE001
        return h


def read_conns() -> Counter:
    """返回 Counter[(remote_ip, remote_port)] = 连接数。"""
    out = Counter()
    for path, v6 in (("/proc/net/tcp", False), ("/proc/net/tcp6", True)):
        txt = sh(f"cat {path}")
        for line in txt.splitlines()[1:]:
            f = line.split()
            if len(f) < 4:
                continue
            rem = f[2]
            if ":" not in rem:
                continue
            rhost, rport = rem.split(":")
            try:
                port = int(rport, 16)
            except ValueError:
                continue
            if port != PORT_443:
                continue
            out[hex_ip(rhost, v6)] += 1
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="通过 /proc/net/tcp 统计 App 的 HTTPS 请求")
    ap.add_argument("--at", default="", help="开抢时刻，用于对齐相对偏移")
    ap.add_argument("--duration", type=float, default=30.0, help="采样时长（秒）")
    ap.add_argument("--interval", type=float, default=0.25, help="采样间隔（秒）")
    args = ap.parse_args()

    base = None
    if args.at:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                base = dt.datetime.strptime(args.at, fmt).timestamp()
                break
            except ValueError:
                continue

    print(f"采样 /proc/net/tcp 中到 :443 的连接，{args.duration}s ...")
    prev = read_conns()
    samples = []
    end = time.time() + args.duration
    t_start = time.time()
    while time.time() < end:
        time.sleep(args.interval)
        cur = read_conns()
        # 新增的连接（这一采样周期内出现的）
        new = 0
        for ip, n in cur.items():
            d = n - prev.get(ip, 0)
            if d > 0:
                new += d
        samples.append((time.time(), new, dict(cur)))
        prev = cur

    print(f"\n共 {len(samples)} 次采样")
    # 按 0.5 秒分桶
    buckets = Counter()
    per_ip_total = Counter()
    for ts, new, cur in samples:
        if base is not None:
            off = ts - base
        else:
            off = ts - t_start
        b = int(round(off * 2) / 2)
        buckets[b] += new
        for ip, n in cur.items():
            per_ip_total[ip] = n

    print("\n=== 每 0.5 秒新建的 HTTPS 连接数 ===")
    for b in sorted(buckets):
        off = f"{b:+7.2f}s" if base is not None else f"{b:7.2f}s"
        bar = "#" * min(buckets[b], 60)
        print(f"  {off:>10s}  {buckets[b]:4d}  {bar}")

    total_new = sum(buckets.values())
    print(f"\n采样期内共新建 {total_new} 条 :443 连接")
    print("\n=== 到各 IP 的连接数（Top 12）===")
    for ip, n in per_ip_total.most_common(12):
        print(f"  {ip:20s} {n}")

    if base is not None:
        print("\n=== 开抢时刻前后的新增连接 ===")
        for b in sorted(buckets):
            if -3 <= b <= 15:
                print(f"  {b:+7.2f}s  {buckets[b]:4d} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
