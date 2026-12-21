"""实习僧投递适配器。

已知约束（2026-08 探测）：
- 列表/详情公开可读（shixiseng-search CLI），投递需要登录（微信/手机号+验证码）。
- 「立即投递」通常在详情页右栏；首次投递会弹登录浮层（由人工完成，不绕过）。
- 投递弹窗常见形态：选择简历（在线简历 / 附件简历）→ 确认投递。部分职位或
  用户状态（非会员/企业 VIP 限制）会拦截，界面提示「需开通/简历未完善」——
  一律报告为 blocked，不做任何绕过。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .base import (
    PortalAdapter,
    JobInfo,
    Blocked,
    click_by_text,
    upload_file,
    wait_for_text,
    fetch_html,
    dump_form_snapshot,
)
from .. import config


def parse_detail_html(html: str, uuid: str | None = None) -> tuple[str, str]:
    """从实习僧详情页 HTML 提取 (title, company)。

    SSR 页面无 <h1>（线上审计 2026-08-23）；标题/公司以内嵌的
    状态赋值（`.iname="..."` / `.cname="..."`）为准，浏览器无关、可离线单测。
    """
    title = ""
    t = re.search(r'\.iname\s*=\s*"((?:[^"\\]|\\.)*)"', html)
    if t:
        title = t.group(1)
    company = ""
    c = re.search(r'\.cname\s*=\s*"((?:[^"\\]|\\.)*)"', html)
    if c:
        company = c.group(1)
    return title, company


def _select_el_option(page: Any, index: int, target: str) -> str | None:
    """按弹窗内可见顺序设置 Element UI 单选下拉，并返回实际选中值。"""
    inputs = page.locator("input[placeholder='请选择']:visible")
    if index >= inputs.count():
        return None
    input_el = inputs.nth(index)
    select = input_el.locator("xpath=ancestor::div[contains(@class,'el-select')][1]")

    def selected_value() -> str:
        selected = select.locator("li.el-select-dropdown__item.selected")
        if selected.count() == 0:
            return ""
        try:
            return (selected.first.inner_text(timeout=1000) or "").strip()
        except Exception:
            return ""

    current = selected_value()
    if current:
        return current if current == target else None
    try:
        input_el.locator("xpath=..").click(timeout=3000)
        page.wait_for_timeout(400)
        options = page.locator(".el-select-dropdown:visible li.el-select-dropdown__item")
        for i in range(options.count()):
            option = options.nth(i)
            if (option.inner_text(timeout=1000) or "").strip() == target:
                option.click(timeout=3000)
                page.wait_for_timeout(300)
                break
    except Exception:
        return None
    return target if selected_value() == target else None


class ShixisengAdapter(PortalAdapter):
    name = "shixiseng"
    url_patterns = ["shixiseng.com"]
    home_url = "https://www.shixiseng.com/"
    login_url = "https://www.shixiseng.com/"

    def is_logged_in(self, page: Any) -> bool:
        # 未登录特征：页面浮层出现「登录」/「扫码登录」；已登录通常出现用户名/退出。
        try:
            body = page.locator("body").inner_text(timeout=3000)
        except Exception:
            return False
        if len(body.strip()) < 50:  # 空白/未加载页面一律视为未登录，绝不误判已登录
            return False
        if "扫码登录" in body or "手机登录" in body:
            return False
        # 打开任意个人中心页面无法直达；以无登录浮层 + 存在用户名元素为粗略判断
        return "登录" not in body or "退出" in body

    def login_hint(self) -> str:
        return "在浏览器窗口完成实习僧登录（微信扫码或手机号+验证码）"

    def open_job(self, page: Any, url: str) -> JobInfo:
        page.goto(url, wait_until="domcontentloaded", timeout=config.NAV_TIMEOUT_MS)
        page.wait_for_timeout(2500)
        m = re.search(r"/intern/(inn_[a-z0-9]+)", page.url)
        uuid = m.group(1) if m else None
        title, company = "", ""
        # 主路径：直接抓 SSR HTML 解析状态赋值（浏览器无关、确定性；已线上验证
        # .iname="..." / .cname="..." 存在于原始 HTML）
        try:
            title, company = parse_detail_html(fetch_html(url), uuid)
        except Exception:
            pass
        # 兜底：浏览器内已执行的 window.__NUXT__（同源数据）
        if not title:
            try:
                state = page.evaluate("JSON.stringify(window.__NUXT__)")
                t = re.search(r'"iname":"((?:[^"\\]|\\.)*)"', state or "")
                if not t:
                    t = re.search(r'"name":"((?:[^"\\]|\\.)*)"', state or "")
                if t:
                    title = t.group(1)
            except Exception:
                pass
        if not title:
            try:
                title = page.locator("h1, h2").first.inner_text(timeout=2000).strip()
            except Exception:
                pass
        if not title:
            title = (page.title() or "").split("_")[0].strip()
        # 公司名的次要来源：浏览器内元素（[class*=company] 匹配线上 .f-r.go-company）
        if not company:
            try:
                company = page.locator(".company-name, .company_name, [class*=company]").first.inner_text(timeout=3000).strip()
            except Exception:
                pass
        if not uuid and "inn_" not in page.url:
            raise Blocked("无法确认实习僧岗位详情页", "请使用 https://www.shixiseng.com/intern/inn_xxx 形式的链接", portal=self.name)
        return JobInfo(title=title or "(未知岗位)", company=company or "(未知公司)", url=page.url, id=uuid)

    def open_apply_form(self, page: Any, job: JobInfo) -> None:
        from .base import wait_for_resume_form
        wait_for_resume_form(page, self.name)

    def fill_form(self, page: Any, job: JobInfo, profile: dict[str, Any], resume: Path | None) -> list[str]:
        filled: list[str] = []
        body = page.locator("body").inner_text(timeout=3000)
        if "开通" in body and "VIP" in body:
            raise Blocked("实习僧提示需开通会员/被企业限制投递", "请人工确认账号状态；不进行任何付费或绕过操作", portal=self.name)
        if not resume:
            raise Blocked("未绑定本岗位附件简历", portal=self.name)
        availability = profile.get("availability", {})
        arrival_target = {"立即": "1周内", "1周内": "1周内", "2周内": "2周内"}.get(availability.get("start_date"))
        months = availability.get("min_months")
        duration_target = ("6个月以上" if months > 6 else "3-6个月") if type(months) is int and months >= 3 else None
        day = re.fullmatch(r"([1-7])天?", str(availability.get("days_per_week") or "").strip())
        if not arrival_target or not duration_target or not day:
            raise Blocked("到岗、时长或每周天数不明确，请本人选择，不预填默认承诺")
        days_target = day[1] + "天"
        upload_file(page, resume)
        filled.append("附件简历上传")
        for label, index, target in [
            ("到岗时间", 0, arrival_target),
            ("实习时长", 1, duration_target),
            ("每周出勤", 2, days_target),
        ]:
            actual = _select_el_option(page, index, target)
            if actual:
                filled.append(f"{label}={actual}")
            else:
                raise Blocked(
                    f"投递弹窗无法设置{label}",
                    "请按 probe 快照核对 Element UI 下拉结构；不点击确认投递",
                    probe=dump_form_snapshot(page),
                    portal=self.name,
                )
        return filled

    def verify(self, page: Any, job: JobInfo) -> list[str]:
        issues: list[str] = []
        try:
            body = page.locator("body").inner_text(timeout=3000)
        except Exception:
            return ["无法读取页面文本"]
        if "未完善" in body or "请先完善" in body:
            issues.append("账号在线简历未完善，可能无法投递（请在浏览器中人工完善）")
        selects = page.locator("input[placeholder='请选择']:visible")
        if selects.count() < 3:
            issues.append("投递弹窗缺少到岗时间/实习时长/每周出勤下拉")
        return issues

    def submit(self, page: Any, job: JobInfo) -> None:
        from .base import click_submit
        click_submit(page, ['确认投递'])

    def wait_receipt(self, page: Any, job: JobInfo, timeout_s: int = 60) -> str | None:
        if wait_for_text(page, r"投递成功|已投递|投递完成", timeout_s=timeout_s):
            return "投递成功"
        return None
