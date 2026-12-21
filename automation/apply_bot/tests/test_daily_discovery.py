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
