"""投递状态日志：apply_log.json（每岗位一条，含回执/失败原因）。"""
from __future__ import annotations

import json
from contextlib import closing
import sqlite3
from .local_files import atomic_json, exclusive
import time
from typing import Any

from . import config


def load() -> dict[str, Any]:
    try:
        data = json.loads(config.APPLY_LOG.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"applications": {}}
    except (OSError, ValueError) as exc:
        raise ValueError("投递日志无法读取，请先恢复并核对记录，已暂停自动操作") from exc
    from .application_store import STATUS_ORDER, STATUS_ALIASES
    if (not isinstance(data, dict) or not isinstance(data.get("applications"), dict)
            or any(not isinstance(e, dict) or not isinstance(e.get("status"), str)
                   or (e["status"] not in STATUS_ORDER and e["status"] not in STATUS_ALIASES) or not isinstance(e.get("url", ""), str)
                   for e in data["applications"].values())):
        raise ValueError("投递日志结构异常，请先核对记录")
    return data


def save(log):
    atomic_json(config.APPLY_LOG, log)


def record(*args, **kwargs):
    with exclusive(config.APPLY_LOG.with_suffix(".lock")):
        return _record(*args, **kwargs)


def _record(
    portal: str,
    company: str,
    title: str,
    url: str,
    status: str,
    *,
    resume: str | None = None,
    receipt: str | None = None,
    error: str | None = None,
    steps: list[str] | None = None,
) -> dict[str, Any]:
    """status: drafted / filled / submitted / submission_unknown / blocked / probe（中途状态见 steps）。

    返回本条记录（供打印）。重复投递同一 公司+岗位 时保留旧的回执，不做覆盖。
    状态推进与 application_store 同序：已提交（或有明确回执）不被降级；
    submission_unknown（点了提交但无回执）只能被带明确回执的 submitted 取代。
    """
    from .application_store import STATUS_ORDER, normalize_status

    log = load()
    from .application_store import stable_application_id
    key = stable_application_id(portal, company, title, url)
    # 保留旧日志的键，仅在原链接一致时更新，避免同名岗位互相覆盖。
    for old_key, old in log["applications"].items():
        if url and old.get("url") == url:
            key = old_key
            break
    entry = {
        "portal": portal,
        "company": company,
        "title": title,
        "url": url,
        "resume": resume,
        "status": status,
        "receipt": receipt,
        "error": error,
        "steps": steps or [],
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    existing = log["applications"].get(key)
    if existing:
        if existing.get("url") != url:
            raise ValueError("历史岗位地址冲突，请人工核实")
        old_status = normalize_status(existing.get("status"))
        incoming = normalize_status(status)
        if (old_status == "applied" or STATUS_ORDER[old_status] > STATUS_ORDER[incoming]
                or (old_status == "submission_unknown" and not (incoming == "applied" and receipt))):
            return existing
    if status == "submitted" and not receipt:
        raise ValueError("没有明确回执，不能标记投递成功")
    log["applications"][key] = entry
    save(log)
    try:
        # 同步到网页控制台的 SQLite；JSON 日志仍保留为兼容与灾备来源。
        from . import application_store

        synced = application_store.record_application(
            portal, company, title, url, entry["status"], resume=resume, receipt=receipt,
            error=error, steps=steps, created_at=entry["ts"],
        )
        if status == "submission_unknown" and synced["status"] != "submission_unknown":
            raise ValueError("已有更高阶段的申请记录")
    except Exception as e:
        # 投递已经发生时，控制台同步失败不能把外部操作误报成“未投递”。
        entry["dashboard_sync_error"] = str(e)
        log["applications"][key] = entry
        save(log)
    return entry


def is_submitted(portal: str, company: str, title: str) -> bool:
    log = load()
    for key, e in log["applications"].items():
        if e.get("company") == company and e.get("title") == title and e.get("portal") == portal:
            return e.get("status") == "submitted"
    return False


def submission_locked(portal, company, title, url="", *, preparing=False):
    """按链接及目录编号检查。旧调用未传链接时保守地按名称判断。"""
    from .application_store import STATUS_ORDER, normalize_status, stable_application_id
    from .job_identity import normalize_url
    provider = portal.removesuffix("-search")
    try:
        canonical = normalize_url(url, provider)
        for entry in load()["applications"].values():
            same = (normalize_url(entry["url"], provider) == canonical if url and entry.get("url") else
                    (entry.get("company") == company and entry.get("title") == title
                     and entry.get("portal") == portal.removesuffix("-search")))
            if same and STATUS_ORDER[normalize_status(entry["status"])] >= 3:
                return True
        if not url or not config.APPLICATION_DB.exists():
            return False
        uri = config.APPLICATION_DB.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            ids = set()
            if "job_sources" in tables:
                ids.update(r[0] for r in db.execute(
                    "SELECT job_id FROM job_sources WHERE url=? OR url_normalized=?", (url, canonical)))
            if "applications" in tables:
                linked = any(c[1] == "job_id" for c in db.execute("PRAGMA table_info(applications)"))
                job_column = "job_id" if linked else "NULL"
                for status, jid in db.execute(f"SELECT status,{job_column} FROM applications WHERE id=? OR url=?",
                        (stable_application_id(portal, company, title, url), url)):
                    if STATUS_ORDER[normalize_status(status)] >= 3:
                        return True
                    if jid:
                        ids.add(jid)
            for jid in ids:
                if "applications" in tables and linked and any(STATUS_ORDER[normalize_status(r[0])] >= 3
                        for r in db.execute("SELECT status FROM applications WHERE job_id=?", (jid,))):
                    return True
                if "job_decisions" in tables:
                    row = db.execute("SELECT queue_status,disliked FROM job_decisions WHERE job_id=?", (jid,)).fetchone()
                    if row and (row[1] or row[0] in {"submitted","submission_unknown","manual","manual_pending","blocked"}
                                or preparing and row[0] in {"filling","reviewing"}):
                        return True
                if "jobs" in tables:
                    from .job_catalog import _effective_state
                    row = db.execute("SELECT deadline_date FROM jobs WHERE job_id=?", (jid,)).fetchone()
                    sources = [r[0] for r in db.execute("SELECT source_state FROM job_sources WHERE job_id=?", (jid,))]
                    if not row or _effective_state({"deadline_date": row[0]}, sources) != "open":
                        return True
        return False
    except (OSError, sqlite3.Error, ValueError):
        return True  # 记录不可靠时禁止外部动作


def begin_submission(portal, job, resume):
    # 所有提交入口共用进程间锁。在调用站点之前就写待核实，进程被终止也不会放行。
    with exclusive(config.APPLY_LOG.with_suffix(".lock")):
        if submission_locked(portal, job.company, job.title, job.url):
            raise ValueError("存在提交、待核实记录或日志异常，已停止。请先核对原申请。")
        result = _record(portal, job.company, job.title, job.url, "submission_unknown",
                         resume=resume, steps=["本人确认，准备提交，等待明确回执"])
        if result.get("dashboard_sync_error") or result["status"] != "submission_unknown":
            raise ValueError("无法安全登记本次操作，未点击提交，请核对投递记录")
