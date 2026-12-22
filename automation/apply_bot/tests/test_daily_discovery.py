"""实习发现回归。全部来源使用内存夹具，仅访问临时目录和本地随机端口。"""
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apply_bot import config, daily_discovery as dd, dashboard, discovery_runtime, job_catalog, tasks


def card(sid="one", **values):
    return {"id": sid, "title": "数据分析实习生", "company": "甲", "location": "上海",
            "url": "https://example.org/" + sid, **values}


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.enterContext(patch.multiple(config, APPLICATION_DB=root / "test.db",
                                         TRACKER_CSV=root / "tracker.csv", STATE_DIR=root))
        self.enterContext(patch.multiple(dd, ROOT=root / "report", SETTINGS=root / "discovery.json"))
        self.opts = dict(keywords=["数据分析"], cities=["上海"], sources=["shixiseng"],
                         companies=["meituan"], limit=10, detail_limit=2)
        dd.SETTINGS.write_text(json.dumps(self.opts), encoding="utf-8")
        self.enterContext(patch.object(dd, "time", Mock()))

    def scan(self, read, history=None):
        return dd.scan(self.opts, history or {}, read=read, progress=lambda _: None)

    def test_modes_across_list_detail_cache_and_previous_report(self):
        cards = [card(workMode="hybrid"), card("two")]
        read = Mock(side_effect=[{"results": cards}, {"id": "one", "description": "数据"},
                                 {"id": "two", "description": "支持线上实习"}, {"results": cards}])
        first, history = self.scan(read)
        again, _ = self.scan(read, history)
        for report in (first, again):
            self.assertEqual([j["work_mode"] for j in report["jobs"]], ["混合办公", "可远程"])
        self.assertEqual(read.call_count, 4)
        dd.ROOT.mkdir(exist_ok=True)
        path = dd.ROOT / "latest.json"
        original = json.dumps({"jobs": [dict(card(), jd="可远程办公", internship=True)]})
        path.write_text(original, encoding="utf8")
        self.assertEqual(dd.latest()["jobs"][0]["work_mode"], "可远程")
        self.assertEqual(path.read_text(encoding="utf8"), original)

    def test_manual_search_recovers_damaged_report(self):
        dd.ROOT.mkdir()
        path = dd.ROOT / "latest.json"
        path.write_bytes(b'{"jobs":')
        with self.assertRaises(dd.InvalidReport):
            dd.latest()
        with patch.object(dd, "fetch", side_effect=RuntimeError("offline")):
            with self.assertRaises(RuntimeError):
                dd.run({}, Mock())
        self.assertEqual(path.read_bytes(), b'{"jobs":')
        with patch.object(dd, "fetch", return_value={"results": []}):
            dd.run({}, Mock())
        self.assertEqual(dd.latest()["jobs"], [])
        self.assertEqual(next(dd.ROOT.glob("latest-damaged-*.json")).read_bytes(), b'{"jobs":')

    def test_empty_db_and_multiple_sources(self):
        config.APPLICATION_DB.touch()
        self.assertEqual(dd.existing(), (set(), set()))
        with closing(job_catalog.connect()) as db, db:
            db.execute("""INSERT INTO jobs(job_id, jd_text, first_seen_at, created_at, updated_at)
                          VALUES ('a','可以远程实习','','',''), ('b','仅线下实习','','','')""")
            db.execute("""INSERT INTO job_sources(job_id, provider, source_job_id, source_state)
                          VALUES ('a','test','1','closed_by_source'), ('a','test','2','open')""")
        candidates = {"a": {"closed": False}}
        dd.complete_saved(candidates, {"a"})
        self.assertFalse(candidates["a"]["closed"])
        for mode in ("remote", "远程", "线上"):
            page = job_catalog.list_jobs(work_mode=mode, read_only=True, per_page=1)
            self.assertEqual(page["total"], 1)
            self.assertEqual(page["items"][0]["work_mode"], "可远程")
            self.assertEqual(len(page["facets"]["work_mode"]), 2)
        self.assertEqual(job_catalog.get_job("a", read_only=True)["work_mode"], "可远程")
        with closing(sqlite3.connect(config.APPLICATION_DB)) as db, db:
            self.assertEqual(db.execute("SELECT work_mode FROM jobs WHERE job_id='a'").fetchone()[0], "")
            db.execute("UPDATE job_sources SET source_state='closed_by_source'")
        dd.complete_saved(candidates, {"a"})
        self.assertTrue(candidates["a"]["closed"])

    def test_remote_opt_in_and_preferences(self):
        defaults = dd.settings()
        self.assertFalse(defaults["nationwide_remote"])
        with self.assertRaises(ValueError):
            dd.validate_settings(dict(defaults, nationwide_remote="false"))
        dd.save_preferences({"previous": defaults, "settings": dict(defaults, nationwide_remote=True)})
        self.assertTrue(dd.settings()["nationwide_remote"])
        read = Mock(return_value={"results": [card("elsewhere", location="北京", description="支持远程实习")]})
        report, _ = self.scan(read)
        self.assertEqual((read.call_count, report["remote_count"], report["jobs"]), (1, 0, []))

    def test_remote_supplement_and_dedup(self):
        self.opts.update(nationwide_remote=True, cities=["上海","杭州"], detail_limit=0)
        local = card("one", description="支持远程办公")
        extra = card("two", location="北京", description="支持线上实习")
        read = Mock(side_effect=[{"results":[local]}, {"results":[]}, {"results":[local, extra, extra]}])
        report, history = self.scan(read)
        self.assertEqual(read.call_count, 3)
        self.assertNotIn("-l", read.call_args.args)
        self.assertEqual(read.call_args.args[3], "数据分析 远程")
        self.assertEqual([(j["source_job_id"], j["remote_extra"]) for j in report["jobs"]], [("one", False),("two", True)])
        self.assertEqual((report["remote_count"], report["new"], len(history["seen"])), (1, 2, 2))
        dd.save(report, history)
        self.assertEqual(dd.latest()["remote_count"], 1)
        self.assertIn("全国远程补充", (dd.ROOT / "latest.txt").read_text(encoding="utf8"))
        self.assertFalse(config.APPLICATION_DB.exists())

    def test_remote_requires_evidence_and_eligibility(self):
        self.opts.update(nationwide_remote=True, detail_limit=0, min_daily_salary=180)
        remote = dict(location="北京", description="远程办公")
        rows = [card(str(i), location="全国", description=text) for i, text in enumerate((
            "线上面试", "不接受线上实习", "远程办公，每周两天到岗", "远程办公，需定期到公司",
            "混合办公", "可远程，需定期到岗", "居家办公，需常驻北京", "支持远程办公，仅限本地", "全程线上实习，必须在北京居住", "每周远程两天", ""))]
        rows += [card("usa", location="United States", description="Fully remote"),
                 card("ft", title="数据分析全职/实习", **remote), card("cheap", salary="120/天", **remote),
                 card("expired", deadline="2020-01-01", **remote), card("other", title="运营实习", **remote),
                 card("ok", location="北京", description="自备电脑，远程办公，无需到公司，日薪200元")]
        report, hist = self.scan(Mock(side_effect=[{"results":[]}, {"results":rows}]))
        self.assertEqual([j["source_job_id"] for j in report["jobs"]], ["ok"])
        self.assertEqual(len(hist["seen"]), 1)
        self.assertIn("未确认远程", "".join(report["runs"][0]["notes"]))

    def test_shared_budget_and_remote_cache(self):
        self.opts.update(nationwide_remote=True)
        local = {"results":[card("a"),card("b")]}
        remote = {"results":[card("z", location="全国"), card("c", location="北京", title="数据分析实习（居家办公）")]}
        read = Mock(side_effect=[local, remote, {"id":"a", "description":"岗位要求"}, {"id":"c", "description":"远程办公"}])
        report, hist = self.scan(read)
        self.assertEqual([r.args[2] for r in read.call_args_list[2:]], ["a", "c"])
        self.assertEqual((report["new"], report["remote_count"]), (3, 1))
        self.opts["detail_limit"] = 0
        second, _ = self.scan(Mock(side_effect=[local,remote]), hist)
        self.assertEqual((second["new"],second["remote_count"]), (0,1))
        self.assertEqual(second["jobs"][-1]["jd"], "远程办公")

    def test_remote_does_not_retry_blocked_source(self):
        self.opts.update(nationwide_remote=True)
        read = Mock(side_effect=[{"results":[card()]}, {"results":[card("remote", location="北京")]}, RuntimeError("403")])
        report, _ = self.scan(read)
        self.assertEqual(read.call_count, 3)
        self.assertEqual(report["runs"][0]["status"], "partial")
        self.assertEqual(len(report["jobs"]), 1)
        read = Mock(side_effect=[{"results":[card()], "meta":{"stopped":True}}])
        self.scan(read)
        self.assertEqual(read.call_count, 1)

    def test_remote_domestic_official_reuses_list(self):
        self.opts.update(nationwide_remote=True, sources=["company"], companies=["jd"])
        row = card(company_id="jd", location="北京", title="数据分析", internship=True,
                   description="可远程", url="https://campus.jd.com/#/details?id=1")
        read = Mock(return_value={"results":[row]})
        report, _ = self.scan(read)
        self.assertEqual((read.call_count,report["remote_count"]), (1,1))

    def test_remote_international_search_china_only(self):
        self.opts.update(nationwide_remote=True, sources=["company"], companies=["intel"])
        row = card(company_id="intel", location="China - Remote", title="Data Analyst Intern",
                   description="数据分析", internship=True, url="https://intel.wd1.myworkdayjobs.com/External/job/123")
        read = Mock(side_effect=[{"results":[]},{"results":[row, dict(row, id="ignored", location="Remote - US")]}])
        report, _ = self.scan(read)
        self.assertEqual(report["remote_count"], 1)
        with patch.object(dd, "find_bun", return_value="bun"), patch.object(dd.campus, "request") as request:
            dd.fetch(*read.call_args.args)
            request.assert_called_once_with("bun","search","intel","数据分析","China")

    def test_deadline_formats_and_conflicts(self):
        for text in ("2028年2月29日", "2028/2/29", "2028-02-29T17:00:00+08:00", "2028.2.29"):
            self.assertEqual(job_catalog.parse_deadline(text), "2028-02-29")
        for text in ("2027-02-29", "2027-01-35", "2026/1.02", "2029-09-30起", "截至月底"):
            self.assertEqual(job_catalog.parse_deadline(text), "")
        for text in ("原定投递截止日期为2020年1月1日", "申请截止：2020-01-01 至 2028-02-01",
                     "面试时间2020年1月1日", "申请截止2020-01-01，投递截止2021-02-02", "报名截止2026-02-30"):
            item = {"jd":text}
            dd.supplement_deadline(item)
            self.assertNotIn("deadline", item)
        rows = [card("a",description="投递截止时间：2028年2月29日"),
                card("b",description="Application deadline: 2028/3/2"),
                card("c",deadline="2029-01-01",description="申请截止：2026-02-01")]
        with patch.object(job_catalog,"today",return_value="2028-03-01"):
            report, _ = self.scan(Mock(return_value={"results":rows}))
        self.assertEqual(report["expired"], 1)
        self.assertEqual([j["deadline"] for j in report["jobs"]],["2028-03-02","2029-01-01"])
        self.assertIn("1 天后截止", report["jobs"][0]["checks"])

    def test_digest_multiple_runs_and_rollover(self):
        self.opts["detail_limit"] = 0
        local = card("a",description="线上实习")
        b = card("b",deadline="2030-01-04")
        def run_at(when, rows, hist):
            with patch.object(job_catalog,"today",return_value=when[:10]), patch.object(job_catalog,"now",return_value=when):
                report, history = self.scan(Mock(return_value={"results":rows}),hist)
                dd.save(report,history)
                return dd.latest(),history
        one, hist = run_at("2030-01-01 08:00:00",[local],{})
        two, hist = run_at("2030-01-01 12:00:00",[local,b],hist)
        self.assertEqual((one["new"],two["new"]), (1,1))
        self.assertEqual(len(two["daily"]["items"]),2)
        self.assertEqual(two["daily"]["items"][0]["first_at"],"2030-01-01 08:00:00")
        three, hist = run_at("2030-01-01 18:00:00",[b],hist)
        self.assertEqual(three["new"],0)
        self.assertEqual(len(three["jobs"]),1)
        digest=three["daily"]
        self.assertEqual([r["current"] for r in digest["items"]],[False,True])
        self.assertEqual((digest["remote"],digest["due_soon"],digest["missing_jd"]), (1,1,1))
        self.assertIn("早前发现", (dd.ROOT/"latest.txt").read_text(encoding="utf8"))
        four, hist = run_at("2030-01-01 21:00:00",[dict(local,isOpen=False)],hist)
        self.assertEqual(len(four["daily"]["items"]),1)
        five, _ = run_at("2030-01-02 08:00:00",[b,card("c")],hist)
        self.assertEqual([r["title"] for r in five["daily"]["items"]],["数据分析实习生"])
        self.assertEqual(five["daily"]["items"][0]["url"],card("c")["url"])

    def test_old_report_expiry_does_not_mutate_snapshot(self):
        self.opts["detail_limit"]=0
        with patch.object(job_catalog,"today",return_value="2030-04-01"):
            report, history = self.scan(Mock(return_value={"results":[card("a",deadline="2030-04-01"),
                                                 card("b",deadline="2030-04-03")]}))
            dd.save(report,history)
        path=dd.ROOT/"latest.json"
        before=path.read_bytes()
        with patch.object(job_catalog,"today",return_value="2030-04-02"):
            shown=dd.latest()
            self.assertEqual(shown,dd.latest())
        self.assertEqual((shown["expired"],shown["new"],len(shown["daily"]["items"])), (1,1,1))
        self.assertEqual(shown["jobs"][0]["checks"],["1 天后截止"])
        self.assertEqual(path.read_bytes(),before)

    def test_missing_known_jd_preview_only(self):
        key = job_catalog.prepare_item(dict(card(),provider="shixiseng",source_job_id="one"))["job_id"]
        with closing(job_catalog.connect()) as db, db:
            db.execute("INSERT INTO jobs(job_id, first_seen_at, created_at, updated_at) VALUES (?,'','','')",(key,))
            db.execute("INSERT INTO job_sources(job_id,provider,source_job_id) VALUES (?,'shixiseng','one')",(key,))
        read=Mock(side_effect=[{"results":[card()]},{"id":"one","description":"本科及以上，每周需到岗3天，实习至少半年，每日薪资180元"},
                               {"results":[card()]}])
        first,hist=self.scan(read)
        j=first["jobs"][0]
        self.assertEqual((j["jd_source"],j["months"],j["salary"],j["missing_fields"]),("detail",6,"180元/天",[]))
        self.assertEqual((first["new"], first["known"]), (0,1))
        again,_=self.scan(read,hist)
        self.assertEqual((again["jobs"][0]["jd_source"],read.call_count), ("cache",3))
        self.assertEqual(job_catalog.get_job(key,read_only=True)["jd_text"],"")

    def test_closed_detail_not_revived_by_budget_or_access_failure(self):
        read = Mock(side_effect=[{"results":[card()]},{"id":"one","description":"岗位已招满"}])
        first, hist = self.scan(read)
        self.assertFalse(first["jobs"])
        self.opts["detail_limit"]=0
        second, hist = self.scan(Mock(return_value={"results":[card()]}),hist)
        self.assertFalse(second["jobs"])
        self.opts["detail_limit"]=1
        third, _ = self.scan(Mock(side_effect=[{"results":[card(isOpen=True)]}, RuntimeError("HTTP 403")]),hist)
        self.assertEqual(third["jobs"][0]["jd_source"],"failed")
        self.assertEqual(third["runs"][0]["status"],"partial")
        self.assertEqual(third["filtered"],{})

    def test_snapshot_incremental(self):
        read = Mock(side_effect=[{"results": [card(), card(), card("two")]},
                                {"id": "one", "description": "A"}, {"id": "two", "description": "B"},
                                {"results": [card(), card("two")]}])
        first, history = self.scan(read)
        again, _ = self.scan(read, history)
        self.assertEqual((first["new"], again["new"], read.call_count), (2, 0, 4))
        self.assertEqual([j["jd"] for j in again["jobs"]], ["A", "B"])
        self.assertTrue(all(j["fit"] == "unknown" for j in first["jobs"]))
        self.assertFalse(config.APPLICATION_DB.exists())

    def test_catalog_and_tracker_read_only(self):
        item = dict(card(), provider="shixiseng", source_job_id="one", jd_text="existing")
        with closing(sqlite3.connect(config.APPLICATION_DB)) as db:
            db.execute("CREATE TABLE job_sources (job_id TEXT)")
            db.execute("INSERT INTO job_sources VALUES (?)", (job_catalog.prepare_item(item)["job_id"],))
            db.commit()
        config.TRACKER_CSV.write_text("company,role,source,status\n另一个,数据分析实习生,https://example.org/other,applied\n", encoding="utf-8")
        with closing(sqlite3.connect(config.APPLICATION_DB)) as conn:
            before = conn.execute("PRAGMA data_version").fetchone()
            read = Mock(return_value={"results": [card(), card("other", company="另一个")]})
            report, _ = self.scan(read)
            self.assertEqual((report["known"], report["new"], read.call_count), (2, 0, 1))
            self.assertEqual(len(report["jobs"]), 2)
            self.assertTrue(all(j["known"] and not j["first"] for j in report["jobs"]))
            self.assertEqual(conn.execute("PRAGMA data_version").fetchone(), before)

    def test_exclusions_and_pending(self):
        self.opts.update(sources=["tencent"], detail_limit=0)
        rows = [card("a", title="高级数据分析师"), card("b", title="数据分析师"),
                card("c", deadline="2001-01-01"), card("d", location="北京"),
                card("e", url="javascript:alert(1)"), card("f", title="市场实习生")]
        report, _ = self.scan(Mock(return_value={"results": rows}))
        self.assertEqual((report["expired"], report["new"], len(report["jobs"])), (1, 0, 1))
        self.assertFalse(report["jobs"][0]["internship"])

    def test_no_retry_and_other_providers_continue(self):
        self.opts.update(sources=["shixiseng", "company"], cities=["上海", "杭州"], companies=["deepseek"])
        read = Mock(side_effect=[RuntimeError("HTTP 403"), {"results": [card(company_id="deepseek",
                    description="JD")], "meta": {"output_truncated": True}}, {"results": []}])
        report, _ = self.scan(read)
        self.assertEqual(read.call_count, 3)
        self.assertEqual([r["status"] for r in report["runs"]], ["error", "partial"])
        self.assertEqual(report["new"], 1)

    def test_boss_separate_and_clean(self):
        links = ["https://www.zhipin.com/job_detail/J1.html?token=secret",
                 "https://m.zhipin.com/job_detail/J1.html", "https://zhipin.com/zhaopin/x/",
                 "https://zhipin.com.evil.org/job_detail/J2.html", "https://www.zhipin.com/web/user/"]
        result = dd.boss_index([dict(title="上海数据分析实习", url=u) for u in links], self.opts)
        self.assertEqual((result["details"], result["groups"], len(result["links"])), (1, 1, 2))
        self.assertNotIn("secret", str(result))
        with patch.object(dd, "fetch", return_value={"results": []}):
            dd.run({}, Mock(), index=result)
            dd.run({}, Mock())
        self.assertEqual(dd.latest()["boss"], result)
        self.assertEqual(dd.latest()["jobs"], [])

    def test_detail_budget_and_id(self):
        self.opts.update(detail_limit=1)
        read = Mock(side_effect=[{"results": [card(), card("two")]}, {"id": "wrong", "description": "X"}])
        report, _ = self.scan(read)
        self.assertEqual(report["runs"][0]["status"], "partial")
        self.assertFalse(any(j["jd"] for j in report["jobs"]))
        self.assertEqual(read.call_count, 2)

    def test_detail_cache_change_and_expiry(self):
        read = Mock(side_effect=[{"results": [card(date="2026-12-01")]},
                                {"id": "one", "description": "A", "deadline": "2000-02-01"},
                                {"results": [card(date="2026-12-02")]},
                                {"id": "one", "description": "B"}])
        first, history = self.scan(read)
        second, _ = self.scan(read, history)
        self.assertEqual((first["expired"], first["new"], read.call_count), (1, 0, 4))
        self.assertEqual(second["jobs"][0]["jd"], "B")
        self.assertEqual(second["new"], 1)

    def test_closed_and_deadline_warnings(self):
        self.opts.update(detail_limit=0)
        rows = [card("gone", description="该职位已下线"), card("gone2", source_state="closed_by_source"),
                card("current", deadline="2026-12-20"), card("recent", deadline="2026-12-22"),
                card("unknown", source_state="unavailable"), card("bad", deadline="2026-02-30")]
        with patch.object(job_catalog, "today", return_value="2026-12-20"):
            report, history = self.scan(Mock(return_value={"results": rows}))
        self.assertEqual(report["filtered"], {"来源已关闭": 2})
        self.assertEqual(len(history["unavailable"]), 2)
        checks = {j["source_job_id"]: j["checks"] for j in report["jobs"]}
        self.assertIn("今天截止", checks["current"])
        self.assertIn("2 天后截止", checks["recent"])
        self.assertIn("截止日期待核实", checks["bad"])
        self.assertIn("unknown", checks)

    def test_new_deadline_takes_precedence_over_cached_details(self):
        read = Mock(side_effect=[{"results": [card()]}, {"id": "one", "description": "A", "deadline": "2099-10-01"},
                                {"results": [card(deadline="2099-11-02")]}])
        _, history = self.scan(read)
        again, _ = self.scan(read, history)
        self.assertEqual(again["jobs"][0]["deadline"], "2099-11-02")
        self.assertEqual(again["jobs"][0]["jd"], "A")

    def test_detail_closure_and_expired_cache(self):
        read = Mock(side_effect=[{"results": [card(), card("two")]},
                                {"id": "one", "description": "岗位已关闭"},
                                {"id": "two", "description": "旧 JD", "deadline": "2000-01-01"},
                                {"results": [card("two")]}])
        first, history = self.scan(read)
        self.assertEqual((first["new"], first["expired"], first["filtered"]["来源已关闭"]), (0, 1, 1))
        self.opts.update(detail_limit=0)
        second, _ = self.scan(read, history)
        self.assertEqual((second["new"], second["expired"]), (0, 1))

    def test_local_aliases_and_boundaries(self):
        self.opts["keywords"] = ["数据分析实习生"]
        rows = [card("a", title="Data-Analytics Intern"), card("b", title="数据分析实习"),
                card("c", title="Senior Data Analyst"), card("d", title="Metadata Analyst Intern")]
        read = Mock(side_effect=[{"results": rows}, {"id": "b", "description": "B"}, {"id": "a", "description": "A"}])
        report, _ = self.scan(read)
        self.assertEqual([j["source_job_id"] for j in report["jobs"]], ["a", "b"])
        self.assertIn("同义词", report["jobs"][0]["match_reason"])
        self.assertEqual([j["jd"] for j in report["jobs"]], ["A", "B"])
        self.assertFalse(dd.campus.matches("Internal Audit", "上海", "intern", "上海"))
        self.assertFalse(dd.campus.matches("Training Intern", "上海", "AI", "上海"))
        self.assertFalse(dd.campus.matches("AI 实习", "ShanghaiWest", "AI", "上海"))

    def test_retry_only_before_task_starts(self):
        clock = iter(datetime(2026, 12, 20, 9, minute) for minute in (0, 1, 4, 5, 6))
        submit = Mock(side_effect=[OSError(), {}])
        with self.assertRaises(StopIteration):
            dd.schedule("09:00", submit, lambda: next(clock), lambda _: None)
        self.assertEqual(submit.call_count, 2)
        now = datetime(2026, 12, 20, 11)
        for status in ("failed", "interrupted", "partial", "running", "queued"):
            task = dict(started_at="2026-12-20 10:00:00", status=status)
            state = dd.schedule_status("09:00", now, None, task)
            self.assertFalse(state["due"])
            self.assertEqual(state["next"], "2026-12-21 09:00")
        task = dict(created_at="2026-12-20 10:00:00", status="interrupted")
        self.assertTrue(dd.schedule_status("09:00", now, None, task)["due"])

    def test_early_manual_success_does_not_replace_schedule(self):
        now = datetime(2026, 12, 20, 10)
        task = dict(scheduled=False, finished_at="2026-12-20 08:12:00", status="succeeded")
        report = {"time": "2026-12-20 08:11:00"}
        self.assertTrue(dd.schedule_status("09:00", now, report, task)["due"])
        for status in ("failed", "partial"):
            self.assertFalse(dd.schedule_status("09:00", now, report, {**task, "status":status})["due"])

    def test_restarted_task_queue(self):
        db = config.STATE_DIR / "tasks.json"
        db.write_text(json.dumps({"tasks": {
            "one": dict(kind="discover_preview", status="queued", created_at="2026-12-20 09:00:00"),
            "two": dict(kind="fill_job", status="running", created_at="2026-12-20 10:00:00")
        }}), encoding="utf-8")
        with patch.multiple(tasks, TASKS_PATH=db, _tasks={}):
            tasks._load_persisted()
            self.assertEqual(tasks.last_discovery()["status"], "interrupted")
            self.assertEqual(tasks.get_task("two")["status"], "interrupted")
            self.assertFalse(tasks.active_fill_job_ids())

    def test_schedule_once_and_startup(self):
        clock = iter(datetime(2026, 12, d, h) for d, h in [(18, 8), (18, 9), (18, 10), (19, 10), (19, 11)])
        submit = Mock()
        with patch.object(dd, "latest", return_value={"time": "2026-12-18 09:01:00"}):
            with self.assertRaises(StopIteration):
                dd.schedule("09:00", submit, lambda: next(clock), lambda _: None)
        submit.assert_called_once_with("discover_preview", {"scheduled": True})

    def test_config_and_task_boundary(self):
        self.assertIs(tasks._resolve_runner({"kind":"discover_preview"}), dd.run)
        for changes in ({"daily_at": "24:10"}, {"sources": ["boss"]}, {"keywords": ["--write"]},
                        {"detail_limit": -1}, {"sources": ["linkedin"]}):
            dd.SETTINGS.write_text(json.dumps({**self.opts, **changes}), encoding="utf-8")
            with self.assertRaises(ValueError):
                dd.settings()

    def test_defaults_and_validation(self):
        old = dd.settings()
        self.assertIsNone(old["daily_at"])
        self.assertEqual(old["preferred_companies"], [])
        for changes in ({"days_per_week": True}, {"months": 0}, {"min_daily_salary": -10},
                        {"available_from": "2027-02-29"}, {"exclude_keywords": "销售"},
                        {"companies": [], "sources": ["company"]}, {"cities": ["杭", "沪", "津"],
                         "keywords": ["数据", "产品", "分析"]}, {"personal_profile": {}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                dd.validate_settings({**old, **changes})
        self.assertEqual(dd.settings(), old)

    def test_preference_filter_and_relaxation(self):
        self.opts.update(min_daily_salary=150, days_per_week=4, months=4, available_from="2027-03-01",
                         exclude_companies=["乙"], exclude_keywords=["外包"], detail_limit=0)
        rows = [card("low", salary="100-149元/天"), card("range", salary="100-150/天"),
                card("unknown", salary="3000/月", deadline="2099-01-01"),
                card("days", daysPerWeek=5), card("months", months=5), card("blocked", company="乙公司"),
                card("title", title="外包数据分析实习生"), card("early", description="最晚2027年2月20日到岗"),
                card("ok", salary="150/天", daysPerWeek=4, months=4, description="最晚2027-03-01入职")]
        read = Mock(return_value={"results": rows})
        report, history = self.scan(read)
        self.assertEqual(report["new"], 3)
        self.assertEqual(len(report["filtered"]), 6)
        self.assertEqual(len(history["seen"]), 3)
        checks = {job["source_job_id"]: job["checks"] for job in report["jobs"]}
        self.assertEqual(checks["ok"], [])
        self.assertIn("部分日薪报价低于预期", checks["range"])
        self.assertIn("日薪待确认", checks["unknown"])
        self.opts.update(months=5)
        again, _ = self.scan(read, history)
        self.assertEqual(again["new"], 1)
        self.assertEqual([j["source_job_id"] for j in again["jobs"] if j["first"]], ["months"])

    def test_preference_cache_details_and_budget(self):
        self.opts.update(detail_limit=1, exclude_companies=["乙"], days_per_week=3, preferred_industries=["金融"])
        rows = {"results": [card("skip", company="乙"), card("target")]}
        read = Mock(side_effect=[rows, {"id": "target", "description": "JD", "industry": "金融业",
                                        "daysPerWeek": 4}, rows])
        first, history = self.scan(read)
        self.assertEqual(first["new"], 0)
        self.opts.update(days_per_week=4)
        second, _ = self.scan(read, history)
        self.assertEqual(read.call_count, 3)
        self.assertEqual(second["jobs"][0]["highlights"], ["偏好行业"])
        self.assertEqual(second["new"], 1)

    def test_priorities(self):
        self.opts.update(preferred_companies=["abc"], limit=1, detail_limit=0)
        read = Mock(return_value={"results": [card("a"), card("b", company="ABC科技"),
                    card("c", company="腾讯科技（深圳）有限公司"), card("d", company="P&G"),
                    card("e", company="腾讯项目外包"), card("f", company="家得宝"), card("a")]})
        result, _ = self.scan(read)
        self.assertEqual([j["source_job_id"] for j in result["jobs"]], ["c", "d", "f", "a", "b", "e"])
        self.assertEqual(sum(job["priority_company"] for job in result["jobs"]), 3)
        self.assertEqual(result["new"], 6)
        self.assertTrue(all(j["fit"] == "unknown" for j in result["jobs"]))

    def test_due_off_and_once_across_processes(self):
        with patch.object(dd, "fetch", return_value={"results": []}) as fetch:
            self.assertIn("skipped", dd.run({"scheduled": True}, Mock()))
            self.assertFalse(dd.ROOT.exists())
            self.opts.update(daily_at="00:00")
            dd.SETTINGS.write_text(json.dumps(self.opts), encoding="utf-8")
            with discovery_runtime.claim(dd.ROOT) as acquired:
                self.assertTrue(acquired)
                self.assertIn("skipped", dd.run({"scheduled": True}, Mock()))
                with self.assertRaises(RuntimeError):
                    dd.run({}, Mock())
            fetch.assert_not_called()
            self.assertEqual(dd.run({"scheduled": True}, Mock())["new"], 0)
            self.assertIn("skipped", dd.run({"scheduled": True}, Mock()))
            fetch.assert_called_once()
            self.assertEqual(discovery_runtime.recent(dd.ROOT)["status"], "succeeded")
            self.assertFalse(config.APPLICATION_DB.exists())

    def test_error_or_crash_not_retried(self):
        self.opts.update(daily_at="00:00")
        dd.SETTINGS.write_text(json.dumps(self.opts), encoding="utf-8")
        with patch.object(dd, "_run_search", side_effect=RuntimeError("not public")) as scan:
            with self.assertRaises(RuntimeError):
                dd.run({"scheduled": True}, Mock())
            self.assertIn("skipped", dd.run({"scheduled": True}, Mock()))
            self.assertNotIn("not public", str(discovery_runtime.read(dd.ROOT)))
            discovery_runtime.record(dd.ROOT, {"status": "running", "started_at": job_catalog.now()})
            self.assertEqual(discovery_runtime.recent(dd.ROOT)["status"], "interrupted")
            self.assertIn("skipped", dd.run({"scheduled": True}, Mock()))
            scan.assert_called_once()

    def test_live_schedule(self):
        times = iter([None, "11:00", "09:00", "09:00", None, "08:00"])
        days = iter([18, 18, 18, 18, 19, 20])
        submit = Mock()
        with self.assertRaises(StopIteration):
            dd.schedule(lambda: next(times), submit, lambda: datetime(2026, 12, next(days), 10), lambda _: None)
        self.assertEqual(submit.call_count, 2)

    def test_preferences_api(self):
        example = dd.SETTINGS.with_name("discovery.example.json")
        dd.SETTINGS.rename(example)
        with dashboard.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{server.server_port}/api/discovery/preferences"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            def call(payload=None, origin="http://127.0.0.1:4173"):
                body = None if payload is None else json.dumps(payload).encode()
                try:
                    with opener.open(urllib.request.Request(url, body, {"Origin": origin})) as resp:
                        return resp.status, json.load(resp)
                except urllib.error.HTTPError as exc:
                    return exc.code, json.load(exc)

            try:
                code, original = call()
                self.assertEqual(code, 200)
                self.assertFalse(original["custom"] or dd.SETTINGS.exists())
                current = original["settings"]
                new = {**current, "keywords": ["商业分析"], "daily_at": "09:00"}
                payload = {"settings": new, "previous": current}
                for value in (None, payload):
                    self.assertEqual(call(value, "https://example.org")[0], 403)
                    with patch.object(dashboard, "PUBLIC_MODE", True):
                        self.assertEqual(call(value)[0], 404)
                self.assertFalse(dd.SETTINGS.exists())
                self.assertEqual(call(payload)[0], 200)
                self.assertEqual(server.daily_at, "09:00")
                self.assertEqual(call()[1]["settings"], new)
                self.assertEqual(call(payload)[0], 400)
                self.assertEqual(call({"previous": new, "settings": {**new, "months": 99}})[0], 400)
                self.assertEqual(dd.settings(), new)
                self.assertEqual(call({"previous": new, "settings": current})[0], 200)
                self.assertIsNone(server.daily_at)
                self.assertFalse(config.APPLICATION_DB.exists() or dd.ROOT.exists())
            finally:
                server.shutdown()
                thread.join()

    def test_campus_evidence_and_domains(self):
        row = card(title="数据分析", company_id="jd", internship=True, url="https://campus.jd.com/#/details?id=123")
        self.assertTrue(dd.classify("company", row, "数据分析实习生", "上海")["internship"])
        for change in [{"internship": False}, {"title": "社招数据分析"}, {"url": "https://campus.jd.com.example.org/"}]:
            self.assertIsNone(dd.classify("company", {**row, **change}, "数据分析", "上海"))
        self.assertTrue({"baidu", "huawei", "microsoft"} <= dd.company_choices().keys())
        self.assertNotIn("apple", dd.company_choices())
        self.assertIn("baidu", dd.preferences()["boards"])

    def test_public_lists_reused_and_isolated(self):
        self.opts.update(sources=["company"], companies=["baidu", "huawei", "microsoft"],
                         cities=["上海", "北京"], keywords=["数据分析", "实习"], detail_limit=0)
        hit = card(title="Data Analyst Intern", location="Shanghai, China", company_id="microsoft",
                   url="https://www.microsoft.com/en-us/research/opportunity/one/", internship=True)
        read = Mock(side_effect=[RuntimeError("HTTP 403"), {"results": []},
                                 {"results": [hit]}, {"results": []}])
        report, _ = self.scan(read)
        self.assertEqual(read.call_count, 4)
        self.assertEqual(report["runs"][0]["status"], "error")
        self.assertEqual(report["new"], 1)
        self.assertEqual(report["jobs"][0]["tenant"], "microsoft")

    def test_baidu_batches_follow_normalized_keyword(self):
        self.opts.update(sources=["company"], companies=["baidu"], cities=["上海", "北京"],
                         keywords=["数据分析", "数据分析实习生", "软件开发"])
        read = Mock(return_value={"results": []})
        self.scan(read)
        self.assertEqual([call.args[3] for call in read.call_args_list], ["数据分析", "软件开发"])

    def test_stopped_page_still_filters_cached_rows_locally(self):
        self.opts.update(sources=["company"], companies=["microsoft"], cities=["上海", "北京"],
                         keywords=["数据分析", "实习"])
        hit = card(title="Research Intern", location="Shanghai, China", company_id="microsoft",
                   url="https://www.microsoft.com/en-us/research/opportunity/one/", internship=True)
        read = Mock(return_value={"results": [hit], "meta": {"stopped": True}})
        report, _ = self.scan(read)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(report["new"], 1)
        self.assertEqual(report["runs"][0]["status"], "partial")

    def test_foreign_alias_and_cache(self):
        self.opts.update(sources=["company"], companies=["intel"], keywords=["数据分析", "Data Analyst"])
        row = card(title="Data Analyst Intern", location="PRC, Shanghai", company_id="intel",
                   url="https://intel.wd1.myworkdayjobs.com/External/job/a_one", internship=True)
        read = Mock(side_effect=[{"results": [row]}, {"id": "one", "description": "岗位职责"}, {"results": [row]}])
        first, history = self.scan(read)
        second, _ = self.scan(read, history)
        self.assertEqual((first["new"], second["new"], read.call_count), (1, 0, 3))
        self.assertEqual(second["runs"][0]["with_jd"], 1)
        self.assertEqual(second["jobs"][0]["fit"], "unknown")

    def test_campus_detail_isolation_and_partial(self):
        self.opts.update(sources=["company"], companies=["intel", "tencent_campus"], cities=["上海", "深圳"])
        row = card(title="Data Analyst Intern", location="Shanghai", company_id="intel",
                   url="https://intel.wd1.myworkdayjobs.com/External/job/a_one", internship=True)
        qq = card("two", company_id="tencent_campus", internship=True, url="https://join.qq.com/123")
        read = Mock(side_effect=[{"results": [row], "meta": {"stopped": True, "warnings": ["HTTP 403"]}},
                                 {"results": [qq]}, {"id": "two", "description": "详情"}])
        report, _ = self.scan(read)
        self.assertEqual(read.call_count, 3)
        self.assertEqual([r["status"] for r in report["runs"]], ["partial", "ok"])
        self.assertEqual([r["with_jd"] for r in report["runs"]], [0, 1])
        self.assertEqual(report["new"], 2)

    def test_official_index_offline_and_separate(self):
        base = "https://talent.baidu.com/jobs/detail/INTERN/00000000-0000-0000-0000-000000000001"
        row = dict(title="数据分析实习生", city="上海", url=base + "?secret=remove")
        with patch.object(dd, "fetch") as fetch:
            self.assertEqual(dd.save_campus_index([row, row, {**row, "url": base.replace("INTERN", "GRADUATE")},
                {**row, "url": base.replace(".com", ".com.example.org")},
                {**row, "url": base[:-1] + "2", "city": "北京"}]), 2)
            self.assertEqual([x["url"] for x in dd.campus_index()["links"]], [base])
            self.assertIsNone(dd.latest())
            self.assertFalse(config.APPLICATION_DB.exists())
            fetch.assert_not_called()

    def test_moka_cards_and_location(self):
        url = dd.campus.BOARDS["didi"]["url"] + "#/job/ab7c35f1-7886-4d8c-9b8c-9813fd385edf"
        card1 = dict(url=url, info=[], lines=["急", "数据分析实习生", "发布于 2026-12-03", "实习", "|",
                                           "硕士", "|", "北京市", "配合上海市团队"])
        page = dd.campus.moka_cards("didi", [card1, {**card1, "lines": ["经理", "全职", "|", "上海市"]}])
        self.assertEqual(len(page["results"]), 1)
        row = page["results"][0]
        self.assertEqual((row["title"], row["location"], row["date"]), ("数据分析实习生", "北京市", "2026-12-03"))
        self.assertIsNone(dd.classify("company", row, "数据分析", "上海"))
        with self.assertRaises(RuntimeError):
            dd.campus.moka_cards("dji", [card1])

    def test_all_boards_selectable_except_links(self):
        choices = dd.company_choices()
        for key, board in dd.campus.BOARDS.items():
            self.assertEqual(key in choices, board["mode"] != "link")
        self.assertTrue({"pwc", "ey", "deloitte", "kpmg"} <= choices.keys())
        with self.assertRaises(RuntimeError):
            dd.campus.request("no-bun", "detail", "didi", "123", "https://example.org/job")

    def test_bilibili_no_retry_for_new_keyword_or_city(self):
        self.opts.update(sources=["company"], companies=["bilibili"], keywords=["测试", "数据"],
                         cities=["上海", "北京"])
        read = Mock(return_value={"results": [], "meta": {"fetched": 0, "complete": True}})
        result, _ = self.scan(read)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(result["runs"][0]["status"], "ok")

    def test_detail_budget_rotates_across_employers(self):
        self.opts.update(sources=["company"], companies=["intel", "nvidia", "puma"], detail_limit=6)
        calls = []

        def read(source, action, *args):
            employer = args[args.index("--companies") + 1]
            if action == "detail":
                calls.append(employer)
                return {"id": args[0], "description": "JD"}
            return {"results": [card(str(i), company_id=employer, internship=True,
                    url=dd.campus.BOARDS[employer]["url"] + "/job/shanghai/test_" + str(i)) for i in range(6)]}

        report, _ = self.scan(read)
        self.assertEqual(calls, self.opts["companies"] * 2)
        self.assertEqual([r["with_jd"] for r in report["runs"]], [2, 2, 2])

    def test_dashboard_is_private(self):
        with patch.object(dd, "fetch", return_value={"results": []}):
            dd.run({}, Mock())
        with dashboard.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{server.server_port}/api/discovery"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                for public, origin, code in [(False, "http://127.0.0.1:4173", 200),
                                             (True, "http://127.0.0.1:4173", 404),
                                             (False, "https://example.org", 403)]:
                    with patch.object(dashboard, "PUBLIC_MODE", public):
                        try:
                            with opener.open(urllib.request.Request(url, headers={"Origin": origin})) as resp:
                                self.assertEqual(code, 200)
                                self.assertEqual(json.load(resp)["report"]["new"], 0)
                        except urllib.error.HTTPError as exc:
                            self.assertEqual(exc.code, code)
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main(verbosity=2)
