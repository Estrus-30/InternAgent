"""Playwright 系统浏览器管理。默认 Edge，仅使用自动化专用持久化目录。"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

from . import config


class BrowserError(RuntimeError):
    pass


class BrowserRuntime:
    """普通模式关闭上下文，独立模式只断开自动化。"""

    def __init__(self, playwright, *, retained: bool = False, browser=None, process=None,
                 session: dict | None = None, context=None):
        self.context = context
        self.playwright = playwright
        self.retained = retained
        self.browser = browser
        self.process = process
        self.session = session  # browser_session 会话描述（R5）

    def stop(self) -> None:
        if self.retained:
            record_browser_event("automation_disconnected", retained=True)
        try:
            if not self.retained and self.context is not None:
                self.context.close()
        finally:
            self.playwright.stop()


def _event_url(value: str) -> str:
    """Keep useful page identity without persisting query strings or fragments."""
    try:
        parts = urlsplit(value)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except Exception:
        return ""


def record_browser_event(event: str, **details) -> None:
    """Append local crash/disconnect diagnostics without form values."""
    try:
        config.ensure_dirs()
        allowed = {"stage", "portal", "url", "error_type", "retained", "port", "pid", "profile"}
        payload = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "event": event,
        }
        for key, value in details.items():
            if key not in allowed or value is None:
                continue
            payload[key] = _event_url(str(value)) if key == "url" else str(value)[:500]
        path = config.STATE_DIR / "browser_events.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception:
        # Diagnostics must never break an application workflow.
        pass


def _startup_page(context, *, reused: bool = False):
    # 仅接管此次启动生成的单个空白页。常驻会话原有标签页可能有待审核内容。
    pages = context.pages
    # Edge 首次启动可能同时显示内置欢迎页。不要接管已打开的网页或旧会话。
    blanks = [page for page in pages if page.url == "about:blank"]
    if not reused and len(blanks) == 1 and all(
        page is blanks[0] or page.url.startswith(("edge://", "chrome://")) for page in pages
    ):
        return blanks[0]
    return context.new_page()


def _bind_diagnostics(context, *, retained: bool) -> None:
    def page_url(page) -> str:
        try:
            return page.url
        except Exception:
            return ""

    def bind_page(page) -> None:
        page.on("crash", lambda: record_browser_event("page_crash", url=page_url(page), retained=retained))
        page.on("close", lambda: record_browser_event("page_closed", url=page_url(page), retained=retained))

    for page in context.pages:
        bind_page(page)
    context.on("page", bind_page)
    context.on("close", lambda: record_browser_event("context_closed", retained=retained))


def launch(
    profile_dir: Path | None = None,
    headless: bool = False,
    retain_on_exit: bool = False,
):
    """启动持久化上下文。返回 (playwright, context, page)。

    headless=True 仅用于探路/巡检；投递流程必须 headless=False（用户需要
    看见页面、登录、并在确认关卡操作）。
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise BrowserError(
            "未安装 playwright：pip install -r automation/apply_bot/requirements.txt"
        ) from e

    if headless and retain_on_exit:
        raise BrowserError("无头浏览器不能使用独立审核保留模式")

    from . import browser_session

    try:
        if retain_on_exit:
            session = browser_session.start_session(profile_dir)
        else:
            selected_profile = browser_session.browser_profile(profile_dir)
    except (OSError, browser_session.BrowserSessionError) as exc:
        raise BrowserError(str(exc)) from exc

    if retain_on_exit:
        port = int(session["port"])
        p = sync_playwright().start()
        try:
            browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=15_000)
            if not browser.contexts:
                raise RuntimeError("未返回可用浏览器上下文")
            context = browser.contexts[0]
            page = _startup_page(context, reused=bool(session.get('reused')))
            _bind_diagnostics(context, retained=True)
            return BrowserRuntime(
                p, retained=True, browser=browser, session=session,
            ), context, page
        except Exception as error:
            p.stop()
            raise BrowserError(f"连接独立浏览器失败（{error}）") from error

    p = sync_playwright().start()
    try:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(selected_profile),
            channel=config.BROWSER_CHANNEL,
            headless=headless,
            viewport=None,
            args=["--start-maximized"],
        )
        page = _startup_page(context)
        _bind_diagnostics(context, retained=False)
        return BrowserRuntime(p, context=context), context, page
    except Exception as e:
        p.stop()
        raise BrowserError(
            f"启动 {config.BROWSER_CHANNEL} 失败（{type(e).__name__}）。"
            f"请确认已安装浏览器，且自动化目录未被占用 {selected_profile}"
        ) from e


def wait_for_login(
    context,
    page,
    is_logged_in: Callable[[object], bool],
    login_hint: str,
    timeout_s: int | None = None,
) -> None:
    """等待用户在打开的浏览器窗口完成登录。

    is_logged_in(page) 返回 True 即结束；每 POLL_INTERVAL 秒检查一次；提示人工
    完成扫码/短信验证码（不做任何绕过）。轮询前会刷新页面以便反映登录态，
    但若页面正处于扫码/验证码交互（body 含「扫码」等字眼）则跳过刷新不打断。
    超时则抛出 BrowserError。
    """
    timeout_s = timeout_s or config.LOGIN_WAIT_S
    deadline = time.time() + timeout_s
    print(f"\n[登录] {login_hint}")
    print(f"[登录] 请在浏览器窗口手动完成登录（扫码/短信验证码/密码均可），完成后自动继续，最长等待 {timeout_s} 秒 ...")
    manual_check = 0
    while time.time() < deadline:
        try:
            if is_logged_in(page):
                print("[登录] 检测到已登录，继续。\n")
                return
        except Exception:
            pass
        time.sleep(config.POLL_INTERVAL_S)
        manual_check += 1
        # 每 ~30 秒刷新一次页面让登录态生效；正在扫码/填验证码时跳过刷新
        if manual_check >= 6:
            manual_check = 0
            try:
                body = page.locator("body").inner_text(timeout=1500)
                login_interaction = body.lower()
                if not any(k in login_interaction for k in (
                    "扫码", "二维码", "验证码", "recaptcha", "verification code",
                    "email login", "phone number login", "wechat",
                )):
                    page.reload(wait_until="domcontentloaded")
            except Exception:
                pass
    raise BrowserError("等待人工登录超时——请重新运行，并在浏览器中先完成登录。")


def open_page(page, url: str) -> None:
    page.goto(url, wait_until="domcontentloaded", timeout=config.NAV_TIMEOUT_MS)
