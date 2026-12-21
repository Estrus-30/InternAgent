"""只读检查 Moka、腾讯校招、美团和 Workday 公开入口。无点击、填写、上传或截图。"""
import argparse
import json
import re
import subprocess
import time
from urllib.parse import urlsplit

from playwright.sync_api import Error, sync_playwright

from . import campus, config, daily_discovery
from .portals.base import Blocked
from .portals.moka import REGISTERED, STOP, VERIFY, VERIFY_HINT, MokaAdapter, account_route


def _form_structure(page, job):
    """限定在原岗位申请页，输出固定类别与数量。绝不输出输入值、文件名或网页原文。"""
    return page.evaluate(r"""([expected, title]) => {
        if (location.href.split('#')[0] !== expected.split('#')[0] ||
            location.hash.split('?')[0] !== '#' + expected.split('#')[1] + '/apply') return null;
        const all = (root, sel) => [...root.querySelectorAll(sel)];
        const visible = el => !!el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden';
        if (all(document,'input[type=password],input[autocomplete=one-time-code],iframe[src*="captcha" i]').some(visible) ||
            /验证码|扫码登录|请先登录|安全验证|人机验证|验证失败|访问受限/.test(document.body.innerText)) return null;
        const names = ['姓名','真实姓名','中文姓名','手机','电话','手机号','手机号码','联系电话','电子邮箱','邮箱',
                       '简历','上传简历','附件简历','简历附件','上传附件简历','上传附件','简历解析','点击上传','重新上传','上传文件','上传','解析简历','本地上传','添加附件'];
        const tokens = ['title','position','job','header','apply','name','item','input','form','label','file',
                        'attachment','resume','upload','button','field','control','wrapper','content','parser','text'];
        const kind = el => [el.tagName, ...tokens.filter(k=>String(el.className).toLowerCase().includes(k))];
        const clean = t => t.replace(/[\s*＊:：]/g,'');
        const labels = all(document,'label,span,div,p,h1,h2,h3,button,a,strong').filter(e =>
            e instanceof HTMLElement && visible(e) && e.childElementCount < 5 && !e.closest('[contenteditable=true]') &&
            (names.includes(clean(e.innerText)) || e.innerText.trim() === title));
        const leaf = labels.filter(e => !labels.some(child=>child!==e && e.contains(child)));
        const fields = leaf.map(el => {
            const key = el.innerText.trim() === title ? 'job' : clean(el.innerText);
            let parent = el;
            const path = [];
            for(let i=0; i<8 && parent && parent!==document.body; i++,parent=parent.parentElement) {
                path.push(kind(parent));
                if(key === 'job' && i===2) break;
                const inputs=all(parent,'input:not([type=hidden]),textarea');
                if(inputs.length) return {key,path,controls:inputs.slice(0,5).map(c=>c.type),n:inputs.length};
            }
            return {key,path};
        });
        const files=all(document,'input[type=file]').map(file=>{
            const path=[];
            let el=file;
            for(let i=0; i<9 && el && el!==document.body; i++,el=el.parentElement) {
                const text=el.innerText || '';
                path.push({kind:kind(el),visible:visible(el),n:all(el,'input').length,
                    words:['简历','上传','附件','解析','作品','证书','拖拽','选择文件','PDF','doc'].filter(w=>text.includes(w))});
            }
            return {path, inForm:!!file.form,labels:file.labels?.length,disabled:file.disabled,
                multiple:file.multiple,accepts:['pdf','doc','image'].filter(x=>file.accept.toLowerCase().includes(x))};
        });
        return {exactRoute:location.href===expected+'/apply',fields:fields.slice(0,25),files};
    }""", [job.url, job.title])


def observe(page, adapter, job, seconds):
    """只在已核实的企业页面统计结构。登录期间不读表单内容。"""
    end = time.monotonic() + seconds
    last = None
    base = urlsplit(job.url)
    while time.monotonic() < end and page.context.pages:
        current = page.context.pages[-1]
        if getattr(adapter, "_denied", False):
            raise Blocked("企业官网限制访问，停止检查")
        status = "等待本人返回原企业页面"
        location = urlsplit(current.url)
        if account_route(current.url):
            status = "等待本人完成登录或验证"
        elif (location.scheme, location.netloc, location.path.rstrip("/")) == (base.scheme, base.netloc, base.path):
            try:
                counts = current.evaluate("""([companyPage, jobTitle]) => {
                    if (location.origin+location.pathname.replace(/\\/$/,'') !== companyPage) return null;
                    const visible = e => e.getClientRects().length > 0;
                    const count = s => [...document.querySelectorAll(s)].filter(visible).length;
                    if (count('input[type=password],input[placeholder*="验证码"],iframe[src*="captcha" i]') ||
                        /验证码|扫码登录|请先登录|安全验证|人机验证/.test(document.body.innerText))
                        return null;
                    const text = document.body.innerText;
                    return {sameTitle:text.includes(jobTitle),
                        resumePrompt:/上传简历|附件简历|简历附件|简历解析/.test(text),
                        contactPrompts:['姓名','手机','邮箱'].map(s=>text.includes(s)),
                        forms:count('form'), inputs:count('input:not([type=hidden]),textarea,select'),
                        files:document.querySelectorAll('input[type=file]').length,
                        visibleFiles:count('input[type=file]'),
                        resumeLabel:[...document.querySelectorAll('label')].some(
                            e=>visible(e) && /简历|resume|CV/i.test(e.innerText)),
                        contactLabels:[...document.querySelectorAll('label')].filter(
                            e=>visible(e) && /姓名|手机|邮箱/.test(e.innerText)).length};
                }""", [job.url.split("#")[0], job.title])
                if counts is None:
                    status = "等待本人完成登录或验证"
                else:
                    verified = current.url in {job.url, job.url + "/apply"} and adapter._title(current) == job.title
                    route = location.fragment.split("?")[0].replace(job.id, "{job}")
                    if route not in {"/job/{job}", "/job/{job}/apply", "/apply/{job}", "/apply", "/resume", "/jobs"}:
                        route = "其他页面（含原职位编号）" if "{job}" in route else "其他页面"
                    status = ("同一岗位" if verified else "岗位待核对") + " " + route + " " + json.dumps(counts)
                    if route == "/job/{job}/apply" and counts["sameTitle"] and counts["files"]:
                        structure = _form_structure(current, job)
                        if structure and status != last:
                            print("控件结构", json.dumps(structure, ensure_ascii=False), flush=True)
                    if verified:
                        state = adapter.inspect_form(current, job)
                        if state["resume_control"]:
                            return state
            except Error:
                status = "等待页面加载"
        if status != last:
            print(status, flush=True)
            last = status
        try:
            current.wait_for_timeout(1000)
        except Error:
            if not current.is_closed():
                raise
    if not page.context.pages:
        raise Blocked("临时窗口已关闭，检查结束，程序未填写或提交")
    raise Blocked("只读检查已结束，未确认可用的简历控件")


def _check_access(company, url):
    result = subprocess.run([daily_discovery.find_bun(), "run", str(config.AUTOMATION_DIR / "campus_search.ts"),
                             "check", company, "", url], cwd=config.WORKSPACE,
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=45, encoding="utf-8")
    if result.returncode or json.loads(result.stdout).get("ok") is not True:
        raise Blocked("无法确认页面访问规则，已停止")


def _inspect_public(page, url, title):
    board = campus.public_entry_board(url)
    if not board or not title.strip():
        raise Blocked("官网地址或标题无法核实。")
    if board == "tencent_campus":
        heading = ".bannerItemText:visible"
        entry = page.get_by_role("button", name="投递简历", exact=True)
    elif board == "meituan":
        heading = "span.title:visible"
        entry = page.get_by_role("button", name="立即申请", exact=True)
    else:
        heading = '[data-automation-id="jobPostingHeader"]:visible'
        entry = page.locator('a[data-automation-id="adventureButton"][href]:visible').filter(
            has_text=re.compile(r"^\s*(?:Apply(?: Now)?|申请|立即申请)\s*$", re.I))
    denied = []
    def watch(response):
        if (response.status in {401, 403, 405, 429}
                and response.request.resource_type in {"document", "xhr", "fetch"}):
            denied.append(response.status)
    page.on("response", watch)
    response = page.goto(url, wait_until="domcontentloaded", timeout=config.NAV_TIMEOUT_MS)
    for _ in range(45):
        if not response or response.status >= 400 or denied:
            raise Blocked("官网页面无法访问，检查已停止。")
        if page.url != url or len(page.context.pages) != 1:
            raise Blocked("已离开原岗位，检查已停止。")
        body = page.locator("body").inner_text(timeout=3000)
        if VERIFY.search(body) or page.locator('input[type=password]:visible, iframe[src*="captcha" i]:visible').count():
            raise Blocked(VERIFY_HINT)
        if STOP.search(body) or re.search(
                "岗位已关闭|岗位已下线|投递已结束|已过期|no longer available|no longer accepting|access denied", body, re.I):
            raise Blocked("出现关闭、受限或已投递提示，请本人核实。")
        titles = page.locator(heading).all_inner_texts()
        if (sum(t.split() == title.split() for t in titles) == 1 and entry.count() == 1
                and entry.is_visible() and entry.is_enabled() and entry.get_attribute("aria-disabled") != "true"
                and not denied and page.url == url and len(page.context.pages) == 1):
            return {"entry": True, "resume_control": False, "contact_controls": 0}
        page.wait_for_timeout(500)
    raise Blocked("未核实原岗位标题及投递入口，未进行任何点击。")


def check(url, wait=0, *, expected_title=None):
    adapter = MokaAdapter()
    public = campus.public_entry_board(url)
    if public and expected_title and not wait:
        company = public
    elif adapter.company(url):
        company = next(key for key, board in REGISTERED.items() if board["url"] == url.split("#")[0])
    else:
        raise ValueError("只接受已登记公司的 Moka 单个岗位详情链接")
    _check_access(company, url)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=config.BROWSER_CHANNEL, headless=not wait)
        try:
            page = browser.new_page(locale="zh-CN", service_workers="block")
            if public:
                return _inspect_public(page, url, expected_title)
            job = adapter.open_job(page, url)
            if expected_title and job.title != expected_title:
                raise Blocked("官网职位名称与岗位库不一致，请本人核对。")
            if not expected_title:
                print(f"已识别 {job.company} · {job.title}", flush=True)
            if wait:
                print("仅在确认会打开表单时由本人进入，同一标签页等待。不要点击提交或一键投递。", flush=True)
                return observe(page, adapter, job, wait)
            return adapter.inspect_form(page, job)
        finally:
            browser.close()


def check_public_entry(url, title):
    """任务仅返回结构化检查结果，避免把页面内容、跳转参数或浏览器异常写入进度。"""
    try:
        result = check(url, expected_title=title)
    except Blocked:
        raise
    except (ValueError, OSError, RuntimeError, Error, subprocess.TimeoutExpired) as exc:
        raise Blocked("无法核实公开岗位页面，已停止。请本人查看官网。") from exc
    if urlsplit(url).hostname == "join.qq.com":
        message = "腾讯校招标题与“投递简历”按钮已核对。该按钮可能直接提交，请本人处理。"
    elif urlsplit(url).hostname == "zhaopin.meituan.com":
        message = "美团岗位标题一致，“立即申请”按钮可见。程序未点击，请本人在官网核对。"
    elif urlsplit(url).hostname.endswith(".myworkdayjobs.com"):
        message = "Workday 岗位标题与申请入口已核对。请本人在企业官网完成后续步骤。"
    elif result["resume_control"]:
        message = "标题一致，页面有明确的简历控件。未填写、未选择文件。"
    elif result["entry"]:
        message = "标题一致，已看到“申请职位”。尚未进入申请表，无法确认能否填写。"
    else:
        raise Blocked("标题一致，但未找到可用的申请入口。请本人查看官网。")
    return {**result, "message": message}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--wait", type=int, default=0, help="显示独立临时浏览器，等待本人打开表单，最多 300 秒")
    args = parser.parse_args()
    if not 0 <= args.wait <= 300:
        parser.error("等待时间须在 0 到 300 秒之间")
    try:
        state = check(args.url, args.wait)
    except (ValueError, Blocked, OSError, RuntimeError, Error, subprocess.TimeoutExpired) as exc:
        parser.exit(1, (exc.reason if isinstance(exc, Blocked) else "未能核实岗位或页面，已停止") + "\n")
    print("申请按钮", "可见" if state["entry"] else "未确认")
    print("明确的简历控件", "已识别" if state["resume_control"] else "未识别")
    print("表单内联系字段数", state["contact_controls"])
    print("未点击、填写、上传或提交。")


if __name__ == "__main__":
    main()
