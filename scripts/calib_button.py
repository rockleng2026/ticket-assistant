"""在目标机上实测三个页面的右下角按钮位置，取公共可点坐标。

三个页面：
  1) 演出详情页   -> 「立即购票 / 已预约」
  2) 票价页       -> 「确定」
  3) 下单页       -> 「立即提交」（用现成的订单进）

用法：python scripts/calib_button.py [serial]
"""
import re
import subprocess
import sys
import time

sys.path.reconfigure(encoding="utf-8") if hasattr(sys, "reconfigure") else None
sys.stdout.reconfigure(encoding="utf-8")

SERIAL = sys.argv[1] if len(sys.argv) > 1 else "XPL0220104002477"


def sh(c, t=25):
    r = subprocess.run(["adb", "-s", SERIAL, "shell", c],
                       capture_output=True, text=True, timeout=t, errors="ignore")
    return (r.stdout or "").strip()


def act():
    out = sh("dumpsys window | grep -m1 mCurrentFocus")
    m = re.search(r"cn\.damai/(\S+?)}", out)
    return m.group(1) if m else out


def tap(x, y):
    sh(f"input tap {x} {y}")


def dump():
    h = sh("uiautomator dump /dev/tty")
    out = []
    for m in re.finditer(r"<node[^>]*>", h):
        s = m.group(0)
        t = re.search(r'text="([^"]*)"', s)
        rid = re.search(r'resource-id="([^"]*)"', s)
        bb = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', s)
        if not bb:
            continue
        out.append((rid.group(1).replace("cn.damai:id/", "") if rid else "",
                    (t.group(1) if t else ""),
                    tuple(map(int, bb.groups()))))
    return out


def bottom_nodes():
    """底部 (y > 0.86*屏幕高) 的可点/重要节点。"""
    h = 2340
    res = []
    for rid, txt, b in dump():
        if b[1] > h * 0.86:
            res.append((rid, txt, b))
    return res


def show(tag):
    print(f"\n--- {tag} | {act()} ---")
    for rid, txt, b in bottom_nodes():
        print(f"   {rid:34s} {txt[:16]!r:20s} {b}")


print("启动大麦…")
sh("am start -n cn.damai/.homepage.MainActivity")
time.sleep(5)
print("act:", act())
show("大麦首页")
