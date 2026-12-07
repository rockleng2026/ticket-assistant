"""通用 UI dump：新版 Android 把 XML 写到文件而不是 /dev/tty。

兼容两种输出：
  1) 直接输出 XML（老系统）
  2) 输出 "UI hierchary dumped to: /data/local/tmp/xxx.xml"（Android 9+）
"""
import re
import subprocess

DUMP_PATH = "/data/local/tmp/gpiao-ui.xml"


def dump_xml(serial: str, timeout: int = 30) -> str:
    """返回 UI 层级的 XML 文本（失败时返回空串）。"""
    out = subprocess.run(
        ["adb", "-s", serial, "shell", f"uiautomator dump {DUMP_PATH}"],
        capture_output=True, timeout=timeout,
    ).stdout.decode("utf-8", "replace") or ""
    if "<node" in out:
        return out
    m = re.search(r"dumped to:\s*(\S+)", out)
    path = m.group(1) if m else DUMP_PATH
    xml = subprocess.run(
        ["adb", "-s", serial, "shell", f"cat {path}"],
        capture_output=True, timeout=timeout,
    ).stdout.decode("utf-8", "replace") or ""
    return xml if "<node" in xml else ""


def nodes(xml: str):
    """把 XML 拆成 (resource_id, text, bounds) 列表。"""
    out = []
    for m in re.finditer(r"<node[^>]*>", xml):
        s = m.group(0)
        t = re.search(r'text="([^"]*)"', s)
        rid = re.search(r'resource-id="([^"]*)"', s)
        bb = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', s)
        if not bb:
            continue
        out.append((
            rid.group(1).replace("cn.damai:id/", "") if rid else "",
            t.group(1) if t else "",
            tuple(map(int, bb.groups())),
        ))
    return out
