"""Wecruit/Hotjob 单岗位适配器（先覆盖已验证的新一代 wecruit.hotjob.cn）。

公开岗位身份由 listPositionDetail API 校验；浏览器只负责官方登录、简历上传、
结构化字段回填与人工审核。详情页的 `.deliver` 只是进入登录/简历预览，最终提交
仍只能由 apply_one 的逐岗位确认关卡触发。

未知或改版后的登录态表单会保存静态 probe 并停止。不会读取输入值、猜测证件附件、
绕过验证码，亦不会把旧版 `www.hotjob.cn/wt/...` 未验证页面冒充为已支持。
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any

from .base import Blocked, JobInfo, PortalAdapter, dump_form_snapshot, fill_by_placeholder, proxy_url, wait_for_text
from .. import config


DELOITTE_TENANT = "SU64365a780dcad43c5ae82bab"
TENANT_EMPLOYERS = {DELOITTE_TENANT: "德勤"}


def parse_hotjob_url(url: str) -> tuple[str, str, str] | None:
    """返回 (tenant, post_id, post_type)，只接受真实单岗位详情 URL。"""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if parsed.hostname != "wecruit.hotjob.cn" or "/pb/posDetail.html" not in parsed.path:
        return None
    tenant_match = re.search(r"/(SU[a-zA-Z0-9]+)/pb/posDetail\.html$", parsed.path)
    query = urllib.parse.parse_qs(parsed.query)
    post_id = (query.get("postId") or [""])[0]
    post_type = (query.get("postType") or ["intern"])[0]
    if not tenant_match or not re.fullmatch(r"[a-fA-F0-9]{24}", post_id):
        return None
    return tenant_match.group(1), post_id.lower(), post_type


def canonical_hotjob_url(tenant: str, post_id: str) -> str:
    return (
        f"https://wecruit.hotjob.cn/{tenant}/pb/posDetail.html?"
        f"postId={urllib.parse.quote(post_id)}&postType=intern"
    )


def _api_post(path: str, tenant: str, data: dict[str, str], timeout: int = 25) -> dict[str, Any]:
    payload = urllib.parse.urlencode(data).encode("utf-8")
    url = f"https://wecruit.hotjob.cn/wecruit{path}/{urllib.parse.quote(tenant)}"
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; apply-bot/1.0; personal-use)",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Referer": f"https://wecruit.hotjob.cn/{tenant}/pb/interns.html",
    }
    proxy = proxy_url()
    handlers = [urllib.request.ProxyHandler({})]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    last_error: Exception | None = None
    for handler in handlers:
        try:
            opener = urllib.request.build_opener(handler)
            request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with opener.open(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as error:
            last_error = error
    raise last_error or RuntimeError(f"Hotjob API request failed: {path}")


def fetch_hotjob_detail(tenant: str, post_id: str) -> dict[str, Any]:
    response = _api_post(
        "/positionInfo/listPositionDetail", tenant,
        {"postId": post_id, "recruitType": "12"},
    )
    data = response.get("data") if response.get("state") == "200" else None
    if not isinstance(data, dict) or not data.get("postName"):
        raise Blocked(
            f"Hotjob 详情接口未返回岗位（state={response.get('state') or 'none'}）",
            "岗位可能已关闭或站点接口已改版；请重新运行 /scrape health 后再处理",
            portal="hotjob",
        )
    return data


def _visible_text(page: Any) -> str:
    try:
        return page.locator("body").inner_text(timeout=3500)
    except Exception:
        return ""


def resume_readiness_issues(text: str) -> list[str]:
    """从 Hotjob 最终审核弹层识别在线简历完整度警告。"""
    issues: list[str] = []
    compact = re.sub(r"\s+", " ", text or "")
    match = re.search(r"简历完整度[:：]?\s*中文\s*(\d+)%\s*英文\s*(\d+)%", compact, re.I)
    if match:
        chinese, english = int(match.group(1)), int(match.group(2))
        if chinese < 100 or english < 100:
            issues.append(f"Hotjob在线简历完整度：中文{chinese}%，英文{english}%")
    if "待完善" in compact:
        issues.append("Hotjob在线简历状态为待完善")
    if "请完善英文简历" in compact:
        issues.append("Hotjob提示请完善英文简历")
    return list(dict.fromkeys(issues))


def _resume_upload(page, resume):
    from .base import upload_file
    return upload_file(page, resume)


class HotjobAdapter(PortalAdapter):
    name = "hotjob"
    url_patterns = ["wecruit.hotjob.cn/"]

    def is_logged_in(self, page: Any) -> bool:
        try:
            state = page.evaluate(
                """() => ({
                  username: localStorage.getItem('username') || '',
                  loginType: localStorage.getItem('loginType') || ''
                })"""
            )
            if state.get("username"):
                return True
        except Exception:
            pass
        body = _visible_text(page)
        if re.search(r"登录/注册|验证码登录|扫码登录|手机号登录", body):
            return False
        if re.search(r"退出登录|我的投递|个人简历", body):
            return True
        # Hotjob 登录后的“选择/新增简历”弹层不总是显示用户名或“我的投递”，
        # 但它只会在投递入口完成鉴权后出现。登录弹层已由上面的明确文案排除，
        # 因此这里可把可见的简历申请弹层认作已登录，避免无限等待。
        try:
            application_dialogs = page.locator(
                ".ant-modal:visible, [role=dialog]:visible, .modal:visible"
            )
            for index in range(min(application_dialogs.count(), 6)):
                text = application_dialogs.nth(index).inner_text(timeout=1200)
                if re.search(r"选择简历|新增简历|新建简历|完善简历|编辑简历|上传简历", text):
                    return True
        except Exception:
            pass
        return False

    def login_hint(self) -> str:
        return "在当前 Hotjob/Wecruit 页面手动完成手机号验证码或扫码登录；完成后不要关闭浏览器"

    def open_job(self, page: Any, url: str) -> JobInfo:
        parsed = parse_hotjob_url(url)
        if not parsed:
            raise Blocked(
                "Hotjob 适配器只接受 pb/posDetail.html 的单岗位直达 URL",
                "请先用 hotjob-search CLI 或 /scrape 获取带 postId 的真实岗位链接",
                portal=self.name,
            )
        tenant, post_id, _ = parsed
        page.goto(canonical_hotjob_url(tenant, post_id), wait_until="domcontentloaded", timeout=config.NAV_TIMEOUT_MS)
        page.wait_for_timeout(2500)
        detail = fetch_hotjob_detail(tenant, post_id)
        deadline = str(detail.get("endDate") or "")[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", deadline) and deadline < date.today().isoformat():
            raise Blocked("Hotjob 岗位已过截止日期", f"官网截止日期：{deadline}", portal=self.name)
        if detail.get("canDelivery") is False:
            raise Blocked("Hotjob 详情接口显示当前岗位不可投递", "可能已投递、已关闭或达到项目投递上限，请人工核验", portal=self.name)
        employer = TENANT_EMPLOYERS.get(tenant) or re.sub(r"招聘$", "", page.title()).strip() or "Hotjob 企业"
        return JobInfo(
            title=str(detail["postName"]).strip(), company=employer,
            url=canonical_hotjob_url(tenant, post_id), id=post_id,
            raw={
                "tenant": tenant,
                "deadline": deadline or None,
                "location": detail.get("workPlaceStr"),
                "department": detail.get("department"),
                "post_code": detail.get("postCode"),
                "can_delivery": detail.get("canDelivery"),
            },
        )

    def open_apply_form(self, page: Any, job: JobInfo) -> None:
        from .base import wait_for_resume_form
        wait_for_resume_form(page, self.name)

    def fill_form(self, page: Any, job: JobInfo, profile: dict[str, Any], resume: Path | None) -> list[str]:
        filled: list[str] = []

        if resume is None:
            raise Blocked("未找到岗位定向简历，请用 --cv 指定", portal=self.name)

        uploaded = _resume_upload(page, resume)
        if uploaded:
            filled.append(f"简历附件={resume.name}")
            page.wait_for_timeout(3500)
            if not wait_for_text(page, rf"{re.escape(resume.name)}|上传成功|更换简历|删除", timeout_s=15):
                raise Blocked(
                    "Hotjob 设置了简历文件，但未检测到页面成功信号",
                    "请人工检查文件名或上传状态；超时不等于失败，因此未继续到提交",
                    probe=dump_form_snapshot(page), portal=self.name,
                )

        identity = profile.get("identity", {})
        for label, pattern, value in [
            ("姓名", r"姓名|Name", identity.get("name")),
            ("手机号", r"手机|手机号|联系电话|Phone|Mobile", identity.get("phone")),
            ("邮箱", r"邮箱|电子邮件|Email|E-mail", identity.get("email")),
            ("出生日期", r"出生日期|出生年月|Birthday", identity.get("birthday")),
        ]:
            if value and fill_by_placeholder(page, pattern, str(value)):
                filled.append(label)

        introduction = profile.get("self_intro", {}).get("zh_200") or profile.get("self_intro", {}).get("zh_60")
        if introduction and fill_by_placeholder(page, r"自我介绍|个人简介|个人优势|Self.?introduction", str(introduction)):
            filled.append("自我介绍")
        availability = profile.get("availability", {})
        if availability.get("days_per_week") and fill_by_placeholder(page, r"每周.*天|实习天数|Days per week", str(availability["days_per_week"])):
            filled.append("每周到岗天数")
        if availability.get("min_months") and fill_by_placeholder(page, r"实习.*月|实习时长|Duration", str(availability["min_months"])):
            filled.append("实习月数")

        return list(dict.fromkeys(filled))

    def verify(self, page: Any, job: JobInfo) -> list[str]:
        result = page.evaluate(
            """() => {
              const visible = el => {
                const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
              };
              const empty = [...document.querySelectorAll('input[required], textarea[required], select[required], [aria-required=true]')]
                .filter(el => visible(el) && el.type !== 'file' && !(el.value || '').trim())
                .map(el => {
                  const box = el.closest('label, .form-item, .ant-form-item, .el-form-item') || el.parentElement;
                  return (box?.textContent || el.placeholder || el.name || el.id || el.tagName).trim().slice(0, 100);
                });
              const errors = [...document.querySelectorAll('.error, .error-message, .ant-form-item-explain-error, .el-form-item__error, [role=alert]')]
                .filter(visible).map(el => (el.textContent || '').trim()).filter(t => t && t.length <= 160);
              const uncheckedPolicy = [...document.querySelectorAll('input[type=checkbox]')].filter(el => {
                if (!visible(el) || el.checked) return false;
                const text = (el.closest('label, .ant-checkbox-wrapper, .el-checkbox, .form-item')?.textContent || '');
                return /隐私|同意.*协议|个人信息保护|privacy/i.test(text);
              }).length;
              return {empty: [...new Set(empty)], errors: [...new Set(errors)], uncheckedPolicy};
            }"""
        )
        issues = [f"可见必填项为空：{label}" for label in result.get("empty", []) if label]
        issues.extend(f"页面校验：{message}" for message in result.get("errors", []))
        if result.get("uncheckedPolicy"):
            issues.append("隐私/个人信息处理协议未勾选")
        issues.extend(resume_readiness_issues(_visible_text(page)))
        return list(dict.fromkeys(issues))

    def submit(self, page: Any, job: JobInfo) -> None:
        from .base import click_submit
        click_submit(page, ['确认投递', '提交申请', '确认提交'])

    def wait_receipt(self, page: Any, job: JobInfo, timeout_s: int = 90) -> str | None:
        if wait_for_text(page, r"投递成功|申请成功|已投递|提交成功", timeout_s=timeout_s):
            return "Hotjob 页面显示投递成功/已投递"
        return None
