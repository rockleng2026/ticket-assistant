"""命令行入口。

常用命令：
  python -m gpiao doctor                      # 环境体检
  python -m gpiao init <name>                 # 生成配方骨架
  python -m gpiao inspect                     # 列出当前页可定位节点
  python -m gpiao record -r recipes/x.yaml -t buy_button   # 标定控件
  python -m gpiao arm   -r recipes/x.yaml    # 只做开售前准备
  python -m gpiao run   -r recipes/x.yaml    # 准备 + 等待 + 到点抢
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time

from pathlib import Path
from typing import List, Optional

from . import clock
from .config import ConfigError, Recipe, load_recipe, save_recipe
from .device import (Device, DeviceError, adb_connect, device_label,
                     device_summary, list_devices, resolve_serial)
from .flow import FlowError, build_context, run_steps
from .logging_setup import RunRecorder, setup_logging
from .selectors import Target, build_targets, candidate_from_row, pick_candidate_interactive

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RECIPES = ROOT / "recipes"
RUNS_DIR = ROOT / "runs"


def fix_console() -> None:
    """Windows 默认 GBK 代码页，中文/符号会炸；统一切到 UTF-8。"""
    if sys.platform == "win32":
        try:
            import os

            os.system("chcp 65001 >nul 2>&1")
        except Exception:  # noqa: BLE001
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------- #
# doctor
# --------------------------------------------------------------------------- #


def _local_ips() -> str:
    """列出本机 IPv4，方便判断手机该用哪个网段连。"""
    try:
        import socket

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
        finally:
            sock.close()
    except Exception:  # noqa: BLE001
        return "?"


def cmd_connect(args) -> int:
    """真机无线 ADB 接入。

    1) 手机：设置 → 关于手机 → 连点「版本号」7 次进开发者选项
             → 打开「无线调试」→ 记下 IP:端口
    2) 首次要配对：  python -m gpiao connect --host <IP> --port <配对端口> --pair
    3) 正式连接：    python -m gpiao connect --host <IP> --port <调试端口>
    """
    host = args.host
    port = args.port
    if not host:
        print("请用 --host 指定手机 IP，例如 --host 192.168.1.23")
        return 1
    if not port:
        port = 5555
    target = f"{host}:{port}"

    if args.pair:
        code = args.code or input("请输入手机上的 6 位配对码: ").strip()
        if not code:
            print("没有配对码，已取消")
            return 1
        out = adb_run("pair", target, timeout=40)
        print(f"配对 {target}: {out}")
        if "successfully" not in out.lower() and "已成功" not in out:
            return 2
        print("\n配对成功。现在请用「无线调试」主界面显示的端口再执行一次：")
        print(f"  python -m gpiao connect --host {host} --port <调试端口>")
        return 0

    print(f"→ 连接 {target}")
    try:
        adb_connect(target)
    except DeviceError as exc:
        print(f"连接失败: {exc}")
        print("\n排查：")
        print("  · 手机和电脑必须在同一 WiFi")
        print("  · 手机「无线调试」已开启")
        print("  · 端口用对了（配对端口 ≠ 调试端口，调试端口会变）")
        print("  · 先执行 --pair 完成配对")
        return 2

    try:
        device = Device.connect(serial=target)
        w, h = device.screen().size
        print(f"✓ 已连接 {target}")
        print(f"  屏幕 {w}x{h}, 时钟偏差 {device.clock_skew():+.2f}s")
        print(f"  当前应用: {device.app_current()[0]}")
        print(f"  美团已安装: {'是' if device.package_installed('com.sankuai.meituan') else '否'}")
    except Exception as exc:  # noqa: BLE001
        print(f"连接成功但通信失败: {exc}")
        return 2
    return 0


def cmd_lockscreen(args) -> int:
    """锁屏开关 / 状态查询。

    ⚠ Android 限制：设备设了 PIN/图案/指纹（安全锁屏）时，
    `locksettings set-disabled` **不生效**（官方原话：只能在 Swipe 和 None 之间切）。
    这种情况下脚本靠下面三件事保证不熄屏：
        - screen_off_timeout = 最大值（屏幕永不熄灭 → keyguard 永不弹出）
        - stay_on_while_plugged_in = 1（充电常亮）
        - 开跑前自检发现被锁屏挡住就中止并提示手动解锁
    """
    device = _connect(None, args)
    locked = device.keyguard_showing()
    disabled = device.lock_screen_disabled()
    print(f"当前锁屏状态 : {'锁定中 ⚠' if locked else '未锁定 ✓'}")
    print(f"系统锁屏开关 : {'已关闭' if disabled else '启用中（PIN 等安全锁屏无法通过 ADB 关闭）'}")

    if args.enable or args.disable:
        out, state = device.set_lock_screen(enabled=args.enable)
        print(f"\n命令返回: {out}")
        if state == (args.enable is False):
            print("✓ 已生效")
        else:
            print("⚠ 未生效 —— 设备设了 PIN/图案/指纹时无法通过 ADB 关闭系统锁屏。")
            print("  脚本靠「屏幕永不熄灭 + 充电常亮 + 开跑前自检」来兜底。")
    return 0


def cmd_task(args) -> int:

    """任务管理：create / list / show / resume / run / rm。"""
    from . import task as taskmod

    root = ROOT
    action = args.task_action

    # ---------------- create ----------------
    if action == "create":
        platform = args.platform
        keyword = args.keyword
        name = args.name or keyword
        prices = []
        for chunk in (args.price or "").replace("，", ",").split(","):
            chunk = chunk.strip().replace("￥", "").replace("¥", "").replace("元", "")
            if chunk:
                prices.append(f"¥{chunk}" if chunk.isdigit() else chunk)
        if not prices:
            print("请用 --price 指定价格，例如 --price 680 或 --price 680,480")
            return 1

        sale_at = None
        if args.at:
            from .config import CST as _CST
            from .config import _parse_datetime

            sale_at = _parse_datetime(args.at, _CST)


        task_id = args.id or taskmod.slugify(f"{keyword}-{platform}")
        exists = (taskmod.tasks_dir(root) / f"{task_id}.json").exists()
        if exists and not args.force:
            print(f"任务 {task_id} 已存在，加 --force 覆盖")
            return 1

        from .platforms import build_recipe
        from .config import save_recipe

        task = taskmod.Task(
            id=task_id,
            name=name,
            platform=platform,
            status="created",
            created_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            schedule=taskmod.Schedule(
                sale_at=sale_at,
                prepare_lead_minutes=int(args.prepare_lead),
                lead_seconds=float(args.lead),
            ),
            target={
                "keyword": keyword,
                "show_name": name,
                "city": args.city,
                "result_match": args.result_match or None,
                "session": args.session or None,
            },
            params={
                "tier_priority": prices,
                "quantity": int(args.qty),
                "attendees": int(args.attendees if args.attendees is not None else args.qty),
                "attendees_filled": bool(args.attendees_filled),
            },
            recipe=str(taskmod.recipe_path(root, task_id).relative_to(root)).replace("\\", "/"),
        )

        # 按平台模板生成配方，并把任务参数同步进去
        # （价格优先级要同时写进 loop 里的 select_tier.priority）
        recipe = build_recipe(platform, name, keyword, args.city or "")
        taskmod.apply_params_to_recipe(recipe, task)
        rpath = taskmod.recipe_path(root, task_id)
        save_recipe(recipe, rpath)

        task.log("created")
        p = taskmod.save_task(root, task)
        print(f"✓ 任务已创建: {task_id}")
        print(f"  任务文件 {p.relative_to(root)}")
        print(f"  配方文件 {task.recipe}")
        print(f"  开售时间 {task.sale_text()}  |  距开抢 {task.countdown_text()}")
        print(f"  价格 {' > '.join(prices)}  |  数量 {task.params['quantity']} 张"
              f"  |  观演人 {task.params['attendees']} 位")
        print(f"  观演人预填: {'已预填' if task.params['attendees_filled'] else '未预填'}")

        print(f"\n开抢前 1 小时执行：  python -m gpiao task resume {task_id}")
        return 0

    # ---------------- list ----------------
    if action == "list":
        tasks = taskmod.list_tasks(root)
        if not tasks:
            print("还没有任务。用 `gpiao task create --help` 看怎么建。")
            return 0
        print(f"{'ID':<26} {'状态':<9} {'开售时间':<21} {'倒计时':<16} 名称")
        print("-" * 100)
        for t in tasks:
            print(f"{t.id:<26} {t.status:<9} {t.sale_text():<21} {t.countdown_text():<16} {t.name}")
        return 0

    # ---------------- show ----------------
    if action == "show":
        t = taskmod.load_task(root, args.task_id)
        print(t.describe())
        print(f"    距开抢 {t.countdown_text()}")
        if t.history:
            print("    历史:")
            for h in t.history[-10:]:
                print(f"      {h.get('ts')} {h.get('event')}")
        return 0

    # ---------------- resume / run ----------------
    if action in ("resume", "run"):
        t = taskmod.load_task(root, args.task_id)
        # 任务参数同步回配方
        taskmod.bind_recipe(root, t)
        recipe = load_recipe(Path(root) / t.recipe)

        # 「生成订单」和「付款」默认关闭，必须显式开启
        if getattr(args, "submit", False):
            recipe.submit_order = True
        if getattr(args, "auto_pay", False):
            recipe.auto_pay = True
            recipe.submit_order = True
        if not recipe.submit_order:
            print("  （本次不会点「立即支付」—— 加 --submit 才生成订单）")


        print(f"▶ 任务 {t.id}")
        print(f"  {t.name}")
        print(f"  开售 {t.sale_text()}  |  距开抢 {t.countdown_text()}")
        print(f"  价格 {' > '.join(t.params.get('tier_priority', []))}"
              f"  |  数量 {t.params.get('quantity')} 张")
        if not t.params.get("attendees_filled"):
            print("  ⚠ 观演人未标记为已预填 —— 实名制演唱会会卡在支付前一步")


        # resume：开抢前 prepare_lead_minutes 分钟就该把设备摆好
        if action == "resume" and t.schedule.sale_at and not args.arm_only:
            import datetime as _dt

            from .config import CST as _CST

            now = _dt.datetime.now(_dt.timezone.utc).astimezone(_CST)
            prepare_at = t.schedule.sale_at - _dt.timedelta(minutes=t.schedule.prepare_lead_minutes)

            if now < prepare_at:
                wait_s = (prepare_at - now).total_seconds()
                print(f"\n  还没到准备时间（{prepare_at.strftime('%m-%d %H:%M')} 开始准备）")
                print(f"  现在 {now.strftime('%m-%d %H:%M')}，需要等 {wait_s / 3600:.1f} 小时")
                print("  → 到了再执行一次 `gpiao task resume <id>`；")
                print("    或加 --wait-now 让脚本在这里一直等到准备时间")
                if not args.wait_now:
                    return 0
                print("  等待中…")
                while _dt.datetime.now(_dt.timezone.utc).astimezone(_CST) < prepare_at:
                    time.sleep(30)


        recorder = taskmod.evidence_dir(root, t.id, action)
        setup_logging(args.verbose, RUNS_DIR / "gpiao.log")
        device = _connect(recipe, args)
        device.recorder = recorder
        ctx = build_context(device, recipe)
        t.status = "armed"
        t.log("armed")
        taskmod.save_task(root, t)

        # 开跑前自检：锁屏 / 登录 / 时钟
        print("\n▶ 开跑前自检")
        ok = True
        locked = device.keyguard_showing()
        if locked:
            print("  ✗ 手机处于锁屏状态 —— 脚本看不到界面，所有点击都会失效")
            print("    解锁手机，或执行：python -m gpiao lockscreen --disable")
            ok = False
        else:
            print("  ✓ 无锁屏阻挡")
        try:
            skew = device.clock_skew()
            if abs(skew) > 1.5:
                print(f"  ⚠ 设备时钟与电脑相差 {skew:+.2f}s（只影响 App 自己显示的倒计时，")
                print("     不影响脚本触发 —— 脚本用的是电脑的 NTP 时钟）")
            else:
                print(f"  ✓ 设备时钟偏差 {skew:+.2f}s（脚本触发用电脑 NTP 时钟）")
        except Exception:  # noqa: BLE001
            pass
        if not ok and not args.force:
            print("\n自检未通过，已中止。确认无误可加 --force 强行继续。")
            return 2

        print("\n▶ 准备阶段")

        try:
            ok_pre = run_steps(ctx, recipe.steps, phase="pre")
        except Exception as exc:  # noqa: BLE001
            print(f"\n⛔ 准备阶段中止: {exc}")
            print("   上膛没有成功 —— 绝不能在错误的位置上开抢。")
            return 2
        if not ok_pre:
            print("\n⛔ 准备阶段未通过（可加 --force 强行继续）")
            if not args.force:
                return 2
        device.screenshot("armed")
        t.status = "armed"
        t.log("armed_ok")
        taskmod.save_task(root, t)

        if args.arm_only:
            print("\n✅ 准备阶段完成（--arm-only：不进入等待与抢购）")
            print(f"证据目录: {recorder.dir}")
            for line in ctx.trace:
                print(f"  · {line}")
            return 0

        plan = clock.build_plan(recipe.sale.at, recipe.sale.lead_seconds,
                                 recipe.sale.prep_lead_seconds)
        print(f"\n▶ {plan.describe()}")
        if args.skip_wait:
            print("  --skip-wait：立即触发")
            plan.fire_epoch = clock.now().timestamp()
        from .flow import make_keepalive, run_fire

        clock.count_down(plan, print, keepalive=make_keepalive(ctx))

        print("\n▶ 触发阶段")
        run_fire(ctx, plan)
        device.screenshot("after-fire")
        t.status = "fired"
        t.log("fired")
        taskmod.save_task(root, t)

        print("\n✅ 流程结束")
        print(f"证据目录: {recorder.dir}")
        for line in ctx.trace:
            print(f"  · {line}")
        return 0

    # ---------------- rm ----------------
    if action == "rm":
        taskmod.delete_task(root, args.task_id)
        print(f"已删除任务 {args.task_id}")
        return 0

    return 1


def cmd_doctor(args) -> int:
    print("=" * 62)
    print(" gpiao 诊断")
    print("=" * 62)

    print("\n[1] Python / 依赖")
    import uiautomator2 as u2

    print(f"    uiautomator2 : {getattr(u2, '__version__', '?')}")
    try:
        import adbutils

        print(f"    adbutils     : {getattr(adbutils, '__version__', '?')}")
    except Exception:  # noqa: BLE001
        print("    adbutils     : 缺失")

    print("\n[2] ADB 设备")
    devices = list_devices()
    if not devices:
        print("    ✗ 没有在线设备")
        print("      - 模拟器：启动后执行  adb connect 127.0.0.1:5555")
        print("      - 真机  ：python -m gpiao connect --host <手机IP> --port <端口>")
    else:
        for info in device_summary():
            print(
                f"    ✓ {info['serial']:<24} {info['brand']} {info['model']} "
                f"Android {info['android']} (SDK {info['sdk']}, {info['abi']})"
            )
    if not any(":" in d for d in devices):
        print("    (提示: 没有无线设备。真机请用 `python -m gpiao connect --host <IP> --port <端口>`)")
    print(f"    本机 WiFi IP: {_local_ips()}")

    print("\n[3] 设备可读性")
    for serial in devices:
        try:
            d = Device.connect(serial=serial)
            w, h = d.screen().size
            skew = d.clock_skew()
            print(f"    ✓ {serial}: 屏幕 {w}x{h}, 时钟偏差 {skew:+.2f}s")
            print(f"      当前应用: {d.app_current()[0]}")
            for pkg in ("com.sankuai.meituan", "cn.damai"):
                print(f"      {pkg}: {'已安装' if d.package_installed(pkg) else '未安装'}")
        except Exception as exc:  # noqa: BLE001
            print(f"    ✗ {serial}: {exc}")

    print("\n[4] 配方")
    if DEFAULT_RECIPES.exists():
        for p in sorted(DEFAULT_RECIPES.glob("*.y*ml")):
            try:
                r = load_recipe(p)
                print(f"    ✓ {p.name}: {r.name} | 开售 {r.sale.describe()}")
            except Exception as exc:  # noqa: BLE001
                print(f"    ✗ {p.name}: {exc}")
    else:
        print("    （还没有 recipes/ 目录，执行 `python -m gpiao init <名称>` 创建）")
    print()
    return 0


# --------------------------------------------------------------------------- #
# init
# --------------------------------------------------------------------------- #

TEMPLATE_STEPS = [
    {"action": "launch", "phase": "pre", "settle": 3.0},
    {"action": "search", "phase": "pre", "text": "", "entry": "search_entry"},
    {"action": "wait_text", "phase": "pre", "text": "演出"},
    {"action": "tap_text", "phase": "pre", "text": ""},
    {"action": "wait", "phase": "pre", "target": "buy_button", "timeout": 30},
    {"action": "burst", "phase": "fire", "target": "buy_button", "until": "order_confirm",
     "window": 6.0, "interval_ms": 180},
    {"action": "stop", "phase": "post", "message": "已提交订单，请手动完成支付"},
]


def cmd_init(args) -> int:
    out = Path(args.output) if args.output else DEFAULT_RECIPES / f"{args.name}.yaml"
    if out.exists() and not args.force:
        print(f"已存在 {out}，加 --force 覆盖")
        return 1
    recipe = Recipe.from_dict(
        {
            "name": args.name,
            "platform": "meituan",
            "concert": {"name": "", "search_keyword": "", "session": None, "tier": None, "quantity": 1},
            "sale": {"at": "2026-01-01 12:00:00", "lead_seconds": 1.2, "burst_seconds": 6.0},
            "device": {},
            "selectors": {
                "search_entry": {"candidates": [{"text": "搜索"}, {"descContains": "搜索"}]},
                "buy_button": {"candidates": [{"text": "立即购买"}, {"textContains": "购买"}],
                               "aliases": []},
            },
            "steps": TEMPLATE_STEPS,
        }
    )
    save_recipe(recipe, out)
    print(f"已生成配方: {out}")
    return 0


# --------------------------------------------------------------------------- #
# 设备连接
# --------------------------------------------------------------------------- #


def _connect(recipe: Optional[Recipe], args) -> Device:
    serial = getattr(args, "serial", None)
    connect_to = getattr(args, "connect", None)
    if recipe is not None:
        serial = serial or recipe.device.serial
        connect_to = connect_to or recipe.device.connect
    if connect_to:
        print(f"→ 连接 {connect_to}")
        adb_connect(connect_to)
        serial = connect_to
    device = Device.connect(serial=serial)
    print(f"✓ 设备已连接: {device.serial}  屏幕 {device.screen().size}")
    if recipe is None or recipe.device.auto_prepare:
        device.prepare()
    return device


# --------------------------------------------------------------------------- #
# inspect / record
# --------------------------------------------------------------------------- #


def cmd_inspect(args) -> int:
    device = _connect(None, args)
    device.prepare()
    device.wake_up()
    rows = pick_candidate_interactive(device)
    if not rows:
        print("当前页面没有可定位节点（可能是空白页或 WebView）")
    print("\n提示：这些节点来自 uiautomator dump；若目标在 WebView 内，dump 可能为空。")
    return 0


def cmd_record(args) -> int:
    recipe = load_recipe(Path(args.recipe))
    device = _connect(recipe, args)
    device.prepare()
    device.wake_up()

    rows = pick_candidate_interactive(device)
    if not rows:
        print("没有可标定的节点")
        return 1

    print("\n输入要标定的节点编号（例如 12），或输入别名（逗号分隔，如 12,立即购买,马上抢）：")
    raw = input("> ").strip()
    if not raw:
        print("已取消")
        return 1

    parts = [p.strip() for p in raw.replace("，", ",").split(",") if p.strip()]
    aliases: List[str] = []
    if parts and parts[0].isdigit():
        idx = int(parts[0])
        if idx < 0 or idx >= len(rows):
            print(f"编号超出范围 (0-{len(rows) - 1})")
            return 1
        aliases = parts[1:]
    else:
        print("只接受编号开头的输入")
        return 1

    row = rows[idx]
    spec = candidate_from_row(row, device.screen().size, aliases)
    recipe.selectors[args.target] = spec
    save_recipe(recipe, Path(args.recipe))
    print(f"\n✓ 已标定 {args.target} -> {json.dumps(spec, ensure_ascii=False)}")
    print(f"  写入 {args.recipe}")
    return 0


# --------------------------------------------------------------------------- #
# arm / run
# --------------------------------------------------------------------------- #


def cmd_arm(args) -> int:
    recipe = load_recipe(Path(args.recipe))
    if not args.yes:
        from .ask import ask, save as save_ask

        recipe, cont = ask(recipe, interactive=True)
        if not cont:
            print("已取消")
            return 1
        save_ask(recipe, Path(args.recipe))
    recorder = RunRecorder(RUNS_DIR, tag="arm")
    setup_logging(args.verbose, RUNS_DIR / "gpiao.log")
    device = _connect(recipe, args)
    device.recorder = recorder
    ctx = build_context(device, recipe)
    device.event("arm_start", recipe=recipe.name)
    ok = run_steps(ctx, recipe.steps, phase="pre")
    device.screenshot("arm-end")
    print("\n准备阶段完成。")
    print(f"证据目录: {recorder.dir}")
    if not ok:
        print("⚠ 有步骤失败，请检查上面的日志与截图")
    return 0 if ok else 2


def cmd_run(args) -> int:
    recipe = load_recipe(Path(args.recipe))
    if recipe.sale.at is None:
        print("配方没有设置 sale.at，无法定时触发")
        return 1

    # 「生成订单」和「付款」都是真金白银，默认关闭，必须显式开启
    if getattr(args, "submit", False):
        recipe.submit_order = True
    if getattr(args, "auto_pay", False):
        recipe.auto_pay = True
        recipe.submit_order = True


    # 开跑前确认 价格 / 数量 / 观演人
    if not args.yes:
        from .ask import ask, save as save_ask

        recipe, cont = ask(recipe, interactive=True)
        if not cont:
            print("已取消")
            return 1
        save_ask(recipe, Path(args.recipe))

    recorder = RunRecorder(RUNS_DIR, tag="run")
    setup_logging(args.verbose, RUNS_DIR / "gpiao.log")
    device = _connect(recipe, args)
    device.recorder = recorder
    ctx = build_context(device, recipe)
    device.event("run_start", recipe=recipe.name, sale_at=recipe.sale.describe())

    print("\n▶ 准备阶段")
    run_steps(ctx, recipe.steps, phase="pre")
    device.screenshot("armed")

    plan = clock.build_plan(recipe.sale.at, recipe.sale.lead_seconds,
                             recipe.sale.prep_lead_seconds)
    print(f"\n▶ {plan.describe()}")
    print(f"  当前时间 {clock.now().strftime('%Y-%m-%d %H:%M:%S')} (北京时间)")

    if args.skip_wait:
        print("  --skip-wait：立即触发")
        plan.fire_epoch = clock.now().timestamp()

    # count_down 一直等到 fire_epoch（含提前量），fire_now 再做精唤醒，
    # 这里绝不能再等一次，否则会白白迟到一个 lead_seconds。
    clock.count_down(plan, print)

    from .flow import run_fire

    print("\n▶ 触发阶段")
    run_fire(ctx, plan)
    device.screenshot("after-fire")

    print("\n✅ 流程结束")
    print(f"证据目录: {recorder.dir}")
    for line in ctx.trace:
        print(f"  · {line}")
    return 0


def cmd_setup(args) -> int:
    """新设备接入向导。"""
    from .setup import run_setup

    return run_setup(calibrate=bool(getattr(args, "calibrate", False)),
                     serial=getattr(args, "serial", "") or "")


def cmd_tiers(args) -> int:
    """标定票价页的票档位置（给「指定档位」抢票用）。

    用法（最常用）：
        python -m gpiao tiers --out tiers.json --shot
        -> 打印每档坐标，并生成一张**画了序号的截图**，
           看图就知道 #2 是 ¥999 那一档（票档名是 canvas 画的，程序读不到）

    只给这台设备标定并存成「按机型」的文件（推荐，新手机接入用）：
        python -m gpiao tiers --device
    """
    import io as _io
    import json as _json

    from .calibrate import attach_prices, list_tiers
    from .device import resolve_serial

    serial = resolve_serial(args.serial)
    # ★ 标定必须用**顶部基准** —— 实点时脚本会先 swipe 回顶部，
    #   两边基准不一致的话坐标全偏（2026-12-07 22:45 实测踩过：
    #   标定时在顶部、开抢时页面已滚到别处 -> 点在空白区 -> 底部 ¥0）。
    do_scroll = not getattr(args, "no_scroll_top", False)
    data = list_tiers(serial=serial, do_scroll=do_scroll)
    data["serial"] = serial

    if getattr(args, "learn", False):
        return _learn_digit_templates(serial, data)

    # 用户直接给价格（可选，不是必须的）：--prices 330,380,580
    prices = _parse_price_list(getattr(args, "prices", ""))
    if prices:
        if len(prices) != len(data["tiers"]):
            print(f"✗ --prices 给了 {len(prices)} 个价格，但页面上有 "
                  f"{len(data['tiers'])} 档 —— 数量对不上")
            return 2
        for t, p in zip(data["tiers"], prices):
            t["price"] = p
        print(f"已按 --prices 填入价格: {prices}")
    else:
        # 票档名是 canvas 画的，XML 读不到 -> 尝试从截图认（认不出不影响坐标）
        try:
            attach_prices(serial, data["tiers"])
        except Exception:  # noqa: BLE001
            pass

    from .device import _model_of
    model = _model_of(serial)
    data["model"] = model

    # ★ 自动读价格：逐档点一下，读底部 tv_price（最后点回原档恢复预约）
    if getattr(args, "auto_price", False) and data["tiers"]:
        from .tierprice import auto_read_prices
        print("自动读价格中（会临时改动「去设置」的预约，读完自动恢复）...")
        try:
            prices, restored = auto_read_prices(serial, data["tiers"],
                                                verbose=True)
            for t, p in zip(data["tiers"], prices):
                t["price"] = p
            print(f"  {restored}")
        except Exception as exc:  # noqa: BLE001
            print(f"  ⚠ 自动读价格失败：{exc}")

    print(f"设备: {device_label(serial)}   机型: {model}")
    print(f"档位数: {len(data['tiers'])}")
    for t in data["tiers"]:
        price = t.get("price")
        mark = {True: "可售", False: (t.get("tag") or "不可售"),
                None: (t.get("tag") or "待开售")}[t["sellable"]]
        pstr = f"¥{price}" if price else "  (价格看截图)"
        print(f"  #{t['index']}  点({t['x']},{t['y']})   {pstr:>12s}   {mark}")

    if not data["tiers"]:
        print()
        print(f"✗ 没有识别出票档：{data.get('error', '未知原因')}")
        print("  · 必须在**票价页**做（详情页点「立即购票」之后）")
        print("  · 大麦改版会改 resource-id，届时用 `gpiao inspect` 重新定位")
        return 2

    # ---------- 标注截图（关键：让用户看图对上号）----------
    shot_path = ""
    try:
        from .tiertext import screenshot
        from .tiershot import annotate
        img = screenshot(serial)
        if img is not None:
            shot_path = f"tiers_{model}.png" if model else "tiers.png"
            got = annotate(img, data["tiers"], shot_path)
            if got:
                print()
                print(f"标注截图 -> {got}")
                print("  ★ 看图确认「#N」对应哪个价格：抢票时 --tier-index N 就选它")
    except Exception as exc:  # noqa: BLE001
        print(f"⚠ 生成标注截图失败（不影响坐标）：{exc}")

    if not do_scroll:
        print()
        print("  ⚠ 没滚到顶部（--no-scroll-top）—— 坐标基准与实点时不一致，慎用")

    # ---------- 存盘 ----------
    out = getattr(args, "out", "") or ""
    if getattr(args, "device", False) or not out:
        out = f"tiers/tiers_{model}.json" if model else "tiers/tiers.json"
        print(f"（按机型保存）")
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        _io.open(out, "w", encoding="utf-8", newline="\n").write(
            _json.dumps(data, ensure_ascii=False, indent=2))
        print(f"已保存 -> {out}")
        # 另存一份到默认位置，抢票时按机型自动找
        try:
            from .tiertext import _model_of
            per = Path("tiers") / f"tiers_{model}.json"
            if str(Path(out)) != str(per):
                per.parent.mkdir(parents=True, exist_ok=True)
                _io.open(per, "w", encoding="utf-8", newline="\n").write(
                    _json.dumps(data, ensure_ascii=False, indent=2))
                print(f"已保存 -> {per}（按机型，抢票时自动匹配）")
        except Exception:  # noqa: BLE001
            pass
    return 0


def _parse_price_list(text: str):
    """解析 --prices "330,380,580" -> ["330","380","580"]。"""
    out = []
    for chunk in (text or "").replace("，", ",").replace("、", ",").split(","):
        chunk = chunk.strip().replace("¥", "").replace("￥", "").replace("元", "")
        if chunk:
            out.append(chunk)
    return out


def _learn_digit_templates(serial: str, data: dict) -> int:
    """交互式标定数字模板。

    流程：打印每档 -> 用户输入该档价格 -> 脚本把切出的数字块跟价格对齐，
         生成模板存到 gpiao/data/digits_<机型>.npz。
    之后 `gpiao tiers` 就能自动读价格。

    ★ 模板**按机型分文件**：不同厂商 ROM 的字体渲染不一样，
      混用会认错价格（实测 Mate30 的「8」和 RMX5090 的「8」相似度只有 0.95，
      拿 Mate30 的模板去认 RMX5090 会把 980 认成 880）。
    """
    from . import tiertext

    tiers = data.get("tiers") or []
    if not tiers:
        print("没有票档，先在票价页跑一次 gpiao tiers")
        return 2

    model = tiertext._model_of(serial)
    img = tiertext.screenshot(serial)
    if img is None:
        print("✗ 截屏失败")
        return 2

    tpl = tiertext.load_digit_templates(model)
    print(f"设备型号: {model}   已有模板: {''.join(sorted(tpl)) or '(无)'}")
    print("请按页面显示的顺序输入每一档的售价（直接回车跳过该档）：")
    prices = []
    for t in tiers:
        raw = input(f"  #{t['index']} 售价？> ").strip()
        raw = raw.replace("¥", "").replace("￥", "").replace("元", "").replace(",", "")
        prices.append(raw if raw.isdigit() else "")

    tpl, learned = tiertext.learn_from_screenshot(img, tiers, prices, tpl)
    ok = sum(1 for x in learned if x)
    if ok:
        tiertext.save_digit_templates(tpl, model)
        print(f"\n✓ 学到 {ok}/{len(tiers)} 档，已保存模板: "
              f"{tiertext.digit_templates_path(model)}")
        print("  覆盖数字: " + "".join(sorted(tpl)))
    else:
        print("\n没有学到任何数字")
    return 0


def cmd_scale(args) -> int:
    """把在参考设备上标定的坐标换算到当前设备（按分辨率比例）。

    例：在 1264x2780 的机器上标定出 (798,2613)，
        换算到 1080x2340 -> (682, 2205)。

    ⚠ 比例换算只是**近似**：不同机型的系统栏/导航栏高度不同，
       最终仍建议在目标设备上用 `gpiao tiers` 实测一遍。
       （现在能自动读本机分辨率，不用手填了。）
    """
    from .calibrate import _screen_size

    if args.from_width and args.from_height:
        ref_w, ref_h = args.from_width, args.from_height
    else:
        # 没给源分辨率 -> 问当前连着的设备要（最常见用法：拿本机当源）
        ref_w, ref_h = _screen_size(resolve_serial(args.serial))
    print(f"参考分辨率 {ref_w}x{ref_h} -> 目标 {args.width}x{args.height}")
    items = []
    for part in args.coords.replace("|", ";").split(";"):
        part = part.strip()
        if not part:
            continue
        x, y = (int(v) for v in part.split(","))
        nx = int(round(x * args.width / ref_w))
        ny = int(round(y * args.height / ref_h))
        items.append((x, y, nx, ny))
        print(f"  ({x},{y}) -> ({nx},{ny})")
    if args.out:
        io.open(args.out, "w", encoding="utf-8", newline="\n").write(
            "\n".join(f"{nx},{ny}" for _, _, nx, ny in items))
        print(f"已保存 -> {args.out}")
    return 0


def cmd_calibrate(args) -> int:
    """标定票价页各档位的坐标与价格。"""
    from .calibrate import calibrate, save

    data = calibrate(serial=args.serial)
    save(args.out, data)
    return 0


def _parse_button(text: str):
    """解析 --button "x,y"。

    没给返回 None —— 表示**自动标定**（从当前页面 XML 读 btn_buy_view）。
    手动指定时才用写死的坐标：798,2613 是 RMX5090(1264x2780) 的，
    Mate 30(1080x2340) 是 682,2205。
    """
    if not text:
        return None
    x, y = (int(v) for v in text.replace(" ", "").split(","))
    return (x, y)


def cmd_grab2(args) -> int:
    """2.0 引擎入口。"""
    from .manual2 import run_grab2

    prio = []
    if getattr(args, "tier_priority", ""):
        prio = [p.strip() for p in args.tier_priority.replace("，", ",").split(",") if p.strip()]

    # ★ 设备 + 档位表：校验是不是**当前这台设备**标定的（防止用错表点错档）
    serial = resolve_serial(args.serial)
    from .device import _model_of
    model = _model_of(serial)
    tiers_file, problem = _resolve_tiers_for(serial, model,
                                             getattr(args, "tiers", "") or "",
                                             bool(getattr(args, "force", False)))
    if problem and not tiers_file:
        print(f"✗ {problem}")
        return 2
    if problem:
        print(f"⚠ {problem}")
    if not tiers_file:
        print("  · grab2 需要档位表才能选档；"
              "如果只想用官方预填写，请用 `gpiao manual`（不带 --tiers）")

    return run_grab2(
        at=args.at,
        serial=serial,
        show=args.show or "",
        submit=bool(args.submit),
        tiers_file=tiers_file,
        tier_priority=prio,
        tier_index=int(getattr(args, "tier_index", -1)),
        auto_sellable=bool(getattr(args, "auto_sellable", False)),
        retry_on_limit=not bool(getattr(args, "no_retry", False)),
        retry_window=float(getattr(args, "retry_window", 20.0)),
        button=_parse_button(getattr(args, "button", "")),
        clock_sync=not bool(getattr(args, "no_clock_sync", False)),
        observe=not bool(getattr(args, "no_observe", False)),
        lead=float(getattr(args, "lead", 0.05)),
        taps=int(getattr(args, "taps", 60)),
        tap_interval=float(getattr(args, "tap_interval", 0.05)),
        dry_run=bool(getattr(args, "dry_run", False)),
    )


def _resolve_tiers_for(serial: str, model: str, explicit: str,
                       force: bool = False):
    """决定用哪份档位表，并校验是否和当前设备匹配。

    返回 (路径 or "", 警告/错误信息)。
    """
    from .tiersfile import resolve_tiers_file
    return resolve_tiers_file(explicit, serial, model, force)


def cmd_manual(args) -> int:
    """人工就位 + 到点抢票（只做固定坐标点击，不做导航）。"""
    import datetime as _dt
    import io
    import json

    from .manual import DEFAULT_BUTTON, run_manual_grab

    if getattr(args, "check", False):
        from .manual import check_deployed

        return check_deployed(serial=resolve_serial(args.serial))

    at = args.at
    if not at and getattr(args, "in_seconds", None):
        at = (_dt.datetime.now() + _dt.timedelta(seconds=args.in_seconds)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    if not at:
        print("需要 --at 'YYYY-MM-DD HH:MM:SS' 或 --in <秒数>")
        return 1

    button = None
    if getattr(args, "button", None):
        button = _parse_button(args.button)

    # ★ 档位表：校验是不是**当前这台设备**标定的（防止用错表点错档）
    serial = resolve_serial(args.serial)
    from .device import _model_of
    model = _model_of(serial)
    explicit = getattr(args, "tiers", "") or ""
    tier_index = int(getattr(args, "tier_index", -1))
    tier_price = str(getattr(args, "tier_price", "") or "").replace("¥", "").replace("元", "")

    if not explicit and tier_index < 0 and not tier_price:
        # ---- 模式B：官方预填写，不碰档位 ----
        print("模式：官方预填写")
        print("  · 你在 App 里「去设置」配好场次/票档/张数/观演人，")
        print("    开售瞬间大麦会自动勾选 —— 脚本只负责点右下角「立即购票」")
        print("  · 不需要标定，也不会有任何副作用")
    else:
        tiers_file, problem = _resolve_tiers_for(serial, model, explicit,
                                                 bool(getattr(args, "force", False)))
        if problem and not tiers_file:
            print(f"✗ {problem}")
            return 2
        if problem:
            print(f"⚠ {problem}")
        # ★★ 档位表是**按场次**的 —— 必须校验演出名！
        #   2026-12-09 实测：用刘若英的档位表去抢张韶涵，
        #   坐标全错、序号也对不上 -> 点了 20 轮都白点。
        if tiers_file and getattr(args, "show", ""):
            try:
                tdata = json.loads(io.open(tiers_file, encoding="utf-8").read())
            except Exception:  # noqa: BLE001
                tdata = {}
            f_show = str(tdata.get("show") or "")
            if f_show:
                kw = args.show
                if kw not in f_show and f_show.find(kw) < 0:
                    print(f"✗ 档位表是**另一个演出**标定的：")
                    print(f"     档位表里的演出: {f_show}")
                    print(f"     你要抢的    : {kw}")
                    print("   档位坐标跟场次绑定，用错表会全部点空。")
                    print(f"   请重新标定: python -m gpiao tiers --device")
                    return 2
                print(f"✓ 档位表演出匹配: {f_show}")
        if tier_price:
            # 按**价格**选档 —— 不受序号/排布变化影响（最稳）
            try:
                data = json.loads(io.open(tiers_file, encoding="utf-8").read())
                hit = [t for t in (data.get("tiers") or [])
                       if str(t.get("price") or "") == tier_price]
            except Exception as exc:  # noqa: BLE001
                print(f"✗ 档位表读取失败: {exc}")
                return 2
            if not hit:
                have = [t.get("price") for t in (data.get("tiers") or [])]
                print(f"✗ 档位表里没有 ¥{tier_price} 这一档")
                print(f"   表里的价格: {[h for h in have if h]}")
                return 2
            if len(hit) > 1:
                print(f"⚠ ¥{tier_price} 有 {len(hit)} 档（{[(t.get('index'), t.get('x'), t.get('y')) for t in hit]}）"
                      f" —— 取第一个")
            tier_index = int(hit[0].get("index", 0))
            print(f"模式：按价格选档  (¥{tier_price} -> #{tier_index})")
        elif tier_index >= 0:
            print(f"模式：指定档位  (#{tier_index})")
        else:
            print("模式：阶梯式换档（逐档尝试）")

    return run_manual_grab(
        at=at,
        serial=serial,
        show=args.show or "",
        submit=bool(args.submit),
        button=button,
        sku_settle=float(args.sku_settle),
        order_settle=float(args.order_settle),
        wait_ready=float(args.wait_ready),
        dry_run=bool(getattr(args, "dry_run", False)),
        taps=int(getattr(args, "taps", 20)),
        tap_interval=float(getattr(args, "tap_interval", 0.05)),
        args_tiers_file=(explicit or ""),
        tier_index=tier_index,
        tier_price=tier_price,
        no_wait=bool(getattr(args, "no_wait", False)),
        lead=float(getattr(args, "lead", 0.05)),
        refresh_before_confirm=not bool(getattr(args, "no_refresh", False)),
        retry_on_limit=not bool(getattr(args, "no_retry", False)),
        retry_window=float(getattr(args, "retry_window", 20.0)),
    )


def cmd_fire(args) -> int:
    """设备已停在购买页，直接到点开抢。"""
    recipe = load_recipe(Path(args.recipe))
    recorder = RunRecorder(RUNS_DIR, tag="fire")
    setup_logging(args.verbose, RUNS_DIR / "gpiao.log")
    device = _connect(recipe, args)
    device.recorder = recorder
    ctx = build_context(device, recipe)
    plan = clock.build_plan(recipe.sale.at, recipe.sale.lead_seconds,
                             recipe.sale.prep_lead_seconds) if recipe.sale.at else None
    from .flow import run_fire

    if plan is None:
        plan = clock.build_plan(clock.now(), 0)
    from .flow import make_keepalive

    clock.count_down(plan, print, keepalive=make_keepalive(ctx))
    run_fire(ctx, plan)
    device.screenshot("after-fire")
    print(f"证据目录: {recorder.dir}")
    return 0


def cmd_dump(args) -> int:
    device = _connect(None, args)
    xml = device.u2.dump_hierarchy()
    out = Path(args.output) if args.output else (RUNS_DIR / "hierarchy.xml")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(xml, encoding="utf-8")
    print(f"已写入 {out}")
    return 0


def cmd_shot(args) -> int:
    device = _connect(None, args)
    out = Path(args.output) if args.output else (RUNS_DIR / "shot.png")
    out.parent.mkdir(parents=True, exist_ok=True)
    device.u2.screenshot().save(out)
    print(f"已保存 {out}")
    return 0


def cmd_tap(args) -> int:
    """一次性点击：按文本 / 无障碍描述 / 坐标。调试与初始化时很好用。"""
    device = _connect(None, args)
    if args.text:
        target = Target.from_dict("inline", {"text": args.text})
        ok = target.click(device, device.screen().size)
        print(f"点击文本 {args.text!r}: {'成功' if ok else '未找到'}")
        return 0 if ok else 2
    if args.contains:
        target = Target.from_dict("inline", {"textContains": args.contains})
        ok = target.click(device, device.screen().size)
        print(f"点击文本包含 {args.contains!r}: {'成功' if ok else '未找到'}")
        return 0 if ok else 2
    if args.desc:
        target = Target.from_dict("inline", {"descContains": args.desc})
        ok = target.click(device, device.screen().size)
        print(f"点击无障碍描述包含 {args.desc!r}: {'成功' if ok else '未找到'}")
        return 0 if ok else 2
    if args.x is not None and args.y is not None:
        device.click(args.x, args.y)
        print(f"点击坐标 ({args.x}, {args.y})")
        return 0
    print("请指定 --text / --contains / --desc / --x --y")
    return 1


def cmd_swipe(args) -> int:
    device = _connect(None, args)
    w, h = device.screen().size
    device.swipe(args.x1, args.y1, args.x2, args.y2, args.duration)
    print(f"滑动 ({args.x1},{args.y1}) -> ({args.x2},{args.y2})")
    return 0


# --------------------------------------------------------------------------- #
# argparse
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gpiao", description="演出票自动抢购助手")
    p.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("doctor", help="环境体检")
    sp.set_defaults(func=cmd_doctor)

    sp = sub.add_parser("connect", help="真机无线 ADB 连接/配对")
    sp.add_argument("--host", required=True, help="手机 IP")
    sp.add_argument("--port", default="5555", help="端口（无线调试主界面显示的端口）")
    sp.add_argument("--pair", action="store_true", help="执行配对（首次连接需要）")
    sp.add_argument("--code", help="6 位配对码，省略则交互输入")
    sp.set_defaults(func=cmd_connect)

    sp = sub.add_parser("lockscreen", help="锁屏状态查询 / 开关（无人值守跑必须解锁）")
    sp.add_argument("--disable", action="store_true", help="关闭系统锁屏（抓完票记得恢复）")
    sp.add_argument("--enable", action="store_true", help="恢复系统锁屏")
    sp.add_argument("--serial")
    sp.add_argument("--connect")
    sp.set_defaults(func=cmd_lockscreen)

    # ---------------- task ----------------
    sp = sub.add_parser("task", help="抢票任务：create / list / show / resume / run / rm")

    tsp = sp.add_subparsers(dest="task_action", required=True)

    c = tsp.add_parser("create", help="创建抢票任务（现在建，开抢前再来跑）")
    c.add_argument("--id", help="任务 id（默认按关键字生成）")
    c.add_argument("--platform", default="meituan", choices=["meituan", "damai"])
    c.add_argument("--name", help="演出名称")
    c.add_argument("--keyword", required=True, help="App 内搜索关键字")
    c.add_argument("--city", default="深圳")
    c.add_argument(
        "--session",
        help="场次标识（如 1月16日场次 / 2027-01-16）。"
        "多场次的演出用它来核对是不是要的那场",
    )
    c.add_argument(
        "--result-match",
        help="搜索结果里更精确的匹配串（如 MADLOVE:ULTRA），"
        "避免匹配到搜索框里刚输入的内容",
    )

    c.add_argument("--price", required=True, help="价格优先级，如 680 或 680,480,880")
    c.add_argument("--qty", type=int, default=1, help="购票数量")
    c.add_argument("--attendees", type=int, default=None, help="实名观演人位数（须等于票数）")
    c.add_argument(
        "--attendees-filled",
        action="store_true",
        help="确认实名观演人已在 App 里预填写完毕",
    )

    c.add_argument("--at", help="开售时间，如 2026-11-27 13:22:00")
    c.add_argument("--prepare-lead", type=int, default=60, help="开抢前多少分钟开始准备")
    c.add_argument("--lead", type=float, default=0.5, help="到点提前量（秒）")
    c.add_argument("--force", action="store_true")
    c.set_defaults(func=cmd_task)

    c = tsp.add_parser("list", help="列出所有任务")
    c.set_defaults(func=cmd_task)

    c = tsp.add_parser("show", help="查看任务详情")
    c.add_argument("task_id")
    c.set_defaults(func=cmd_task)

    c = tsp.add_parser("resume", help="继续任务：准备 -> 等待 -> 抢")
    c.add_argument("task_id")
    c.add_argument("--serial")
    c.add_argument("--connect")
    c.add_argument("--skip-wait", action="store_true", help="不等待，立即触发")
    c.add_argument("--wait-now", action="store_true", help="还没到准备时间就原地等待")
    c.add_argument("--arm-only", action="store_true", help="只做准备阶段，不等待不抢购")
    c.add_argument("--force", action="store_true", help="自检不通过也强行继续")
    c.add_argument("--submit", action="store_true", help="允许点「立即支付」生成订单（会锁票）")
    c.add_argument("--auto-pay", action="store_true", help="允许自动完成付款（会真的扣钱）")
    c.set_defaults(func=cmd_task)

    c = tsp.add_parser("run", help="立刻执行任务（不等准备时间）")
    c.add_argument("task_id")
    c.add_argument("--serial")
    c.add_argument("--connect")
    c.add_argument("--skip-wait", action="store_true")
    c.set_defaults(func=cmd_task)

    c = tsp.add_parser("rm", help="删除任务")
    c.add_argument("task_id")
    c.set_defaults(func=cmd_task)

    sp = sub.add_parser("init", help="生成配方骨架")
    sp.add_argument("name", help="配方名（也用作文件名）")
    sp.add_argument("-o", "--output", help="输出路径")
    sp.add_argument("--force", action="store_true")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("inspect", help="列出当前页可定位节点")
    sp.add_argument("--serial")
    sp.add_argument("--connect")
    sp.set_defaults(func=cmd_inspect)

    sp = sub.add_parser("record", help="标定控件并写入配方")
    sp.add_argument("-r", "--recipe", required=True, help="配方文件")
    sp.add_argument("-t", "--target", required=True, help="控件名")
    sp.add_argument("--serial")
    sp.add_argument("--connect")
    sp.set_defaults(func=cmd_record)

    sp = sub.add_parser("arm", help="只执行开售前准备")
    sp.add_argument("-r", "--recipe", required=True)
    sp.add_argument("--serial")
    sp.add_argument("--connect")
    sp.add_argument("--yes", "-y", action="store_true", help="跳过开跑前的参数问询")
    sp.set_defaults(func=cmd_arm)

    sp = sub.add_parser("run", help="准备 + 等待 + 到点抢")
    sp.add_argument("-r", "--recipe", required=True)
    sp.add_argument("--serial")
    sp.add_argument("--connect")
    sp.add_argument("--skip-wait", action="store_true", help="不等待，立即触发（演练用）")
    sp.add_argument("--yes", "-y", action="store_true", help="跳过开跑前的参数问询")
    sp.add_argument("--submit", action="store_true", help="允许点「立即支付」生成订单（会锁票）")
    sp.add_argument("--auto-pay", action="store_true", help="允许自动完成付款（会真的扣钱）")
    sp.set_defaults(func=cmd_run)


    sp = sub.add_parser("setup", help="新设备接入向导（自检 + 标定 + 检查）")
    sp.add_argument("--serial", default="", help="设备（默认自动选）")
    sp.add_argument("--calibrate", action="store_true",
                    help="顺便标定档位（要求当前在票价页）")
    sp.set_defaults(func=cmd_setup)

    sp = sub.add_parser("tiers", help="标定票价页的票档位置（给「指定档位」抢票用）")
    sp.add_argument("--serial", default="",
                    help="设备序列号（默认自动选：只有一台就用它，多台用上次那台）")
    sp.add_argument("--out", default="", help="顺便存成 json")
    sp.add_argument("--device", action="store_true",
                    help="只为**当前这台设备**标定，存成 tiers/tiers_<机型>.json")
    sp.add_argument("--shot", action="store_true",
                    help="生成画了序号的标注截图（看图确认 #N 是哪一档）")
    sp.add_argument("--auto-price", action="store_true",
                    help="自动读出每档价格（逐档点一下读底部价格，读完恢复预约）")
    sp.add_argument("--scroll-top", action="store_true",
                    help="（已默认开启）先滚到顶部再读")
    sp.add_argument("--no-scroll-top", action="store_true",
                    help="**不**滚到顶部，按当前滚动位置读（与实点基准不一致，慎用）")
    sp.add_argument("--learn", action="store_true",
                    help="交互标定数字模板（输入各档价格，之后能自动读出价格）")
    sp.add_argument("--prices", default="",
                    help="直接指定各档价格（逗号分隔，按页面从上到下的顺序）"
                         "：--prices 330,380,580,680,780,880,880")
    sp.set_defaults(func=cmd_tiers)

    sp = sub.add_parser("scale", help="把坐标按分辨率比例换算到另一台设备")
    sp.add_argument("--coords", required=True, help="如 '798,2613' 或 '798,2613;94,2293'")
    sp.add_argument("--width", type=int, required=True, help="目标设备宽")
    sp.add_argument("--height", type=int, required=True, help="目标设备高")
    sp.add_argument("--from-width", type=int, default=0, help="源设备宽（默认取当前连着的设备）")
    sp.add_argument("--from-height", type=int, default=0, help="源设备高（默认取当前连着的设备）")
    sp.add_argument("--serial", default="", help="读哪台设备的分辨率（默认自动选）")
    sp.add_argument("--out", default="")
    sp.set_defaults(func=cmd_scale)

    sp = sub.add_parser("calibrate", help="标定票价页各档位的坐标（票价页上跑）")
    sp.add_argument("--serial", default="", help="设备序列号（默认自动选）")
    sp.add_argument("--out", default="tiers.json", help="输出 json 路径")
    sp.set_defaults(func=cmd_calibrate)

    sp = sub.add_parser("grab2", help="2.0 引擎：主动选档 + 状态机点击 + 请求级观测")
    sp.add_argument("--at", required=True, help="开抢时刻 YYYY-MM-DD HH:MM:SS")
    sp.add_argument("--serial", default="", help="设备序列号（默认自动选）")
    sp.add_argument("--show", default="", help="演出名关键词，确认页面没走错")
    sp.add_argument("--submit", action="store_true", help="最后一步点「立即提交」（会真下单）")
    sp.add_argument("--tiers", default="",
                    help="档位表 json（gpiao tiers 产出）。"
                         "不给就自动用当前机型的 tiers/tiers_<机型>.json")
    sp.add_argument("--force", action="store_true",
                    help="档位表和当前设备对不上时也强行继续（危险）")
    sp.add_argument("--button", default="",
                    help="右下角主按钮坐标 x,y（默认 798,2613；Mate 30 用 682,2205）")
    sp.add_argument("--tier-index", type=int, default=-1,
                    help="直接指定第几个档位（-1 = 不指定）")
    sp.add_argument("--auto-sellable", action="store_true",
                    help="自动选第一个「无缺货登记标签」的档位")
    sp.add_argument("--tier-priority", default="",
                    help="价格优先级列表，如 680,780,880；第一个没票换下一个")
    sp.add_argument("--no-clock-sync", action="store_true", help="不打开系统自动对时")
    sp.add_argument("--no-observe", action="store_true", help="不记录逐刀时序")
    sp.add_argument("--no-retry", action="store_true", help="不做限流重试（需 PC 在场）")
    sp.add_argument("--retry-window", type=float, default=20.0, help="限流重试窗口秒")
    sp.add_argument("--lead", type=float, default=0.05, help="提前量秒（默认 0.05）")
    sp.add_argument("--taps", type=int, default=60, help="最多点多少刀")
    sp.add_argument("--tap-interval", type=float, default=0.05, help="连点间隔秒")
    sp.add_argument("--dry-run", action="store_true", help="只检查就位与计划，不下发")
    sp.set_defaults(func=cmd_grab2)

    sp = sub.add_parser("manual", help="人工就位 + 到点抢票（只点右下角，不导航）")
    sp.add_argument("--at", help="开抢时刻 YYYY-MM-DD HH:MM:SS")
    sp.add_argument("--in", dest="in_seconds", type=int, help="多少秒后开抢（测试用）")
    sp.add_argument("--serial")
    sp.add_argument("--show", help="演出名关键词，确认页面没走错")
    sp.add_argument("--submit", action="store_true", help="最后一步也点「立即提交」（会真下单）")
    sp.add_argument("--button", help="右下角主按钮坐标 x,y（默认 798,2613）")
    sp.add_argument("--sku-settle", type=float, default=0.60, help="点完立即购票后等多少秒再点确定")
    sp.add_argument("--order-settle", type=float, default=0.70, help="点完确定后等多少秒再点提交")
    sp.add_argument("--wait-ready", type=float, default=0.0, help="不在详情页时等人手动就位的秒数")
    sp.add_argument("--taps", type=int, default=20,
                    help="对右下角连点多少次（覆盖立即购票/确定/立即提交）")
    sp.add_argument("--tap-interval", type=float, default=0.05,
                    help="连点间隔秒（设备端 input 启动约 30ms，实际每刀约 80ms）")
    sp.add_argument("--check", action="store_true",
                    help="只检查设备端脚本是否就位 + 打印连点日志（不需要电脑守着）")
    sp.add_argument("--no-wait", action="store_true",
                    help="部署完立刻返回（不等到开抢）—— 部署后就可以拔线")
    sp.add_argument("--lead", type=float, default=0.05,
                    help="提前量秒：点「立即购票」提前多少秒发 sku 请求"
                         "（默认 0.05；实测 0.4 太早，会拿回开售前的预约态数据）")
    sp.add_argument("--no-refresh", action="store_true",
                    help="不执行开售后刷新票价页的兜底")
    sp.add_argument("--retry-window", type=float, default=20.0,
                    help="触发后多久内做限流重试（秒，默认 20）")
    sp.add_argument("--no-retry", action="store_true",
                    help="不做限流重试（被限流弹回详情页就收手）")
    sp.add_argument("--tiers", help="档位表 json（gpiao tiers 生成）—— 指定要抢哪一档")
    sp.add_argument("--force", action="store_true",
                    help="档位表和当前设备对不上时也强行继续（危险）")
    sp.add_argument("--tier-index", type=int, default=-1,
                    help="只抢第几个档位（0 起）；不给就是阶梯式逐档尝试")
    sp.add_argument("--tier-price", default="",
                    help="按**价格**抢（最稳）：--tier-price 680。"
                         "不受序号/页面排布变化影响")
    sp.add_argument("--dry-run", action="store_true", help="只检查就位与计划，不下发")
    sp.set_defaults(func=cmd_manual)

    sp = sub.add_parser("fire", help="直接执行到点抢购（设备已就位）")
    sp.add_argument("-r", "--recipe", required=True)
    sp.add_argument("--serial")
    sp.add_argument("--connect")
    sp.set_defaults(func=cmd_fire)

    sp = sub.add_parser("dump", help="导出当前 UI 层级 XML")
    sp.add_argument("-o", "--output")
    sp.add_argument("--serial")
    sp.add_argument("--connect")
    sp.set_defaults(func=cmd_dump)

    sp = sub.add_parser("shot", help="截取设备屏幕")
    sp.add_argument("-o", "--output")
    sp.add_argument("--serial")
    sp.add_argument("--connect")
    sp.set_defaults(func=cmd_shot)

    sp = sub.add_parser("tap", help="按文本或坐标点击一次")
    sp.add_argument("--text")
    sp.add_argument("--contains")
    sp.add_argument("--desc", help="按 content-desc 匹配")
    sp.add_argument("--x", type=int)
    sp.add_argument("--y", type=int)
    sp.add_argument("--serial")
    sp.add_argument("--connect")
    sp.set_defaults(func=cmd_tap)

    sp = sub.add_parser("swipe", help="滑动一次")
    sp.add_argument("--x1", type=int, required=True)
    sp.add_argument("--y1", type=int, required=True)
    sp.add_argument("--x2", type=int, required=True)
    sp.add_argument("--y2", type=int, required=True)
    sp.add_argument("--duration", type=float, default=0.3)
    sp.add_argument("--serial")
    sp.add_argument("--connect")
    sp.set_defaults(func=cmd_swipe)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    fix_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command != "doctor":
        setup_logging(args.verbose, RUNS_DIR / "gpiao.log")
    try:
        return args.func(args)
    except (ConfigError, DeviceError, FlowError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已中断")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
