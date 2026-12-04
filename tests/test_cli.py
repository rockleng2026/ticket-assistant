"""CLI 冒烟测试：防止子命令重复注册这类"一改全崩"的问题。

2026-12-04 教训：grab2 子命令被重复注册了一次，argparse 直接抛
`conflicting subparser`，**所有 gpiao 子命令都不可用**。
这类问题单元测试测不到，只能靠「真的把 parser 建出来」。
"""

from __future__ import annotations

import pytest


def test_cli_parser_builds_without_conflict():
    """build_parser 不能抛异常（重复注册子命令会在这里炸）。"""
    from gpiao.cli import build_parser

    parser = build_parser()
    assert parser is not None


def test_cli_subcommands_are_unique():
    """所有子命令名唯一、且关键命令都在。"""
    import argparse

    from gpiao.cli import build_parser

    parser = build_parser()
    sub = None
    for act in parser._actions:
        if isinstance(act, argparse._SubParsersAction):
            sub = act
            break
    assert sub is not None, "没有找到子命令解析器"
    names = list(sub.choices.keys())
    assert len(names) == len(set(names)), f"有重复子命令: {names}"
    for must in ("doctor", "task", "manual", "grab2", "calibrate", "fire", "dump"):
        assert must in names, f"缺少子命令 {must}"
    print("子命令:", ", ".join(names))
