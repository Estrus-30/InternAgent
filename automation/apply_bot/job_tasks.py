"""固定任务类型的执行体（R7）。

run_fill_job：经队列授权的单岗位「上传 + 自动填写」，结束时保留可见浏览器
供人工审核。绝不点击最终提交。

run_refresh_source：从来源页触发一次允许的来源刷新——调用真实的 sync_seen
两阶段管线（bun run automation/sync_seen.ts），只传固定参数。
"""
from __future__ import annotations

import re
import json
from hashlib import sha256
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from . import browser_session, campus, config, job_catalog, state
from .application_store import record_application
from .browser import launch
from .job_catalog import clean_text
from .portals import adapter_for_url
from . import submission
from .portals.base import Blocked, JobInfo
from .portals.hotjob import parse_hotjob_url

SYNC_SEEN_PATH = config.AUTOMATION_DIR / "sync_seen.ts"
ALLOWED_REFRESH_SOURCES = {"shixiseng", "tencent", "linkedin", "freehire", "hotjob", "company"}


MANUAL_BOARDS = {b["url"].rstrip("/") for b in campus.BOARDS.values() if b.get("manual_apply")}


def _links(job, *, include_closed=False):
    """只使用岗位记录里的 HTTPS 地址。忽略异常链接，继续检查其他来源。"""
    sources = job.get("sources") or []
    if include_closed:
        sources = sorted(sources, key=lambda s: s.get("source_state") in {"closed_by_source", "expired"})
    for source in sources:
        url = source.get("url") or ""
        if not isinstance(url, str) or not url:
            continue
        if not include_closed and source.get("source_state") in {"closed_by_source", "expired"}:
            continue
        try:
            parsed = urlsplit(url)
            if (parsed.scheme == "https" and parsed.hostname and parsed.username is None
                    and parsed.port is None and "\\" not in url and not any(c.isspace() or ord(c) < 32 for c in url)):
                yield source, url, parsed
        except ValueError:
            continue


def manual_link(job, *, include_closed=False):
    return next((url for _, url, _ in _links(job, include_closed=include_closed)), "")


def _detail_supported(adapter, source, job, url, parsed):
    """按现有填写适配器能够核对的单岗路由判断，不用站点域名推断整站可填。"""
    name = adapter.name
    host = parsed.hostname
    path = parsed.path.rstrip("/")
    if name == "moka":
        return (source.get("provider") == "company" and bool(job.get("title"))
                and adapter.company(url) == job.get("company"))
    if name == "shixiseng":
        return host in {"www.shixiseng.com", "shixiseng.com"} and re.fullmatch(r"/intern/inn_[a-z0-9]+", path)
    if name == "tencent":
        ids = parse_qs(parsed.query, keep_blank_values=True).get("postId", [])
        return (host == "careers.tencent.com" and path == "/jobdesc.html"
                and len(ids) == 1 and re.fullmatch(r"[0-9]+", ids[0]))
    if name == "bytedance":
        return host == "jobs.bytedance.com" and re.fullmatch(r"/(?:campus/)?position/[0-9]+(?:/detail)?", path)
    if name == "xiaohongshu":
        return host in adapter.url_patterns and re.fullmatch(r"/campus/position/[0-9]+", path)
    if name == "bilibili":
        return host == "jobs.bilibili.com" and re.fullmatch(r"/(?:campus|social)/positions/[0-9]+", path)
    if name == "hotjob":
        return bool(parse_hotjob_url(url))
    if name == "zhaopin":
        return any(host in {domain, "www." + domain} and path.startswith("/" + prefix)
                   for domain, prefix in (p.split("/", 1) for p in adapter.url_patterns))
    return False


def _site_route(job):
    """站点能力和实际任务共用同一判断。只看公开岗位，不读取浏览器、简历或登录状态。"""
    if job.get("state") != "open":
        return "unavailable", "岗位已过期或关闭，暂停准备。", "", None
    links = list(_links(job))
    if not links:
        return "unavailable", "缺少有效的 HTTPS 原岗位链接，请先核实来源。", "", None
    for _, url, parsed in links:
        base = parsed._replace(fragment="", query="").geturl().rstrip("/")
        if base in MANUAL_BOARDS:
            return "manual", "该官网由本人在日常浏览器中登录、上传并提交，回来后登记结果。", url, None
    for source, url, parsed in links:
        adapter = adapter_for_url(url)
        if not adapter or not _detail_supported(adapter, source, job, url, parsed):
            continue
        if adapter.name == "moka":
            if job["company"] == "智谱AI":
                return "form", "本人打开表单后，可尝试填写空白姓名、邮箱并选择简历。请自行核实手机区号和号码。选择简历可能立即上传，程序不会提交。", url, adapter
            return "form", "仅支持本人打开表单后辅助填写。需现场核对岗位和简历控件，遇到验证会暂停。若不确定按钮是否直接提交，请勿点击。", url, adapter
        if adapter.name == "zhaopin":
            return "resume", "仅在简历中心准备材料。岗位页的投递按钮可能直接提交，请本人核实。", url, adapter
        hint = f"请本人登录并打开申请表。{adapter.login_hint()}。程序仅在岗位与附件框可核实时辅助填写，无法确定时停止。"
        return "login", hint, url, adapter
    url = links[0][1]
    host = links[0][2].hostname
    if host == "join.qq.com":
        reason = "腾讯校招的“投递简历”可能直接提交。请本人在官网核实，程序不会点击。"
    elif host == "zhaopin.meituan.com":
        reason = "美团的“立即申请”需本人操作。请先核对岗位及站内简历，再决定是否投递。"
    elif host.endswith(".myworkdayjobs.com"):
        reason = "Workday 支持核对公开岗位入口。请本人在对应企业官网登录、选择简历并完成申请。"
    elif host == "app.mokahr.com":
        reason = "该公司的 Moka 表单尚未核实，请在官网自行投递。"
    elif host == "zhipin.com" or host.endswith(".zhipin.com"):
        reason = "BOSS 直聘由本人沟通，系统不会自动打招呼或发送简历。"
    else:
        reason = "该链接没有匹配的填写适配器，请本人在原网站投递并登记结果。"
    return "manual", reason, url, None


def application_route(job):
    """供列表和简报使用。静态分类不代表当前已登录、材料已齐或网站可访问。"""
    kind, hint, _, _ = _site_route(job)
    return {"kind": kind, "hint": hint}


def entry_check_url(job):
    """只接受已登记的公司单岗。大疆和已有处理记录不再探测。"""
    status = (job.get("decision") or {}).get("queue_status")
    if (not job.get("title") or job.get("already_prepared")
            or (job.get("ranking") or {}).get("rank_status") == "expired"
            or status not in {None, "", "queued", "waiting_eval", "waiting_materials", "ready"}):
        return ""
    kind, _, url, _ = _site_route(job)
    if kind == "form":
        return url
    board = campus.public_entry_board(url)
    if (kind == "manual" and board and job.get("company") == campus.BOARDS[board]["name"]
            and any(s.get("provider") == "company" and s.get("url") == url for s in job["sources"])):
        return url
    return ""


def run_entry_check(params, progress):
    from .moka_check import check_public_entry

    job = job_catalog.get_job(params["job_id"], include_private=True)
    url = entry_check_url(job) if job else ""
    if not url:
        raise ValueError("该岗位暂不支持检查，或申请进度已变化")
    progress("正在核对公开职位标题与申请入口，不点击、不登录、不上传。")
    try:
        result = check_public_entry(url, job["title"])
    except Blocked as exc:
        result = {"blocked": True, "message": exc.reason}
    progress(result["message"])
    return result


def fill_source(job):
    """只接受已适配的招聘页，避免把跟踪参数里的站点名当作目标主机。"""
    if job.get("already_prepared"):
        raise ValueError("已有填写或投递记录，请先核对原申请，不重复填写")
    if job.get("state") != "open" or (job.get("ranking") or {}).get("rank_status") == "expired":
        raise ValueError("岗位已过期或已关闭，自动填写已停止")
    if (job.get("decision") or {}).get("queue_status") in {"manual", "manual_pending"}:
        raise ValueError("此岗位已交给本人处理，不启动自动填写")
    _, hint, url, adapter = _site_route(job)
    if not adapter:
        raise ValueError(hint)
    return url, adapter


def fill_version(job):
    """仅保存版本指纹，不把简历正文或联系方式放入任务日志。"""
    decision = job.get("decision") or {}
    raw = decision.get("resume_path")
    if not raw or decision.get("queue_status") not in {"ready", "filling"}:
        raise ValueError("请先核实岗位并绑定本次使用的简历")
    path = (config.WORKSPACE / raw).resolve()
    if not any(path.is_relative_to(root.resolve()) for root in (config.CV_DIR, config.DOCUMENTS_DIR)):
        raise ValueError("简历必须位于本项目材料目录")
    url, _ = fill_source(job)
    version = [job["job_id"], job["title"], job["company"], job.get("jd_text"), url,
               str(path), decision.get("resume_filename"), decision.get("fit_hint"), decision.get("disliked"),
               job.get("ranking"), submission.material_step(path)]
    for p in (config.PROFILE_JSON, config.SUPPLEMENTAL_PROFILE_JSON):
        version.append(sha256(p.read_bytes()).hexdigest() if p.is_file() else None)
    return sha256(json.dumps(version, sort_keys=True).encode()).hexdigest()


def run_fill_job(params: dict[str, Any], progress: Callable[[str], None]) -> dict[str, Any]:
    from . import form_learning, materials, model
    from .browser import wait_for_login

    job_id = str(params.get("job_id") or "")
    job = job_catalog.get_job(job_id, include_private=True)
    if job is None:
        raise ValueError(f"目录中不存在岗位 {job_id}")
    decision = job.get("decision") or {}
    url, adapter = fill_source(job)

    queue_status = decision.get("queue_status") or ""
    if queue_status != "ready":
        raise ValueError(
            f"队列状态为 {queue_status or '未入队'}，不满足自动填写条件"
            f"（{decision.get('queue_reason') or '先完成评估与定向材料绑定'}）")
    if not job_catalog.evaluated(job.get("ranking"), decision.get("fit_hint")):
        raise ValueError("请先核实岗位并完成匹配判断")
    approved = params.get("approved_version")
    if approved and fill_version(job) != approved:
        raise ValueError("排队期间岗位、简历或个人资料发生变化，请重新核对后启动")
    profile = model.load_fill_profile()
    resume_raw = str(decision.get("resume_path") or "").strip()
    if not resume_raw:
        raise ValueError("尚未绑定岗位定向简历")
    resume_path = Path(resume_raw)
    if not resume_path.is_absolute():
        resume_path = (config.WORKSPACE / resume_path).resolve()
    resume_path = resume_path.resolve()
    if not any(resume_path.is_relative_to(root.resolve()) for root in (config.CV_DIR, config.DOCUMENTS_DIR)):
        raise ValueError("简历必须位于本项目的 cv/ 或 documents/ 内")
    if not resume_path.is_file():
        raise ValueError(f"绑定的定向简历不存在: {resume_path.name}")

    upload_name = clean_text(decision.get("resume_filename")) or None
    prepared_resume = materials.prepare_upload_file(resume_path.resolve(), upload_name)
    version = submission.material_step(prepared_resume)
    progress(f"定向简历就绪: {prepared_resume.name}")

    company = job.get("company") or ""
    title = job.get("title") or ""
    with job_catalog.connect() as conn:
        changed = conn.execute("""UPDATE job_decisions SET queue_status='filling', updated_at=?
                                  WHERE job_id=? AND queue_status='ready' AND resume_path=? AND disliked=0""",
                               (job_catalog.now(), job_id, resume_raw))
        if changed.rowcount != 1:
            raise ValueError("岗位已在处理或材料发生变化")
        conn.commit()
    progress(f"启动可见浏览器（{adapter.name}）")
    playwright = None
    upload_started = False
    try:
        playwright, context, page = launch(headless=False, retain_on_exit=True)
        page.set_default_timeout(config.ELEMENT_TIMEOUT_MS)
        session = getattr(playwright, "session", None)

        home = adapter.home_url or adapter.login_url
        if home:
            page.goto(home, wait_until="domcontentloaded", timeout=config.NAV_TIMEOUT_MS)
        if not adapter.is_logged_in(page):
            progress("需要登录：请在浏览器窗口完成扫码/验证码（最长等待 10 分钟）")
            if adapter.login_url:
                page.goto(adapter.login_url, wait_until="domcontentloaded", timeout=config.NAV_TIMEOUT_MS)
            wait_for_login(context, page, adapter.is_logged_in, adapter.login_hint())

        progress("打开岗位页并核验公司/岗位")
        job_info: JobInfo = adapter.open_job(page, url)
        if adapter.name not in {"moka", "zhaopin"}:
            progress("请在原标签页打开含简历附件的申请表；若可能直接提交，请停下。")
        if adapter.name == "moka":
            if job_info.title != title or job_info.company != company:
                raise Blocked("官网岗位与已核实的记录不一致", portal=adapter.name)
            progress("请在原标签页进入申请表，等待最多 2 分钟。不要点击一键投递或提交。")
        if company and job_info.company and company not in job_info.company:
            raise Blocked(f"公司不匹配：期望 {company}，页面 {job_info.company}", portal=adapter.name)
        if title and job_info.title and title not in job_info.title:
            raise Blocked(f"岗位名不匹配：期望 {title}，页面 {job_info.title}", portal=adapter.name)
        submission.check_preparation(adapter, job_info, url, company, title, dashboard=True)
        adapter.open_apply_form(page, job_info)
        if not adapter.is_logged_in(page):
            wait_for_login(context, page, adapter.is_logged_in, adapter.login_hint())

        progress("上传定向简历并自动填写")
        submission.check_form_page(adapter, job_info, page)
        if approved:
            current = job_catalog.get_job(job_id, include_private=True)
            if (not current or current["decision"]["queue_status"] != "filling"
                    or fill_version(current) != approved):
                raise Blocked("等待期间岗位、资料或简历发生变化")
        if version != submission.material_step(prepared_resume):
            raise Blocked("等待期间简历已变化")
        steps = ["打开申请表", version]
        upload_started = True
        fields = adapter.fill_form(page, job_info, profile, prepared_resume)
        learned_filled = [] if adapter.name == "moka" else form_learning.fill_learned_fields(page, adapter.name, profile)
        if learned_filled:
            fields.extend(f"历史补充:{label}" for label in learned_filled)
        fields = list(dict.fromkeys(fields))
        steps.append("填写:" + ",".join(fields) if fields else "填写")
        issues = adapter.verify(page, job_info)
        if issues:
            steps.append("校验:" + "; ".join(issues))
        try:
            from .portals.base import dump_form_snapshot

            snapshot = dump_form_snapshot(page)
            learned = form_learning.learn_snapshot(
                snapshot, portal=adapter.name, url=job_info.url, company=job_info.company,
                title=job_info.title, profile=profile, issues=issues,
            )
            steps.append(f"表单学习:{learned['learned']}字段,缺资料{learned['missing']},待映射{learned['unmapped']}")
        except Exception as learn_error:
            progress(f"表单学习未完成: {learn_error}")

        record = state.record(adapter.name, job_info.company, job_info.title, job_info.url,
                              "filled", resume=str(prepared_resume), steps=steps)
        # 关联回目录
        app_row = record_application(
            adapter.name, job_info.company, job_info.title, job_info.url, "filled",
            resume=str(prepared_resume), steps=steps,
        )
        with job_catalog.connect() as conn:
            conn.execute("UPDATE applications SET job_id = ? WHERE id = ?", (job_id, app_row["id"]))
            conn.commit()
        progress("请在原标签页核对，未保存个人资料截图")

        if session:
            try:
                target_id = browser_session.page_target_id(page)
                if target_id:
                    browser_session.register_tab(
                        session_id=str(session.get("session_id")), target_id=target_id,
                        url=page.url, job_id=job_id, application_id=app_row["id"],
                        tab_key=f"application:{app_row['id']}",
                    )
            except Exception as register_error:
                progress(f"标签页映射登记失败: {register_error}")

        job_catalog.update_decision(
            job_id, {"queue_status": "reviewing",
                     "queue_reason": "存在待核对项，请在原表单检查" if issues else "等待本人核实表单与附件，提交需另行确认"},
            db_path=None,
        )
        return {
            "application_id": app_row["id"],
            "company": job_info.company,
            "title": job_info.title,
            "resume": prepared_resume.name,
            "issues": issues,
            "partial": bool(issues),
            "screenshot": "",
            "browser_retained": True,
        }
    except Blocked as exc:
        if adapter.name == "moka" or upload_started:
            reason = exc.reason
            if upload_started:
                reason += " 已进入填写阶段，请先检查页面有无附件或提交记录。"
            job_catalog.update_decision(job_id, {"queue_status": "blocked", "queue_reason": reason})
            progress(reason)
            return {"blocked": True, "reason": reason}
        job_catalog.update_decision(job_id, {"queue_status": "ready", "queue_reason": "上次填写受阻，请核对原页面"})
        raise
    except Exception:
        # 失败可回滚：队列退回 ready 并记录原因（blocked 时保留页面供人工检查）。
        try:
            job_catalog.update_decision(
                job_id, {"queue_status": "blocked" if upload_started else "ready",
                         "queue_reason": "可能已上传，请核对原页面再决定" if upload_started else "填写前中断"},
                db_path=None,
            )
        except Exception:
            pass
        raise
    finally:
        if playwright is not None:
            try:
                playwright.stop()  # 只断开自动化；浏览器继续保留
            except Exception:
                pass


def run_refresh_source(params: dict[str, Any], progress: Callable[[str], None]) -> dict[str, Any]:
    source = str(params.get("source") or "")
    keyword = str(params.get("keyword") or "数据分析")
    location = str(params.get("location") or "上海")
    if source not in ALLOWED_REFRESH_SOURCES:
        raise ValueError(f"来源 {source} 不在允许列表中")
    command = ["bun", "run", str(SYNC_SEEN_PATH), "--sources", source,
               "--keyword", keyword, "--location", location, "--write"]
    progress(f"运行来源刷新: {source}（关键词 {keyword}）")
    proc = subprocess.run(command, cwd=str(config.AUTOMATION_DIR), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=600)
    tail = "\n".join((proc.stdout or "").strip().splitlines()[-12:])
    if proc.returncode != 0:
        raise RuntimeError(f"sync_seen 退出码 {proc.returncode}: {(proc.stderr or tail)[-500:]}")
    summary = next((line[12:] for line in reversed(tail.splitlines()) if line.startswith("SYNC_RESULT ")), "")
    if not summary:
        raise RuntimeError("刷新结束但缺少来源统计，请先核对本轮结果")
    result = json.loads(summary)
    return {"output_tail": tail, "source": source, "partial": result["partial"]}
