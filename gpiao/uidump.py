"""通用 UI dump：新版 Android 把 XML 写到文件而不是 /dev/tty。

兼容两种输出：
  1) 直接输出 XML（老系统）
  2) 输出 "UI hierchary dumped to: /data/local/tmp/xxx.xml"（Android 9+）

★ 重试机制（2026-12-07 加）：
  `uiautomator dump` 会**偶发失败**（实测报 "Failed to write while dumping
  service window: Broken pipe"），失败时 stdout 里没有 "<node"，旧代码直接
  返回空串 —— 上层就看到「档位数 0」，而**没有任何报错**，
  让人以为页面上真的没有票档。
  现在改成重试若干次，全失败才返回空串，并且把失败原因带出来。
"""
import re
import subprocess
import time

DUMP_PATH = "/data/local/tmp/gpiao-ui.xml"


def _run(serial: str, cmd: str, timeout: int) -> str:
    try:
        r = subprocess.run(
            ["adb", "-s", serial, "shell", cmd],
            capture_output=True, timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        return f"<cmd-error> {exc}"
    out = r.stdout.decode("utf-8", "replace") or ""
    err = r.stderr.decode("utf-8", "replace") or ""
    return out + ("\n" + err if err.strip() else "")


def dump_xml(serial: str, timeout: int = 30, retries: int = 3,
             retry_delay: float = 0.6) -> str:
    """返回 UI 层级的 XML（失败时返回空串）。

    失败信息通过 `last_error()` 取。
    """
    last = ""
    for attempt in range(max(1, retries)):
        out = _run(serial, f"uiautomator dump {DUMP_PATH}", timeout)
        if "<node" in out:
            return out
        last = out.strip()
        # 新版 Android：dump 到文件，再 cat 出来
        m = re.search(r"dumped to:\s*(\S+)", out)
        path = m.group(1) if m else DUMP_PATH
        xml = _run(serial, f"cat {path}", timeout)
        if "<node" in xml:
            return xml
        last = (out + " | " + xml).strip()
        if attempt < retries - 1:
            time.sleep(retry_delay)
    _LAST_ERROR["error"] = last
    return ""


_LAST_ERROR: dict = {"error": ""}


def last_error() -> str:
    """上一次 dump_xml 失败的原因（成功时为空）。"""
    return _LAST_ERROR.get("error", "")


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
