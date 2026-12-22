"""岗位发现：用浏览器会话抓取「无公开 API」站点的职位列表。

用法：
  python -m apply_bot.discover bytedance [--keyword 数据分析] [--location 上海]
        [--limit 20] [--write] [--headless] [--list-url <完整列表页URL>]

--write 才写入统一岗位目录（provider=bytedance 等，来源引用 job_sources），
缺省为预览。所有写入走 job_catalog（与 sync_seen.ts 同一服务）：身份去重、
详情判定、运行历史与计数都在目录层完成，不再直接改 seen_jobs.json
（兼容视图由目录再生）。投递未验证前 fit=unknown，由 /rank 接手评估。
--list-url 直接打开带筛选参数的列表页（如 from=xx&keywords=xx 的完整 URL）。
BOSS 预览只输出当前页岗位，不采集 API 地址或访问岗位库。其他来源会把页面加载期间与 job/api 相关的 JSON 响应 URL 打印出来——若站点
暴露公开接口，可据此为对应来源建立免浏览器通道。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import threading
from urllib.parse import urlsplit

from . import config, job_catalog, source_monitor
from .browser import BrowserError, launch
from .portals.bytedance import discover_jobs as discover_bytedance
from .portals.xiaohongshu import discover_jobs as discover_xiaohongshu
from .portals.bilibili import discover_jobs as discover_bilibili
from .portals.boss import discover_jobs as discover_boss
from .portals.base import Blocked

DISCOVERERS = {
    "bytedance": discover_bytedance,
    "xiaohongshu": discover_xiaohongshu,
    "bilibili": discover_bilibili,
    "boss": discover_boss,
}


_preview_lock = threading.Lock()


def import_preview(job_id: str, report_time: str, favorite: bool = False) -> dict:
    """只接受本机最新简报中的一个直连岗位。浏览器不能传入岗位事实或匹配结论。"""
    from . import daily_discovery as dd

    with _preview_lock:
        report = dd.latest() or {}
        if not report_time or report_time != report.get("time"):
            raise ValueError("简报已更新，请刷新后重新选择")
        job = next((j for j in report.get("jobs", []) if j.get("job_id") == job_id), None)
        if not job or job.get("internship") is not True or job.get("provider") not in dd.PORTALS:
            raise ValueError("只能保存简报中已识别的直连实习岗位")
        if job.get("tracked"):
            raise ValueError("该岗位已有跟踪记录，请先在投递页核实")
        url = urlsplit(job.get("url") or "")
        domain = {"shixiseng": "www.shixiseng.com", "tencent": "careers.tencent.com"}.get(job["provider"])
        if job["provider"] == "company":
            tenant = job.get("tenant")
            board = dd.campus.BOARDS.get(tenant) or dd.company_sources().get(tenant, {})
            domain = urlsplit(board.get("url", "")).hostname
            if board.get("mode") == "moka_page" and job["url"] != board["url"] + "#/job/" + str(job.get("source_job_id")):
                raise ValueError("官网链接与职位编号不一致")
        if (url.scheme != "https" or not domain or url.netloc != domain or
                not job.get("source_job_id") or job_catalog.prepare_item(job)["job_id"] != job_id):
            raise ValueError("岗位身份异常，请重新搜索")
        if job.get("closed") or dd.closed_by_source(job) or dd.expired(job):
            raise ValueError("岗位已关闭或已过期")
        added = False
        if not job_catalog.get_job(job_id):
            # 只把来源提供的办公方式作为事实存储，JD 推断在展示时动态计算。
            item = dict(job, work_mode=job.get("source_work_mode", ""),
                        jd_text=job.get("jd"), salary_raw=job.get("salary"),
                        days_per_week=job.get("daysPerWeek"), posted_date=job.get("date"))
            plan = job_catalog.plan_sync([item], claim=False)
            result = job_catalog.commit_sync(
                {"portal": job["provider"], "mode": "preview_import", "status": "success",
                 "started_at": report_time, "message": "从本机简报逐条保存"},
                plan["decisions"], insert_only=True)
            added = bool(result["stats"]["added"])
        if favorite:
            job_catalog.update_decision(job_id, {"favorite": 1})
        return {"job_id": job_id, "added": added}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="浏览器会话岗位发现")
    ap.add_argument("portal", nargs="?", choices=sorted(DISCOVERERS), help="站点")
    ap.add_argument("--import-preview", metavar="JOB_ID", help="从最新简报保存一个岗位，需要 --write")
    ap.add_argument("--keyword", default="数据分析")
    ap.add_argument("--location", default="")
    ap.add_argument("--limit", type=int, default=15)
    ap.add_argument("--list-url", help="直接打开完整列表页 URL（跳过关键词构造）")
    ap.add_argument("--write", action="store_true", help="写入统一岗位目录")
    ap.add_argument("--headless", action="store_true", help="无头（发现用）")
    ap.add_argument("--manual-wait", type=int, default=0,
                    help="BOSS 遇到登录或验证时等待本人操作的秒数，默认立即停止")
    args = ap.parse_args(argv)
    if args.import_preview:
        if args.portal or not args.write:
            ap.error("保存简报岗位需单独使用 --import-preview JOB_ID --write")
        from . import daily_discovery
        print(import_preview(args.import_preview, (daily_discovery.latest() or {}).get("time")))
        return 0
    if not args.portal:
        ap.error("请选择站点")
    if args.manual_wait < 0 or (args.manual_wait and (args.headless or args.portal != "boss")):
        ap.error("--manual-wait 只支持有界面的 BOSS 预览或发现，秒数不能为负")
    boss_preview = args.portal == "boss" and not args.write
    started_at = time.strftime("%Y-%m-%d %H:%M:%S")
    entry_url = args.list_url or source_monitor.default_entry_url(args.portal)

    config.ensure_dirs()

    api_urls: list[str] = []

    p = None
    try:
        p, context, page = launch(headless=args.headless)
        if args.portal != "boss":
            page.on(
                "response",
                lambda res: api_urls.append(res.url)
                if ("api" in res.url and "json" in (res.headers.get("content-type") or ""))
                else None,
            )
        jobs = DISCOVERERS[args.portal](
            page,
            keyword=args.keyword,
            limit=args.limit,
            location=args.location,
            list_url=args.list_url,
            **({"manual_wait": args.manual_wait} if args.portal == "boss" else {}),
        )
    except (BrowserError, Blocked) as e:
        if not boss_preview:
            source_monitor.record_run(
                args.portal, status="error", mode="browser", keyword=args.keyword,
                location=args.location, entry_url=entry_url, message=str(e), started_at=started_at,
            )
        print(f"⛔ {e}")
        if isinstance(e, Blocked) and e.hint:
            print(e.hint)
        return 1
    finally:
        if p is not None:
            try:
                p.stop()
            except Exception:
                pass

    if boss_preview:
        print(f"BOSS 当前页匹配 {len(jobs)} 条，预览未写库。空字段表示页面未提供或无法确认。")
        print(json.dumps(jobs, ensure_ascii=False, indent=2))
        return 0

    if api_urls:
        print("\n页面加载期间发现的 JSON API 响应（可用于免浏览器抓取调研）:")
        for u in sorted(set(api_urls)):
            print(f"  {u}")
        try:
            out = config.STATE_DIR / f"{args.portal}_api_urls.json"
            out.write_text(json.dumps(sorted(set(api_urls)), ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"  已存 {out}")
        except Exception:
            pass

    # 统一身份与两阶段判定：浏览器来源没有独立详情通道，列表即全部。
    items = [
        {
            "provider": args.portal,
            "tenant": "",
            "source_job_id": j.get("id") or "",
            "url": j["url"],
            "title": j["title"],
            "company": j["company"],
            "location": args.location,
        }
        for j in jobs
        if j.get("url")
    ]
    plan = job_catalog.plan_sync(items, claim=bool(args.write))
    run_status = "success" if jobs else "warning"
    run_message = (
        f"成功读取 {len(jobs)} 条岗位。" if jobs
        else "官网返回 0 条岗位；没有把其他招聘类别当作实习结果。请检查入口、筛选条件或站点状态。"
    )

    if args.write:
        result = job_catalog.commit_sync(
            {
                "portal": args.portal,
                "status": run_status,
                "mode": "browser",
                "keyword": args.keyword,
                "location": args.location,
                "entry_url": entry_url,
                "started_at": started_at,
                "list_requests": 1,
                "message": run_message,
                "details_browser": True,
            },
            plan["decisions"],
            claim_token=plan["claim_token"],
        )
        stats = result["stats"]
        new_count = stats["added"]
        try:
            job_catalog.export_seen_view()
        except Exception as error:
            print(f"（seen 兼容视图再生失败: {error}）")
        source_monitor.record_run(
            args.portal, status=run_status, mode="browser", keyword=args.keyword,
            location=args.location, discovered_count=len(jobs), new_count=new_count,
            entry_url=entry_url, message=run_message, started_at=started_at,
            details={"api_urls": len(set(api_urls)), **stats},
        )
        print(f"发现 {len(jobs)} 条，新增 {new_count} 条（详情请求 {stats['detail_requests']}，缓存命中 {stats['detail_cache_hits']}）：")
        for it in plan["decisions"]:
            if it.get("action") in {"fetch_detail", "use_list"} and "新岗位" in str(it.get("plan_reason")):
                print(f"  + {it.get('company')} — {it.get('title')}  {it.get('url')}")
    else:
        would_add = sum(1 for it in plan["decisions"] if "新岗位" in str(it.get("plan_reason")))
        source_monitor.record_run(
            args.portal, status=run_status, mode="browser", keyword=args.keyword,
            location=args.location, discovered_count=len(jobs), new_count=0,
            entry_url=entry_url, message=run_message + "（预览，未写库）", started_at=started_at,
            details={"preview": True, "would_add": would_add, "api_urls": len(set(api_urls))},
        )
        print(f"发现 {len(jobs)} 条，预览判定新增 {would_add} 条。预览模式；加 --write 写入统一目录。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
