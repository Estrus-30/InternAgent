"""本机求职控制台 + 岗位发现站：统一 API 服务。

两个网站共用本 API 与 automation/dashboard 前端：
- 岗位发现（公开字段白名单）：/api/jobs、/api/jobs/<id>、/api/jobs/facets
- 私人投递管理：/api/dashboard、/api/applications、/api/queue、/api/tasks、
  /api/browser/*、/api/requirements、/api/sources

安全：
- 只绑定 127.0.0.1；对有副作用的请求校验 Host 与 Origin（不仅靠 CORS 头）。
- 公开接口只输出 job_catalog.PUBLIC_JOB_FIELDS 白名单字段，不含评分、收藏、
  队列、备注、简历、浏览器会话或原始私人错误。
- OH_PUBLIC_MODE=1 时（只读公开模式）私人接口一律 404，私人页面在后端无数据。

用法：
  cd automation
  python -m apply_bot.dashboard            # API + 前端开发服务器
  python -m apply_bot.dashboard --prod     # API + 前端生产构建（先 npm run build）
  python -m apply_bot.dashboard --api-only
  OH_PUBLIC_MODE=1 python -m apply_bot.dashboard --api-only   # 公开只读模式
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
from contextlib import closing
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import (application_store, browser_session, config, daily_discovery, discovery_runtime, form_learning,
               job_catalog, source_monitor, tasks as job_tasks, tracker)


_preferences_lock = threading.Lock()
PUBLIC_MODE = os.environ.get("OH_PUBLIC_MODE", "").strip().lower() in {"1", "true", "yes", "on"}

TRACKER_STATUSES = {
    "drafted", "applied", "written_test", "interview", "offer", "hired", "rejected",
    "no_response", "offer_declined", "withdrawn",
}

# 队列绑定简历只允许 cv/ 与 documents/ 下的真实文件（R7：不接受任意路径）。
_ALLOWED_RESUME_ROOTS = (config.CV_DIR, config.DOCUMENTS_DIR)
_RESUME_SUFFIXES = {".pdf", ".doc", ".docx"}

QUEUE_STATUSES = {
    "", "queued", "waiting_eval", "waiting_materials", "ready",
    "filling", "reviewing", "submission_unknown", "submitted", "blocked",
}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _sync_tracker(app: dict[str, Any]) -> None:
    status = app["status"] if app["status"] in TRACKER_STATUSES else "drafted"
    tracker.upsert(
        app["company"], app["title"], portal=app["portal"], url=app["url"],
        cv_file=app.get("resume", ""), fit_rating=app.get("fit_rating", ""),
        status=status, deadline=app.get("deadline", ""), sector=app.get("sector", ""),
        role_type=app.get("role_type", ""), user_reported=True,
    )


def _dashboard_payload() -> dict[str, Any]:
    payload = application_store.dashboard_payload()
    payload.update(source_monitor.source_payload())
    return payload


def _public_job_payload(job_id: str) -> dict[str, Any]:
    job = job_catalog.get_job(job_id, include_private=False, read_only=PUBLIC_MODE)
    if job is None:
        raise ApiError(404, "岗位不存在")
    return _with_route(job)


def _with_route(job: dict[str, Any]) -> dict[str, Any]:
    from .job_tasks import application_route

    return {**job, "application_route": application_route(job)}


def _report_with_routes(report):
    """为已有简报即时补上站点能力，不改历史简报、缓存或岗位库。"""
    from .job_tasks import application_route

    if not report or not report.get("jobs"):
        return report
    jobs = []
    for item in report["jobs"]:
        job = {"company": item.get("company"), "title": item.get("title"),
               "state": "expired" if daily_discovery.expired(item) else "open",
               "sources": [{"provider": item.get("provider"), "url": item.get("url")}]}
        route = application_route(job)
        if not item.get("internship"):
            route = {"kind": "unavailable", "hint": "请先核实是否为实习岗位。"}
        jobs.append({**item, "application_route": route})
    return {**report, "jobs": jobs}


def _validate_resume_path(raw: str) -> str:
    if not raw:
        return ""
    path = Path(raw)
    if not path.is_absolute():
        path = (config.WORKSPACE / raw).resolve()
    resolved = path.resolve()
    if not any(resolved.is_relative_to(root.resolve()) for root in _ALLOWED_RESUME_ROOTS if root.exists()):
        raise ApiError(400, "简历路径必须位于仓库 cv/ 或 documents/ 目录内")
    if resolved.suffix.lower() not in _RESUME_SUFFIXES:
        raise ApiError(400, "简历只支持 PDF/DOC/DOCX")
    if not resolved.is_file():
        raise ApiError(400, f"简历文件不存在: {resolved.name}")
    return str(resolved)


def _preparation_modes(job: dict[str, Any]) -> dict[str, Any]:
    from .job_tasks import fill_source, manual_link

    handed_off = (job.get("decision") or {}).get("queue_status") in {"manual", "manual_pending"}
    eligible = (not job.get("already_prepared") and job.get("state") == "open"
                and (job.get("ranking") or {}).get("rank_status") != "expired")
    url = manual_link(job, include_closed=handed_off) if eligible or handed_off else ""
    try:
        _, adapter = fill_source(job)
    except ValueError as exc:
        return {"manual_url": url, "manual_only": bool(url) or handed_off, "manual_form": False,
                "problem": "" if url else str(exc)}
    return {"manual_url": url, "manual_only": False, "manual_form": adapter.name != "zhaopin", "problem": ""}


def _preparation_payload(job: dict[str, Any]) -> dict[str, Any]:
    from . import model

    # 仅列出简历文件夹，不枚举 documents 下的证件和其他个人材料。
    choices = []
    for folder in (config.DOCUMENTS_DIR / "cv", config.CV_DIR):
        if not folder.is_dir() or folder.is_symlink() or not folder.resolve().is_relative_to(config.WORKSPACE.resolve()):
            continue
        for path in sorted(folder.iterdir()):
            if (path.suffix.lower() in _RESUME_SUFFIXES and not path.name.startswith(("~", ".", "main_example."))
                    and not path.is_symlink() and path.is_file() and path.resolve().parent == folder.resolve()):
                choices.append(path.relative_to(config.WORKSPACE).as_posix())
    modes = _preparation_modes(job)
    if not modes["manual_only"] and not modes["problem"]:
        try:
            model.load_fill_profile()
        except (OSError, ValueError, model.ProfileError, KeyError, TypeError):
            modes["problem"] = "个人资料缺失或仍为示例。请先核对 automation/profile/profile.json，当前可以保存简历选择。"
    return {"resumes": choices, **modes}


def _queue_payload() -> dict[str, Any]:
    queued = []
    page = 1
    while True:
        items = job_catalog.list_jobs(include_private=True, queued_only=True, per_page=100, page=page)
        queued.extend(items["items"])
        if len(queued) >= items["total"] or not items["items"]:
            break
        page += 1
    return {"items": queued, "count": len(queued)}


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "JobDashboard/2.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        if os.environ.get("OH_QUIET_LOG") != "1":
            print(f"[dashboard] {self.address_string()} {fmt % args}")

    # ----- 通用安全设施 -----

    def _same_origin(self) -> bool:
        """对有副作用的请求做 Host/Origin 校验（不只设置 CORS 响应头）。

        允许的 Origin/Host 只限回环上的 API 端口与前端端口；其它来源
        （包括本机其他端口上的页面）一律拒绝，防跨站与 DNS rebinding。
        """
        api_port = self.server.server_address[1]
        host = (self.headers.get("Host") or "").lower()
        allowed_hosts = {
            f"127.0.0.1:{api_port}", f"localhost:{api_port}",
        }
        if host not in allowed_hosts:
            return False
        origin = self.headers.get("Origin") or ""
        if not origin:
            return True  # 同源 fetch 不一定带 Origin；Host 已校验
        allowed_origins = set()
        for port in {api_port, getattr(self.server, "frontend_port", 4173)}:
            allowed_origins |= {
                f"http://127.0.0.1:{port}", f"http://localhost:{port}",
            }
        return origin.lower().rstrip("/") in allowed_origins

    def _origin(self) -> str | None:
        origin = self.headers.get("Origin", "")
        if origin and self._same_origin():
            return origin
        return None

    def _send(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        origin = self._origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) > 1 or (
                lengths and not re.fullmatch(r"[0-9]{1,10}", lengths[0])):
            raise ApiError(400, "请求长度无效")
        length = int(lengths[0]) if lengths else 0
        if length > 1_000_000:
            raise ApiError(413, "请求体过大")
        raw = self.rfile.read(length) if length else b"{}"
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ApiError(400, "请求体必须是 JSON 对象")
        return payload

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        origin = self._origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Vary", "Origin")
        self.end_headers()

    # ----- 路由 -----

    def do_GET(self) -> None:  # noqa: N802
        try:
            if not self._same_origin():
                raise ApiError(403, "仅允许本机看板访问")
            parsed = urlparse(self.path)
            path, query = parsed.path, parse_qs(parsed.query)
            if path == "/api/health":
                self._send(200, {"ok": True, "local_only": True, "public_mode": PUBLIC_MODE,
                                 "app": "InternAgent", "frontend_port": getattr(self.server, "frontend_port", None)})
                return
            if path == "/api/jobs" or path == "/api/jobs/facets":
                if path == "/api/jobs/facets":
                    payload = job_catalog.list_jobs(per_page=1, read_only=PUBLIC_MODE)
                    self._send(200, {"facets": payload["facets"]})
                    return
                items = job_catalog.list_jobs(
                    query=(query.get("q") or [""])[0],
                    location=(query.get("location") or [""])[0],
                    category=(query.get("category") or [""])[0],
                    provider=(query.get("provider") or [""])[0],
                    work_mode=(query.get("work_mode") or [""])[0],
                    state=(query.get("state") or [""])[0],
                    sort=(query.get("sort") or ["recent"])[0],
                    page=int((query.get("page") or ["1"])[0] or 1),
                    per_page=int((query.get("per_page") or ["30"])[0] or 30),
                    include_private=False, read_only=PUBLIC_MODE,
                )
                items["items"] = [_with_route(job) for job in items["items"]]
                self._send(200, items)
                return
            if path.startswith("/api/jobs/"):
                job_id = path.removeprefix("/api/jobs/")
                if "/" in job_id or not re.fullmatch(r"[0-9a-f]{16,24}", job_id):
                    raise ApiError(404, "岗位不存在")
                self._send(200, _public_job_payload(job_id))
                return
            if PUBLIC_MODE:
                # 公开模式：私人接口一律不存在（隐藏导航不是隔离措施）。
                raise ApiError(404, "接口不存在")

            if not self._same_origin():
                raise ApiError(403, "跨源请求被拒绝")
            if path in {"/api/discovery", "/api/discovery/preferences"}:
                if path.endswith("/preferences"):
                    self._send(200, daily_discovery.preferences())
                    return
                warnings = []
                try:
                    report = _report_with_routes(daily_discovery.latest())
                except daily_discovery.InvalidReport as exc:
                    report = None
                    warnings.append(str(exc))
                last_search = job_tasks.last_discovery()
                try:
                    last_search = discovery_runtime.recent(daily_discovery.ROOT, last_search)
                except ValueError as exc:
                    warnings.append(str(exc))
                saved = []
                if report and report.get("jobs"):
                    known, _ = daily_discovery.existing()
                    saved = [j["job_id"] for j in report["jobs"] if j["job_id"] in known]
                self._send(200, {"report": report, "warning": " ".join(warnings),
                                 "saved": saved,
                                 "search_running": last_search.get("status") == "running",
                                 "schedule": None if warnings else daily_discovery.schedule_status(
                                     getattr(self.server, "daily_at", None), daily_discovery.datetime.now(),
                                     report, last_search),
                                 "campus_index": daily_discovery.campus_index(report),
                                 "daily_at": getattr(self.server, "daily_at", None)})
                return
            if path == "/api/dashboard":
                self._send(200, _dashboard_payload())
                return
            if path == "/api/queue":
                self._send(200, _queue_payload())
                return
            if path == "/api/tasks":
                self._send(200, {"tasks": job_tasks.list_tasks()})
                return
            if path.startswith("/api/tasks/"):
                task = job_tasks.get_task(path.removeprefix("/api/tasks/"))
                self._send(200, {"task": task}) if task else self._send(404, {"error": "任务不存在"})
                return
            if path == "/api/browser/sessions":
                self._send(200, {"sessions": browser_session.session_status()})
                return
            if path == "/api/browser/tabs":
                self._send(200, {"tabs": browser_session.list_tabs()})
                return
            if path == "/api/private/jobs":
                items = job_catalog.list_jobs(
                    query=(query.get("q") or [""])[0],
                    location=(query.get("location") or [""])[0],
                    provider=(query.get("provider") or [""])[0],
                    work_mode=(query.get("work_mode") or [""])[0],
                    state=(query.get("state") or [""])[0],
                    sort=(query.get("sort") or ["recent"])[0],
                    page=int((query.get("page") or ["1"])[0] or 1),
                    per_page=int((query.get("per_page") or ["30"])[0] or 30),
                    include_private=True,
                    favorite=int((query.get("favorite") or ["0"])[0] or 0) or None,
                    queue_status=(query.get("queue_status") or [""])[0],
                )
                items["items"] = [_with_route(job) for job in items["items"]]
                self._send(200, items)
                return
            if path.startswith("/api/private/jobs/"):
                job_id = path.removeprefix("/api/private/jobs/")
                if job_id.endswith("/preparation"):
                    if not self._same_origin():
                        raise ApiError(403, "跨源请求被拒绝")
                    job = job_catalog.get_job(job_id.removesuffix("/preparation"), include_private=True)
                    if not job:
                        raise ApiError(404, "岗位不存在")
                    self._send(200, _preparation_payload(job))
                    return
                job = job_catalog.get_job(job_id, include_private=True)
                if job:
                    from .job_tasks import entry_check_url
                    job["can_check_entry"] = bool(entry_check_url(job))
                self._send(200, _with_route(job)) if job else self._send(404, {"error": "岗位不存在"})
                return
            if path == "/api/private/duplicates":
                self._send(200, {"items": job_catalog.list_duplicates()})
                return
            if path.startswith("/api/applications/"):
                app = application_store.get_application(path.removeprefix("/api/applications/"))
                self._send(200, app) if app else self._send(404, {"error": "岗位不存在"})
                return
            raise ApiError(404, "接口不存在")
        except ApiError as e:
            self._send(e.status, {"error": e.args[0]})
        except (ValueError, json.JSONDecodeError) as e:
            self._send(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            self._send(500, {"error": f"本机数据操作失败: {e}"})

    def do_POST(self) -> None:  # noqa: N802
        try:
            if not self._same_origin():
                raise ApiError(403, "跨源请求被拒绝")
            if PUBLIC_MODE:
                raise ApiError(404, "接口不存在")
            path = urlparse(self.path).path
            if path == "/api/discovery/save":
                from .discover import import_preview
                payload = self._read_json()
                self._send(200, import_preview(payload.get("job_id"), payload.get("time"),
                                               payload.get("favorite") is True))
                return
            if path == "/api/discovery/preferences":
                payload = self._read_json()
                with _preferences_lock:
                    saved = daily_discovery.save_preferences(payload)
                    self.server.daily_at = saved["settings"]["daily_at"]
                self._send(200, saved)
                return
            if path == "/api/sync":
                # 重新读取本机已有记录（seen/apply_log/tracker → SQLite），不触网。
                imported = application_store.import_existing_sources()
                learned = form_learning.import_historical_snapshots()
                self._send(200, {"ok": True, "imported": imported, "learned": learned,
                                 "data": _dashboard_payload()})
                return
            if path == "/api/tasks":
                payload = self._read_json()
                if payload.get("kind") in ("fill_job", "check_entry"):
                    from .job_tasks import entry_check_url, fill_source
                    if not isinstance(payload.get("params"), dict):
                        raise ApiError(400, "请提供一个岗位编号")
                    target = job_catalog.get_job(str(payload["params"].get("job_id") or ""), include_private=True)
                    if not target:
                        raise ApiError(404, "岗位不存在")
                    if payload["kind"] == "check_entry":
                        if not entry_check_url(target):
                            raise ApiError(400, "该岗位不支持检查，或已有申请进度")
                    else:
                        fill_source(target)
                task = job_tasks.submit_task(str(payload.get("kind") or ""), payload.get("params") or {})
                self._send(200, {"ok": True, "task": task})
                return
            if path == "/api/browser/focus":
                payload = self._read_json()
                application_id = str(payload.get("application_id") or "")
                tab = browser_session.find_tab(application_id=application_id)
                if tab is None:
                    raise ApiError(404, "该申请没有登记的浏览器标签页")
                status = browser_session.check_tab(tab["target_id"], tab["session_id"])
                if status["state"] != "open":
                    raise ApiError(410, f"原标签页已{status['state']}；重开只是重新打开岗位，表单不会恢复")
                ok = browser_session.focus_tab(tab["session_id"], tab["target_id"])
                self._send(200, {"ok": ok, "tab": status})
                return
            if path == "/api/queue":
                payload = self._read_json()
                job_id = str(payload.get("job_id") or "")
                if job_id in job_tasks.active_fill_job_ids():
                    raise ApiError(409, "该岗位正在准备，请等待填写结束")
                manual_fit = str(payload.get("manual_fit") or "")
                if manual_fit and payload.get("reviewed") is not True:
                    raise ApiError(400, "请先核对岗位信息和任职要求")
                resume_path = _validate_resume_path(str(payload.get("resume_path") or ""))
                job = job_catalog.get_job(job_id, include_private=True)
                if not job:
                    raise ApiError(404, "岗位不存在")
                modes = _preparation_modes(job)
                manual = modes["manual_only"] or payload.get("manual") is True
                if manual and not modes["manual_url"]:
                    raise ApiError(400, "没有可用的原岗位链接，或已有申请记录")
                decision = job_catalog.queue_add(
                    job_id, resume_path=resume_path, manual_fit=manual_fit, manual=manual,
                    resume_filename=str(payload.get("resume_filename") or ""),
                )
                self._send(200, decision) if decision else self._send(404, {"error": "岗位不存在"})
                return
            if path.startswith("/api/queue/") and path.endswith("/manual-result"):
                job_id = path.removeprefix("/api/queue/").removesuffix("/manual-result")
                if job_id in job_tasks.active_fill_job_ids():
                    raise ApiError(409, "请等待填写任务结束后核对结果")
                result = job_catalog.manual_result(job_id, self._read_json())
                warning = ""
                if result["application"]:
                    try:
                        _sync_tracker(result["application"])
                    except (OSError, ValueError, KeyError):
                        warning = "已登记到本机数据库，追踪表同步失败，请检查 CSV 文件。请勿重复投递。"
                self._send(200, {"decision": result["decision"], "warning": warning})
                return
            if path.startswith("/api/queue/") and path.endswith("/dequeue"):
                job_id = path.removeprefix("/api/queue/").removesuffix("/dequeue")
                decision = job_catalog.update_decision(job_id, {"queue_status": ""}, db_path=None)
                self._send(200, {"ok": True, "decision": decision})
                return
            if path.startswith("/api/decisions/"):
                job_id = path.removeprefix("/api/decisions/")
                payload = self._read_json()
                changes = {}
                for field in ("favorite", "disliked"):
                    if field in payload:
                        changes[field] = 1 if payload[field] else 0
                if payload.get("fit_hint") in {"high", "medium", "unknown", "low", ""}:
                    changes["fit_hint"] = payload.get("fit_hint")
                if not changes:
                    raise ApiError(400, "没有可更新的决策字段")
                decision = job_catalog.update_decision(job_id, changes, db_path=None)
                self._send(200, {"ok": True, "decision": decision}) if decision else \
                    self._send(404, {"error": "岗位不存在"})
                return
            if path.startswith("/api/private/duplicates/"):
                candidate_id = int(path.rsplit("/", 1)[-1])
                payload = self._read_json()
                result = job_catalog.resolve_duplicate(
                    candidate_id, str(payload.get("resolution") or ""),
                    keep=str(payload.get("keep") or ""),
                )
                self._send(200, {"ok": True, "candidate": result}) if result else \
                    self._send(404, {"error": "候选不存在"})
                return
            raise ApiError(404, "接口不存在")
        except ApiError as e:
            self._send(e.status, {"error": e.args[0]})
        except (ValueError, json.JSONDecodeError) as e:
            self._send(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            self._send(500, {"error": f"本机数据操作失败: {e}"})

    def _guard_queue_edit(self, job_id):
        job = job_catalog.get_job(job_id, include_private=True)
        if job and (job.get("decision") or {}).get("queue_status") in {
                "filling", "reviewing", "manual_pending", "submission_unknown", "submitted"}:
            raise ApiError(409, "此申请正在处理或需要核实，不能修改队列")

    def do_DELETE(self) -> None:  # noqa: N802
        try:
            if not self._same_origin() or PUBLIC_MODE:
                raise ApiError(404, "接口不存在")
            path = urlparse(self.path).path
            if path.startswith("/api/queue/"):
                job_id = path.removeprefix("/api/queue/")
                self._guard_queue_edit(job_id)
                decision = job_catalog.update_decision(
                    job_id, {"queue_status": "", "resume_path": "", "resume_filename": ""},
                    db_path=None)
                self._send(200, {"ok": True, "decision": decision}) if decision else \
                    self._send(404, {"error": "岗位不存在"})
                return
            raise ApiError(404, "接口不存在")
        except ApiError as e:
            self._send(e.status, {"error": e.args[0]})
        except ValueError as e:
            self._send(409, {"error": str(e)})

    def do_PATCH(self) -> None:  # noqa: N802
        try:
            if not self._same_origin() or PUBLIC_MODE:
                raise ApiError(404, "接口不存在")
            path = urlparse(self.path).path
            payload = self._read_json()
            if path.startswith("/api/applications/"):
                app_id = path.removeprefix("/api/applications/")
                if "status" in payload and payload["status"] not in application_store.STATUS_ORDER:
                    raise ApiError(400, "无法识别的申请进度")
                app = application_store.update_application(app_id, payload)
                if app is None:
                    raise ApiError(404, "岗位不存在")
                if app["status"] in TRACKER_STATUSES:
                    _sync_tracker(app)
                self._send(200, {"ok": True, "application": app})
                return
            if path.startswith("/api/queue/"):
                job_id = path.removeprefix("/api/queue/")
                self._guard_queue_edit(job_id)
                changes = {k: v for k, v in payload.items()
                           if k in {"queue_status", "queue_reason", "resume_path", "resume_filename"}}
                if "resume_path" in changes:
                    changes["resume_path"] = _validate_resume_path(str(changes["resume_path"]))
                if "queue_status" in changes and str(changes["queue_status"]) not in QUEUE_STATUSES:
                    raise ApiError(400, f"未知队列状态: {changes['queue_status']}")
                decision = job_catalog.update_decision(job_id, changes, db_path=None)
                self._send(200, {"ok": True, "decision": decision}) if decision else \
                    self._send(404, {"error": "岗位不存在"})
                return
            if path.startswith("/api/requirements/"):
                requirement_id = path.removeprefix("/api/requirements/")
                item = form_learning.resolve_requirement(
                    requirement_id, str(payload.get("action") or ""),
                    profile_path=str(payload.get("profile_path") or ""), value=payload.get("value"),
                )
                self._send(200, {"ok": True, "requirement": item})
                return
            raise ApiError(404, "接口不存在")
        except ApiError as e:
            self._send(e.status, {"error": e.args[0]})
        except (ValueError, json.JSONDecodeError) as e:
            self._send(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            self._send(500, {"error": f"本机数据操作失败: {e}"})


def _wait_for_frontend(url: str, process, timeout_s: int = 90, stop=None) -> bool:
    deadline = time.time() + timeout_s
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while time.time() < deadline and process.poll() is None and not (stop and stop.is_set()):
        try:
            with opener.open(url, timeout=3) as response:
                return response.status == 200
        except Exception:
            time.sleep(1)
    return False


def run(api_port: int = 8765, frontend_port: int = 4173, *, api_only: bool = False,
        open_browser: bool = True, prod: bool = False, real: bool = False, managed: bool = False) -> int:
    from . import desktop
    if not desktop.supported():
        print(desktop.UNSUPPORTED)
        return 2
    dashboard_dir = config.AUTOMATION_DIR / "dashboard"
    next_cli = dashboard_dir / "node_modules/next/dist/bin/next"
    standalone = prod and (dashboard_dir / "server.js").is_file()
    node = shutil.which("node")
    if not api_only:
        if not node or (not standalone and not next_cli.is_file()):
            print("网页依赖未就绪，请在项目根目录运行 python start.py --install")
            return 2
        if prod and not (dashboard_dir / ".next/BUILD_ID").is_file():
            print("缺少生产构建，请先在 automation/dashboard 运行 npm run build")
            return 2
        if prod and api_port != 8765:
            print("生产构建默认使用 API 端口 8765。自定义 API 端口请使用开发模式。")
            return 2
        if api_port == frontend_port:
            print("前端和 API 需要不同的端口")
            return 2
    try:
        if not api_only:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", frontend_port))
        server = ThreadingHTTPServer(("127.0.0.1", api_port), DashboardHandler)
    except (OSError, OverflowError):
        print("本机端口不可用，请检查是否已启动看板，或更换端口")
        return 2
    server.frontend_port = frontend_port
    if not PUBLIC_MODE:
        try:
            config.ensure_dirs()
            # 空白安装无需先打开岗位列表。先建申请表，再补目录表与关联字段。
            with closing(application_store.connect()) as db:
                job_catalog.init_db(db)
                db.commit()
            imported = application_store.import_existing_sources()
            learned = form_learning.import_historical_snapshots()
            job_tasks.start_worker()
            print(f"数据已同步：{imported}，表单学习：{learned['runs']} 次")
        except Exception:
            server.server_close()
            raise
        try:
            server.daily_at = daily_discovery.settings().get("daily_at")
        except (ValueError, OSError) as exc:
            server.daily_at = None
            print(f"未启用定时发现，请检查配置（{exc}）")
        threading.Thread(target=daily_discovery.schedule, args=(lambda: server.daily_at, job_tasks.submit_task),
                         kwargs={"last_task": job_tasks.last_discovery},
                         name="discovery-schedule", daemon=True).start()
    print(f"本机 API: http://127.0.0.1:{api_port}/api/jobs")
    if api_only:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    script = "start" if prod else "dev"
    command = [node, str(next_cli), script, "--hostname", "127.0.0.1", "--port", str(frontend_port)]
    if standalone:
        command = [node, str(dashboard_dir / "server.js")]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    frontend_url = f"http://127.0.0.1:{frontend_port}/"
    target = frontend_url + ("today?mode=real" if real else "")
    stop = threading.Event()
    if managed:
        # 启动器关闭管道（包括意外退出）后只回收本次启动的服务。
        def monitor():
            try:
                sys.stdin.readline()
            finally:
                stop.set()
        threading.Thread(target=monitor, daemon=True).start()
    process = None
    try:
        process = subprocess.Popen(
            command,
            cwd=dashboard_dir, stdin=subprocess.DEVNULL if managed else None,
            env={**os.environ, "HOSTNAME": "127.0.0.1", "PORT": str(frontend_port),
                 "NEXT_PUBLIC_API_BASE": f"http://127.0.0.1:{api_port}",
                 "NEXT_TELEMETRY_DISABLED": "1"},
        )
        if not _wait_for_frontend(target, process, stop=stop):
            if stop.is_set():
                return 0
            print("网页启动失败或超时，请查看上方前端输出")
            return 3
        print(f"InternAgent 已启动 {target}", flush=True)
        if open_browser:
            webbrowser.open(target)
        if managed:
            while process.poll() is None:
                if stop.wait(0.3):
                    return 0
        return process.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        server.shutdown()
        server.server_close()
        if process is not None and process.poll() is None:
            if os.name == "nt" and not prod:
                # Windows 上仅 terminate 父进程会留下 Next dev 的监听子进程。
                try:
                    subprocess.run([os.path.join(os.environ["SystemRoot"], "System32", "taskkill.exe"),
                                    "/PID", str(process.pid), "/T", "/F"],
                                   capture_output=True, timeout=8)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="启动本机求职进度与岗位发现控制台")
    parser.add_argument("--api-port", type=int, default=8765)
    parser.add_argument("--frontend-port", type=int, default=4173)
    parser.add_argument("--api-only", action="store_true")
    parser.add_argument("--prod", action="store_true", help="启动生产构建（先运行 npm run build）")
    parser.add_argument("--real", action="store_true", help="在浏览器中打开本机真实模式")
    parser.add_argument("--managed", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args(argv)
    return run(args.api_port, args.frontend_port, api_only=args.api_only,
               open_browser=not args.no_open, prod=args.prod, real=args.real, managed=args.managed)


if __name__ == "__main__":
    sys.exit(main())
