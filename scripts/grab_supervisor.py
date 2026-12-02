"""开抢监督进程：
1) 11:50 重新下发一次（防设备重启/脚本丢失），并把大麦拉回前台、确认在详情页
2) 12:00:40 读取连点日志与页面状态出报告
"""
import datetime as dt
import io
import re
import subprocess
import sys
import time

sys.path.insert(0, r"D:\project\goupiao")
sys.stdout.reconfigure(encoding="utf-8")

import uiautomator2 as u2

from gpiao.device import Device

SERIAL = "b4ebadca"
LOG = "/data/local/tmp/manual-grab.log"
SH = "/data/local/tmp/manual-grab.sh"
BX, BY = 798, 2613
TAPS = 200
CST = dt.timezone(dt.timedelta(hours=8))
LOCAL = r"C:\Users\lengz\AppData\Local\Temp\opencode\grab_zhang.sh"


def sh(cmd, timeout=25):
    r = subprocess.run(["adb", "-s", SERIAL, "shell", cmd],
                       capture_output=True, text=True, timeout=timeout, errors="ignore")
    return (r.stdout or "").strip()


def build_and_push(target_dev):
    body = f"""#!/system/bin/sh
T={target_dev}
while : ; do
  N=$(date +%s%3N)
  [ $N -ge $T ] && break
  D=$((T-N))
  if [ $D -gt 40 ]; then sleep 0.02; fi
done
i=0
while [ $i -lt {TAPS} ]; do
  echo "$(date +%s%3N) tap$i" >> {LOG}
  input tap {BX} {BY}
  i=$((i+1))
  sleep 0.08
done
echo "$(date +%s%3N) t-end" >> {LOG}
"""
    io.open(LOCAL, "w", encoding="utf-8", newline="\n").write(body)
    subprocess.run(["adb", "-s", SERIAL, "push", LOCAL, SH], capture_output=True, timeout=25)
    sh(f"chmod 755 {SH}")
    subprocess.run(["adb", "-s", SERIAL, "shell", f"nohup {SH} >/dev/null 2>&1 &"],
                   capture_output=True, timeout=10)
    got = sh(f"head -3 {SH}")
    m = re.search(r"^T=(\d+)", got, re.M)
    return bool(m) and int(m.group(1)) == target_dev


def ensure_front():
    """把大麦拉回前台，并确认停在演出详情页。"""
    try:
        u = u2.connect(SERIAL)
    except Exception as e:
        print(f"  连接设备失败: {e}", flush=True)
        return "?"
    try:
        dev = Device.connect(serial=SERIAL)
        dev.unlock()
    except Exception:
        pass
    act = ""
    try:
        act = u.app_current()["activity"]
    except Exception:
        pass
    if "projectdetail" not in (act or "").lower():
        print(f"  当前在 {act}，把大麦拉回前台", flush=True)
        try:
            u.app_start("cn.damai")
            time.sleep(4)
            act = u.app_current()["activity"]
        except Exception as e:
            print(f"  拉回前台失败: {e}", flush=True)
    # 标题确认
    title = ""
    try:
        h = u.dump_hierarchy()
        for m in re.finditer(r"<node[^>]*>", h):
            s = m.group(0)
            rid = re.search(r'resource-id="([^"]*)"', s)
            t = re.search(r'text="([^"]*)"', s)
            if rid and "project_title_tv1" in rid.group(1) and t:
                title = t.group(1)
                break
    except Exception:
        pass
    print(f"  当前 {act}  标题 {title!r}", flush=True)
    return act


dev = Device.connect(serial=SERIAL)
skew = dev.clock_skew_ms()
target = dt.datetime.now(CST).replace(hour=12, minute=0, second=0, microsecond=0)
if target.timestamp() < time.time() + 60:
    target += dt.timedelta(days=1)
TARGET_PC = int(target.timestamp() * 1000)
target_dev = TARGET_PC + int(skew)
print(f"目标(PC) {target.strftime('%Y-%m-%d %H:%M:%S')}  设备端 {target_dev}", flush=True)

# ---- 保活循环：每 5 分钟把大麦拉回前台 + 保证常亮 ----
while time.time() < target.timestamp() - 600:
    time.sleep(30)
    try:
        sh("svc power stayon true")
        sh("settings put system screen_off_timeout 2147483647")
    except Exception:
        pass

# ---- 11:50 重新下发 ----
redeploy_at = target.timestamp() - 600
while time.time() < redeploy_at:
    time.sleep(10)
print(f"[{dt.datetime.now().strftime('%H:%M:%S')}] 重新下发…", flush=True)
ensure_front()
sh("pkill -f manual-grab.sh")
ok = build_and_push(target_dev)
print(f"  下发结果: {ok}", flush=True)

# ---- 等开抢结束 ----
while time.time() < target.timestamp() + 40:
    time.sleep(2)

print(f"\n[{dt.datetime.now().strftime('%H:%M:%S')}] 开抢结果：", flush=True)
out = sh(f"cat {LOG}")
skew_now = dev.clock_skew_ms()
for line in out.splitlines():
    p = line.split()
    if p and p[0].isdigit():
        pc = int(p[0]) - int(skew_now)
        print(f"  {line:32s} -> PC {pc}  偏差 {pc - TARGET_PC:+d} ms", flush=True)
print("\n当前页面:", sh("dumpsys window | grep -m1 mCurrentFocus"), flush=True)
