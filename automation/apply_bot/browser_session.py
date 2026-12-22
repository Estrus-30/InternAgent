"""常驻审核浏览器会话管理（R5）。

目标：自动化进程退出后，独立系统浏览器继续运行供人工审核；
停止/重连只操作确认属于本项目的会话，绝不误伤用户日常浏览器。

归属校验（综合证据，防 PID/端口复用与旧 session 文件误连）：
1. profile 目录内的会话文件存在且 profile 路径一致；
2. CDP 在该端口可达（仅绑定 127.0.0.1）；
3. PID 存活，且进程创建时间与会话登记一致（防 PID 复用）。

用法：
  python -m apply_bot.browser_session start [--profile-dir DIR] [--url URL]
  python -m apply_bot.browser_session status
  python -m apply_bot.browser_session tabs [--session ID]
  python -m apply_bot.browser_session open --session ID --url URL
  python -m apply_bot.browser_session stop --session ID
"""
from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import ProxyHandler, Request, build_opener

from . import config

SESSION_FILE = ".apply-bot-browser-session.json"
REGISTRY_PATH = config.STATE_DIR / "browser_sessions.json"


class BrowserSessionError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# 基础工具（自包含；browser.py 复用同一实现）
# ---------------------------------------------------------------------------

_BROWSERS = {
    "msedge": ("Microsoft/Edge/Application/msedge.exe", ("msedge", "microsoft-edge")),
    "chrome": ("Google/Chrome/Application/chrome.exe", ("chrome", "google-chrome")),
}


def browser_profile(profile_dir: Path | None = None) -> Path:
    channel = config.BROWSER_CHANNEL
    if channel not in _BROWSERS:
        raise BrowserSessionError("OH_BROWSER 仅支持 msedge 或 chrome")
    profile = (profile_dir or config.BROWSER_PROFILE_DIR).resolve()
    local = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData/Local")
    mac = Path.home() / "Library/Application Support"
    for root in (local / "Microsoft/Edge/User Data", local / "Google/Chrome/User Data",
                 mac / "Microsoft Edge", mac / "Google/Chrome"):
        if profile.is_relative_to(root.resolve()):
            raise BrowserSessionError("拒绝使用日常浏览器的用户数据目录")
    # 新建目录用标记防止跨浏览器误用，兼容项目原有的 Chrome 专用目录。
    profile.mkdir(parents=True, exist_ok=True)
    marker = profile / ".apply-bot-browser"
    if marker.exists():
        if marker.read_text(encoding="utf-8").strip() != channel:
            raise BrowserSessionError("此自动化目录属于其他浏览器，请更换目录")
    else:
        legacy = (channel == "chrome" and profile.parent == Path(__file__).resolve().parent
                  and profile.name.startswith(".chrome-profile"))
        if not legacy and any(profile.iterdir()):
            raise BrowserSessionError("请使用空目录或本项目创建的自动化目录")
        marker.write_text(channel, encoding="utf-8")
    return profile


def _browser_executable() -> Path:
    import shutil

    relative, names = _BROWSERS[config.BROWSER_CHANNEL]
    if sys.platform == "darwin":
        name = "Microsoft Edge" if config.BROWSER_CHANNEL == "msedge" else "Google Chrome"
        for folder in (Path("/Applications"), Path.home() / "Applications"):
            binary = folder / f"{name}.app/Contents/MacOS" / name
            if binary.is_file():
                return binary
    for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        root = os.getenv(key)
        if root and (Path(root) / relative).is_file():
            return Path(root) / relative
    for name in names:
        command = shutil.which(name)
        if command:
            return Path(command)
    raise BrowserSessionError(f"未找到系统浏览器 {config.BROWSER_CHANNEL}")


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _cdp_id(port: int, timeout: float = 0.8) -> str:
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return urlsplit(payload["webSocketDebuggerUrl"]).path.rsplit("/", 1)[-1]
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# 进程创建时间（防 PID 复用）
# ---------------------------------------------------------------------------

def _pid_start(pid: int) -> str:
    try:
        if os.name == "nt":
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return ""
            try:
                creation = ctypes.c_ulonglong(0)
                exit_time = ctypes.c_ulonglong(0)
                kernel_time = ctypes.c_ulonglong(0)
                user_time = ctypes.c_ulonglong(0)
                if not kernel32.GetProcessTimes(
                    handle,
                    ctypes.byref(creation), ctypes.byref(exit_time),
                    ctypes.byref(kernel_time), ctypes.byref(user_time),
                ):
                    return ""
                # FILETIME（100ns since 1601-01-01）→ 秒级 ISO 语义仅作比对用
                return str(creation.value)
            finally:
                kernel32.CloseHandle(handle)
        if sys.platform == "darwin":
            # macOS 没有 /proc。只读取指定进程的启动时间，不读取命令行和账号。
            return subprocess.check_output(
                ["/bin/ps", "-p", str(pid), "-o", "lstart="], text=True,
                env={**os.environ, "LC_ALL": "C"}, timeout=2,
            ).strip()
        stat = Path(f"/proc/{pid}/stat")
        if stat.exists():
            return stat.read_text().split(") ", 1)[1].split()[19]
    except Exception:
        return ""
    return ""


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if handle:
                kernel32.CloseHandle(handle)
                return True
            return False
        os.kill(pid, 0)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 会话文件与注册表
# ---------------------------------------------------------------------------

def _session_path(profile_dir: Path) -> Path:
    return profile_dir / SESSION_FILE


def _load_registry() -> list[dict[str, Any]]:
    try:
        return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save_registry(entries: list[dict[str, Any]]) -> None:
    config.ensure_dirs()
    tmp = REGISTRY_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(REGISTRY_PATH)


def _upsert_registry(entry: dict[str, Any]) -> None:
    entries = [e for e in _load_registry() if e.get("session_id") != entry.get("session_id")]
    entries.append(entry)
    _save_registry(entries)


def verify_session(session: dict[str, Any]) -> bool:
    """综合证据校验会话归属：profile + CDP + PID 存活 + 创建时间一致。"""
    try:
        port, pid = int(session["port"]), int(session["pid"])
        profile = Path(session["profile"]).resolve()
        saved = _read_profile_session(profile)
        keys = ("session_id", "port", "pid", "pid_start", "profile", "channel", "cdp_id")
        if not saved or not session.get("session_id") or any(saved.get(k) != session.get(k) for k in keys):
            return False
        return bool(session.get("pid_start") and _pid_alive(pid)
                    and _pid_start(pid) == session["pid_start"]
                    and session.get("cdp_id") and _cdp_id(port) == session["cdp_id"])
    except (KeyError, ValueError, TypeError, OSError):
        return False


def _read_profile_session(profile_dir: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(_session_path(profile_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("profile") != str(profile_dir.resolve()):
        return None
    return payload


# ---------------------------------------------------------------------------
# 启动 / 停止
# ---------------------------------------------------------------------------

def _windows_browser_child(parent: int, executable: str, profile: Path, port: int) -> int | None:
    """Windows 上启动器有时将窗口交给子进程。仅接受本次启动的唯一匹配项。"""
    # 不拼接命令行参数，不导出进程命令行。仅查询本次启动器的直接子进程。
    script = """
    $ErrorActionPreference = 'Stop'
    $filter = "ParentProcessId = " + [int]$env:OH_LAUNCHER_PID
    Get-CimInstance Win32_Process -Filter $filter | ForEach-Object {
        if ($_.ExecutablePath -eq $env:OH_EXPECTED_BINARY -and $_.CommandLine) {
            $line = $_.CommandLine.Replace('"', '') + ' '
            if ($line.Contains(' --user-data-dir=' + $env:OH_EXPECTED_PROFILE + ' ') -and
                $line.Contains(' --remote-debugging-port=' + $env:OH_EXPECTED_PORT + ' ') -and
                -not $line.Contains(' --type=')) { $_.ProcessId }
        }
    }
    """
    try:
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        output = subprocess.check_output(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
            env={**os.environ, "OH_LAUNCHER_PID": str(parent), "OH_EXPECTED_BINARY": executable,
                 "OH_EXPECTED_PROFILE": str(profile), "OH_EXPECTED_PORT": str(port)},
            stderr=subprocess.DEVNULL, text=True, timeout=6, creationflags=subprocess.CREATE_NO_WINDOW,
        ).strip()
        return int(output) if output.isdecimal() and int(output) > 0 else None
    except (KeyError, OSError, subprocess.SubprocessError, ValueError):
        return None


def start_session(profile_dir: Path | None = None, *, open_url: str = "") -> dict[str, Any]:
    """启动（或复用）一个独立审核浏览器。返回会话描述。"""
    profile = browser_profile(profile_dir)
    existing = _read_profile_session(profile)
    if existing and existing.get("channel") == config.BROWSER_CHANNEL and verify_session(existing):
        if open_url:
            open_tab(existing, open_url)
        return {**existing, "reused": True}

    port = _free_loopback_port()
    args = [
        str(_browser_executable()),
        f"--user-data-dir={profile}",
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        "--start-maximized",
        "--no-first-run",
        "--no-default-browser-check",
        open_url or "about:blank",
    ]
    popen_kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL, "close_fds": True}
    process = None
    if os.name == "nt":
        base_flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
        try:
            process = subprocess.Popen(args, creationflags=base_flags | breakaway, **popen_kwargs)
        except OSError:
            process = subprocess.Popen(args, creationflags=base_flags, **popen_kwargs)
    else:
        process = subprocess.Popen(args, start_new_session=True, **popen_kwargs)

    deadline = time.monotonic() + 20
    pid = process.pid
    while time.monotonic() < deadline:
        cdp_id = _cdp_id(port)
        if process.poll() is not None:
            if os.name != "nt":
                raise BrowserSessionError("独立浏览器启动后立即退出，请确认专用目录未被占用")
            if cdp_id:
                pid = _windows_browser_child(process.pid, args[0], profile, port)
                if not pid:
                    raise BrowserSessionError("无法核实浏览器子进程归属，请手动关闭此次启动的独立窗口")
        if cdp_id:
            break
        time.sleep(0.25)
    else:
        raise BrowserSessionError("独立浏览器未开放本机调试端口，请确认专用目录未被占用")

    session = {
        "session_id": uuid.uuid4().hex[:16],
        "port": port,
        "channel": config.BROWSER_CHANNEL,
        "cdp_id": cdp_id,
        "pid": pid,
        "pid_start": _pid_start(pid),
        "profile": str(profile),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "browser_session",
    }
    _session_path(profile).write_text(json.dumps(session, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    if not verify_session(session):
        raise BrowserSessionError("无法确认新浏览器归属，请手动关闭此次启动的独立窗口")
    _upsert_registry(session)
    return session


def stop_session(session_id: str) -> bool:
    """只停止确认归属的会话；找不到或校验失败返回 False（不误杀）。"""
    session = next((s for s in _load_registry() if s.get("session_id") == session_id), None)
    if session is None:
        return False
    if session.get("stopped_at") or not verify_session(session):
        return False
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{session['port']}", timeout=10_000)
            if not verify_session(session):
                return False
            browser.new_browser_cdp_session().send("Browser.close")
    except Exception:
        # 关闭时连接可能先断开；以该调试端点实际退出为准，决不强杀进程。
        pass
    for _ in range(50):
        if _cdp_id(session["port"]) != session["cdp_id"]:
            break
        time.sleep(0.1)
    else:
        return False
    _mark_stopped(session_id)
    return True


def _mark_stopped(session_id: str) -> None:
    entries = _load_registry()
    for entry in entries:
        if entry.get("session_id") == session_id:
            entry["stopped_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _save_registry(entries)
    profile = next((e.get("profile") for e in entries if e.get("session_id") == session_id), None)
    if profile:
        try:
            saved = _read_profile_session(Path(profile))
            if saved and saved.get("session_id") == session_id:
                _session_path(Path(profile)).unlink(missing_ok=True)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 标签页
# ---------------------------------------------------------------------------

def _cdp_list(port: int) -> list[dict[str, Any]]:
    opener = build_opener(ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/json/list", timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def page_target_id(page) -> str:
    """按实际 Page 获取标签页 ID，避免同路径不同岗位被误匹配。"""
    client = page.context.new_cdp_session(page)
    try:
        return client.send("Target.getTargetInfo")["targetInfo"]["targetId"]
    finally:
        client.detach()


def open_tab(session: dict[str, Any], url: str) -> str | None:
    if not verify_session(session):
        raise BrowserSessionError("无法确认目标会话归属，拒绝打开标签页")
    opener = build_opener(ProxyHandler({}))
    request = Request(f"http://127.0.0.1:{session['port']}/json/new?{quote(url, safe='')}", method="PUT")
    with opener.open(request, timeout=5) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return str(payload.get("id")) if payload.get("id") else None


def list_tabs(session_id: str | None = None) -> list[dict[str, Any]]:
    sessions = _live_sessions()
    if session_id:
        sessions = [s for s in sessions if s["session_id"] == session_id]
    tabs: list[dict[str, Any]] = []
    for session in sessions:
        try:
            for target in _cdp_list(int(session["port"])):
                if target.get("type") != "page":
                    continue
                tabs.append({
                    "session_id": session["session_id"],
                    "profile": session.get("profile"),
                    "target_id": target.get("id"),
                    "title": target.get("title"),
                    "url": target.get("url"),
                })
        except Exception:
            continue
    return tabs


def _live_sessions() -> list[dict[str, Any]]:
    """注册表中仍然存活的会话（顺带清理已停止条目）。"""
    entries = _load_registry()
    live: list[dict[str, Any]] = []
    changed = False
    for entry in entries:
        if entry.get("stopped_at"):
            changed = True
            continue
        if verify_session(entry):
            entry["last_checked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            live.append(entry)
        else:
            entry["stopped_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            changed = True
    if changed:
        _save_registry(entries)
    return live


def session_status() -> list[dict[str, Any]]:
    sessions = _live_sessions()
    out = []
    for session in sessions:
        tab_count = 0
        try:
            tab_count = sum(1 for t in _cdp_list(int(session["port"])) if t.get("type") == "page")
        except Exception:
            pass
        out.append({
            "session_id": session["session_id"],
            "profile": session.get("profile"),
            "channel": session.get("channel"),
            "port": session.get("port"),
            "pid": session.get("pid"),
            "created_at": session.get("created_at"),
            "last_checked_at": session.get("last_checked_at"),
            "tabs": tab_count,
            "state": "running",
        })
    return out


# ---------------------------------------------------------------------------
# 标签页映射（application/job ↔ browser tab）
# ---------------------------------------------------------------------------

def _tab_conn():
    from . import job_catalog

    conn = job_catalog.connect()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS browser_tabs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          session_id TEXT NOT NULL,
          target_id TEXT NOT NULL DEFAULT '',
          job_id TEXT NOT NULL DEFAULT '',
          application_id TEXT NOT NULL DEFAULT '',
          tab_key TEXT NOT NULL DEFAULT '',
          url TEXT NOT NULL DEFAULT '',
          created_at TEXT NOT NULL,
          last_checked_at TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'open'
        )
        """,
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_browser_tabs_app ON browser_tabs(application_id)")
    conn.commit()
    return conn


def register_tab(*, session_id: str, target_id: str, url: str = "",
                 job_id: str = "", application_id: str = "", tab_key: str = "") -> None:
    from . import job_catalog

    conn = _tab_conn()
    try:
        existing = conn.execute(
            "SELECT id FROM browser_tabs WHERE tab_key = ? AND tab_key != '' AND state = 'open'",
            (tab_key,),
        ).fetchone() if tab_key else None
        stamp = job_catalog.now()
        if existing:
            conn.execute(
                "UPDATE browser_tabs SET session_id = ?, target_id = ?, url = ?, last_checked_at = ? WHERE id = ?",
                (session_id, target_id, _strip_url(url), stamp, existing["id"]),
            )
        else:
            conn.execute(
                "INSERT INTO browser_tabs(session_id, target_id, job_id, application_id, tab_key, url, "
                "created_at, last_checked_at, state) VALUES(?,?,?,?,?,?,?,?, 'open')",
                (session_id, target_id, job_id, application_id, tab_key, _strip_url(url), stamp, stamp),
            )
        conn.commit()
    finally:
        conn.close()


def _strip_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except Exception:
        return ""


def find_tab(*, application_id: str = "", job_id: str = "") -> dict[str, Any] | None:
    conn = _tab_conn()
    try:
        row = None
        if application_id:
            row = conn.execute(
                "SELECT * FROM browser_tabs WHERE application_id = ? AND state = 'open' "
                "ORDER BY id DESC LIMIT 1", (application_id,),
            ).fetchone()
        if row is None and job_id:
            row = conn.execute(
                "SELECT * FROM browser_tabs WHERE job_id = ? AND state = 'open' "
                "ORDER BY id DESC LIMIT 1", (job_id,),
            ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def check_tab(target_id: str, session_id: str) -> dict[str, Any]:
    """刷新标签页实际状态（存在/URL），返回 {state, url, last_checked_at}。"""
    from . import job_catalog

    session = next((s for s in _load_registry() if s.get("session_id") == session_id), None)
    url = ""
    state = "stopped"
    if session and verify_session(session):
        try:
            targets = _cdp_list(int(session["port"]))
            match = next((t for t in targets if t.get("id") == target_id), None)
            if match:
                state, url = "open", str(match.get("url") or "")
            else:
                state = "closed"
        except Exception:
            state = "unknown"
    conn = _tab_conn()
    try:
        conn.execute(
            "UPDATE browser_tabs SET state = ?, last_checked_at = ? WHERE target_id = ?",
            (state, job_catalog.now(), target_id),
        )
        conn.commit()
    finally:
        conn.close()
    return {"state": state, "url": _strip_url(url), "last_checked_at": job_catalog.now()}


def focus_tab(session_id: str, target_id: str) -> bool:
    """把原标签页带到前台（CDP activate：只聚焦，不刷新、不重填）。"""
    session = next((s for s in _load_registry() if s.get("session_id") == session_id), None)
    if session is None or not verify_session(session):
        return False
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{session['port']}/json/activate/{target_id}", timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="常驻审核浏览器会话管理（R5）")
    sub = parser.add_subparsers(dest="command", required=True)
    p_start = sub.add_parser("start", help="启动（或复用）独立审核浏览器")
    p_start.add_argument("--profile-dir", default="")
    p_start.add_argument("--url", default="")
    sub.add_parser("status", help="列出本项目存活会话")
    p_tabs = sub.add_parser("tabs", help="列出会话标签页")
    p_tabs.add_argument("--session", default="")
    p_open = sub.add_parser("open", help="在会话中打开岗位页（复用映射标签页时用 dashboard API）")
    p_open.add_argument("--session", required=True)
    p_open.add_argument("--url", required=True)
    p_stop = sub.add_parser("stop", help="显式停止会话（只操作本项目会话）")
    p_stop.add_argument("--session", required=True)
    args = parser.parse_args(argv)

    config.ensure_dirs()
    if args.command == "start":
        profile = Path(args.profile_dir) if args.profile_dir else None
        session = start_session(profile, open_url=args.url)
        print(json.dumps({k: session.get(k) for k in (
            "session_id", "channel", "port", "pid", "profile", "created_at", "reused")}, ensure_ascii=False, indent=2))
        return 0
    if args.command == "status":
        print(json.dumps(session_status(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "tabs":
        print(json.dumps(list_tabs(args.session or None), ensure_ascii=False, indent=2))
        return 0
    if args.command == "open":
        session = next((s for s in _live_sessions() if s["session_id"] == args.session), None)
        if session is None:
            print("会话不存在或已停止")
            return 1
        target = open_tab(session, args.url)
        print(target or "")
        return 0 if target else 1
    if args.command == "stop":
        ok = stop_session(args.session)
        print("已停止" if ok else "未找到可停止的归属会话（不误杀其他浏览器）")
        return 0 if ok else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
