"""隔离目录、虚拟队列和模拟来源；不请求招聘网站。"""
import json
import queue
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apply_bot import application_store as apps, backup, config, daily_discovery as dd
from apply_bot import discovery_runtime, jd_fields, tasks, web_index


class Regression(unittest.TestCase):
    def setUp(self):
        root = self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(config, STATE_DIR=root, AUTOMATION_DIR=root, WORKSPACE=root,
            EMAIL_DRAFT_DIR=root / "email", APPLICATION_DB=root / "db", TRACKER_CSV=root / "tracker.csv",
            APPLY_LOG=root / "log.json", SEEN_JOBS_JSON=root / "seen.json", SOURCE_RUN_LOG=root / "runs.jsonl"))
        self.enterContext(patch.object(dd, "ROOT", root / "discovery"))
        self.enterContext(patch.multiple(tasks, _queue=queue.Queue(), _search_queue=queue.Queue(),
                                         _tasks={}, TASKS_PATH=root / "tasks.json"))
        connect = apps.connect

        @contextmanager
        def managed(*args, **kwargs):
            with closing(connect(*args, **kwargs)) as db, db:
                yield db

        self.enterContext(patch.object(apps, "connect", managed))
        self.opts = dd.validate_settings(dict(keywords=["数据分析"], cities=["上海"], sources=["shixiseng"],
                                               companies=[], limit=10, detail_limit=0))

    def test_fresh_install_without_profile(self):
        from apply_bot import form_learning, model
        with patch.object(config, "PROFILE_JSON", self.root / "missing.json"):
            self.assertEqual(form_learning.import_historical_snapshots(), {"runs": 0, "fields": 0})
            self.assertFalse(config.PROFILE_JSON.exists())
            with self.assertRaises(model.ProfileError):
                model.load_fill_profile()

    def test_incomplete_profile_does_not_block_dashboard(self):
        from apply_bot import form_learning, model
        with patch.multiple(config, PROFILE_JSON=self.root / "profile.json",
                            SUPPLEMENTAL_PROFILE_JSON=self.root / "missing.json"):
            for raw in ("{}", "{", "[]", '{"identity":null}', '{"identity":{"name":" "}}'):
                config.PROFILE_JSON.write_text(raw, encoding="utf-8")
                self.assertEqual(form_learning.import_historical_snapshots(), {"runs": 0, "fields": 0})
                with self.assertRaises((model.ProfileError, ValueError)):
                    model.load_fill_profile()
                self.assertEqual(config.PROFILE_JSON.read_text(encoding="utf-8"), raw)
            config.PROFILE_JSON.write_text('{"identity":{"name":"测试"}}', encoding="utf-8-sig")
            self.assertEqual(model.load_profile()["identity"]["name"], "测试")

    def test_work_modes(self):
        for expected, cases in {
            "可远程": ["可远程", "支持线上实习", "居家办公", "Work from home", "fully remote", "remote internship"],
            "混合办公": ["可远程，每周需到岗两天", "每周两天远程办公", "部分远程", "Hybrid role", "混合办公"],
            "现场办公": ["不支持远程实习", "不接受线上", "远程办公不允许", "不可以远程", "需线下办公", "no remote work", "remote work is not allowed"],
            "": ["线上面试", "支持远程面试", "线上业务", "remote sensing", "远程协作工具", "remote interview", "实习"]
        }.items():
            for text in cases:
                with self.subTest(text=text):
                    self.assertEqual(jd_fields.work_mode("", "", "", text), expected)
        self.assertEqual(jd_fields.work_mode("", "数据分析（远程）", "", ""), "可远程")
        self.assertEqual(jd_fields.work_mode("", "", "上海/Remote", ""), "可远程")
        self.assertEqual(jd_fields.work_mode("hybrid", "", "", "支持远程办公"), "混合办公")

    def test_edge_welcome_tab(self):
        from types import SimpleNamespace
        from apply_bot.browser import _startup_page
        blank = SimpleNamespace(url="about:blank")
        welcome = SimpleNamespace(url="edge://welcome")
        new = object()
        context = SimpleNamespace(pages=[welcome, blank], new_page=lambda: new)
        self.assertIs(_startup_page(context), blank)
        self.assertIs(_startup_page(context, reused=True), new)
        context.pages.append(SimpleNamespace(url="https://example.org/application"))
        self.assertIs(_startup_page(context), new)

    def test_desktop_platforms(self):
        from types import SimpleNamespace
        from apply_bot import desktop, browser_session
        for system, major, product, allowed in (
            ("win32", 10, 1, True), ("win32", 6, 1, False), ("win32", 10, 3, False),
            ("linux", 0, 0, False), ("darwin", 0, 0, True)
        ):
            version = SimpleNamespace(major=major, product_type=product)
            with patch.object(sys, "platform", system), patch.object(sys, "getwindowsversion", create=True, return_value=version):
                self.assertEqual(desktop.supported(), allowed)
        with patch.object(Path, "home", return_value=self.root), patch.object(sys, "platform", "darwin"):
            with self.assertRaises(browser_session.BrowserSessionError):
                browser_session.browser_profile(self.root / "Library/Application Support/Microsoft Edge/Default")
            with patch.object(config, "BROWSER_CHANNEL", "msedge"), patch.object(Path, "is_file", return_value=True):
                self.assertTrue(str(browser_session._browser_executable()).endswith("Microsoft Edge"))

    def test_extract(self):
        self.assertEqual(jd_fields.extract("本科及以上学历，日薪 150-200 元，每周至少实习三天，实习期 3 至 6 个月"),
                         dict(degree="本科", salary="150-200元/天", daysPerWeek=3, months=3))
        self.assertEqual(jd_fields.extract("4 days per week, internship duration: 6 months"),
                         dict(daysPerWeek=4, months=6))
        self.assertEqual(jd_fields.extract("月薪5000元，餐补100元/天，硕士优先，实习3个月以上者优先，需实习6个月经验"), {})
        self.assertEqual(jd_fields.extract("每周3天，每周4天，日薪100元，日薪200元"), {})

    def test_preference_uses_description_only_if_missing(self):
        row = dict(id="x", title="数据分析实习", location="上海", company="测试",
                   url="https://example.org/x", description="每周至少4天，实习期3个月，150元/天")
        def scan():
            with patch.object(dd, "existing", return_value=(set(), set())):
                return dd.scan(dict(self.opts, days_per_week=3), {}, read=lambda *_: {"results": [row]},
                               pause=lambda _: None, progress=lambda _: None)[0]
        self.assertEqual(scan()["filtered"], {"每周出勤超出可用时间": 1})
        row["daysPerWeek"] = 3
        job = scan()["jobs"][0]
        self.assertEqual(job["daysPerWeek"], 3)
        self.assertEqual(job["months"], 3)
        self.assertIn("JD", str(job["checks"]))

    def test_preview_is_independent(self):
        dd.ROOT.mkdir()
        latest = dd.ROOT / "latest.json"
        latest.write_text("{}", encoding="utf8")
        title = "「数据分析实习生招聘」_上海甲公司招聘-BOSS直聘"
        r = dict(title=title, url="https://m.zhipin.com/job_detail/key.html?tracking=1", snippet=title + "\n北京")
        self.assertIsNone(web_index.extract("boss", r, self.opts))
        with patch.object(web_index, "search", return_value=[r, dict(r, snippet="上海"), dict(r, snippet="上海")]) as fetch:
            out = dd.public_preview(["boss", "boss"], opts=self.opts)
        fetch.assert_called_once()
        self.assertEqual(out["duplicates"], 1)
        self.assertIn("地点", out["runs"][0]["note"])
        self.assertEqual(out["links"][0]["company"], "上海甲公司")
        self.assertNotIn("tracking", out["links"][0]["url"])
        self.assertEqual(latest.read_text(), "{}")
        self.assertFalse(config.APPLICATION_DB.exists())

    def test_import_isolated_and_repeatable(self):
        entry = dict(company="测试", title="测试", url="https://example.org/1", status="applied",
                     receipt="r", ts="2026-05-01 13:05:00")
        config.APPLY_LOG.write_text(json.dumps({"applications": {
            "bad":dict(entry, url="https://example.org/bad", receipt={}), "ok":entry}}), encoding="utf8")
        config.TRACKER_CSV.write_text("company,role,status,source,notes\nTest,Test,applied,https://example.org/1,tracker\n")
        self.assertEqual(apps.import_existing_sources(), dict(apply_log=1, tracker=1, seen_jobs=0, skipped=1))
        old, = apps.list_applications()
        self.assertEqual((old["receipt"], old["applied_at"]), ("r", entry["ts"]))
        with patch.object(apps, "now", return_value="2099-01-01 00:00:00"):
            apps.import_existing_sources()
        self.assertEqual(apps.list_applications(), [old])
        self.assertEqual(len(apps.get_application(old["id"])["events"]), 1)

    def test_unconfirmed_submission_is_preserved(self):
        row = apps.record_application("mock", "A", "B", "https://example.org/1", "submission_unknown", receipt="unknown")
        config.TRACKER_CSV.write_text("company,role,status,source\nA,B,applied,https://example.org/1\n")
        apps.import_existing_sources()
        self.assertEqual(apps.get_application(row["id"])["status"], "submission_unknown")

    def snapshot(self):
        with closing(sqlite3.connect(config.APPLICATION_DB)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE jobs (id INTEGER)")
            db.execute("INSERT INTO jobs VALUES (1)")
            db.commit()
            (self.root / "profile").mkdir()
            (self.root / "profile/profile.json").write_text("private")
            config.TRACKER_CSV.write_text("test\n")
            return backup.create()

    def test_restore_wal_and_refuse_overwrite(self):
        saved = self.snapshot()
        self.assertEqual(len(backup.verify(saved)["sha256"]), 2)
        dest = backup.restore(saved, self.root / "new")
        with closing(sqlite3.connect(dest / backup.DB)) as db:
            self.assertEqual(db.execute("SELECT * FROM jobs").fetchall(), [(1,)])
        self.assertFalse((dest / "automation/profile/profile.json").exists())
        with self.assertRaises(FileExistsError):
            backup.restore(saved, dest)

    def test_refuse_corruption_and_unexpected_files(self):
        saved = self.snapshot()
        (saved / "job_search_tracker.csv").write_text("changed")
        with self.assertRaises(ValueError):
            backup.restore(saved, self.root / "new")
        self.assertFalse((self.root / "new").exists())
        manifest = saved / "manifest.json"
        obj = json.loads(manifest.read_text())
        obj["sha256"]["../abc"] = "x"
        manifest.write_text(json.dumps(obj))
        with self.assertRaisesRegex(ValueError, "清单"):
            backup.verify(saved)

    def test_search_lock(self):
        with discovery_runtime.claim(dd.ROOT):
            with self.assertRaises(RuntimeError):
                backup.create()
            with self.assertRaises(RuntimeError):
                dd.public_preview(["boss"], opts=self.opts)

    def test_background_concurrency(self):
        started, release, checked = (threading.Event() for _ in range(3))
        def resolve(task):
            def run(params, progress):
                if task["kind"] == "discover_preview":
                    started.set()
                    if not release.wait(10):
                        raise RuntimeError
                else:
                    checked.set()
                return {}
            return run

        with patch.object(tasks, "_resolve_runner", resolve):
            workers = []
            for lane in (tasks._queue, tasks._search_queue):
                worker = threading.Thread(target=tasks._run_worker, args=(lane,), daemon=True)
                workers.append(worker)
                worker.start()
            try:
                first = tasks.submit_task("discover_preview", {})
                self.assertTrue(started.wait(5))
                same = tasks.submit_task("discover_preview", {"scheduled": True})
                self.assertEqual(first["id"], same["id"])
                tasks.submit_task("check_entry", {"job_id":"demo"})
                self.assertTrue(checked.wait(5))
                self.assertEqual(tasks.get_task(first["id"])["status"], "running")
            finally:
                release.set()
                for lane in (tasks._queue, tasks._search_queue):
                    lane.put(None)
                for worker in workers:
                    worker.join(10)
            self.assertEqual([t["status"] for t in tasks.list_tasks()], ["succeeded"] * 2)

    def test_progress_burst(self):
        task = tasks.submit_task("discover_preview", {})

        def burst(params, progress):
            for i in range(10000):
                progress(str(i))
            return {}

        with patch.object(tasks, "_resolve_runner", return_value=burst), \
                patch.object(tasks.time, "monotonic", return_value=1), \
                patch.object(tasks, "_persist", wraps=tasks._persist) as save:
            tasks._run_one(task["id"])
        self.assertEqual(save.call_count, 3)
        finished = json.loads(tasks.TASKS_PATH.read_text(encoding="utf8"))["tasks"][task["id"]]
        self.assertEqual(finished["status"], "succeeded")
        self.assertEqual(len(finished["progress"]), 200)
        self.assertEqual(finished["progress"][-1]["message"], "9999")

    def test_retention_and_snapshot(self):
        tasks._tasks.update({str(i): dict(status="succeeded", kind="check_entry") for i in range(500)})
        with self.assertRaises(ValueError):
            tasks.submit_task("discover_preview", dict(scheduled="false"))
        submitted = tasks.submit_task("discover_preview", {})
        submitted["status"] = "fake"
        self.assertEqual(tasks.get_task(submitted["id"])["status"], "queued")
        self.assertEqual(len(tasks._tasks), 201)


if __name__ == "__main__":
    unittest.main()
