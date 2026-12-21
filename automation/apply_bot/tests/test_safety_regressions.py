"""离线故障回归。仅使用虚构材料、虚构来源、临时库和模拟传输。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
import json
import sys
import tempfile
import unittest
from unittest.mock import Mock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apply_bot import (config, daily_discovery as dd, state, submission, run_batch, tasks,
                       application_store as apps, job_catalog as catalog, email_apply,
                       job_service, job_tasks, review_submit)
from apply_bot.portals.base import Blocked, JobInfo, upload_file
from apply_bot.portals import adapter_for_url


def managed(connect):
    @contextmanager
    def wrapped(*args, **kwargs):
        with closing(connect(*args, **kwargs)) as db, db:
            yield db
    return wrapped


class SafetyTests(unittest.TestCase):
    def setUp(self):
        root = self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(config, STATE_DIR=root, WORKSPACE=root, CV_DIR=root,
            DOCUMENTS_DIR=root, APPLICATION_DB=root / "temp.db", TRACKER_CSV=root / "t.csv",
            APPLY_LOG=root / "log.json", SEEN_JOBS_JSON=root / "seen.json",
            PROFILE_JSON=root / "p.json", SUPPLEMENTAL_PROFILE_JSON=root / "supplement.json"))
        self.enterContext(patch.object(dd, "ROOT", root / "reports"))
        self.enterContext(patch.object(tasks, "_tasks", {}))
        self.enterContext(patch.object(tasks, "_queue", Mock()))
        self.enterContext(patch.object(tasks, "_search_queue", Mock()))
        self.enterContext(patch.object(tasks, "TASKS_PATH", root / "tasks.json"))
        for module in (apps, catalog):
            self.enterContext(patch.object(module, "connect", managed(module.connect)))
        self.cv = root / "fake.pdf"
        self.cv.write_bytes(b"sample")
        self.url = "https://careers.tencent.com/jobdesc.html?postId=123"
        self.job = JobInfo("数据分析实习生", "模拟公司", self.url)
        self.fields = ("tencent", self.job.company, self.job.title, self.url)
        self.steps = [submission.material_step(self.cv)]
        self.page, self.adapter = Mock(), Mock()
        self.page.url = self.url
        self.body = "模拟公司\n数据分析实习生\nfake.pdf"
        self.page.locator.return_value.inner_text.return_value = self.body
        self.page.locator.return_value.evaluate_all.return_value = False
        self.adapter.name = "tencent"
        self.adapter.verify.return_value = []
        self.opts = dict(keywords=["数据分析"], cities=["上海"], sources=["shixiseng"],
                         companies=[], limit=10, detail_limit=1)

    def check(self):
        return submission.check_review(self.page, self.job, self.adapter, str(self.cv), self.steps)

    def submit(self, approved):
        return submission.submit_confirmed(self.page, self.job, self.adapter, str(self.cv), self.steps, approved)

    def test_disconnect_after_click(self):
        def click(*_):
            self.assertTrue(state.submission_locked(*self.fields))
        self.adapter.submit.side_effect = click
        self.adapter.wait_receipt.side_effect = TimeoutError
        self.assertIsNone(self.submit(self.check()))
        self.adapter.submit.assert_called_once()
        with self.assertRaises(Blocked):
            self.check()
        self.assertEqual(apps.get_application(apps.stable_application_id(*self.fields))["status"], "submission_unknown")

    def test_wrong_job_and_replaced_file(self):
        approved = self.check()
        self.page.url = self.url + "4"
        with self.assertRaises(Blocked):
            self.submit(approved)
        self.page.url = self.url
        self.cv.write_bytes(b"changed")
        with self.assertRaises(Blocked):
            self.submit(approved)
        self.adapter.submit.assert_not_called()

    def test_generic_messages_are_not_receipts(self):
        self.adapter.wait_receipt.return_value = "投递成功"
        self.page.locator.return_value.inner_text.return_value += "\n感谢\n完成\n我的投递"
        self.assertIsNone(self.submit(self.check()))

    def test_new_success_only(self):
        def clicked(*_):
            self.page.locator.return_value.inner_text.return_value += "\n投递成功"
        self.adapter.submit.side_effect = clicked
        self.adapter.wait_receipt.return_value = "投递成功"
        self.assertEqual(self.submit(self.check()), "投递成功")
        state.record(*self.fields, "submitted", receipt="投递成功")
        self.assertTrue(state.is_submitted(*self.fields[:3]))

    def test_concurrent_confirmation(self):
        def attempt(_):
            try:
                state.begin_submission("tencent", self.job, str(self.cv))
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(attempt, range(2))), 1)

    def test_same_name_and_bad_log(self):
        state.record(*self.fields, "submitted", receipt="ok")
        other = (*self.fields[:3], self.url + "4")
        self.assertFalse(state.submission_locked(*other))
        state.record(*other, "filled")
        self.assertEqual(len(state.load()["applications"]), 2)
        config.APPLY_LOG.write_text("{")
        self.assertTrue(state.submission_locked(*other))
        with self.assertRaises(ValueError):
            state.record(*other, "blocked")
        self.assertEqual(config.APPLY_LOG.read_text(), "{")

    def test_unknown_cannot_reenter_review(self):
        state.record(*self.fields, "submission_unknown")
        self.assertEqual(state.record(*self.fields, "submitted")["status"], "submission_unknown")
        with patch.object(review_submit.browser_session, "find_tab") as find:
            self.assertNotEqual(review_submit.run(apps.stable_application_id(*self.fields)), 0)
            find.assert_not_called()

    def test_applied_cannot_be_demoted(self):
        apps.record_application(*self.fields, "applied", receipt="ok")
        row = apps.record_application(*self.fields, "submission_unknown")
        self.assertEqual(row["status"], "applied")
        with self.assertRaises(ValueError):
            apps.update_application(row["id"], {"status": "drafted"})

    def test_missing_queue_and_expired(self):
        path = self.root / "q.json"
        with self.assertRaises(ValueError):
            run_batch.build_queue("queue", path, ["high"], None)
        row = dict(portal="tencent", company="模拟公司", title="岗位", fit="high", url=self.url)
        path.write_text(json.dumps([dict(row, status="expired"), row, row]))
        self.assertEqual(run_batch.build_queue("queue", path, ["high"], None), [row])

    def test_ambiguous_upload_and_foreign_host(self):
        controls = [Mock(), Mock()]
        self.page.locator.return_value.element_handles.return_value = controls
        with self.assertRaises(Blocked):
            upload_file(self.page, self.cv)
        for el in controls:
            el.set_input_files.assert_not_called()
        self.assertIsNone(adapter_for_url("https://example.org/?next=careers.tencent.com"))

    def test_task_does_not_start_if_persistence_fails(self):
        with patch.object(tasks, "_persist", return_value=False), self.assertRaises(ValueError):
            tasks.submit_task("refresh_source", dict(source="tencent"))
        tasks._search_queue.put.assert_not_called()
        self.assertEqual(tasks._tasks, {})

    def test_distinct_city_tasks(self):
        params = dict(source="tencent", keyword="数据分析", location="上海")
        first = tasks.submit_task("refresh_source", params)
        self.assertEqual(tasks.submit_task("refresh_source", params)["id"], first["id"])
        self.assertNotEqual(tasks.submit_task("refresh_source", dict(params, location="北京"))["id"], first["id"])

    def test_export_pages_and_limit(self):
        rows = [catalog.prepare_item(dict(provider="tencent", source_job_id=str(i),
                url=self.url + str(i), company="模拟", title="测试", jd_text="描述" + str(i))) for i in range(125)]
        catalog.commit_sync(dict(portal="tencent", status="success"), rows)
        out = self.root / "export.json"
        job_service.cmd_export_public(SimpleNamespace(db=None, limit=111, out=out))
        result = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(result["count"], 111)
        self.assertEqual(len({item["jd_text"] for item in result["jobs"]}), 111)
        self.assertTrue(all("decision" not in item for item in result["jobs"]))

    def test_preview_does_not_create_db(self):
        catalog.plan_sync([], claim=False)
        self.assertFalse(config.APPLICATION_DB.exists())

    def test_mixed_role_pending(self):
        for text in ("全职/实习", "实习/全职"):
            row = dict(id="a", company="模拟", location="上海", title="数据分析（" + text + "）", url=self.url)
            self.assertFalse(dd.classify("company", row, "数据分析", "上海")["internship"])

    def test_total_failure_preserves_success(self):
        dd.ROOT.mkdir()
        path = dd.ROOT / "latest.json"
        path.write_text('{"jobs":[]}')
        with patch.object(dd, "fetch", side_effect=RuntimeError("offline")), patch.object(dd.time, "sleep"):
            with self.assertRaises(RuntimeError):
                dd._run_search(self.opts, Mock(), None)
        self.assertEqual(path.read_text(), '{"jobs":[]}')
        self.assertTrue((dd.ROOT / "last-failure.json").exists())

    def test_queued_file_replaced(self):
        item = catalog.prepare_item(dict(provider="tencent", source_job_id="123", url=self.url,
                                    title=self.job.title, company=self.job.company))
        catalog.commit_sync(dict(portal="tencent", status="success"), [item])
        key = item["job_id"]
        catalog.queue_add(key, manual_fit="high", resume_path=str(self.cv))
        task = tasks.submit_task("fill_job", dict(job_id=key))
        self.cv.write_bytes(b"changed")
        with patch.object(job_tasks, "launch") as launch, self.assertRaisesRegex(ValueError, "排队期间"):
            job_tasks.run_fill_job(task["params"], Mock())
        launch.assert_not_called()

    def test_old_undated_cache_refetched_and_same_title_not_hidden(self):
        config.TRACKER_CSV.write_text("company,role,source,status\n模拟,数据分析实习生,https://example.org/other,applied\n",
                                     encoding="utf-8")
        row = dict(id="other", title="数据分析实习生", company="模拟", location="上海", url=self.url)
        old = dd.classify("shixiseng", row, "数据分析", "上海")
        history = {"cache": {old["job_id"]: {"date":None, "jd":"旧", "checked_on":"2001-01-01"}}}
        read = Mock(side_effect=[{"results":[row]}, {"id":"other", "description":"新"}])
        report, _ = dd.scan(self.opts, history, read=read, pause=Mock(), progress=Mock())
        self.assertEqual(report["new"], 1)
        self.assertEqual(report["jobs"][0]["jd"], "新")

    def test_rejected_evaluation_and_private_readonly(self):
        item = catalog.prepare_item(dict(provider="tencent", source_job_id="123", url=self.url,
                                    title=self.job.title, company=self.job.company))
        catalog.commit_sync(dict(portal="tencent", status="success"), [item])
        key = item["job_id"]
        with catalog.connect() as db:
            db.execute("INSERT INTO job_rankings(job_id,rank_verdict,rank_status) VALUES(?,?,?)",
                       (key,"Low","ranked"))
        saved = catalog.queue_add(key, resume_path=str(self.cv))
        self.assertEqual(saved["queue_status"], "waiting_eval")
        with patch.object(catalog, "connect", side_effect=AssertionError("只读访问不得打开写连接")):
            self.assertEqual(catalog.list_jobs(read_only=True)["total"], 1)
            self.assertNotIn("decision", catalog.get_job(key,read_only=True))

    def test_smtp_timeout_cannot_resend(self):
        profile = {"identity": {"name": "测试", "email": "test@example.org"}}
        with patch.object(email_apply.model, "load_profile", return_value=profile):
            draft = email_apply.prepare_draft(recipient="to@example.org", subject="模拟邮件", body="仅测试",
                attachments=[self.cv], company="模拟", role="测试", draft_root=self.root, sync_tracking=False)
        transport = MagicMock()
        send = transport.return_value.__enter__.return_value.send_message
        send.side_effect = TimeoutError
        for _ in range(2):
            with self.assertRaises(email_apply.EmailApplicationError):
                email_apply.send_draft(draft["draft_id"], draft_root=self.root,
                    environ={"AI_JOB_QQ_SMTP_USER":"test@example.org","AI_JOB_QQ_SMTP_AUTH_CODE":"dummy"},
                    input_func=lambda _:draft["confirmation_token"], smtp_factory=transport, sync_tracking=False)
        send.assert_called_once()


if __name__ == "__main__":
    unittest.main()
