"""BOSS直聘适配器（仅浏览/搜索，不自动沟通）。

BOSS 直聘是沟通型平台：「打招呼 / 发送简历」属于对外沟通行为，且平台对自动化
沟通有严格限制（风控、滑块验证码、限流）。本工作流遵守「对外沟通每次人工发送」
的原则，本适配器只做：
- 在复用登录态的会话中浏览职位列表/职位详情（探路或人工辅助）。
- 明确拒绝任何形式的自动打招呼/自动发送。
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .base import PortalAdapter, JobInfo, Blocked
from .. import config


class BossAdapter(PortalAdapter):
    name = "boss"
    url_patterns = ["zhipin.com"]
    home_url = "https://www.zhipin.com/"
    login_url = "https://www.zhipin.com/web/user/?ka=header-login"

    def is_logged_in(self, page: Any) -> bool:
        try:
            body = page.locator("body").inner_text(timeout=3000)
            names = {c.get("name") for c in page.context.cookies("https://www.zhipin.com")}
        except Exception:
            return False
        return "登录/注册" not in body and ("退出" in body or bool(names & {"wt2", "t", "zp_token"}))

    def login_hint(self) -> str:
        return "在浏览器窗口完成 BOSS 直聘登录（APP 扫码）"

    def open_job(self, page: Any, url: str) -> JobInfo:
        page.goto(url, wait_until="domcontentloaded", timeout=config.NAV_TIMEOUT_MS)
        page.wait_for_timeout(2500)
        if "/job_detail/" in url and "/job_detail/" not in page.url:
            raise Blocked(
                "BOSS 岗位详情被重定向，无法可靠核对目标岗位",
                "请人工完成登录/安全验证后重跑；不做风控绕过",
                portal=self.name,
            )
        title = ""
        for selector in [".job-name", "h1", "[class*=job-title]"]:
            loc = page.locator(selector).first
            if not loc.count():
                continue
            try:
                title = loc.inner_text(timeout=1800).strip()
            except Exception:
                continue
            if title:
                break
        company = ""
        for selector in [".company-info .name", ".company-name", "a[href*=gongsi]"]:
            loc = page.locator(selector).first
            if not loc.count():
                continue
            try:
                company = loc.inner_text(timeout=1800).strip()
            except Exception:
                continue
            if company:
                break
        body = page.locator("body").inner_text(timeout=3500)
        job_id = (re.search(r"/job_detail/([^/?]+)", page.url) or [None, None])[1]
        return JobInfo(
            title=title or page.title() or "(未知岗位)",
            company=company or "(来自BOSS直聘)",
            url=page.url,
            id=job_id,
            raw={"description": body[:12_000]},
        )

    def open_apply_form(self, page: Any, job: JobInfo) -> None:
        raise Blocked(
            "BOSS直聘为沟通型平台：发送消息/简历属于对外沟通，本工作流不自动执行，"
            "请在浏览器中人工点击「沟通/打招呼」发送（内容可先在本仓库准备）",
            portal=self.name,
        )

    def fill_form(self, page: Any, job: JobInfo, profile: dict[str, Any], resume: Path | None) -> list[str]:
        raise Blocked("BOSS直聘无标准化申请表", portal=self.name)

    def submit(self, page: Any, job: JobInfo) -> None:
        raise Blocked("BOSS直聘发送动作不自动执行", portal=self.name)


def _boss_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        if parts.port not in (None, 443):
            return False
    except ValueError:
        return False
    return (parts.scheme == "https" and parts.hostname in {"www.zhipin.com", "zhipin.com"}
            and not parts.username and not parts.password)


def _list_url(url: str) -> bool:
    if not _boss_url(url):
        return False
    path = urlsplit(url).path
    return path.rstrip("/") == "/web/geek/jobs" or path.startswith("/zhaopin/")


# 只取已渲染的卡片。右侧 JD 必须能通过岗位链接和卡片对应，不能套用到整列。
_SNAPSHOT = r"""() => {
    const visible = e => e && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
    const onScreen = e => {
        const r = e.getBoundingClientRect();
        return visible(e) && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;
    };
    const first = (root, sel) => Array.from(root.querySelectorAll(sel)).find(visible);
    const text = (root, sel) => first(root, sel)?.innerText.trim() || '';
    const body = document.body?.innerText || '';
    if (/访问频繁|操作过于频繁|访问受限|访问被拒绝|当前IP存在异常/.test(body))
        return {state: 'restricted'};
    if (/安全验证|滑动验证|拖动滑块|人机验证|请完成验证|扫码登录|登录后查看更多职位/.test(body)
        || first(document, '.login-dialog, .login-register, iframe[src*="captcha"]'))
        return {state: 'login'};
    const link = 'a[href*="/job_detail/"]';
    const card = '.job-card-wrapper, .job-card-box, .job-card, .job-card-item';
    const nodes = Array.from(document.querySelectorAll(card)).filter(onScreen)
        .filter(e => !e.parentElement.closest(card));
    if (!nodes.length) {
        for (const a of document.querySelectorAll(link)) {
            if (onScreen(a)) nodes.push(a.closest('li') || a);
        }
    }
    const detail = first(document, '.job-detail-box, .job-detail-container, .job-detail');
    const detailLink = detail && first(detail, '.job-name a[href*="/job_detail/"], a.job-name[href*="/job_detail/"]');
    const detailPath = detailLink?.pathname;
    const rows = nodes.map(e => {
        const a = e.matches(link) ? e : first(e, link);
        const title = text(e,'.job-name, .job-title, .job-card-name') || a?.innerText.trim().split('\n')[0];
        const description = text(e,'.job-desc, .job-sec-text, .job-description')
            || (a && a.pathname === detailPath ? text(detail,'.job-sec-text, .job-description') : '');
        return {title, company:text(e,'.company-name, .company-info .name, a[href*="/gongsi/"]'),
            area:text(e,'.job-area, .job-location, .job-area-wrapper, .job-address'),
            salary:text(e,'.salary, .job-salary'), url:a?.href || '', description, text:e.innerText};
    }).filter(r => r.title);
    if (rows.length) return {state:'ready', rows};
    if (/暂无相关职位|未找到相关职位|没有找到相关职位|没有找到符合条件的职位/.test(body))
        return {state:'empty'};
    return {state: /登录\/注册/.test(body) ? 'guest' : 'loading'};
}"""


def _parse_cards(rows, keyword: str, location: str, limit: int) -> list[dict[str, Any]]:
    jobs, seen = [], set()
    for row in rows:
        if len(jobs) >= limit:
            break
        text = row["text"]
        if keyword and keyword not in text:
            continue
        if location and location.rstrip("市") not in (row["area"] or text):
            continue
        url = row["url"]
        match = re.fullmatch(r"/job_detail/([\w-]+)\.html", urlsplit(url).path) if _boss_url(url) else None
        # 保留原岗位路径，去掉追踪参数和可能的会话标识。
        url = urlsplit(url)._replace(query="", fragment="").geturl() if match else ""
        job_id = match[1] if match else ""
        key = job_id or (row["title"], row["company"], row["area"], row["salary"])
        if key in seen:
            continue
        seen.add(key)

        def field(pattern):
            found = re.search(pattern, text)
            return found[0] if found else ""

        jobs.append({
            "id": job_id, "title": row["title"], "company": row["company"],
            "city": re.split(r"[·\s]", row["area"])[0], "location": row["area"],
            "salary": row["salary"] or field(r"\d+(?:-\d+)?(?:元/天|[kK])|薪资面议"),
            "education": field(r"(?:本科|大专|硕士|博士|研究生|高中|中专)(?:及以上|以上)?|学历不限"),
            "days_per_week": field(r"(?:每周\s*)?\d(?:-\d)?\s*天/周|每周\s*\d(?:-\d)?\s*天"),
            "duration": field(r"\d+(?:-\d+)?\s*个?月(?:以上)?"),
            "description": row["description"], "url": url,
        })
    return jobs


def _read_list(page, manual_wait: int) -> list:
    from playwright.sync_api import Error

    deadline = time.monotonic() + config.ELEMENT_TIMEOUT_MS / 1000
    waiting = False
    while True:
        if page.is_closed():
            raise Blocked("目标标签页已关闭", portal="boss")
        url = page.url
        if url.startswith("about:blank"):
            raise Blocked("原标签页跳转到 about:blank，已停止，不自动重试", portal="boss")
        if not _boss_url(url):
            raise Blocked("跳转到非 BOSS 页面，已停止", portal="boss")
        try:
            path = urlsplit(url).path
            if path.startswith(("/web/user", "/web/passport/", "/web/common/security",
                                "/web/common/verify", "/web/common/safe")):
                if page.get_by_text(re.compile("访问频繁|操作过于频繁|访问受限|访问被拒绝|当前IP存在异常")).first.is_visible():
                    raise Blocked("BOSS 提示访问受限，已停止", portal="boss")
                state = "login"
            elif not _list_url(url):
                raise Blocked("已离开指定岗位列表，停止读取", portal="boss")
            else:
                snapshot = page.evaluate(_SNAPSHOT)
                state = snapshot["state"]
                if state == "restricted":
                    raise Blocked("BOSS 提示访问受限，已停止", portal="boss")
                if state == "ready":
                    return snapshot["rows"]
                if state == "empty":
                    return []
        except Error as exc:
            # 只等待原标签页的新文档，不重新导航。
            if "Execution context was destroyed" in str(exc) and time.monotonic() < deadline:
                print("[BOSS] 页面正在切换文档，等待新文档", flush=True)
                page.wait_for_timeout(500)
                continue
            raise
        if state == "login" or (state == "guest" and time.monotonic() >= deadline):
            if not manual_wait:
                raise Blocked("列表暂不可读，页面提示登录或验证", "可加 --manual-wait 600 在原标签页手动完成。", portal="boss")
            if not waiting:
                print(f"[BOSS] 请本人在原标签页完成登录或验证并返回列表，最多等待 {manual_wait} 秒。", flush=True)
                deadline = time.monotonic() + manual_wait
                waiting = True
        if time.monotonic() >= deadline:
            reason = "等待人工操作超时" if waiting else "未识别到可见岗位卡片，可能仍在加载或页面结构已变化"
            raise Blocked(reason, portal="boss")
        page.wait_for_timeout(1000 if waiting else 500)


def discover_jobs(page: Any, keyword: str = "", limit: int = 20, location: str = "",
                  list_url: str | None = None, manual_wait: int = 0) -> list[dict[str, Any]]:
    """单次导航，只读用户提供的当前列表页，不翻页、不点击、不刷新。"""
    from playwright.sync_api import Error

    if not list_url or not _list_url(list_url):
        raise Blocked("请用 --list-url 提供 BOSS 的 HTTPS 岗位列表地址", portal="boss")

    def navigation(frame):
        if frame == page.main_frame:
            path = urlsplit(frame.url).path if _boss_url(frame.url) else (
                "about:blank" if frame.url.startswith("about:blank") else "站外页面"
            )
            print(f"[BOSS] 原标签页主框架 → {path}", flush=True)

    client = None
    page.on("framenavigated", navigation)
    try:
        # 仅监听页面请求导航的原因，不注入脚本、不拦截请求。
        client = page.context.new_cdp_session(page)
        client.send("Page.enable")
        main_id = client.send("Page.getFrameTree")["frameTree"]["frame"]["id"]

        def requested(event):
            if event.get("frameId") == main_id and event.get("url", "").startswith("about:blank"):
                print("[BOSS] 主框架请求 about:blank，原因", event.get("reason"), flush=True)

        client.on("Page.frameRequestedNavigation", requested)
        client.on("Page.frameScheduledNavigation", requested)
        response = page.goto(list_url, wait_until="domcontentloaded", timeout=config.NAV_TIMEOUT_MS)
        if response:
            print(f"[BOSS] 主文档 HTTP {response.status}，标签页数 {len(page.context.pages)}", flush=True)
            if response.status >= 400:
                raise Blocked(f"列表 HTTP {response.status}，已停止", portal="boss")
        rows = _read_list(page, manual_wait)
        print(f"[BOSS] 页面识别到 {len(rows)} 张岗位卡片")
        return _parse_cards(rows, keyword, location, limit)
    except Error as exc:
        reason = "页面已关闭" if page.is_closed() else f"页面导航或读取失败（{type(exc).__name__}）"
        if page.url.startswith("about:blank"):
            reason += "，当前地址为 about:blank"
        if "Execution context was destroyed" in str(exc):
            reason += "，页面切换导致原文档失效"
        network_error = re.search(r"net::ERR_[A-Z_]+", str(exc))
        if network_error:
            reason += f" {network_error[0]}"
        raise Blocked(reason, portal="boss") from exc
    finally:
        page.remove_listener("framenavigated", navigation)
        if client:
            try:
                client.detach()
            except Error:
                pass
