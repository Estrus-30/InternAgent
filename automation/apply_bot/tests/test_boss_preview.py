"""本地页面夹具，所有页面请求由测试拦截，不访问招聘站点。直接运行以启用浏览器测试。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apply_bot import browser, browser_session, config, discover
from apply_bot.portals import boss
from apply_bot.portals.base import Blocked

URL = "https://www.zhipin.com/web/geek/jobs?query=test"
CARD = """
<div class="job-card-wrapper">
  <a class="job-name" href="/job_detail/abc-123.html?token=unused">数据分析实习生</a>
  <span class="job-area">上海·浦东</span><span class="salary">200元/天</span>
  <div>每周4天 3个月 本科及以上</div><span class="company-name">示例公司</span>
  <span>招聘人员</span>
</div>
"""
DETAIL = """
<div class="job-detail-box">
  <a class="job-name" href="/job_detail/abc-123.html">数据分析实习生</a>
  <div class="job-sec-text">用 SQL 分析指标</div>
</div>
"""


class Preview(unittest.TestCase):
    def test_no_catalog_or_log_on_success_or_failure(self):
        with patch.object(discover, "launch", return_value=(Mock(), None, Mock())), \
             patch.object(discover, "job_catalog") as catalog, \
             patch.object(discover.source_monitor, "record_run") as log, \
             patch.dict(discover.DISCOVERERS, boss=Mock(side_effect=[[], Blocked("test")])):
            self.assertEqual(discover.main(["boss", "--list-url", URL]), 0)
            self.assertEqual(discover.main(["boss", "--list-url", URL]), 1)
            self.assertFalse(catalog.mock_calls)
            log.assert_not_called()

    def test_reject_profile_mixup(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, LOCALAPPDATA=tmp):
            for name in ["Microsoft/Edge/User Data", "Google/Chrome/User Data/Default"]:
                with self.assertRaises(browser_session.BrowserSessionError):
                    browser_session.browser_profile(Path(tmp) / name)
            profile = browser_session.browser_profile(Path(tmp) / "dedicated")
            other = "chrome" if config.BROWSER_CHANNEL == "msedge" else "msedge"
            with patch.object(config, "BROWSER_CHANNEL", other), self.assertRaises(browser_session.BrowserSessionError):
                browser_session.browser_profile(profile)

    def test_url(self):
        self.assertTrue(boss._list_url(URL))
        self.assertTrue(boss._list_url("https://www.zhipin.com/zhaopin/test"))
        self.assertFalse(boss._list_url("https://www.zhipin.com.example.org/web/geek/jobs"))


@unittest.skipUnless(__name__ == "__main__", "请单独运行本地浏览器测试")
class LocalBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        state = patch.object(config, "STATE_DIR", root / "state")
        state.start()
        cls.addClassCleanup(state.stop)
        cls.runtime, cls.context, cls.page = browser.launch(root / "profile")
        cls.addClassCleanup(cls.runtime.stop)
        cls.context.route("**/*", lambda route: route.fulfill(
            status=cls.status, content_type="text/html; charset=utf-8", body=cls.html))

    def load(self, html, status=200, **kwargs):
        type(self).html, type(self).status = html, status
        return boss.discover_jobs(self.page, list_url=URL, **kwargs)

    def test_cards(self):
        self.assertEqual(len(self.context.pages), 1)
        jobs = self.load(CARD * 2 + DETAIL, keyword="数据分析", location="上海市")
        self.assertEqual(jobs, [dict(id="abc-123", title="数据分析实习生", company="示例公司",
            city="上海", location="上海·浦东", salary="200元/天", education="本科及以上",
            days_per_week="每周4天", duration="3个月", description="用 SQL 分析指标",
            url="https://www.zhipin.com/job_detail/abc-123.html")])

    def test_missing_fields(self):
        jobs = self.load(CARD.replace('href=', 'data-ignore=') + DETAIL)
        self.assertEqual((jobs[0]["url"], jobs[0]["description"]), ("", ""))

    def test_manual_wait(self):
        html = """<script>history.replaceState(null, '', '/web/passport/zp/security.html');
            setTimeout(() => history.replaceState(null, '', '/web/geek/jobs'), 700)</script>"""
        self.assertEqual(len(self.load(html + CARD, manual_wait=4)), 1)

    def test_blocked(self):
        for html, status, reason in [
            ("访问受限" + CARD, 200, "受限"), ("安全验证" + CARD, 200, "验证"),
            (CARD, 403, "403"), (CARD, 429, "429"),
            ("<script>setTimeout(() => location.href='about:blank', 100)</script>", 200, "about:blank")
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(Blocked, reason):
                self.load(html, status)

    def test_empty(self):
        self.assertEqual(self.load("暂无相关职位"), [])

    def test_distinct_tabs(self):
        self.load(CARD)
        other = self.context.new_page()
        try:
            other.goto(URL)
            self.assertNotEqual(browser_session.page_target_id(self.page), browser_session.page_target_id(other))
        finally:
            other.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
