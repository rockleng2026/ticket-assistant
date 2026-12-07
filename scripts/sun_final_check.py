"""开抢前最终检查（12:25）+ 开抢后报告（12:31）。

检查两台：当前页面是不是演出详情页、设备端脚本进程在不在、目标时刻对不对。
"""
import datetime as dt
import re
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"D:\project\goupiao")

CST = dt.timezone(dt.timedelta(hours=8))
DEVICES = {
    "XPL0220104002477": ("Mate30", 682, 2205),
    "b4ebadca": ("RMX5090", 798, 2613),
}
SALE = dt.datetime(2026, 12, 7, 12, 30, 0, tzinfo=CST)


def sh(s, c, t=25):
    r = subprocess.run(["adb", "-s", s, "shell", c], capture_output=True, timeout=t)
    return r.stdout.decode("utf-8", "replace")


def act(s):
    o = sh(s, "dumpsys window | grep -m1 mCurrentFocus")
    m = re.search(r"cn\.damai/([\w.$]+)", o)
    return m.group(1) if m else o[:60].replace("\n", " ")


def timer_alive(s):
    out = sh(s, "cat /proc/*/cmdline 2>/dev/null | tr '\\0' ' '")
    return "grab2.sh" in out or "manual-grab.sh" in out


def timer_target(s):
    out = sh(s, "head -3 /data/local/tmp/grab2.sh")
    m = re.search(r"^T=(\d+)", out, re.M)
    return int(m.group(1)) if m else 0


print(f"目标 {SALE:%Y-%m-%d %H:%M:%S}   现在 {dt.datetime.now(CST):%H:%M:%S}", flush=True)

# ---- 12:25 最终检查 ----
while dt.datetime.now(CST) < SALE - dt.timedelta(minutes=5):
    time.sleep(20)

print("\n===== 开抢前最终检查 =====", flush=True)
for s, (name, btn) in DEVICES.items():
    a = act(s)
    alive = timer_alive(s)
    t = timer_target(s)
    ok_detail = "projectdetail" in a.lower()
    ok_time = abs(t - int(SALE.timestamp() * 1000)) < 3000
    print(f"  {name:9s} 页面={a[:52]}")
    print(f"            详情页 {'✓' if ok_detail else '✗ 请手动打开到九江场首页'}   "
          f"脚本进程 {'✓' if alive else '✗'}   目标时刻 "
          f"{'✓' if ok_time else '✗ ' + str(t)}")

# ---- 12:31 结果报告 ----
while dt.datetime.now(CST) < SALE + dt.timedelta(seconds=65):
    time.sleep(3)

print("\n===== 开抢结果 =====", flush=True)
for s, (name, btn) in DEVICES.items():
    print(f"\n--- {name} ({s}) ---", flush=True)
    print("  当前页面:", act(s), flush=True)
    log = sh(s, "cat /data/local/tmp/grab2.log")
    lines = [l for l in log.splitlines() if l.strip()]
    base = int(SALE.timestamp() * 1000)
    for l in lines[-14:]:
        p = l.split()
        if p and p[0].isdigit():
            print(f"    {l:30s} 偏差 {int(p[0]) - base:+d} ms", flush=True)
        else:
            print("   ", l, flush=True)
