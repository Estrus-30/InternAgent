"""全程离线验证公开搜索和合并，不使用真实求职数据。"""
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apply_bot import config, daily_discovery as dd, web_index as web


def result(n=1, **kwargs):
    return dict({"title": "数据分析专员实习生 - 小米实习生招聘",
                 "url": f"https://xiaomi.jobs.f.mioffice.cn/internship/position/{n}/detail?token=private",
                 "snippet": "Highlights:\n上海\n校招\n实习\n职位描述\n岗位内容"}, **kwargs)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.opts = dd.validate_settings(dict(keywords=["数据分析"], cities=["上海"], companies=["xiaomi"],
                                              sources=["company"], web_sources=["xiaomi"], limit=10, detail_limit=0))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(dd, ROOT=root / "output", SETTINGS=root / "discovery.json"))
        self.enterContext(patch.multiple(config, APPLICATION_DB=root / "db", TRACKER_CSV=root / "tracker"))
        dd.SETTINGS.write_text(json.dumps(self.opts), encoding="utf-8")

    def test_transport_sse_and_json(self):
        example = result()
        block = f"Title: {example['title']}\nURL: {example['url']}\n{example['snippet']}"
        msg = json.dumps(dict(id=1, result=dict(content=[dict(type="text", text=block + "\n\n---\n\n" + block)])))
        self.assertEqual(len(web.parse_response("event: message\ndata: " + msg + "\n\n")), 2)
        self.assertEqual(web.parse_response(msg)[0]["url"], example["url"])
        for bad in [dict(isError=True), dict(content=[dict(type="text", text="captcha")]), {}]:
            with self.assertRaises(RuntimeError):
                web.parse_response(json.dumps(dict(id=1, result=bad)))

    def test_agreed_sources_and_no_personal_fields(self):
        with self.assertRaises(ValueError):
            dd.validate_settings(dict(self.opts, web_sources=["https://example.org"]))
        self.opts.update(preferred_companies=["secret"], preferred_industries=["private"])
        query = web.make_query("apple", self.opts)
        self.assertIn("Data Analyst", query)
        self.assertIn("Shanghai", query)
        self.assertNotIn("secret", query)
        self.assertNotIn("private", query)
        self.assertFalse(dd.validate_settings({k: v for k, v in self.opts.items() if k != "web_sources"})["web_sources"])

    def test_match_requires_host_title_city_and_open(self):
        self.assertTrue(web.extract("xiaomi", result(), self.opts))
        for record in [result(snippet="岗位职责：向上海团队汇报"), result(snippet="上海，该职位已下线"),
                       result(url=result()["url"].replace(".cn", ".cn.evil.org")),
                       result(title="运营实习生", snippet="上海\n任职要求：数据分析能力")]:
            self.assertIsNone(web.extract("xiaomi", record, self.opts))
        self.assertIsNone(web.extract("baidu", result(), self.opts))
        self.assertNotIn("token", str(web.extract("xiaomi", result(), self.opts)))

    def test_baidu_and_boss(self):
        baidu = result(url="https://talent.baidu.com/jobs/detail/INTERN/12345678-1234-1234-1234-123456789012",
                       title="百度校园招聘", snippet="百度校园招聘\n数据分析实习生（J123）\n上海市日常实习项目")
        self.assertIn("J123", web.extract("baidu", baidu, self.opts)["title"])
        boss = result(title="上海 数据分析实习生", url="https://m.zhipin.com/job_detail/abc.html?x=1")
        self.assertEqual(web.extract("boss", boss, self.opts)["url"], "https://www.zhipin.com/job_detail/abc.html")
        self.assertIsNone(web.extract("boss", dict(boss, url="https://www.zhipin.com/zhaopin/abc/"), self.opts))

    def test_cache_does_not_refresh_on_failure(self):
        _, _, cache = web.refresh(self.opts, {}, Mock(), fetch=lambda q: [result()])
        self.opts["web_sources"].append("boss")
        fetch = Mock(side_effect=RuntimeError("HTTP 429"))
        runs, links, new = web.refresh(self.opts, cache, Mock(), fetch=fetch)
        self.assertEqual([r["status"] for r in runs], ["error", "skipped"])
        fetch.assert_called_once()
        self.assertTrue(links[0]["cached"])
        self.assertEqual(cache, new)
        cache["xiaomi"]["time"] = "2000-01-01 00:00:00"
        self.assertFalse(web.refresh(self.opts, cache, Mock(), fetch=fetch)[1])
        self.opts.update(cities=["北京"])
        self.assertFalse(web.refresh(self.opts, new, Mock(), fetch=fetch)[1])

    def test_rotation(self):
        self.opts["web_sources"] = list(web.SITES)
        first, _, old = web.refresh(self.opts, {}, Mock(), fetch=lambda _: [], sleep=Mock())
        second, _, _ = web.refresh(self.opts, old, Mock(), fetch=lambda _: [], sleep=Mock())
        self.assertEqual(len({r["name"] for r in first + second if r["status"] == "ok"}), 8)
        self.assertEqual(sum(r["status"] == "skipped" for r in first), 4)

    def test_full_run_merge_and_read_only(self):
        with closing(sqlite3.connect(config.APPLICATION_DB)) as db:
            db.execute("CREATE TABLE job_sources (job_id TEXT, url TEXT)")
            db.execute("INSERT INTO job_sources VALUES (?,?)", ("old", result(3)["url"]))
            db.commit()
        direct = dict(id="1", company="小米", company_id="xiaomi", title="数据分析实习生",
                      url=result(1)["url"].split("?")[0], location="上海", internship=True, description="官方 JD")
        with patch.object(dd, "fetch", return_value={"results": [direct]}), \
             patch.object(web, "search", return_value=[result(), result(2), result(2), result(3)]):
            stats = dd.run({}, Mock())
        report = dd.latest()
        self.assertEqual((stats["new"], stats["web_leads"], report["web"]["duplicates"]), (1, 1, 3))
        self.assertEqual(report["jobs"][0]["jd"], "官方 JD")
        self.assertNotIn("private", json.dumps(report))
        self.assertNotIn("岗位内容", (dd.ROOT / "history.json").read_text(encoding="utf8"))
        self.assertIn("待核验 1 条", (dd.ROOT / "latest.txt").read_text(encoding="utf-8-sig"))
        with closing(sqlite3.connect(config.APPLICATION_DB)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM job_sources").fetchone()[0], 1)

    def test_unavailable_search_does_not_cancel_report(self):
        with patch.object(dd, "fetch", return_value={"results": []}), patch.object(web, "search", side_effect=TimeoutError):
            self.assertTrue(dd.run({}, Mock())["partial"])
        self.assertEqual(dd.latest()["web"]["runs"][0]["status"], "error")


if __name__ == "__main__":
    unittest.main()
