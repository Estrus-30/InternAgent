"""独立 Edge 上的离线表单夹具，所有网络请求拦截在浏览器本地。"""
from pathlib import Path
import sys
import tempfile
import unittest

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apply_bot.portals import adapter_for_url
from apply_bot.portals.moka import BOARDS, VERIFY_HINT, ZHIPU_BASE
from apply_bot.moka_check import observe, _inspect_public, _form_structure
from apply_bot.portals.base import Blocked

KEY = "12345678-1234-1234-1234-123456789abc"
ZHIPU = """
<div class="job-box"><div class="title-x">数据分析实习</div></div>
<form><input placeholder="搜索"></form>
<div class="apply-form">
  <div class="apply-profile-upload-field">
    <div class="title"><span><span>上传简历</span></span></div>
    <div><div class="file-upload">
      <button onclick="window.clicked=true"><span>上传简历</span></button>
      <input type="file" hidden accept=".pdf,.doc,.docx,image/*">
    </div></div>
  </div>
  <div class="apply-profile-field"><div class="title"><span>姓名</span></div><input id="name"></div>
  <div class="apply-profile-field"><div class="title"><span>手机号码</span></div><input id="code"><input id="phone"></div>
  <div class="apply-profile-field"><div class="title"><span>邮箱</span></div><input id="email"></div>
  <button onclick="window.submitted=true">提交</button>
</div>"""
FORM = """<!doctype html><meta charset="utf-8"><h1>数据分析实习</h1>
<form onsubmit="window.submitted=true;return false">
<label>姓名<input></label><label>联系电话<input value="原值"></label>
<label>邮箱<input type="email"></label><label>身份证号<input></label>
<label>证书<input type="file"></label><label>附件简历<input type="file"></label>
<button>一键投递</button></form>"""


@unittest.skipUnless(__name__ == "__main__", "请单独运行离线 Edge 表单测试")
class MokaFormTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch(channel="msedge", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(service_workers="block")
        self.addCleanup(self.page.close)
        self.page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=FORM)
                        if route.request.resource_type == "document" else route.abort())
        self.resume = Path(self.enterContext(tempfile.TemporaryDirectory())) / "dummy.pdf"
        self.resume.write_bytes(b"offline test only")
        self.profile = {"identity": {"name": "测试", "phone": "000", "email": "test@example.org"}}

    def open(self, base):
        self.page.goto("about:blank")
        url = base + "#/job/" + KEY
        self.adapter = adapter_for_url(url)
        self.job = self.adapter.open_job(self.page, url)
        self.adapter.open_apply_form(self.page, self.job)

    def test_upload_requires_one_resume_label_and_no_existing_file(self):
        from apply_bot.portals.base import upload_file
        self.page.set_content("""
            <label>头像<input type=file></label>
            <label>上传简历<input type=file hidden></label>
        """)
        self.assertTrue(upload_file(self.page, self.resume))
        self.assertEqual(self.page.locator("input").evaluate_all("es=>es.map(e=>e.files.length)"), [0, 1])
        with self.assertRaises(Blocked):
            upload_file(self.page, self.resume)
        self.page.set_content("<label>简历<input type=file></label>" * 2)
        with self.assertRaises(Blocked):
            upload_file(self.page, self.resume)
        self.assertEqual(self.page.locator("input").evaluate_all("es=>es.map(e=>e.files.length)"), [0, 0])

    def test_learning_preserves_choice_and_rejects_changed_label(self):
        from apply_bot.form_learning import _fill_from_meta
        self.page.set_content("""<label>城市<select id="city"><option>上海</option><option>北京</option></select></label>
                                 <label>身份证号<input id="field"></label>""")
        self.assertFalse(_fill_from_meta(self.page, {"id":"city", "label":"城市"}, "北京"))
        self.assertFalse(_fill_from_meta(self.page, {"id":"field","label":"姓名"}, "测试"))
        self.assertEqual(self.page.locator("select").input_value(), "上海")
        self.assertEqual(self.page.locator("#field").input_value(), "")

    def test_only_exact_unique_button_is_clicked_once(self):
        from apply_bot.portals.base import click_submit
        self.page.set_content("""<button onclick="window.hits++">确认提交</button>
                                 <button onclick="window.hits++">确认提交</button>
                                 <script>window.hits=0</script>""")
        with self.assertRaises(Blocked):
            click_submit(self.page, ["确认提交"])
        self.page.locator("button").last.evaluate("b => b.innerText = '不确认提交'")
        click_submit(self.page, ["确认提交"])
        self.assertEqual(self.page.evaluate("window.hits"), 1)

    def test_only_empty_fields_and_labelled_attachment(self):
        for base in BOARDS:
            with self.subTest(base=base):
                self.open(base)
                self.adapter.fill_form(self.page, self.job, self.profile, self.resume)
                self.assertEqual(self.page.get_by_label("姓名").input_value(), "测试")
                self.assertEqual(self.page.get_by_label("邮箱").input_value(), "test@example.org")
                self.assertEqual(self.page.get_by_label("联系电话").input_value(), "原值")
                for label in ("证书", "身份证号"):
                    self.assertEqual(self.page.get_by_label(label).input_value(), "")
                self.assertTrue(self.page.get_by_label("附件简历").input_value().endswith("dummy.pdf"))
                with self.assertRaises(Blocked):
                    self.adapter.submit(self.page, self.job)
                self.assertFalse(self.page.evaluate("!!window.submitted"))

    def open_zhipu(self):
        self.open(ZHIPU_BASE)
        self.page.evaluate("location.hash += '/apply'")
        self.page.set_content(ZHIPU)

    def test_zhipu_custom_form(self):
        self.open_zhipu()
        result = self.adapter.inspect_form(self.page, self.job)
        self.assertEqual(result, {"entry":False,"resume_control":True,"contact_controls":2})
        self.page.locator("#name").fill("PRIVATE_TEST_VALUE")
        report = _form_structure(self.page, self.job)
        self.assertTrue(report["exactRoute"])
        self.assertNotIn("PRIVATE_TEST_VALUE",str(report))
        self.adapter.fill_form(self.page, self.job, self.profile, self.resume)
        self.assertEqual(self.page.locator("#name").input_value(), "PRIVATE_TEST_VALUE")
        self.assertEqual(self.page.locator("#email").input_value(), "test@example.org")
        for selector in ("#code","#phone","form input"):
            self.assertFalse(self.page.locator(selector).input_value())
        self.assertTrue(self.page.locator("input[type=file]").input_value().endswith("dummy.pdf"))
        self.assertFalse(self.page.evaluate("!!(window.clicked || window.submitted)"))
        with self.assertRaises(Blocked):
            self.adapter.fill_form(self.page,self.job,self.profile,self.resume)

    def test_zhipu_does_not_guess_hidden_upload(self):
        for change in ("document.querySelector('.file-upload button').textContent='上传作品'",
                       "document.querySelector('.title').textContent='证件'",
                       "document.querySelector('.file-upload button').disabled=true",
                       "document.querySelector('.file-upload').hidden=true",
                       "document.body.insertAdjacentHTML('beforeend','<input type=file hidden>')",
                       "document.querySelector('input[type=file]').accept='image/*'",
                       "document.querySelector('.title-x').textContent='不同岗位'",
                       "document.body.prepend('安全验证')"):
            with self.subTest(change=change):
                self.open_zhipu()
                self.page.evaluate(change)
                with self.assertRaises(Blocked):
                    self.adapter.fill_form(self.page,self.job,self.profile,self.resume)
                self.assertFalse(self.page.locator("#name").input_value())
                self.assertFalse(self.page.locator("input[type=file]").first.input_value())

    def test_zhipu_replaced_file_control_stops_upload(self):
        self.open_zhipu()
        self.page.evaluate("""document.querySelector('#email').oninput=()=>{
          const f=document.querySelector('input[type=file]'); f.replaceWith(f.cloneNode());
        }""")
        with self.assertRaisesRegex(Blocked,"控件发生变化"):
            self.adapter.fill_form(self.page,self.job,self.profile,self.resume)
        self.assertFalse(self.page.locator("input[type=file]").input_value())

    def test_zhipu_waits_for_title_and_does_not_fill_while_loading(self):
        self.open_zhipu()
        self.page.evaluate("""() => {
            const el=document.querySelector('.title-x'), parent=el.parentElement;
            el.remove(); setTimeout(()=>parent.append(el), 500);
        }""")
        self.adapter.open_apply_form(self.page,self.job)
        self.assertFalse(self.page.locator("#name").input_value())
        self.assertFalse(self.page.locator("input[type=file]").input_value())

    def test_meituan_and_workday_read_only(self):
        for url, body in (
            ("https://zhaopin.meituan.com/web/position/detail?jobUnionId=123",
             '<span class="title">培训实习生</span><button onclick="window.clicked=true">立即申请</button>'),
            ("https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/Shanghai/Intern_JR1",
             '<h2 data-automation-id="jobPostingHeader">培训实习生</h2>'
             '<a data-automation-id="adventureButton" href="#apply" onclick="window.clicked=true">Apply</a>'),
        ):
            with self.subTest(url=url):
                html = '<meta charset="utf-8">' + body
                self.page.route(url, lambda r: r.fulfill(content_type="text/html", body=html))
                state = _inspect_public(self.page, url, "培训实习生")
                self.assertTrue(state["entry"])
                self.assertFalse(self.page.evaluate("!!window.clicked"))
                self.assertEqual(self.page.url, url)
                html += "<div>岗位已关闭</div>"
                with self.assertRaisesRegex(Blocked, "关闭"):
                    _inspect_public(self.page, url, "培训实习生")

    def test_real_heading_and_no_click(self):
        self.open(next(iter(BOARDS)))
        self.page.set_content("""
            <h1>校园招聘</h1>
            <div class="title-test sd-foundation-heading-40-abc">数据分析实习</div>
            <div class="title-sticky sd-foundation-heading-40-def">数据分析实习</div>
            <button onclick="window.clicked=true">申请职位</button><form><input type=search></form>""")
        state = self.adapter.inspect_form(self.page, self.job)
        self.assertEqual(state, {"entry": True, "resume_control": False, "contact_controls": 0})
        self.assertFalse(self.page.evaluate("!!window.clicked"))
        self.page.locator(".title-sticky").evaluate("e=>e.textContent='另一岗位'")
        with self.assertRaises(Blocked):
            self.adapter.inspect_form(self.page, self.job)

    def test_tencent_campus_read_only(self):
        url = "https://join.qq.com/post_detail.html?postid=123"
        html = """<meta charset="utf-8"><div class="bannerItem bannerItemText">算法-数据科学方向</div>
                  <button onclick="window.submitted=true">投递简历</button>"""
        self.page.route(url, lambda r: r.fulfill(content_type="text/html", body=html))
        result = _inspect_public(self.page, url, "算法-数据科学方向")
        self.assertTrue(result["entry"])
        self.assertFalse(result["resume_control"])
        self.assertFalse(self.page.evaluate("!!window.submitted"))
        html += "<div>安全验证</div>"
        with self.assertRaises(Blocked) as stopped:
            _inspect_public(self.page, url, "算法-数据科学方向")
        self.assertEqual(stopped.exception.reason, VERIFY_HINT)
        self.assertFalse(self.page.evaluate("!!window.submitted"))

    def test_two_moka_companies_cannot_share_a_form(self):
        targets = {name: base for base, name in BOARDS.items()}
        self.open(targets["智谱AI"])
        self.page.goto(targets["DeepSeek"] + "#/job/" + KEY)
        with self.assertRaisesRegex(Blocked, "原岗位"):
            self.adapter.fill_form(self.page, self.job, self.profile, self.resume)
        self.assertFalse(self.page.get_by_label("姓名").input_value())
        self.assertFalse(self.page.get_by_label("附件简历").input_value())

    def test_disabled_entry_or_hidden_file_is_not_ready(self):
        self.open(next(iter(BOARDS)))
        self.page.set_content("""<h1>数据分析实习</h1><button disabled>申请职位</button>
                           <form><label>简历<input type="file" hidden></label></form>""")
        state = self.adapter.inspect_form(self.page, self.job)
        self.assertFalse(state["entry"])
        self.assertFalse(state["resume_control"])

    def test_observe_only_and_login_guard(self):
        self.open(next(iter(BOARDS)))
        state = observe(self.page, self.adapter, self.job, 2)
        self.assertTrue(state["resume_control"])
        self.assertFalse(self.page.get_by_label("姓名").input_value())
        self.assertFalse(self.page.get_by_label("附件简历").input_value())
        self.page.evaluate("document.body.prepend('注册失败，请重新验证')")
        with self.assertRaises(Blocked) as stopped:
            self.adapter.open_apply_form(self.page, self.job)
        self.assertEqual(stopped.exception.reason, VERIFY_HINT)

    def test_popup_does_not_trigger_background_form(self):
        self.open(next(iter(BOARDS)))
        with self.page.expect_popup() as popup:
            self.page.evaluate("window.open('about:blank')")
        try:
            with self.assertRaisesRegex(Blocked, "新窗口"):
                self.adapter.inspect_form(self.page, self.job)
        finally:
            popup.value.close()

    def test_stop_before_filling(self):
        for change in ("document.body.prepend('安全验证')", "document.body.prepend('已投递')",
                       "document.querySelector('h1').textContent='其他岗位'",
                       "document.querySelector('form').insertAdjacentHTML('beforeend','<label>简历<input type=file></label>')",
                       "location.hash='#/job/another'"):
            with self.subTest(change=change):
                self.open(next(iter(BOARDS)))
                self.page.evaluate(change)
                with self.assertRaises(Blocked):
                    self.adapter.fill_form(self.page, self.job, self.profile, self.resume)
                self.assertFalse(self.page.get_by_label("姓名").input_value())
                self.assertFalse(self.page.get_by_label("附件简历").input_value())


if __name__ == "__main__":
    unittest.main()
