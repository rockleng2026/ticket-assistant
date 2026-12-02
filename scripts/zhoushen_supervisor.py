"""周深 20:00 抢票监督：
19:45  把大麦拉回前台 -> 导航到周深详情页 -> 重新下发连点脚本 -> 读回校验
19:59  再校验一次（确保 15 分钟内没被打扰）
20:00:40 读连点日志出报告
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

SERIAL = "b4ebadca"
CST = dt.timezone(dt.timedelta(hours=8))
SHOW = "周深"
AT = "2026-12-02 20:00:00"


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


def find_rid(suffix, tries=8):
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
        time.sleep(1.0)
    return None


def go_detail():
    """导航到周深详情页。路径：首页 -> 我的 -> 抢票预约 -> 列表里点周深。"""
    u = u2.connect(SERIAL)
    # 回大麦
    try:
        u.app_start("cn.damai")
    except Exception:
        pass
    time.sleep(4)
    for i in range(6):
        if "projectdetail" in act().lower():
            return True
        sh("input keyevent 4")
        time.sleep(2.0)
    # 首页 -> 我的
    tap(1137, 2665)
    time.sleep(4)
    # 抢票预约
    b = find_rid("tv_reservation_card")
    if b:
        tap((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)
    else:
        tap(762, 1244)
    time.sleep(7)
    # 列表里找周深
    for _ in range(14):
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
                    return "projectdetail" in act().lower()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)
    return False


def redeploy():
    print("[deploy] 重新下发连点脚本…", flush=True)
    r = subprocess.run(
        [sys.executable, "-u", "-m", "gpiao", "manual", "--at", AT,
         "--show", SHOW, "--submit", "--no-wait", "--tap-interval", "0.10"],
        capture_output=True, text=True, timeout=180, cwd=r"D:\project\goupiao",
    )
    print(r.stdout[-800:], flush=True)
    if r.stderr:
        print("ERR:", r.stderr[-400:], flush=True)


def check():
    out = subprocess.run([sys.executable, "-u", "-m", "gpiao", "manual", "--check"],
                         capture_output=True, text=True, timeout=120,
                         cwd=r"D:\project\goupiao")
    print(out.stdout, flush=True)


target = dt.datetime.strptime(AT, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
print(f"目标 {AT}，现在 {dt.datetime.now(CST):%H:%M:%S}", flush=True)

# 19:45 归位 + 重新下发
while time.time() < target.timestamp() - 900:
    time.sleep(30)
    try:
        sh("svc power stayon true")
    except Exception:
        pass

print(f"[{dt.datetime.now(CST):%H:%M:%S}] 归位到详情页…", flush=True)
ok = go_detail()
print(f"  详情页: {ok}  当前 {act()}", flush=True)
redeploy()

# 19:59 再确认一次
while time.time() < target.timestamp() - 60:
    time.sleep(20)
print(f"[{dt.datetime.now(CST):%H:%M:%S}] 触发前最终确认：", flush=True)
print(f"  当前页面 {act()}", flush=True)
check()

# 等开抢结束
while time.time() < target.timestamp() + 45:
    time.sleep(2)
print(f"[{dt.datetime.now(CST):%H:%M:%S}] 开抢结果：", flush=True)
check()
print("当前页面:", act(), flush=True)
