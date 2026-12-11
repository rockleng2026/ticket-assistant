"""2.0 抢票引擎：以「请求链」而不是「点击」为优化目标。

和 1.0（gpiao/manual.py）的差别：

1. **主动选档，绕过大麦的「自动勾选」**
   1.0 依赖大麦替你把预约的场次/票档/数量自动套上，这要多等一个服务端
   往返 + 分配（实测 ~1.5 秒，占整个请求链的一半以上）。
   2.0 自己点那个档位：「点某个档位」在大麦里的语义是改「去设置」的预约，
   而我们点的正是预约里已经配好的那一档 —— 预约不变、无副作用，
   但省掉了那 1.5 秒。
   *前提*：档位表里必须带价格（canvas 画的票价在预约态读不到，
   要在票还能读到价格时标定）。价格对不上就**自动放弃**、退回自动勾选。

2. **状态机点击，每一刀都有效**
   详情页「立即购票」与票价页「确定」在同一个坐标，纯连点会在两页横跳，
   把票价页的自动勾选反复重置。2.0 按 Activity 决策这一刀点哪。

3. **时钟**
   设备时钟比电脑慢 ~700ms。App 自己发的请求带的是系统时间，
   若大麦校验时间戳就可能被拒。2.0 打开系统「自动确定时间」让设备自己同步，
   同时仍用「设备时钟 + 偏差补偿」做触发基准。

4. **观测**
   逐刀记录（毫秒时间戳 + 当前 Activity），出阶段耗时表，
   下次开抢能直接看出瓶颈在哪一段。

详见 docs/2.0-方案与分析.md
"""

from __future__ import annotations

import datetime as dt
import io
import json
import re
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import uiautomator2 as u2

from .device import resolve_serial
from .trigger import compute_target_ms

CST = dt.timezone(dt.timedelta(hours=8))

# 设备端脚本的**兼容层**：老设备（Mate 9 / Android 6~7 的 toybox 0.7.x）
#   * date 不支持 %3N（毫秒）-> 退回秒级（开抢是整点，秒级够用）
#   * 没有 timeout 命令 -> 用「后台跑 + 1 秒后 kill」兜底
COMPAT_SNIPPET = """
# ---- 兼容层：老设备（toybox 0.7.x）没有 %3N、也没有 timeout ----
now_ms() {
  V=$(date +%s%3N 2>/dev/null)
  case "$V" in
    ''|*[!0-9]*) echo $(( $(date +%s) * 1000 )) ;;
    *) echo $V ;;
  esac
}
"""

ACT_DETAIL = ("projectdetail", "ProjectDetail")
ACT_SKU = ("NcovSkuActivity", "sku", "SeatActivity")
# ★ 只认真正的下单页 DmOrderActivity —— 详情页 activity 含 "newtradeorder"，
#   早先用 *order* 匹配会把详情页误判成下单页，脚本第 1 刀就 break。
ACT_ORDER = ("DmOrderActivity", "ultron.view.activity")
ACT_ANY = ACT_DETAIL + ACT_SKU + ACT_ORDER
ACT_ANY = ACT_DETAIL + ACT_SKU + ACT_ORDER


# --------------------------------------------------------------------------- #
# 设备辅助
# --------------------------------------------------------------------------- #

def _shell(serial: str, cmd: str, timeout: int = 25) -> str:
    r = subprocess.run(["adb", "-s", serial, "shell", cmd],
                       capture_output=True, text=True, timeout=timeout, errors="ignore")
    return (r.stdout or "").strip()


def _device_online(serial: str) -> bool:
    try:
        r = subprocess.run(["adb", "devices"], capture_output=True, text=True,
                           timeout=15, errors="ignore")
        for line in (r.stdout or "").splitlines():
            if line.strip().startswith(serial):
                return line.strip().endswith("device")
    except Exception:  # noqa: BLE001
        pass
    return False


def _activity(serial: str) -> str:
    out = _shell(serial, "dumpsys window | grep -m1 mCurrentFocus")
    m = re.search(r"cn\.damai/(\S+?)}", out)
    return m.group(1) if m else out


def _clock_skew_ms(serial: str) -> int:
    """设备时钟 - 电脑时钟（毫秒），已补偿 adb 往返。"""
    t0 = time.time()
    dev = _shell(serial, "date +%s%3N")
    t1 = time.time()
    try:
        return int(dev) - int((t0 + t1) / 2 * 1000)
    except ValueError:
        return 0


def _parse_at(at: str) -> dt.datetime:
    s = at.strip()
    now = dt.datetime.now(CST)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                "%m-%d %H:%M:%S", "%m-%d %H:%M"):
        try:
            t = dt.datetime.strptime(s, fmt)
        except ValueError:
            continue
        if fmt.startswith("%m"):
            t = t.replace(year=now.year)
            if t.timestamp() < now.timestamp() - 5:
                t = t.replace(year=now.year + 1)
        return t
    raise ValueError(f"无法解析开抢时刻: {at!r}")


# --------------------------------------------------------------------------- #
# 连接观测：每次 HTTPS 请求 = 一条新 TCP 连接（keep-alive 会复用，所以是下界）
# --------------------------------------------------------------------------- #

class ConnWatcher:
    """采样 /proc/net/tcp 里到 :443 的连接数变化。"""

    def __init__(self, serial: str):
        self.serial = serial
        self.samples: List[Tuple[float, int]] = []

    @staticmethod
    def _hex_ip(h: str, v6: bool = False) -> str:
        try:
            b = bytes.fromhex(h)
            if v6:
                b = b[-4:] if len(b) >= 4 else b
            return ".".join(str(x) for x in reversed(b))
        except Exception:  # noqa: BLE001
            return h

    def _count(self) -> Counter:
        out: Counter = Counter()
        for path, v6 in (("/proc/net/tcp", False), ("/proc/net/tcp6", True)):
            try:
                txt = _shell(self.serial, f"cat {path}")
            except Exception:  # noqa: BLE001
                continue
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
                if port != 443:
                    continue
                out[self._hex_ip(rhost, v6)] += 1
        return out

    def run(self, stop_at: float, interval: float = 0.25) -> None:
        prev = self._count()
        while time.time() < stop_at:
            time.sleep(interval)
            cur = self._count()
            new = sum(max(0, n - prev.get(ip, 0)) for ip, n in cur.items())
            self.samples.append((time.time(), new))
            prev = cur

    def report(self, base: Optional[float]) -> str:
        if not self.samples:
            return "  (没有采样到连接变化)"
        buckets: Counter = Counter()
        for ts, new in self.samples:
            off = (ts - base) if base else (ts - self.samples[0][0])
            buckets[int(round(off * 2) / 2)] += new
        lines = []
        for b in sorted(buckets):
            if base and not (-2 <= b <= 12):
                continue
            lines.append(f"    {b:+7.2f}s  {buckets[b]:4d} 条  {'#' * min(buckets[b], 40)}")
        total = sum(buckets.values())
        head = f"  开抢前后新建的 :443 连接（每个 HTTPS 请求至少一条；keep-alive 会复用，故为下界）"
        return head + "\n" + ("\n".join(lines) if lines else "    (无)") + f"\n    采样期合计 {total} 条"


# --------------------------------------------------------------------------- #
# 2.0 主流程
# --------------------------------------------------------------------------- #

def run_grab2(
    at: str,
    serial: str = "",
    show: str = "",
    submit: bool = False,
    tiers_file: str = "",
    tier_priority: Optional[List[str]] = None,
    tier_index: int = -1,
    button: Optional[Tuple[int, int]] = None,
    retry_on_limit: bool = True,
    retry_window: float = 20.0,
    clock_sync: bool = True,
    auto_sellable: bool = False,
    observe: bool = True,
    lead: float = 0.05,
    taps: int = 60,
    tap_interval: float = 0.05,
    dry_run: bool = False,
) -> int:
    serial = resolve_serial(serial)
    if not _device_online(serial):
        print("✗ 设备不在线，adb devices 看不到它")
        print("   插好数据线 / adb connect <ip>:5555 / adb reconnect")
        return 4

    target = _parse_at(at)

    # ---------- 时钟 ----------
    if clock_sync:
        # 打开系统自动对时（非 root 唯一能做的），让 App 发出的请求带正确时间戳
        _shell(serial, "settings put global auto_time 1")
        _shell(serial, "settings put global auto_time_zone 1")
        print("已打开系统自动确定时间（消除设备时钟偏差）")

    # 保活 + 解锁：没插着充电的机型会自动锁屏，
    # 锁屏时点击落在锁屏界面上 = 白点
    _shell(serial, "settings put system screen_off_timeout 2147483647")
    _shell(serial, "svc power stayon true")
    _shell(serial, "input keyevent KEYCODE_WAKEUP")
    _shell(serial, "wm dismiss-keyguard")
    _shell(serial, "input keyevent 82")

    skew = _clock_skew_ms(serial)
    print(f"设备时钟偏差 {skew:+d} ms（已换算进触发时刻）")

    # ---------- 就位检查 ----------
    u = u2.connect(serial)
    act = _activity(serial)
    if not any(k.lower() in act.lower() for k in ACT_ANY):
        print(f"✗ 当前不在大麦的演出页面：{act}")
        print("   请手动打开到演出首页（详情页）后重跑")
        return 2
    where = ("详情页" if any(k.lower() in act.lower() for k in ACT_DETAIL)
             else "票价页" if any(k.lower() in act.lower() for k in ACT_SKU) else "下单页")
    print(f"✓ 已就位（{where}）：{act}")

    # ---------- 主按钮坐标 ----------
    # ★ 坐标跟机型有关（RMX5090 798,2613 / Mate30 682,2205），
    #   现在从当前页面 XML 里直接读 btn_buy_view，读不到再按分辨率换算。
    if button is None:
        from .button import resolve_button
        from .calibrate import _screen_size
        try:
            w, h = _screen_size(serial)
        except Exception:  # noqa: BLE001
            w = h = 0
        button = resolve_button(serial, "", w, h)
        print(f"主按钮坐标 {button}（自动标定）")
    else:
        print(f"主按钮坐标 {button}（手动指定）")

    # ---------- 档位表 & 目标档位 ----------
    tiers: List[Dict[str, Any]] = []
    if tiers_file:
        try:
            data = json.loads(io.open(tiers_file, encoding="utf-8").read())
            tiers = data.get("tiers") or []
            print(f"档位表 {tiers_file} -> "
                  f"{[t.get('price') or t.get('index') for t in tiers]}")
        except Exception as exc:  # noqa: BLE001
            print(f"⚠ 档位表读取失败：{exc}")
            tiers = []

    pick: Optional[Dict[str, Any]] = None
    if tiers and tier_index >= 0:
        # 直接指定第几个档位（ll_perform_item 能标出每档坐标；
        # 「没有缺货登记标签」= 可售）
        if tier_index < len(tiers):
            pick = tiers[tier_index]
            price = pick.get("price")
            print(f"指定档位 #{tier_index} @ ({pick['x']},{pick['y']})  "
                  f"¥{price}  tag={pick.get('tag')!r}")
            tag = str(pick.get("tag") or "")
            if "缺货" in tag or "不可售" in tag or "售罄" in tag:
                print(f"⚠ 第 {tier_index} 档标着「{tag}」，"
                      f"点了也点不动（会白费三刀）")
                ok = [t.get("index") for t in tiers
                      if not any(k in str(t.get("tag") or "")
                                 for k in ("缺货", "不可售", "售罄"))]
                print(f"   可售的档位: {ok}")
        else:
            print(f"⚠ 档位表只有 {len(tiers)} 档，没有第 {tier_index} 档")
    elif tiers and tier_priority:
        # 按价格优先级找第一个在表里的档位。
        # ★ 同价可能有多档（如 ¥880 早鸟票 + ¥880 看台），要**全部**留着，
        #   不能用 dict 覆盖（那会只剩最后一档）。
        by_price: Dict[str, List[Dict[str, Any]]] = {}
        for t in tiers:
            key = str(t.get("price") or "")
            if key:
                by_price.setdefault(key, []).append(t)
        for p in tier_priority:
            p = str(p).replace("¥", "").replace("￥", "").replace("元", "")
            if p in by_price:
                pick = by_price[p][0]
                extra = len(by_price[p]) - 1
                print(f"主动选档目标：¥{p} @ ({pick['x']},{pick['y']})")
                if extra > 0:
                    print(f"   （¥{p} 有 {extra + 1} 档，取序号最小的；"
                          f"要指定用 --tier-index）")
                break
        if pick is None:
            have = sorted(by_price)
            print(f"⚠ 档位表里没有价格优先级里的档位 -> 退回等大麦自动勾选")
            print(f"   表里的价格: {have}")
    elif tiers and auto_sellable:
        # 「可售」= 没有「缺货登记」标签。
        # ★ sellable 现在可能是 None（页面显示「可预约」= 还没开售，
        #   能不能买还不知道），这**不算**可售，别把这种档位当目标。
        #   判据统一成：没有「缺货」类标签就算候选。
        for t in tiers:
            tag = str(t.get("tag") or "")
            if "缺货" in tag or "不可售" in tag or "售罄" in tag:
                continue
            pick = t
            print(f"自动选可售档位 #{t.get('index')} @ ({pick['x']},{pick['y']})")
            break
    elif tiers:
        print("未给 --tier-priority/--tier-index -> 不主动选档（用预约自动勾选，更慢但更稳）")

    # ---------- 生成设备端脚本 ----------
    # ★ 与 1.0（manual）共用 trigger.py —— 两个引擎的触发时刻算法必须一致
    target_dev_ms = compute_target_ms(target.timestamp(), skew, lead)
    LOG = "/data/local/tmp/grab2.log"
    SH = "/data/local/tmp/grab2.sh"
    BX, BY = int(button[0]), int(button[1])
    pick_x = pick["x"] if pick else 0
    pick_y = pick["y"] if pick else 0

    body = f"""#!/system/bin/sh
T={target_dev_ms}
"""
    body += COMPAT_SNIPPET
    # ★ 心跳：脚本一启动就写一行 —— 一眼就能看出脚本起没起
    #   （1.0 manual 那边因为缺这个，RMX5090 白等了 24 分钟）
    body += f"""echo "$(now_ms) script-armed" >> {LOG}
# ★★ 等待触发：**先睡后自旋**（2026-12-09 13:00 实测教训）
#   老写法每 20ms fork 一次 date，等 24 分钟 = 7.2 万次 fork
#   -> Android 把它杀了（日志只有 script-armed、没有 fired）。
#   现在先 sleep 到离目标 ~400ms，再自旋（只 fork 十几次）。
N=$(now_ms)
D=$((T-N))
if [ $D -gt 400 ]; then
  S=$((D/1000 - 1))
  [ $S -gt 0 ] && sleep $S
fi
while : ; do
  N=$(now_ms)
  [ $N -ge $T ] && break
  D=$((T-N))
  if [ $D -gt 40 ]; then sleep 0.02; fi
done
act() {{
  # ★★ 2026-12-07 22:55 / 23:05 两次实测修：**开售瞬间 dumpsys 会卡死**。
  #   演进：
  #     v1 `timeout 1 dumpsys | grep`     -> grep 卡在管道上 -> 脚本卡死
  #     v2 `dumpsys & ; kill -9 ; wait $P` -> dumpsys 卡在不可中断态时 kill 不掉
  #                                       -> **wait 永远阻塞**（23:05 实测又卡了）
  #     v3 **绝不 wait** -> 只 sleep 固定时间再读文件，act() 必定返回。
  #   老设备（Mate 9 / toybox）没有 timeout，正好也不需要了。
  dumpsys window > /data/local/tmp/gpiao-dw.txt 2>/dev/null &
  ( sleep 0.5; kill -9 $! 2>/dev/null ) &
  sleep 0.55
  grep -m1 mCurrentFocus /data/local/tmp/gpiao-dw.txt 2>/dev/null
}}
i=0
PICKED=0
# ★ 每次连点前先唤醒 + 解锁。
#   很多机型（尤其没插着充电的）会自动锁屏，锁屏时 input tap
#   落在锁屏界面上，等于白点。wm dismiss-keyguard + keyevent 82
#   在没有密码锁的机器上直接进桌面。
while [ $i -lt {int(taps)} ]; do
  if [ $((i % 4)) -eq 0 ]; then
    input keyevent KEYCODE_WAKEUP
    wm dismiss-keyguard 2>/dev/null
    input keyevent 82
  fi
  echo "$(now_ms) tap$i $i" >> {LOG}
  F=""
  if [ $((i % 3)) -eq 0 ]; then
    F=$(act)
  fi
  case "$F" in
    *DmOrderActivity*|*ultron.view.activity*)
      break
      ;;
    *NcovSkuActivity*|*sku*|*SeatActivity*)
      # 进票价页后，**连点几次**目标档位：
      #   刚进页面时票档卡片可能还没渲染完，点一次会点空；
      #   连续多点几次就能覆盖「渲染完成的那一刻」。
      if [ {pick_x} -gt 0 ] && [ $PICKED -lt 3 ]; then
        echo "$(date +%s%3N) pick-tier$PICKED" >> {LOG}
        input tap {pick_x} {pick_y}
        PICKED=$((PICKED+1))
        sleep 0.30
      fi
      input tap {BX} {BY}
      ;;
    *)
      input tap {BX} {BY}
      ;;
  esac
  i=$((i+1))
  sleep {tap_interval:.3f}
done
# ★ 提交段**无条件连点**，不判断当前在哪一页：
#   在票价页 -> 点的是「确定」-> 进下单页 -> 后续点击自动落到「立即提交」
#   在下单页 -> 点的是「立即提交」
#   这样即使 dumpsys 卡死判断不出来，也一定能点到提交。
#   （2026-12-06 实测：进单了但卡在 activity 判断里，压根没提交。）
"""
    if submit:
        body += f"""echo "$(now_ms) submit-phase" >> {LOG}
# 先点 3 次（覆盖瞬时失败），间隔要短
j=0
while [ $j -lt 3 ]; do
  echo "$(now_ms) submit$j" >> {LOG}
  input tap {BX} {BY}
  j=$((j+1))
  sleep 0.22
done
# ★ 收手检查：订单一旦生成，大麦会跳到支付页，
#   继续点就会落在支付页上（万一点到「取消订单」这单就没了）。
#   所以先看页面：已经离开下单页就收手；还在下单页说明提交失败，再补几刀。
F=$(act)
case "$F" in
  *DmOrderActivity*|*ultron.view.activity*|*PayActivity*|*OrderDetail*|*tradeorder*)
    echo "$(now_ms) submitted-stop" >> {LOG}
    ;;
  *)
    echo "$(now_ms) submit-retry" >> {LOG}
    j=0
    while [ $j -lt 5 ]; do
      echo "$(now_ms) submit$j" >> {LOG}
      input tap {BX} {BY}
      j=$((j+1))
      sleep 0.25
    done
    ;;
esac
"""
    else:
        # ★ 没加 --submit -> **不点「立即提交」**，停在提交前（不生成订单）。
        #   2026-12-07 修：老代码提交段是无条件加上的，
        #   `submit` 参数只用来打印文案 -> 「不带 --submit 也真下单」。
        body += f"""echo "$(now_ms) stop-before-submit" >> {LOG}
# 没有 --submit -> 停在「立即提交」之前，不生成订单
"""
    body += f"""echo "$(now_ms) t-end" >> {LOG}
"""

    print(f"\n开抢时刻 {at}   提前量 {lead:.2f}s   设备端目标 {target_dev_ms}")
    print(f"坐标: 立即购票/确定/提交 ({BX},{BY})"
          + (f"   主动选档 ({pick_x},{pick_y})" if pick else "   不主动选档"))
    if dry_run:
        print("(dry-run：不下发)")
        return 0

    local = str(Path(__file__).resolve().parent.parent / "scripts" / "_grab2_device.sh")
    Path(local).parent.mkdir(parents=True, exist_ok=True)
    io.open(local, "w", encoding="utf-8", newline="\n").write(body)
    # ★ 先杀掉旧脚本进程（重复部署时旧进程还在跑 -> 两个脚本同时点，
    #   日志交错、t-end 出现多次 —— 2026-12-07 实测）
    _shell(serial, "pkill -f grab2.sh")
    time.sleep(0.4)
    _shell(serial, f"rm -f {LOG}")
    subprocess.run(["adb", "-s", serial, "push", local, SH], capture_output=True, timeout=25)
    _shell(serial, f"chmod 755 {SH}")

    # ★★ 下发前**语法自检**（`sh -n` 只解析不执行）。
    #   2026-12-07 教训：1.0 那边脚本语法错误（case 分支被复制了一份），
    #   脚本第 40 行就退出 —— 表现和「dumpsys 卡死」一模一样，
    #   白排查了三轮。所以两边都加这道保险。
    chk = _shell(serial, f"sh -n {SH}")
    if chk.strip():
        print("✗ 设备端脚本**语法错误**，已中止（不部署，免得白等）")
        print(f"   {chk.strip()}")
        print(f"   本地文件: {local}")
        return 3

    # ★ 必须用 setsid + </dev/null（2026-12-11 实测）：
    #   `nohup {SH} >/dev/null 2>&1 &` 的进程**起来就死** ——
    #   adb shell 的父 shell 退出时 adbd 会把它启动的后台子进程一起收掉。
    #   setsid 新建独立 session，adbd 收不掉（见 manual.py 里的详细实测）。
    subprocess.run(["adb", "-s", serial, "shell",
                    f"setsid {SH} </dev/null >/dev/null 2>&1 &"],
                   capture_output=True, timeout=10)
    time.sleep(0.8)

    # 读回校验
    got = _shell(serial, f"head -3 {SH}")
    m = re.search(r"^T=(\d+)", got, re.M)
    if not m or int(m.group(1)) != target_dev_ms:
        print("✗ 下发校验失败：设备端目标时刻不对")
        return 3

    # ★ 心跳校验：脚本一启动就会写 "script-armed"。
    #   没有它 = 脚本**根本没跑起来**（1.0 manual 那边因为缺这个，
    #   RMX5090 白等了 24 分钟还以为部署成功了）。
    time.sleep(0.5)
    log_now = _shell(serial, f"cat {LOG}")
    if "script-armed" not in log_now:
        print("✗ 下发校验失败：脚本没写心跳（script-armed）—— 脚本没真正跑起来")
        print(f"   日志内容: {log_now.strip()[:200] or '(空)'}")
        print("   手机可能息屏/锁屏、或 adb 连接不稳 —— 重新插线后再试")
        return 3

    print("✓ 设备端脚本已下发并校验通过"
          f"（目标 {target_dev_ms}，距触发 {(target_dev_ms - int(_shell(serial, 'date +%s%3N')))/1000:.1f}s）")

    # ---------- 限流重试（2.0 补上：1.0 有，2.0 之前漏了）----------
    # 大麦限流会弹「抢票人数太多啦，继续尝试别放弃」：
    #   * **不要点「继续尝试」**（点了会退回详情页 = 丢掉排队位置）
    #   * 正确做法：留在原地继续点；被弹回详情页就再点一次「立即购票」重新排队
    if retry_on_limit and not dry_run:
        import threading

        def _retry_loop():
            wait_to = target.timestamp() - 0.15
            while time.time() < wait_to:
                time.sleep(0.1)
            print(f"\n(限流重试已开，{time.strftime('%H:%M:%S')} 起盯，"
                  f"窗口 {retry_window:.0f}s)")
            end = time.time() + float(retry_window)
            last_act = ""
            while time.time() < end:
                time.sleep(0.22)
                try:
                    cur = _activity(serial)
                except Exception:  # noqa: BLE001
                    continue
                # 1) 弹窗挡路 -> 点掉它（但别点「继续尝试」）
                try:
                    if u2.connect(serial).textContains("抢票人数").exists:
                        print(f"  [{time.strftime('%H:%M:%S')}] 限流弹窗 -> 点掉")
                        for t in ("知道了", "我知道了", "确认并知晓"):
                            try:
                                n = u2.connect(serial).textContains(t)
                                if n.exists:
                                    n.click()
                                    break
                            except Exception:  # noqa: BLE001
                                pass
                        time.sleep(0.4)
                except Exception:  # noqa: BLE001
                    pass
                if cur == last_act:
                    continue
                last_act = cur
                if any(k.lower() in cur.lower() for k in ACT_DETAIL):
                    print(f"  [{time.strftime('%H:%M:%S')}] 回到详情页 -> 重新点「立即购票」")
                    try:
                        Device.connect(serial=serial).tap(bx, by)
                    except Exception:  # noqa: BLE001
                        pass
                elif any(k.lower() in cur.lower() for k in ACT_ORDER):
                    print(f"  [{time.strftime('%H:%M:%S')}] 到达下单页")
                    return

        threading.Thread(target=_retry_loop, daemon=True).start()

    # ---------- 等触发 + 观测 ----------
    watcher = ConnWatcher(serial) if observe else None
    th = None
    if watcher is not None:
        import threading

        th = threading.Thread(target=watcher.run, args=(time.time() + 25,), daemon=True)
        th.start()

    while time.time() < target.timestamp() - 1:
        time.sleep(0.2)
        if clock_sync and int(time.time()) % 30 < 1:
            _shell(serial, "settings put global auto_time 1")

    time.sleep(12)
    log = _shell(serial, f"cat {LOG}")
    lines = [l for l in log.splitlines() if l.strip()]
    base = int(target.timestamp() * 1000)

    print("\n===== 2.0 时序 =====")
    stages = {}
    for l in lines:
        p = l.split()
        if not p or not p[0].isdigit():
            continue
        ts = int(p[0])
        tag = p[1] if len(p) > 1 else ""
        off = ts - base
        if tag.startswith("tap"):
            n = int(tag[3:]) if tag[3:].isdigit() else 0
            if n < 4 or n % 10 == 0:
                print(f"  {tag:12s} {off:+7d} ms")
            stages.setdefault("最后一次点击", off)
        else:
            print(f"  ★ {tag:12s} {off:+7d} ms")
            stages[tag] = off
    print("\n===== 阶段耗时 =====")
    if "reached-order" in stages:
        print(f"  T0 → 进下单页   {stages['reached-order']:+d} ms")
        if "step-submit" in stages:
            print(f"  T0 → 点提交     {stages['step-submit']:+d} ms")
    print(f"  T0 → 最后一次点击 {stages.get('最后一次点击', 0):+d} ms")
    print(f"\n结束页面: {_activity(serial)}")
    if observe and watcher is not None:
        print("\n===== 请求观测 =====")
        print(watcher.report(base))
    if not submit:
        print("（没点「立即提交」—— 未生成订单）")
    return 0
