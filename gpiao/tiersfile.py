"""档位表辅助：读出「这个档位表是哪台设备标定的」。

2026-12-07 实测踩过的坑：
    两台设备并行时跑
        gpiao manual --tiers tiers/tiers_TAS-AN00.json ...
        gpiao manual --tiers tiers/tiers_RMX5090.json ...
    两条命令**都没带 --serial** -> `resolve_serial("")` 都选了「上次那台」
    -> 两条都部署到同一台设备 -> 第二条把第一条的脚本覆盖了
    -> 一台设备抢两次，另一台根本没部署。

解法：档位表里本来就记着 `serial` 字段（`gpiao tiers` 存的时候写进去的），
    给了 --tiers 就用它来定设备。
"""

from __future__ import annotations

import io
import json
import os
from typing import Optional


def serial_of_tiers_file(path: str) -> Optional[str]:
    """从档位表 json 里读出 serial（读不到返回 None）。"""
    if not path or not os.path.exists(path):
        return None
    try:
        data = json.loads(io.open(path, encoding="utf-8").read())
    except Exception:  # noqa: BLE001
        return None
    serial = data.get("serial")
    return serial if isinstance(serial, str) and serial else None


def model_of_tiers_file(path: str) -> Optional[str]:
    """从档位表文件名里推断机型（tiers_TAS-AN00.json -> TAS-AN00）。"""
    if not path:
        return None
    base = os.path.basename(path)
    if base.startswith("tiers_") and base.endswith(".json"):
        return base[len("tiers_"):-len(".json")]
    return None
