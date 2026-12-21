"""真实申请入口共享的岗位、材料及回执核对。"""
from hashlib import sha256
from pathlib import Path
import re
from urllib.parse import urlsplit, parse_qs

from . import state
from .job_identity import normalize_url
from .portals.base import Blocked

SUCCESS = re.compile(r"^(?:恭喜[！!，, ]*)?(?:申请成功|投递成功|提交成功|简历投递成功|职位申请成功)[！!。]?$")


def material_step(path):
    if not path or not Path(path).is_file() or Path(path).stem.lower() == "main_example":
        raise Blocked("请明确指定本岗位已核对的非示例简历")
    return "简历版本=" + sha256(Path(path).read_bytes()).hexdigest()


def check_preparation(adapter, job, expected_url, company="", title="", *, dashboard=False):
    if (not job.company or not job.title or "未知" in job.company or "未知" in job.title
            or (company and company != job.company) or (title and title != job.title)):
        raise Blocked("页面公司或岗位名称与选择不一致，请本人核对")
    provider = "company" if adapter.name == "moka" else adapter.name
    if normalize_url(expected_url, provider) != normalize_url(job.url, provider):
        raise Blocked("打开后的岗位地址已变化，未授权填写新页面")
    if state.submission_locked(adapter.name, job.company, job.title, expected_url, preparing=not dashboard):
        raise Blocked("已提交、待核实、不可申请或记录异常，请先核对原记录")


def _check_url(adapter, job, current):
    expected = urlsplit(job.url)
    actual = urlsplit(current)
    if (expected.scheme != "https" or actual.scheme != "https" or not actual.hostname
            or actual.netloc != expected.netloc or actual.username is not None):
        raise Blocked("审核页面已离开目标网站")
    if current == job.url:
        return
    # 仅允许在相同来源中保留明确职位编号的已知表单路由。
    if adapter.name == "tencent":
        expected_ids = parse_qs(expected.query).get("postId")
        if (expected_ids and len(expected_ids) == 1 and expected_ids[0].isdigit()
                and parse_qs(actual.query).get("postId") == expected_ids):
            return
    if adapter.name in {"xiaohongshu", "bytedance", "bilibili"} and job.id and str(job.id).isdigit():
        if str(job.id) in actual.path.split("/") and actual.path.endswith(("/apply", "/resume")):
            return
    if normalize_url(job.url, adapter.name) != normalize_url(current, adapter.name):
        raise Blocked("无法确认当前表单对应原岗位编号，请本人处理")


def check_form_page(adapter, job, page):
    if adapter.name == "moka":  # Moka 在填写及上传每一步自行检查表单路由和控件。
        return
    if adapter.name == "zhaopin" and page.url == "https://i.zhaopin.com/resume":
        return
    _check_url(adapter, job, page)


def check_review(page, job, adapter, resume, steps):
    if adapter.name in {"generic", "moka", "boss", "nowcoder"}:
        raise Blocked("本站不支持自动提交")
    if state.submission_locked(adapter.name, job.company, job.title, job.url):
        raise Blocked("存在已提交、待核实或异常记录，请本人核对")
    _check_url(adapter, job, page.url)
    body = page.locator("body").inner_text(timeout=3000)
    lines = [s.strip() for s in body.splitlines() if s.strip()]
    if (not job.company or not job.title or "未知" in job.title or "未知" in job.company
            or job.company not in body or job.title not in lines):
        raise Blocked("当前页不能同时核对原公司和完整岗位名称")
    if any(SUCCESS.fullmatch(s) or s in {"已申请", "已投递"} for s in lines):
        raise Blocked("页面已经存在投递提示，请先核对申请记录")
    version = material_step(resume)
    if version not in (steps or []):
        raise Blocked("简历版本不一致或缺少填写时的记录")
    name = Path(resume).name
    matched = page.locator("input[type=file]").evaluate_all(
        "(els, name) => els.some(e => e.files.length === 1 && e.files[0].name === name)", name)
    if not matched and name not in body:
        raise Blocked("未能核对页面中的附件，请本人处理")
    issues = adapter.verify(page, job)
    if issues:
        raise Blocked("请先处理表单校验问题：" + "；".join(issues))
    _check_url(adapter, job, page.url)
    return page.url, version


def submit_confirmed(page, job, adapter, resume, steps, approved):
    if check_review(page, job, adapter, resume, steps) != approved:
        raise Blocked("确认期间页面或简历已变化，请重新审核")
    state.begin_submission(adapter.name, job, resume)
    try:
        if page.url != approved[0]:
            raise Blocked("页面变化，未点击")
        adapter.submit(page, job)
        receipt = adapter.wait_receipt(page, job)
        if receipt:
            _check_url(adapter, job, page.url)
            body = page.locator("body").inner_text(timeout=3000)
            if (job.title in body and job.company in body
                    and any(SUCCESS.fullmatch(s.strip()) for s in body.splitlines())):
                return receipt
    except Exception:
        # 可能已点击，不能以 blocked 或失败覆盖待核实，更不能重试。
        pass
    return None
