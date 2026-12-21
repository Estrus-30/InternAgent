"""手动绑定成品简历。只使用临时数据库和虚构材料，禁止真实上传。"""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apply_bot import application_store, config, dashboard, daily_discovery, discover, job_catalog, job_tasks, model


class ManualPreparationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cv = root / "cv"
        docs = root / "documents"
        cv.mkdir()
        (docs / "cv").mkdir(parents=True)
        self.enterContext(patch.multiple(config, WORKSPACE=root, CV_DIR=cv, DOCUMENTS_DIR=docs,
                                         TRACKER_CSV=root / "tracker.csv",
                                         APPLICATION_DB=root / "test.db", PROFILE_JSON=root / "profile.json",
                                         SUPPLEMENTAL_PROFILE_JSON=root / "extra.json"))
        self.enterContext(patch.multiple(dashboard, _ALLOWED_RESUME_ROOTS=(cv, docs), PUBLIC_MODE=False))
        # sqlite 的事务上下文不会关闭文件句柄。Windows 清理临时目录前显式释放。
        connect = job_catalog.connect
        @contextmanager
        def test_connection(*args, **kwargs):
            with closing(connect(*args, **kwargs)) as conn, conn:
                yield conn
        self.enterContext(patch.object(job_catalog, "connect", test_connection))
        self.launch = self.enterContext(patch.object(job_tasks, "launch", side_effect=AssertionError("不可启动浏览器")))
        self.resume = docs / "cv" / "手动 简历.pdf"
        self.resume.write_bytes(b"dummy pdf")
        self.item = job_catalog.prepare_item(dict(provider="shixiseng", tenant="_", source_job_id="inn_unit",
            title="数据分析实习生", company="本地测试", location="上海",
            url="https://www.shixiseng.com/intern/inn_unit"))
        job_catalog.commit_sync({"portal": "shixiseng", "status": "success"}, [self.item])
        self.key = self.item["job_id"]

    def test_bind_replace_and_review(self):
        saved = job_catalog.queue_add(self.key, resume_path=str(self.resume), resume_filename="旧名.pdf")
        self.assertEqual(saved["queue_status"], "waiting_eval")
        saved = job_catalog.queue_add(self.key, resume_path=str(self.resume), manual_fit="medium")
        self.assertEqual((saved["queue_status"], saved["fit_hint"], saved["resume_filename"]), ("ready", "medium", ""))
        job_catalog.update_decision(self.key, {"queue_status": "reviewing"})
        with self.assertRaises(ValueError):
            job_catalog.queue_add(self.key, resume_path=str(self.resume))
        self.assertEqual(self.resume.read_bytes(), b"dummy pdf")
        self.launch.assert_not_called()

    def test_no_implicit_assessment(self):
        for bad in ("unknown", "yes", "low"):
            with self.assertRaises(ValueError):
                job_catalog.queue_add(self.key, manual_fit=bad, resume_path=str(self.resume))
        with self.assertRaises(ValueError):
            job_catalog.queue_add(self.key, manual_fit="high")
        job_catalog.update_decision(self.key, {"queue_status": "ready", "resume_path": str(self.resume)})
        with self.assertRaisesRegex(ValueError, "匹配"):
            job_tasks.run_fill_job({"job_id": self.key}, Mock())

    def preview(self):
        return job_catalog.prepare_item(dict(self.item, provider="company", tenant="didi",
            source_job_id="12345678-1234-1234-1234-123456789abc", company="滴滴",
            url="https://app.mokahr.com/apply/didiglobal/6222#/job/12345678-1234-1234-1234-123456789abc",
            internship=True, fit="unknown", salary="200元/天", jd="测试职责", daysPerWeek=4,
            months=3, degree="本科", deadline="2099-01-01"))

    def test_import_preview_and_favorite_without_queue(self):
        job = self.preview()
        key = job["job_id"]
        with patch.object(daily_discovery, "latest", return_value=dict(time="one", jobs=[job])):
            self.assertTrue(discover.import_preview(key, "one", True)["added"])
            job["title"] = "不可覆盖"
            self.assertFalse(discover.import_preview(key, "one")["added"])
        saved = job_catalog.get_job(key, include_private=True)
        self.assertEqual((saved["jd_text"], saved["title"], saved["days_per_week"], saved["salary_raw"]),
                         ("测试职责", self.item["title"], 4, "200元/天"))
        self.assertEqual(saved["decision"]["favorite"], 1)
        self.assertEqual((saved["degree"], saved["months"]), ("本科", 3))
        self.assertFalse(saved["decision"]["queue_status"])
        self.assertEqual(job_tasks.fill_source(saved)[1].name, "moka")
        self.assertEqual(dashboard._queue_payload()["count"], 0)
        target = config.WORKSPACE / "view.json"
        job_catalog.export_seen_view(target)
        self.assertEqual({v["fit"] for v in json.loads(target.read_text(encoding="utf-8"))["seen"].values()}, {"unknown"})
        self.assertEqual(job_catalog.queue_add(key, resume_path=str(self.resume))["queue_status"], "waiting_eval")
        self.assertEqual(dashboard._queue_payload()["count"], 1)
        self.launch.assert_not_called()

    def test_account_gate_stops_before_file_and_requires_manual_rearm(self):
        from apply_bot import materials
        from apply_bot.portals.moka import MokaAdapter, VERIFY_HINT
        job = self.preview()
        key = job["job_id"]
        with patch.object(daily_discovery, "latest", return_value=dict(time="one", jobs=[job])):
            discover.import_preview(key, "one")
        job_catalog.queue_add(key, resume_path=str(self.resume), manual_fit="medium")
        runtime, context, page = Mock(), Mock(), Mock()
        page.url = "about:blank"
        self.launch.side_effect = None
        self.launch.return_value = runtime, context, page
        info = job_tasks.JobInfo(company=job["company"], title=job["title"], url=job["url"])
        def redirect(*args):
            page.url = "https://accounts.example.org/login?session=private"
            return info
        with patch.object(model, "load_fill_profile", return_value={}), \
             patch.object(materials, "prepare_upload_file", return_value=self.resume), \
             patch.object(MokaAdapter, "open_job", side_effect=redirect), \
             patch.object(MokaAdapter, "fill_form") as fill:
            result = job_tasks.run_fill_job({"job_id": key}, Mock())
            self.assertEqual(result, {"blocked": True, "reason": VERIFY_HINT})
            with self.assertRaises(ValueError):
                job_tasks.run_fill_job({"job_id": key}, Mock())
            self.launch.assert_called_once()
            fill.assert_not_called()
            page.screenshot.assert_not_called()
        decision = job_catalog.get_job(key, include_private=True)["decision"]
        self.assertEqual(decision["queue_status"], "blocked")
        self.assertEqual(decision["queue_reason"], VERIFY_HINT)
        restored = job_catalog.queue_add(key, resume_path=str(self.resume))
        self.assertEqual(restored["queue_status"], "ready")
        self.launch.assert_called_once()

    def test_import_invalid(self):
        job = self.preview()
        for changes in (dict(internship=False), dict(deadline="2000-01-01"), dict(closed=True),
                        dict(provider="web"), dict(source_job_id="different"), dict(url="javascript:alert(1)")):
            with patch.object(daily_discovery, "latest", return_value=dict(time="one", jobs=[dict(job, **changes)])):
                with self.assertRaises(ValueError):
                    discover.import_preview(job["job_id"], "one")
        with patch.object(daily_discovery, "latest", return_value=dict(time="one", jobs=[job])):
            with self.assertRaises(ValueError):
                discover.import_preview(job["job_id"], "old")
        self.assertEqual(job_catalog.list_jobs()["total"], 1)

    def test_priority_before_pagination_and_catalog_details(self):
        job = self.preview()
        with patch.object(daily_discovery, "latest", return_value=dict(time="one", jobs=[job])):
            discover.import_preview(job["job_id"], "one")
        first = job_catalog.list_jobs(sort="employer", per_page=1)
        second = job_catalog.list_jobs(sort="employer", per_page=1, page=2)
        self.assertEqual(first["items"][0]["company"], "滴滴")
        self.assertEqual(second["items"][0]["job_id"], self.key)
        item = dict(job, jd="", salary="来源新报价", degree=None, daysPerWeek=None, months=None)
        daily_discovery.complete_saved({job["job_id"]: item}, {job["job_id"]})
        self.assertEqual((item["jd"], item["degree"], item["daysPerWeek"], item["months"], item["salary"]),
                         ("测试职责", "本科", 4, 3, "来源新报价"))

    def test_progress_persists_and_does_not_reopen(self):
        connect = application_store.connect
        @contextmanager
        def connection(*args, **kwargs):
            with closing(connect(*args, **kwargs)) as conn, conn:
                yield conn
        with patch.object(application_store, "connect", connection):
            args = ("shixiseng", "本地测试", self.item["title"], self.item["url"])
            app = application_store.record_application(*args, "applied")
            updated = application_store.update_application(app["id"], {"status": "written_test", "next_action": "准备笔试",
                                                                         "notes": "私人备注"})
            self.assertEqual(updated["events"][-1]["to_status"], "written_test")
            synced = application_store.record_application(*args, "written_test", from_tracker=True, notes="dashboard:written_test")
            self.assertEqual(synced["notes"], "私人备注")
            self.assertEqual(application_store.record_application(*args, "applied")["status"], "written_test")
            self.assertEqual(application_store.dashboard_payload()["summary"]["active"], 1)
            with self.assertRaises(ValueError):
                job_catalog.queue_add(self.key, resume_path=str(self.resume))
            for status in ("interview", "offer"):
                updated = application_store.update_application(app["id"], {"status": status})
                self.assertEqual(updated["status"], status)
                self.assertEqual(updated["next_action"], "准备笔试")

    def test_expired_after_queue(self):
        job_catalog.queue_add(self.key, manual_fit="medium", resume_path=str(self.resume))
        with closing(sqlite3.connect(config.APPLICATION_DB)) as conn:
            conn.execute("UPDATE jobs SET deadline_date='2000-01-01'")
            conn.commit()
        with self.assertRaisesRegex(ValueError, "过期"):
            job_catalog.queue_add(self.key, resume_path=str(self.resume))
        with self.assertRaisesRegex(ValueError, "过期"):
            job_tasks.run_fill_job({"job_id": self.key}, Mock())

    def test_previous_application_prevents_repeat_even_if_queue_cleared(self):
        job_catalog.queue_add(self.key, manual_fit="medium", resume_path=str(self.resume))
        with closing(sqlite3.connect(config.APPLICATION_DB)) as conn:
            conn.execute("CREATE TABLE applications (job_id TEXT, url TEXT, status TEXT)")
            conn.execute("INSERT INTO applications VALUES ('', ?, 'submission_unknown')", (self.item["url"],))
            conn.commit()
        with self.assertRaisesRegex(ValueError, "原申请"):
            job_tasks.run_fill_job({"job_id": self.key}, Mock())
        job_catalog.update_decision(self.key, {"queue_status": ""})
        with self.assertRaisesRegex(ValueError, "重新绑定"):
            job_catalog.queue_add(self.key, resume_path=str(self.resume))

    def test_unsupported_or_wrong_domain(self):
        for url in ("https://www.zhipin.com/job_detail/example.html", "https://example.org/?q=shixiseng.com",
                    "https://shixiseng.com.example.org/"):
            with self.assertRaises(ValueError):
                job_tasks.fill_source({"state": "open", "sources": [{"url": url}]})

    def test_site_capability_matches_fill_source(self):
        for url, kind, adapter in [
            (self.item["url"], "login", "shixiseng"),
            ("https://careers.tencent.com/jobdesc.html?postId=2123456789012345678", "login", "tencent"),
            ("https://jobs.bytedance.com/campus/position/123/detail", "login", "bytedance"),
            ("https://jobs.bilibili.com/campus/positions/123", "login", "bilibili"),
            ("https://job.xiaohongshu.com/campus/position/123", "login", "xiaohongshu"),
            ("https://wecruit.hotjob.cn/SU123/pb/posDetail.html?postId=" + "a"*24, "login", "hotjob"),
            ("https://www.zhaopin.com/jobdetail/CC123J456.htm", "resume", "zhaopin"),
            (self.preview()["url"], "form", "moka"),
        ]:
            with self.subTest(url=url):
                job = dict(state="open", company="滴滴", title="实习", sources=[dict(url=url, provider="company")])
                route = job_tasks.application_route(job)
                self.assertEqual(route["kind"], kind)
                self.assertTrue(route["hint"])
                self.assertEqual(job_tasks.fill_source(job)[1].name, adapter)
                self.assertFalse(dashboard._preparation_modes(job)["manual_only"])
        self.launch.assert_not_called()

    def test_unverified_boards_and_search_pages_never_auto_fill(self):
        for url in [
            "https://join.qq.com/post_detail.html?postid=123",
            "https://careers.tencent.com/jobdesc.html?postId=1&postId=2",
            "https://careers.tencent.com/search.html?postId=1",
            "https://www.shixiseng.com/interns",
            "https://www.zhipin.com/job_detail/123.html",
            "https://app.mokahr.com/apply/unverified/6222#/job/123",
            "https://jobs.bilibili.com/?redirect=/campus/positions/123",
            "https://example.org/intern/inn_x?ref=shixiseng.com",
            "https://careers.tencent.com.example.org/jobdesc.html?postId=123",
            self.preview()["url"],  # 公司名不一致
        ]:
            with self.subTest(url=url):
                job = dict(state="open", company="其他公司", title="实习", sources=[dict(url=url, provider="company")])
                self.assertEqual(job_tasks.application_route(job)["kind"], "manual")
                self.assertTrue(dashboard._preparation_modes(job)["manual_only"])
                with self.assertRaises(ValueError):
                    job_tasks.fill_source(job)
        self.launch.assert_not_called()

    def test_capabilities_do_not_probe_or_leak_private_state(self):
        job = job_catalog.get_job(self.key, include_private=True)
        private = dict(job, decision=dict(queue_status="manual_pending", resume_path="private.pdf"))
        with patch.object(model, "load_fill_profile", side_effect=AssertionError):
            route = job_tasks.application_route(private)
            self.assertEqual(route, job_tasks.application_route(job))
            self.assertEqual(set(route), {"kind", "hint"})
            self.assertNotIn("private.pdf", str(route))
            self.assertTrue(dashboard._preparation_modes(private)["manual_only"])
            with self.assertRaises(ValueError):
                job_tasks.fill_source(private)
            for bad in [dict(state="closed"), dict(state="expired"), dict(sources=[]),
                        dict(sources=[dict(url="https://[bad")]), dict(sources=[dict(url="javascript:alert(1)")])]:
                self.assertEqual(job_tasks.application_route({**job, **bad})["kind"], "unavailable")
            self.assertEqual(job_tasks.application_route(dict(job, sources=[
                dict(url="https://[bad"), *job["sources"]]))["kind"], "login")
        self.launch.assert_not_called()

    def test_report_classification_is_read_only(self):
        original = {"jobs": [self.preview(), dict(self.item, internship=True), dict(self.item, internship=False),
                             dict(self.item, internship=True, deadline="2000-01-01")]}
        result = dashboard._report_with_routes(original)
        self.assertEqual([j["application_route"]["kind"] for j in result["jobs"]],
                         ["form", "login", "unavailable", "unavailable"])
        self.assertNotIn("application_route", original["jobs"][0])
        self.assertFalse(dashboard._report_with_routes(None))
        self.launch.assert_not_called()

    def test_example_identity_never_uploaded(self):
        example = config.AUTOMATION_DIR / "profile" / "profile.example.json"
        config.PROFILE_JSON.write_bytes(example.read_bytes())
        job_catalog.queue_add(self.key, manual_fit="high", resume_path=str(self.resume))
        with self.assertRaisesRegex(model.ProfileError, "示例"):
            job_tasks.run_fill_job({"job_id": self.key}, Mock())
        self.launch.assert_not_called()

    def test_manual_resume_and_review_survive_change(self):
        job_catalog.queue_add(self.key, manual_fit="medium", resume_path=str(self.resume))
        second = config.CV_DIR / "新文件.docx"
        second.touch()
        saved = job_catalog.queue_add(self.key, resume_path=str(second))
        self.assertEqual(saved["queue_status"], "ready")
        self.assertEqual(saved["fit_hint"], "medium")
        self.assertEqual(saved["resume_path"], str(second))

    def test_preview_api_ignores_client_facts(self):
        job = self.preview()
        report = dict(time="2026-12-20 09:00:00", jobs=[job])
        self.enterContext(patch.object(daily_discovery, "latest", return_value=report))
        self.enterContext(patch.object(daily_discovery, "campus_index", return_value=None))
        self.enterContext(patch.object(config, "TRACKER_CSV", config.WORKSPACE / "tracker.csv"))
        with dashboard.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}/api/discovery"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            data = json.dumps(dict(job_id=job["job_id"], time=report["time"], fit="high",
                                   favorite=True, title="伪造", queue_status="ready")).encode()
            try:
                with patch.object(dashboard, "PUBLIC_MODE", True), self.assertRaises(urllib.error.HTTPError) as hidden:
                    opener.open(origin + "/save", data)
                self.assertEqual(hidden.exception.code, 404)
                with self.assertRaises(urllib.error.HTTPError) as denied:
                    opener.open(urllib.request.Request(origin + "/save", data, {"Origin": "https://example.org"}))
                self.assertEqual(denied.exception.code, 403)
                for added in (True, False):
                    with opener.open(origin + "/save", data) as response:
                        self.assertEqual(json.load(response)["added"], added)
                with opener.open(origin) as response:
                    self.assertEqual(json.load(response)["saved"], [job["job_id"]])
                saved = job_catalog.get_job(job["job_id"], include_private=True)
                self.assertEqual(saved["title"], job["title"])
                self.assertNotEqual(saved["decision"]["fit_hint"], "high")
                self.assertFalse(saved["decision"]["queue_status"])
                self.launch.assert_not_called()
            finally:
                server.shutdown()
                thread.join()

    def test_dji_handoff_and_local_result(self):
        job = job_catalog.prepare_item(dict(self.preview(), company="大疆 DJI", tenant="dji",
            url="https://apply.careers.dji.com/social-recruitment/dji/168240#/job/12345678-1234-1234-1234-123456789abc"))
        job_catalog.commit_sync({"portal": "company", "status": "success"}, [job])
        key = job["job_id"]
        with dashboard.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}/api"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            def request(path, body=None, method=None):
                data = None if body is None else json.dumps(body).encode()
                with opener.open(urllib.request.Request(origin + path, data, method=method)) as response:
                    return json.load(response)
            try:
                with patch.object(model, "load_fill_profile", side_effect=AssertionError("人工无需个人资料")):
                    options = request(f"/private/jobs/{key}/preparation")
                self.assertTrue(options["manual_only"])
                self.assertFalse(request(f"/private/jobs/{key}")["can_check_entry"])
                with patch.object(dashboard.job_tasks, "submit_task") as submit, self.assertRaises(urllib.error.HTTPError):
                    request("/tasks", dict(kind="check_entry", params={"job_id":key}))
                submit.assert_not_called()
                with opener.open(origin + "/jobs/" + key) as response:
                    public = json.load(response)
                self.assertEqual(public["application_route"]["kind"], "manual")
                self.assertNotIn("decision", public)
                self.assertNotIn("resume_path", public)
                for endpoint in ("/private/jobs", "/jobs"):
                    item = next(i for i in request(endpoint)["items"] if i["job_id"] == key)
                    self.assertEqual(item["application_route"], public["application_route"])
                self.assertEqual(options["manual_url"], job["url"])
                with self.assertRaisesRegex(ValueError, "本人"):
                    job_tasks.run_fill_job({"job_id": key}, Mock())
                payload = dict(job_id=key, resume_path=str(self.resume), manual_fit="high", reviewed=True)
                self.assertEqual(request("/queue", payload)["queue_status"], "manual")
                result = f"/queue/{key}/manual-result"
                check = dict(expected_resume=str(self.resume), expected_status="manual", expected_url=job["url"])
                with self.assertRaises(urllib.error.HTTPError):
                    request(result, dict(check, action="applied", confirmed="true"))
                self.assertEqual(request(result, dict(check, action="pending"))["decision"]["queue_status"], "manual_pending")
                for path, body, method in [
                    ("/queue", payload, "POST"), (f"/queue/{key}", None, "DELETE"),
                    (f"/queue/{key}", {"queue_status":"ready"}, "PATCH"),
                    ("/tasks", {"kind":"fill_job","params":{"job_id":key}}, "POST"),
                    (result, dict(check, action="applied", confirmed=True), "POST"),
                ]:
                    with self.assertRaises(urllib.error.HTTPError) as rejected:
                        request(path, body, method)
                    self.assertIn(rejected.exception.code, {400, 409})
                self.assertFalse(config.TRACKER_CSV.exists())
                check["expected_status"] = "manual_pending"
                saved = request(result, dict(check, action="applied", confirmed=True, company="错误公司"))
                self.assertEqual(saved["decision"]["queue_status"], "submitted")
                self.assertFalse(saved["warning"])
                with self.assertRaises(urllib.error.HTTPError):
                    request(result, dict(check, action="applied", confirmed=True))
                with job_catalog.connect() as conn:
                    row, = conn.execute("SELECT * FROM applications")
                    self.assertEqual((row["company"],row["job_id"],row["status"],row["receipt"]), ("大疆 DJI",key,"applied",""))
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM status_events").fetchone()[0], 1)
                csv = config.TRACKER_CSV.read_text(encoding="utf-8")
                self.assertIn("user_reported:applied", csv)
                self.assertNotIn("auto-submit", csv)
                # 另一份岗位由本人主动切换。即使追踪表被占用，数据库中也只登记一次。
                other = dict(payload, job_id=self.key, manual=True)
                self.assertEqual(request("/queue", other)["queue_status"], "manual")
                self.assertEqual(request("/queue")["count"], 2)
                with patch.object(dashboard, "_sync_tracker", side_effect=PermissionError):
                    saved = request(f"/queue/{self.key}/manual-result", dict(check, expected_status="manual",
                        expected_url=self.item["url"], action="applied", confirmed=True))
                self.assertIn("追踪表同步失败", saved["warning"])
                self.assertTrue(job_catalog.get_job(self.key, include_private=True)["already_prepared"])
                self.assertEqual(config.TRACKER_CSV.read_text(encoding="utf-8"), csv)
                self.launch.assert_not_called()
            finally:
                server.shutdown()
                thread.join()

    def test_opt_in_and_recheck(self):
        saved = job_catalog.queue_add(self.key, manual_fit="medium", resume_path=str(self.resume), manual=True)
        self.assertEqual(saved["queue_status"], "manual")
        with self.assertRaises(ValueError):
            job_tasks.run_fill_job({"job_id": self.key}, Mock())
        data = dict(expected_status="manual", expected_resume=str(self.resume))
        with self.assertRaises(ValueError):
            job_catalog.manual_result(self.key, dict(data, action="applied", confirmed=True, expected_url="https://example.org"))
        with self.assertRaises(ValueError):
            job_catalog.manual_result(self.key, dict(data, action="pending", expected_resume="old"))
        job_catalog.manual_result(self.key, dict(data, action="pending"))
        back = dict(data, expected_status="manual_pending", action="not_applied")
        with self.assertRaises(ValueError):
            job_catalog.manual_result(self.key, back)
        self.assertEqual(job_catalog.manual_result(self.key, dict(back, confirmed=True))["decision"]["queue_status"], "manual")
        self.assertFalse(config.TRACKER_CSV.exists())
        self.launch.assert_not_called()

    def test_user_reported_same_title_distinct_jobs(self):
        row = dict(company="测试", title="分析实习", portal="company", status="applied")
        for suffix in ("a", "b", "a"):
            dashboard._sync_tracker(dict(row, url="https://example.org/" + suffix))
        contents = config.TRACKER_CSV.read_text(encoding="utf-8")
        self.assertEqual(contents.count("user_reported:applied"), 2)
        for suffix in ("a", "b"):
            self.assertEqual(contents.count("https://example.org/" + suffix), 1)

    def test_manual_url_validation(self):
        for url in ("javascript:alert(1)", "http://example.org", "https://x@y.com/", "https://test:0/",
                    "https://[bad", "https://test/ bad"):
            self.assertFalse(job_tasks.manual_link({"sources":[{"url":url}]}))

    def test_moka_registered_detail_only(self):
        from apply_bot import campus, prepare_batch
        from apply_bot.portals.moka import REGISTERED
        for key, name in (("deepseek", "DeepSeek"), ("zhipu", "智谱AI")):
            self.assertNotIn(key, campus.BOARDS)  # 搜索仍走原公司接口
            url = REGISTERED[key]["url"] + "#/job/" + self.preview()["source_job_id"]
            job = dict(title="实习", company=name, state="open", sources=[dict(provider="company",url=url)])
            self.assertEqual(job_tasks.entry_check_url(job), url)
            self.assertTrue(dashboard._preparation_modes(job)["manual_form"])
            self.assertEqual(job_tasks.fill_source(job)[1].name, "moka")
            for bad in (dict(company="其他公司"), dict(state="expired"), dict(already_prepared=True),
                        dict(sources=[dict(provider="company",url=url+"/apply")]),
                        dict(sources=[dict(provider="other",url=url)]),
                        dict(decision={"queue_status":"manual_pending"})):
                self.assertFalse(job_tasks.entry_check_url({**job, **bad}))
                with self.assertRaises(ValueError):
                    job_tasks.fill_source({**job, **bad})
            page = Mock()
            result = prepare_batch._prepare_one(page, dict(url=url), self.resume, {}, 1)
            self.assertEqual(result["status"], "unsupported")
            page.goto.assert_not_called()

    def test_check_entry_job_id_only_and_no_write(self):
        from apply_bot import moka_check, tasks
        job = self.preview()
        job_catalog.commit_sync({"portal":"company","status":"success"}, [job])
        key = job["job_id"]
        before = job_catalog.get_job(key, include_private=True)
        run = tasks._resolve_runner({"kind":"check_entry"})
        self.assertEqual(run, job_tasks.run_entry_check)
        with patch.object(moka_check, "check_public_entry", return_value={"message":"只读完成"}) as inspect, \
                patch.object(model, "load_fill_profile", side_effect=AssertionError):
            self.assertEqual(run({"job_id":key, "url":"https://example.org/"},Mock())["message"], "只读完成")
            inspect.assert_called_once_with(job["url"],job["title"])
            inspect.side_effect = job_tasks.Blocked("等待本人验证")
            self.assertTrue(run({"job_id":key}, Mock())["blocked"])
            with self.assertRaises(ValueError):
                run({"job_id":self.key},Mock())
        self.assertEqual(job_catalog.get_job(key,include_private=True), before)
        self.assertFalse(config.TRACKER_CSV.exists())
        self.launch.assert_not_called()

    def test_check_entry_http_and_conflict(self):
        from apply_bot import tasks
        job = self.preview()
        job_catalog.commit_sync({"portal":"company","status":"success"}, [job])
        key = job["job_id"]
        with patch.multiple(tasks, _tasks={}, _queue=Mock(), _persist=Mock()), \
                dashboard.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}/api"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            payload = dict(kind="check_entry", params={"job_id":key, "url":"https://wrong.example/"})
            data = json.dumps(payload).encode()
            try:
                with opener.open(origin + f"/private/jobs/{key}") as response:
                    self.assertTrue(json.load(response)["can_check_entry"])
                with patch.object(dashboard,"PUBLIC_MODE",True), self.assertRaises(urllib.error.HTTPError) as denied:
                    opener.open(origin + "/tasks", data)
                self.assertEqual(denied.exception.code, 404)
                with opener.open(origin + "/tasks", data) as response:
                    task = json.load(response)["task"]
                self.assertEqual(task["params"], {"job_id":key})
                with opener.open(origin + "/tasks", data) as response:
                    self.assertEqual(json.load(response)["task"]["id"],task["id"])
                with self.assertRaisesRegex(ValueError,"等待任务结束"):
                    tasks.submit_task("fill_job", {"job_id":key})
                tasks._queue.put.assert_called_once_with(task["id"])
                self.launch.assert_not_called()
            finally:
                server.shutdown()
                thread.join()

    def test_tencent_campus_check_does_not_authorize_filling(self):
        url = "https://join.qq.com/post_detail.html?postid=1211674464354570240"
        job = dict(company="腾讯校招",title="测试实习",state="open",sources=[dict(provider="company",url=url)])
        self.assertEqual(job_tasks.entry_check_url(job),url)
        self.assertTrue(dashboard._preparation_modes(job)["manual_only"])
        with self.assertRaises(ValueError):
            job_tasks.fill_source(job)
        for suffix in ("&postid=123","#/other","?x","/apply"):
            job["sources"][0]["url"] = url + suffix
            self.assertFalse(job_tasks.entry_check_url(job))

    def test_entry_company_and_workday_path(self):
        from apply_bot import campus
        for key, board in campus.BOARDS.items():
            if key == "meituan":
                url = "https://zhaopin.meituan.com/web/position/detail?jobUnionId=4970459211"
            elif board["mode"] == "workday":
                url = board["url"] + "/job/China-Shanghai/Software-Intern_JR2026972-2"
            else:
                continue
            with self.subTest(key=key):
                job = dict(state="open", company=board["name"], title="实习",
                           sources=[dict(provider="company", url=url)])
                self.assertEqual(job_tasks.entry_check_url(job),url)
                self.assertTrue(dashboard._preparation_modes(job)["manual_only"])
                self.assertFalse(job_tasks.entry_check_url(dict(job, company="其他企业")))
                self.assertFalse(job_tasks.entry_check_url(dict(job, decision=dict(queue_status="blocked"))))
                with self.assertRaises(ValueError):
                    job_tasks.fill_source(job)
                for suffix in ("?other=1", "/apply", "#apply", "%2f", "/../a_b"):
                    self.assertFalse(campus.public_entry_board(url + suffix))
        for path in ("../fake_JR1", "%2e%2e/fake_JR1", "%5cpath_JR1", "x%252f_JR1"):
            self.assertFalse(campus.public_entry_board(campus.BOARDS["intel"]["url"] + "/job/" + path))
        self.launch.assert_not_called()

    def test_check_entry_sanitizes_browser_errors(self):
        from apply_bot import moka_check
        with patch.object(moka_check, "check", side_effect=moka_check.Error("TOKEN_PRIVATE")):
            with self.assertRaises(job_tasks.Blocked) as error:
                moka_check.check_public_entry(self.preview()["url"], "实习")
            self.assertNotIn("TOKEN_PRIVATE", str(error.exception))

    def test_private_endpoint_and_explicit_review(self):
        (config.CV_DIR / "main_example.pdf").touch()
        (config.CV_DIR / "test.docx").touch()
        (config.DOCUMENTS_DIR / "private.pdf").touch()
        (config.CV_DIR / "folder.pdf").mkdir()
        with dashboard.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}"
            get = origin + f"/api/private/jobs/{self.key}/preparation"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(get) as res:
                    values = json.load(res)
                self.assertEqual(values["resumes"], ["documents/cv/手动 简历.pdf", "cv/test.docx"])
                self.assertNotIn(str(config.WORKSPACE), str(values))
                with self.assertRaises(urllib.error.HTTPError) as denied:
                    opener.open(urllib.request.Request(get, headers={"Origin": "https://example.org"}))
                self.assertEqual(denied.exception.code, 403)
                with patch.object(dashboard, "PUBLIC_MODE", True), self.assertRaises(urllib.error.HTTPError) as hidden:
                    opener.open(get)
                self.assertEqual(hidden.exception.code, 404)
                payload = dict(job_id=self.key, resume_path=values["resumes"][0], manual_fit="medium")
                with self.assertRaises(urllib.error.HTTPError) as refused:
                    opener.open(origin + "/api/queue", json.dumps(payload).encode())
                self.assertEqual(refused.exception.code, 400)
                with opener.open(origin + "/api/queue", json.dumps(dict(payload, reviewed=True)).encode()) as res:
                    self.assertEqual(json.load(res)["queue_status"], "ready")
                self.launch.assert_not_called()
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
