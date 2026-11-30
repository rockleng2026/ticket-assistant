#!/usr/bin/env python
"""人工就位 + 到点抢票（薄封装，逻辑在 gpiao/manual.py）。

推荐直接用子命令：
    python -m gpiao manual --at "2026-12-01 11:00:00" --show 周传雄 --submit

这个脚本等价于：
    python -m gpiao manual --at "<时刻>" ...
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gpiao.manual import DEFAULT_BUTTON, run_manual_grab  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="人工就位 + 固定坐标到点抢票")
    ap.add_argument("--at", required=True, help="开抢时刻 YYYY-MM-DD HH:MM:SS")
    ap.add_argument("--serial", default="b4ebadca")
    ap.add_argument("--show", default="", help="演出名关键词，确认页面没走错")
    ap.add_argument("--submit", action="store_true",
                    help="最后一步也点「立即提交」（会真的生成订单）")
    ap.add_argument("--button", default=",".join(str(v) for v in DEFAULT_BUTTON),
                    help="右下角主按钮坐标 x,y（默认 798,2613）")
    ap.add_argument("--sku-settle", type=float, default=0.60)
    ap.add_argument("--order-settle", type=float, default=0.70)
    ap.add_argument("--wait-ready", type=float, default=0.0)
    args = ap.parse_args()

    x, y = (int(v) for v in args.button.replace(" ", "").split(","))
    return run_manual_grab(
        at=args.at,
        serial=args.serial,
        show=args.show,
        submit=args.submit,
        button=(x, y),
        sku_settle=args.sku_settle,
        order_settle=args.order_settle,
        wait_ready=args.wait_ready,
    )


if __name__ == "__main__":
    sys.exit(main())
