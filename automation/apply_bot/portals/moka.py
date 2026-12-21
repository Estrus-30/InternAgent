"""Moka 单岗表单。仅支持已核对的官网入口，无提交能力。"""
import json
import re
from urllib.parse import urlsplit

from .. import campus, config
from .base import Blocked, JobInfo, PortalAdapter

def _registered_boards():
    # 只信任仓库登记的官方入口。私人搜索配置不能授权填写或上传。
    boards = {key: board for key, board in campus.BOARDS.items() if board["mode"] == "moka_page"}
    catalog = config.AUTOMATION_DIR.parent / ".agents/skills/company-careers-search/companies.example.json"
    if catalog.is_file():
        for board in json.loads(catalog.read_text(encoding="utf-8-sig")):
            if board["id"] in {"zhipu", "deepseek"} and re.fullmatch(
                    r"https://app[.]mokahr[.]com/social-recruitment/[a-z0-9-]+/[0-9]+", board["url"]):
                boards[board["id"]] = board
    return boards


REGISTERED = _registered_boards()
BOARDS = {board["url"]: board["name"] for board in REGISTERED.values()}
JOB = re.compile(r"(.+)#/job/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})")
# 官网可能有多份吸顶标题，类名后缀随构建改变。排除侧栏的相似职位和普通栏目标题。
MOKA_TITLE = 'div[class*="title-"][class*="sd-foundation-heading-40-"]:visible'
TITLE = MOKA_TITLE + ', h1:visible, h2:visible, [class*="job-title"]:visible, [class*="position-title"]:visible'
STOP = re.compile(r"职位已关闭|职位已下线|停止招聘|已投递|已申请|重复投递|投递成功|已截止|"
                  r"访问受限|already applied|job closed", re.I)
VERIFY = re.compile(r"安全验证|人机验证|验证码|扫码登录|请先登录|登录后申请|验证失败|注册失败|"
                    r"账号登录|账户登录|请先注册|登录或注册|captcha|sign in to apply|verify you are human", re.I)
VERIFY_HINT = "等待本人验证。请在官网自行完成登录或验证，若验证失败请暂停，系统不会自动重试。"


def account_route(url):
    # 只判断路由，不保留查询参数或跳转地址。
    parts = urlsplit(url)
    path = parts.path + "/" + parts.fragment.split("?")[0]
    return bool(re.search(r"(?:^|[./_-])(?:login|signin|sign-in|register|passport|sso|oauth2?|auth|captcha)(?:$|[./_-])",
                          (parts.hostname or "") + path, re.I))
RESUME = re.compile(r"^\s*[*＊]?\s*(?:上传)?(?:附件简历|简历附件|简历|resume|cv)\s*[*＊:：]?\s*$", re.I)
CONTACTS = {"name": "姓名", "phone": "手机号(?:码)?|联系电话", "email": "邮箱|电子邮箱"}
ZHIPU_BASE = REGISTERED.get("zhipu", {}).get("url")
APPLY_TITLE = 'div[class*="job" i] > div[class*="title" i]:visible'
APPLY_ROOT = 'div[class*="apply" i][class*="form" i]:visible'
APPLY_FIELD = 'div[class*="apply" i][class*="field" i]:visible'


def _zhipu_apply(url):
    return bool(ZHIPU_BASE and url.startswith(ZHIPU_BASE + "#/job/") and url.endswith("/apply")
                and JOB.fullmatch(url.removesuffix("/apply")))


def _custom_controls(page):
    """智谱申请页没有原生表单关联。仅认已核实的上传区、可见按钮与同一容器内的文件框。"""
    root = page.locator(APPLY_ROOT)
    if root.count() != 1 or page.locator('input[type=file]').count() != 1:
        return None
    upload = root.locator('div[class*="apply" i][class*="field" i][class*="upload" i]:visible')
    if upload.count() != 1:
        return None
    caption = upload.locator(':scope > div[class*="title" i]:visible').get_by_text("上传简历", exact=True)
    file = upload.locator('div[class*="file" i][class*="upload" i]:visible > input[type=file]')
    if caption.count() != 1 or not caption.is_visible() or file.count() != 1:
        return None
    button = file.locator("..").get_by_role("button", name="上传简历", exact=True)
    if (button.count() != 1 or not button.is_visible() or not button.is_enabled() or not file.is_enabled()
            or file.evaluate("e => !!e.form || e.multiple || !/pdf|doc/i.test(e.accept)")
            or re.search(r"作品|证书|证件|身份证|重新上传|替换简历|删除简历", upload.inner_text())):
        return None
    contacts = {}
    for key, text in (("name", "姓名"), ("email", "邮箱")):
        section = root.locator(APPLY_FIELD).filter(
            has=page.locator(':scope > div[class*="title" i]:visible').get_by_text(text, exact=True))
        target = section.locator("input")
        if section.count() == 1 and target.count() == 1 and target.is_visible():
            contacts[key] = target
    # 实测手机号码栏含两个文本框，无法只凭顺序区分区号与号码。
    return file, contacts


def _controls(page):
    if _zhipu_apply(page.url):
        return _custom_controls(page)
    form = page.locator("form:visible").filter(has=page.get_by_label(RESUME))
    file = form.get_by_label(RESUME)
    if (form.count() != 1 or file.count() != 1 or not file.is_visible()
            or file.get_attribute("type") != "file" or not file.is_enabled()):
        return None
    contacts = {}
    for key, label in CONTACTS.items():
        target = form.get_by_label(re.compile(r"^\s*[*＊]?\s*(?:" + label + r")\s*[*＊:：]?\s*$"))
        if target.count() == 1 and target.is_visible():
            contacts[key] = target
    return file, contacts


class MokaAdapter(PortalAdapter):
    name = "moka"
    url_patterns = sorted({urlsplit(u).hostname for u in BOARDS})

    @staticmethod
    def company(url):
        match = JOB.fullmatch(url)
        return BOARDS.get(match[1]) if match else None

    def _check(self, page, job, *, loading=False):
        if getattr(self, "_denied", False):
            raise Blocked("官网限制访问，已停止", portal=self.name)
        popup = getattr(self, "_popup", None)
        if popup and not popup.is_closed():
            raise Blocked(VERIFY_HINT if account_route(popup.url) else
                          "官网打开了新窗口，请本人核实登录状态和岗位。已停止填写。", portal=self.name)
        if account_route(page.url):
            raise Blocked(VERIFY_HINT, portal=self.name)
        if page.url not in {job.url, job.url + "/apply"} or not self.company(job.url):
            raise Blocked("页面已离开原岗位，请人工确认", portal=self.name)
        body = page.locator("body").inner_text()
        if STOP.search(body):
            raise Blocked("出现关闭、访问受限或已有投递提示，停止填写，请本人核实", portal=self.name)
        if VERIFY.search(body) or page.locator(
                'input[type=password]:visible, input[autocomplete=one-time-code]:visible, '
                'input[placeholder*="验证码"]:visible, iframe[src*="captcha" i]:visible').count():
            raise Blocked(VERIFY_HINT, portal=self.name)
        title = self._title(page)
        if loading and not title and _zhipu_apply(page.url) and not page.locator(APPLY_TITLE).count():
            return False  # 切换到申请页时标题可能还没有渲染，期间不操作控件。
        if title != job.title:
            raise Blocked("无法在申请页确认原岗位名称", portal=self.name)
        return True

    def _title(self, page):
        if _zhipu_apply(page.url):
            titles = page.locator(APPLY_TITLE).all_inner_texts()
            return titles[0].strip() if len(titles) == 1 else ""
        for selector in (MOKA_TITLE, '[class*="job-title"]:visible, [class*="position-title"]:visible',
                         'h1:visible', 'h2:visible'):
            titles = {t.strip() for t in page.locator(selector).all_inner_texts() if t.strip()}
            if titles:
                return titles.pop() if len(titles) == 1 else ""
        return ""

    def is_logged_in(self, page):
        # 首次检查发生在新标签页。实际访问后由 _check 逐次拦截登录和风控。
        return page.url == "about:blank" or bool(self.company(page.url.removesuffix("/apply")))

    def open_job(self, page, url):
        company = self.company(url)
        if not company:
            raise Blocked("未核实的 Moka 职位链接", portal=self.name)
        self._denied = False
        self._popup = None
        page.on("popup", lambda popup: setattr(self, "_popup", popup))
        def watch(response):
            if (response.status in {401, 403, 405, 429}
                    and response.request.resource_type in {"document", "xhr", "fetch"}
                    and urlsplit(response.url).hostname in self.url_patterns):
                self._denied = True
        page.on("response", watch)
        response = page.goto(url, wait_until="domcontentloaded", timeout=config.NAV_TIMEOUT_MS)
        if not response or response.status >= 400 or self._denied:
            raise Blocked("官网无法访问，停止打开申请表", portal=self.name)
        if account_route(page.url):
            raise Blocked(VERIFY_HINT, portal=self.name)
        page.locator(TITLE).first.wait_for(timeout=15000)
        title = self._title(page)
        if not title:
            raise Blocked("官网未显示职位名", portal=self.name)
        job = JobInfo(title=title, company=company, url=url, id=JOB.fullmatch(url)[2])
        self._check(page, job)
        return job

    def inspect_form(self, page, job):
        """只统计控件结构，不读取个人资料、输入值或文件名。"""
        self._check(page, job)
        controls = _controls(page)
        entry = page.get_by_role("button", name="申请职位", exact=True)
        return {"entry": any(b.is_visible() and b.is_enabled() for b in entry.all()),
                "resume_control": controls is not None,
                "contact_controls": len(controls[1]) if controls else 0}

    def open_apply_form(self, page, job):
        # 不点击“申请职位”等可能直接提交的按钮。只等待本人在原标签进入表单。
        for _ in range(120):
            if self._check(page, job, loading=True) and _controls(page):
                return
            page.wait_for_timeout(1000)
        raise Blocked("未找到带明确简历标签的申请表，未填写或上传", portal=self.name)

    def fill_form(self, page, job, profile, resume):
        self._check(page, job)
        controls = _controls(page)
        if not resume or not controls or controls[0].evaluate("e => e.files.length > 0"):
            raise Blocked("未确认唯一可用的空白简历控件，停止填写", portal=self.name)
        file = controls[0].element_handle()
        fields = []
        for key, target in controls[1].items():
            value = profile.get("identity", {}).get(key)
            if (value and target.count() == 1 and target.is_visible() and target.is_editable()
                    and target.evaluate("e => e.tagName === 'INPUT' && ['text','email','tel'].includes(e.type)")
                    and not target.input_value().strip()):
                self._check(page, job)
                target.fill(str(value))
                fields.append(key)
        self._check(page, job)
        current = _controls(page)
        if not current or not current[0].evaluate(
                "(e, previous) => e === previous && e.isConnected && e.type === 'file' && !e.files.length", file):
            raise Blocked("简历控件发生变化，停止上传", portal=self.name)
        self._check(page, job)
        file.set_input_files(str(resume))
        return fields + ["已选择简历文件，请核实上传结果"]

    def verify(self, page, job):
        self._check(page, job)
        issues = ["请本人核对手机区号及号码"] if _zhipu_apply(page.url) else []
        if page.locator('[role=alert]:visible, [aria-invalid=true]:visible').count():
            issues.append("表单提示错误，请在原页面核对")
        return issues

    def submit(self, page, job):
        raise Blocked("Moka 仅支持辅助填表，不自动提交", portal=self.name)
