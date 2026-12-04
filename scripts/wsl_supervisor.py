"""汪苏泷 13:00 最终确认：12:55 重新归位 + 重新下发 + 校验，开抢后出报告。"""
import datetime as dt
import io
import re
import subprocess
import sys
import time

sys.path.insert(0, r"D:\project\goupiao")
sys.stdout.reconfigure(encoding="utf-8")

import uiautomator2 as u2

SERIAL = "b4ebadca"
CST = dt.timezone(dt.timedelta(hours=8))
AT = "2026-12-04 13:00:00"
SHOW = "汪苏泷"


def sh(cmd, timeout=25):
    r = subprocess.run(["adb", "-s", SERIAL, "shell", cmd],
                       capture_output=True, text=True, timeout=timeout, errors="ignore")
    return (r.stdout or "").strip()


def tap(x, y):
    sh(f"input tap {x} {y}")


def act():
    out = sh("dumpsys window | grep -m1 mCurrentFocus")
    m = re.search(r"cn\.damai/(\S+?)}", out)
    return m.group(1) if m else out


def find_rid(suffix, tries=6):
    for _ in range(tries):
        try:
            u = u2.connect(SERIAL)
            h = u.dump_hierarchy()
            for m in re.finditer(r"<node[^>]*>", h):
                s = m.group(0)
                rid = re.search(r'resource-id="([^"]*)"', s)
                b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', s)
                if rid and rid.group(1).endswith(suffix) and b:
                    return tuple(map(int, b.groups()))
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.8)
    return None


def ensure_detail():
    """确保停在汪苏泷详情页。"""
    u = u2.connect(SERIAL)
    for i in range(6):
        if "projectdetail" in act().lower():
            break
        sh("input keyevent 4")
        time.sleep(2.0)
    # 若不在详情页 -> 走「我的 -> 抢票预约」找汪苏泷
    if "projectdetail" not in act().lower():
        tap(1137, 2665)
        time.sleep(4)
        b = find_rid("tv_reservation_card")
        if b:
            tap((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
            time.sleep(7)
        for _ in range(12):
            try:
                h = u.dump_hierarchy()
                for m in re.finditer(r"<node[^>]*>", h):
                    s = m.group(0)
                    t = re.search(r'text="([^"]*)"', s)
                    bb = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', s)
                    if t and SHOW in t.group(1) and bb:
                        v = list(map(int, bb.groups()))
                        tap((v[0] + v[2]) // 2, (v[1] + v[3]) // 2)
                        time.sleep(7)
                        return True
            except Exception:  # noqa: BLE001
                pass
            time.sleep(2)
    # 校验标题
    try:
        h = u.dump_hierarchy()
        for m in re.finditer(r"<node[^>]*>", h):
            s = m.group(0)
            rid = re.search(r'resource-id="([^"]*)"', s)
            t = re.search(r'text="([^"]*)"', s)
            if rid and "project_title_tv1" in rid.group(1) and t:
                print(f"  标题: {t.group(1)[:46]}", flush=True)
                return SHOW in t.group(1)
    except Exception:  # noqa: BLE001
        pass
    return False


target = dt.datetime.strptime(AT, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
print(f"目标 {AT}，现在 {dt.datetime.now(CST):%H:%M:%S}", flush=True)

# 12:55 最终确认
while time.time() < target.timestamp() - 330:
    time.sleep(20)
    try:
        sh("svc power stayon true")
        sh("settings put system screen_off_timeout 2147483647")
    except Exception:
        pass

print(f"[{dt.datetime.now(CST):%H:%M:%S}] 最终确认…", flush=True)
ok = ensure_detail()
print(f"  在汪苏泷详情页: {ok}  当前 {act()}", flush=True)

# 重新下发（先清旧的，避免两个脚本同时连点）
sh("pkill -f manual-grab.sh")
time.sleep(0.5)
r = subprocess.run(
    [sys.executable, "-u", "-m", "gpiao", "manual", "--at", AT, "--show", SHOW,
     "--submit", "--lead", "0.05", "--taps", "60"],
    capture_output=True, text=True, timeout=180, cwd=r"D:\project\goupiao",
)
print(r.stdout[-700:], flush=True)

# 开抢后出报告
while time.time() < target.timestamp() + 45:
    time.sleep(2)
print(f"[{dt.datetime.now(CST):%H:%M:%S}] 开抢结果：", flush=True)
print(sh("cat /data/local/tmp/manual-grab.log"), flush=True)
print("当前页面:", act(), flush=True)
