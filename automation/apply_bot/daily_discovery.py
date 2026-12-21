"""只读发现实习候选，独立保存本地简报，不调用入库、评分、填表或投递。"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections import deque
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from . import campus, config, discovery_runtime, employers, jd_fields, job_catalog, web_index

COMPANY_NAMES = {"deepseek": "DeepSeek", "zhipu": "智谱 AI",
                 **{k: v["name"] for k, v in campus.BOARDS.items()}}
PORTALS = {"shixiseng": "实习僧", "tencent": "腾讯", "company": "公司官网"}
ROOT = config.STATE_DIR / "discovery"
SETTINGS = config.AUTOMATION_DIR / "profile" / "discovery.json"


def company_sources():
    """与官网 CLI 使用相同的公司表，供偏好选项与入库域名校验使用。"""
    src = config.AUTOMATION_DIR / "profile/company_sources.json"
    if not src.exists():
        src = config.WORKSPACE / ".agents/skills/company-careers-search/companies.example.json"
    rows = json.loads(src.read_text(encoding="utf-8-sig"))
    if not isinstance(rows, list) or any(not isinstance(row, dict) or
            not isinstance(row.get("id"), str) or not isinstance(row.get("name"), str) for row in rows):
        raise ValueError("公司来源配置格式错误")
    return {row["id"]: row for row in rows}


def company_choices():
    choices = {key: row["name"] for key, row in company_sources().items()}
    choices.update({k: v["name"] for k, v in campus.BOARDS.items() if v["mode"] != "link"})
    return {key: name for key, name in choices.items() if campus.BOARDS.get(key, {}).get("mode") != "link"}


def settings(path=None):
    path = path or SETTINGS
    src = path if path.exists() else path.with_name("discovery.example.json")
    return validate_settings(json.loads(src.read_text(encoding="utf-8-sig")))


def validate_settings(data):
    if not isinstance(data, dict):
        raise ValueError("发现配置必须是 JSON 对象")
    optional = dict(min_daily_salary=None, days_per_week=None, months=None, available_from=None,
                    preferred_industries=[], preferred_companies=[], exclude_companies=[],
                    exclude_keywords=[], daily_at=None, web_sources=[])
    if data.keys() - optional.keys() - {"keywords", "cities", "sources", "companies", "limit", "detail_limit"}:
        raise ValueError("发现配置含不支持的字段，请先核对文件")
    data = {**optional, **data}
    for key, minimum, maximum, label in (
        ("keywords", 1, 5, "关键词"), ("cities", 1, 5, "城市"), ("sources", 1, 3, "来源"),
        ("companies", 0, 24, "公司官网"),
        ("web_sources", 0, len(web_index.SITES), "公开搜索来源"),
        ("preferred_industries", 0, 20, "偏好行业"), ("preferred_companies", 0, 20, "偏好公司"),
        ("exclude_companies", 0, 20, "排除公司"), ("exclude_keywords", 0, 20, "排除词"),
    ):
        values = data.get(key)
        if not isinstance(values, list) or not minimum <= len(values) <= maximum or any(
            not isinstance(v, str) or not v.strip() or v.strip().startswith("-") or len(v) > 50
            or not v.isprintable() for v in values
        ):
            raise ValueError(f"请检查{label}，需要 {minimum} 到 {maximum} 项，每项最多 50 字")
        data[key] = list(dict.fromkeys(v.strip() for v in values))
    if "company" in data["sources"] and not data["companies"]:
        raise ValueError("请至少选择一家企业官网")
    if set(data["web_sources"]) - web_index.SITES.keys():
        raise ValueError("未知的公开搜索来源")
    if set(data["sources"]) - PORTALS.keys():
        raise ValueError("发现来源仅支持 shixiseng、tencent 和 company，BOSS 线索单独处理")
    if len(data["keywords"]) * len(data["cities"]) > 8:
        raise ValueError("单轮最多 8 组城市与关键词")
    if any(not re.fullmatch("[a-z0-9_-]+", c) for c in data["companies"]):
        raise ValueError("companies 请使用公司配置中的小写 ID")
    for key, low, high in (("limit", 1, 30), ("detail_limit", 0, 10)):
        if type(data.get(key)) is not int or not low <= data[key] <= high:
            raise ValueError(f"{key} 应在 {low} 到 {high} 之间")
    at = data["daily_at"]
    if at is not None and (not isinstance(at, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", at)):
        raise ValueError("daily_at 应为 HH:MM 或 null")
    for key, maximum, label in (("min_daily_salary", 10000, "最低日薪"), ("days_per_week", 7, "每周天数"),
                                ("months", 36, "实习月数")):
        value = data[key]
        if value is not None and (type(value) is not int or not 1 <= value <= maximum):
            raise ValueError(f"{label}应为 1 到 {maximum} 的整数或留空")
    start = data["available_from"]
    if start is not None:
        try:
            if date.fromisoformat(start).isoformat() != start:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("到岗日期应为有效的年-月-日") from None
    return data


def preferences():
    return {"settings": settings(), "companies": company_choices(), "custom": SETTINGS.exists(),
            "boards": campus.BOARDS, "web_choices": web_index.NAMES}


def save_preferences(payload):
    opts = validate_settings(payload.get("settings"))
    current = preferences()
    if payload.get("previous") != current["settings"]:
        raise ValueError("偏好已在其他地方更改，请刷新页面后重新编辑")
    if "company" in opts["sources"] and set(opts["companies"]) - current["companies"].keys():
        raise ValueError("所选公司官网不在公司来源表中，请重新选择")
    temp = None
    try:
        with NamedTemporaryFile(dir=SETTINGS.parent, mode="w", encoding="utf-8", delete=False) as f:
            temp = Path(f.name)
            json.dump(opts, f, ensure_ascii=False, indent=2)
            f.write("\n")
        temp.replace(SETTINGS)
    finally:
        if temp:
            temp.unlink(missing_ok=True)
    return {**current, "settings": opts, "custom": True}


def find_bun():
    if os.getenv("OH_BUN"):
        return os.environ["OH_BUN"]
    found = shutil.which("bun")
    if found:
        return found
    local = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData/Local")
    for exe in [Path.home() / ".bun/bin/bun.exe", *(local / "Microsoft/WinGet/Packages").glob(
            "Oven-sh.Bun_*/bun-windows-x64/bun.exe")]:
        if exe.is_file():
            return str(exe)
    raise RuntimeError("未找到 Bun，可设置 OH_BUN 指向 bun.exe")


def fetch(source, *args):
    if source == "company" and "--companies" in args:
        company = args[args.index("--companies") + 1]
        if company in campus.BOARDS:
            if args[0] == "detail":
                return campus.request(find_bun(), "detail", company, args[1], args[2])
            city = args[args.index("-l") + 1].removesuffix("市")
            keyword = args[args.index("-q") + 1]
            # 实习专栏的职位标题经常省略“实习生”，服务端先按岗位方向查找。
            role = re.sub(r"实习生?$", "", keyword).strip()
            return campus.request(find_bun(), "search", company, role or keyword, campus.CITIES.get(city, city))
    skill = "company-careers" if source == "company" else source
    cli = config.WORKSPACE / ".agents/skills" / f"{skill}-search/cli/src/cli.ts"
    proc = subprocess.run([find_bun(), "run", str(cli), *args, "--format", "json"],
                          cwd=config.WORKSPACE, capture_output=True, text=True, encoding="utf-8",
                          timeout=100, stdin=subprocess.DEVNULL)
    if proc.returncode == 2 and source == "company" and proc.stdout:
        messages = json.loads(proc.stdout).get("meta", {}).get("errors", [])
        raise RuntimeError("；".join(str(m)[:140] for m in messages) or "官网访问失败")
    if proc.returncode:
        reason = re.search(r"401|403|405|429|5\d\d|captcha|robots|timeout|no state", proc.stderr, re.I)
        raise RuntimeError(f"访问或解析失败（{reason[0] if reason else '退出码 ' + str(proc.returncode)}）")
    output = json.loads(proc.stdout)
    if not isinstance(output, dict):
        raise ValueError("来源响应格式异常")
    return output


def existing():
    # 不经 connect()，避免预览时建表、迁移或清理租约。
    ids, tracked = set(), set()
    if config.APPLICATION_DB.is_file():
        uri = config.APPLICATION_DB.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            ids.update(row[0] for row in db.execute("SELECT job_id FROM job_sources"))
    if config.TRACKER_CSV.is_file():
        with config.TRACKER_CSV.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                url = (row.get("source") or "").strip()
                if url.startswith("https://") and row.get("status") not in {"drafted", "cancelled", "discovered"}:
                    tracked.add(url)
    return ids, tracked


def boss_index(results, opts):
    """仅检查外部搜索引擎返回的标题和链接，不向 BOSS 发送请求。"""
    if not isinstance(results, list) or len(results) > 100:
        raise ValueError("搜索索引须为最多 100 条的数组")
    links = {}
    for record in results:
        if not isinstance(record, dict):
            continue
        url = str(record.get("url") or "")
        match = re.fullmatch(
            r"https://(?:(?:www|m)\.)?zhipin\.com/(job_detail/[\w-]+\.html|zhaopin/[\w~-]+/?)"
            r"(?:[?#].*)?", url, re.ASCII)
        title = job_catalog.clean_text(record.get("title"))[:140]
        if match and title:
            path = match[1].rstrip("/")
            kind = "detail" if path.startswith("job_detail/") else "group"
            links.setdefault(path, {"kind": kind, "title": title, "url": url.split("?")[0].split("#")[0]})
    relevant = [link for link in links.values() if any(
        k.casefold() in link["title"].casefold() for k in opts["keywords"])
        and re.search(r"实习|intern", link["title"], re.I)]
    return {"checked_at": job_catalog.now(), "received": len(results),
            "groups": sum(link["kind"] == "group" for link in links.values()),
            "details": sum(link["kind"] == "detail" for link in links.values()),
            "links": relevant}


def closed_by_source(row):
    """只采信明确的关闭状态或整行下线提示。访问失败、没有 JD 都不能证明停招。"""
    if row.get("source_state") == "closed_by_source" or row.get("isOpen") is False:
        return True
    message = str(row.get("description") or "").strip()
    return bool(re.fullmatch(
        r"(?:(?:该|此|本)?(?:职位|岗位|招聘)(?:已下线|已关闭|已停招|已结束|已停止招聘)|"
        r"(?:this )?(?:job|position) is (?:closed|no longer available))[。.!！]?", message, re.I))


def classify(source, row, keyword, city):
    title = job_catalog.clean_text(row.get("title"))
    location = job_catalog.clean_text(row.get("location"))
    company = job_catalog.clean_text(row.get("company"))
    url = job_catalog.clean_text(row.get("url"))
    if not title or not company or not row.get("id") or not url.startswith("https://") or not urlsplit(url).hostname:
        return None
    board = campus.BOARDS.get(row.get("company_id")) if source == "company" else None
    verified = bool(board and row.get("internship") is True)
    if board and (not verified or urlsplit(url).netloc != urlsplit(board["url"]).netloc):
        return None
    mixed = re.search(r"全职\s*[/／或兼]\s*实习|实习\s*[/／或兼]\s*全职", title)
    checked_title = title.replace(mixed.group(), "实习") if mixed else title
    if re.search(r"社招|非实习|资深|高级|总监|经理级|专家|全职(?!实习)|\b(?:senior|principal|director|staff engineer|non[- ]?intern(?:ship)?)\b", checked_title, re.I):
        return None
    internship = verified or source == "shixiseng" or bool(re.search(r"实习|(?<![a-z])intern(?:ship)?(?![a-z])", title, re.I))
    if not campus.matches(title, location, keyword, city, internship=internship):
        return None
    if mixed:
        internship = False  # 兼招岗位进入待核实区
    item = job_catalog.prepare_item({
        "provider": source, "tenant": row.get("company_id") or "", "source_job_id": str(row["id"]),
        "title": title, "company": company, "location": location, "url": url,
    })
    return {**item, "internship": internship, "fit": "unknown", "date": row.get("date"),
            "match_reason": campus.title_match(title, keyword, internship),
            "closed": closed_by_source(row),
            **{k: row[k] for k in ("industry", "degree", "daysPerWeek", "months") if row.get(k) is not None},
            "salary": row.get("salary"), "jd": row.get("description") or "", "deadline": row.get("deadline")}


def enrich(item, read):
    extra = [item["url"], "--companies", item["tenant"]] if item["provider"] == "company" else []
    detail = read(item["provider"], "detail", item["source_job_id"], *extra)
    if str(detail.get("id")) != item["source_job_id"]:
        raise ValueError("岗位详情 ID 不一致")
    item["closed"] = closed_by_source(detail)
    item["jd"] = "\n".join(filter(None, (detail.get("introduction"), detail.get("description"))))
    for key in ("salary", "degree", "daysPerWeek", "months", "deadline", "industry"):
        if detail.get(key) is not None:
            item[key] = detail[key]


def expired(item):
    deadline = job_catalog.parse_deadline(item.get("deadline"))
    try:
        return bool(deadline and date.fromisoformat(deadline) < date.fromisoformat(job_catalog.today()))
    except ValueError:
        return False


def preference_check(item, opts):
    """返回排除原因。只按明确的冲突排除，信息不足的岗位保留并提示核对。"""
    def matches(key, text):
        return any(word.casefold() in str(text or "").casefold() for word in opts.get(key, []))

    if matches("exclude_companies", item["company"]):
        return "排除公司"
    if matches("exclude_keywords", item["title"]):
        return "标题排除词"
    notes, highlights = [], []
    if item.get("inferred_fields"):
        notes.append("从 JD 提取" + "、".join(item["inferred_fields"]) + "，请核对原文")
    deadline = job_catalog.parse_deadline(item.get("deadline"))
    if deadline:
        try:
            days = (date.fromisoformat(deadline) - date.fromisoformat(job_catalog.today())).days
            if 0 <= days <= 3:
                notes.append("今天截止" if not days else f"{days} 天后截止")
        except ValueError:
            notes.append("截止日期待核实")
    if minimum := opts.get("min_daily_salary"):
        salary = re.fullmatch(r"(\d{1,6})(?:[-~至–](\d{1,6}))?元?/(?:天|日)", re.sub(r"\s+", "", str(item.get("salary"))))
        if not salary:
            notes.append("日薪待确认")
        else:
            low, high = sorted(int(v) for v in (salary[1], salary[2] or salary[1]))
            if high < minimum:
                return "日薪不足"
            if low < minimum:
                notes.append("部分日薪报价低于预期")
    for field, pref, label in (("daysPerWeek", "days_per_week", "每周出勤"), ("months", "months", "实习时长")):
        if maximum := opts.get(pref):
            value = item.get(field)
            if type(value) is not int or value <= 0:
                notes.append(label + "待确认")
            elif value > maximum:
                return label + "超出可用时间"
    if start := opts.get("available_from"):
        # 招聘截止时间与到岗日期不同，不从模糊的「尽快到岗」推断具体日期。
        latest_start = re.search(
            r"最晚(?:于|在)?\s*(\d{4})[年./-](\d{1,2})[月./-](\d{1,2})日?(?:之?前)?\s*(?:到岗|入职)",
            str(item["jd"]))
        try:
            if latest_start and date(*map(int, latest_start.groups())).isoformat() < start:
                return "到岗过晚"
        except ValueError:
            latest_start = None
        if not latest_start:
            notes.append("到岗时间待确认")
    if matches("preferred_companies", item["company"]):
        highlights.append("偏好公司")
    if matches("preferred_industries", item.get("industry")):
        highlights.append("偏好行业")
    item.update(checks=notes, highlights=highlights)
    return None


def complete_saved(candidates, known):
    """只读补齐本轮命中的已入库岗位，避免重复请求或用缓存覆盖新信息。"""
    ids = known.intersection(candidates)
    if not ids:
        return
    with closing(sqlite3.connect(config.APPLICATION_DB.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone():
            return
        db.row_factory = sqlite3.Row
        for key in ids:
            row = db.execute(
                """SELECT jd_text AS jd, salary_raw AS salary, days_per_week AS daysPerWeek, degree, months,
                   COALESCE(NULLIF(deadline_date, ''), deadline_raw) AS deadline, source_state
                   FROM jobs JOIN job_sources USING(job_id) WHERE job_id=?""", (key,)).fetchone()
            if row:
                item = candidates[key]
                for name in ("jd", "salary", "daysPerWeek", "degree", "months", "deadline"):
                    if item.get(name) in (None, "") and row[name]:
                        item[name] = row[name]
                if row["source_state"] in {"closed_by_source", "expired"}:
                    item["closed"] = True


def order_matches(items):
    for item in items:
        item["priority_company"] = employers.priority(item)
    # 稳定分组，同组沿用来源顺序，保留每个符合条件的岗位。
    items.sort(key=lambda j: (not j["internship"], not j["priority_company"]))


def scan(opts, history, *, read=None, progress=print, pause=None):
    read = read or fetch
    pause = pause or time.sleep
    known, tracked = existing()
    candidates, runs = {}, []
    cached = history.get("cache", {}).copy()
    seen = set(history.get("seen", []))
    sources = [(s, c) for s in opts["sources"] for c in (opts["companies"] if s == "company" else [""])]
    pending = deque()
    budget = opts["detail_limit"]
    for source, company in sources:
        label = COMPANY_NAMES.get(company, company) or PORTALS[source]
        run = {"name": label, "status": "ok", "received": 0, "details": 0, "notes": [],
               "output_truncated": False}
        board = campus.BOARDS.get(company, {})
        if board:
            run["url"] = board["url"]
        runs.append(run)
        batches = {}
        stopped = False
        try:
            for keyword in opts["keywords"]:
                for city in opts["cities"]:
                    progress(f"搜索 {label} · {city} · {keyword}")
                    args = ["search", "-q", keyword, "-l", city, "--limit", str(opts["limit"])]
                    if company:
                        args.extend(["--companies", company, "--max-pages", "3"])
                    # 国内官网按关键词取列表，外企按城市取实习列表，同一轮复用相同请求。
                    batch_key = city if board.get("mode") in {"workday", "amazon", "ey_page", "research"} else keyword
                    if company in {"bilibili", "huawei"}:
                        batch_key = "intern"
                    if company == "baidu":
                        batch_key = re.sub(r"实习生?$", "", keyword).strip() or "实习"
                    fresh = not board or batch_key not in batches
                    if fresh and stopped:
                        continue
                    if fresh:
                        pause(0.7)
                        out = read(source, *args)
                        if board:
                            batches[batch_key] = out
                    else:
                        out = batches[batch_key]
                    meta = out.get("meta") or {}
                    if not isinstance(out.get("results"), list):
                        raise ValueError("缺少列表")
                    if meta.get("errors"):
                        raise ValueError("来源失败")
                    run["output_truncated"] = bool(run.get("output_truncated") or meta.get("output_truncated"))
                    if run["output_truncated"] or meta.get("warnings") or meta.get("complete") is False:
                        run["status"] = "partial"
                        run["notes"].extend(meta.get("warnings") or ["只覆盖部分列表"])
                    if fresh:
                        run["received"] += meta.get("fetched", len(out["results"]))
                    for row in out["results"]:
                        if board and row.get("company_id") != company:
                            raise RuntimeError("官网公司编号与搜索来源不符")
                        item = classify(source, row, keyword, city)
                        if not item:
                            continue
                        key = item["job_id"]
                        if key not in candidates:
                            item["city_rank"] = opts["cities"].index(city)
                            item["tracked"] = item["url"] in tracked
                            item["known"] = key in known or item["tracked"]
                            item["first"] = not item["known"] and key not in seen
                            candidates[key] = item
                        else:
                            if item["match_reason"].startswith("标题"):
                                candidates[key]["match_reason"] = item["match_reason"]
                            candidates[key]["city_rank"] = min(candidates[key]["city_rank"], opts["cities"].index(city))
                            if item["closed"]:
                                candidates[key]["closed"] = True
                    if meta.get("stopped"):
                        # 停止网络请求，但仍用已取回的列表匹配本轮其余关键词与城市。
                        stopped = True
            if stopped:
                raise RuntimeError("已保留读取成功的岗位，停止该来源")
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired, TypeError, AttributeError) as exc:
            run["status"] = "partial" if run["received"] else "error"
            run["notes"].append(str(exc) if isinstance(exc, RuntimeError) else f"读取中止（{type(exc).__name__}）")
            continue

        if company and company not in {"tencent_campus", "xiaomi", "bytedance"} and board.get("mode") not in {
            "workday", "hotjob", "moka_page", "research", "huawei_page"
        }:
            continue
        queue = []
        for key, item in candidates.items():
            if item["provider"] != source or (company and item["tenant"] != company):
                continue
            if item["closed"] or expired(item):
                cached.pop(key, None)
                continue
            if not item["internship"] or item["jd"]:
                continue
            prev = cached.get(key)
            if prev:
                try:
                    age = (date.today() - date.fromisoformat(prev.get("checked_on", ""))).days
                except (TypeError, ValueError):
                    age = -1
                if not 0 <= age < (7 if item["date"] else 1):
                    cached.pop(key, None)
                    prev = None
            if prev and prev.get("date") == item["date"] and expired(prev) and not item.get("deadline"):
                item["deadline"] = prev["deadline"]
            elif prev and prev.get("date") == item["date"] and not expired(prev):
                # 只补空字段，避免用旧缓存覆盖官网刚更新的截止日期和薪资。
                for field, value in prev.items():
                    if field != "checked_on" and item.get(field) in (None, ""):
                        item[field] = value
            elif not item["known"] and not preference_check(item, opts):
                cached.pop(key, None)
                queue.append(item)
        if queue:
            queue.sort(key=lambda item: (not item["first"], item["city_rank"], item["match_reason"].startswith("同义词")))
            pending.append((run, deque(queue)))

    # 按来源轮流补一次详情，失败的来源本轮不再发请求。缓存命中不消耗预算。
    while pending and budget:
        run, queue = pending.popleft()
        item = queue.popleft()
        budget -= 1
        run["details"] += 1
        progress(f"补查 {run['name']} · {item['title']}")
        try:
            pause(1)
            enrich(item, read)
            if expired(item):
                cached[item["job_id"]] = {"date": item["date"], "deadline": item["deadline"]}
            elif item["jd"] and not item["closed"]:
                cached[item["job_id"]] = {k: item[k] for k in (
                    "date", "jd", "salary", "deadline", "degree", "daysPerWeek", "months", "industry") if k in item}
            if item["job_id"] in cached:
                cached[item["job_id"]]["checked_on"] = date.today().isoformat()
            if queue:
                pending.append((run, queue))
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired, TypeError, AttributeError) as exc:
            run["status"] = "partial"
            run["notes"].append(str(exc) if isinstance(exc, RuntimeError) else f"详情中止（{type(exc).__name__}）")

    complete_saved(candidates, known)
    for item in candidates.values():
        jd_fields.supplement(item, item["jd"])
    for run, (source, company) in zip(runs, sources):
        run["notes"] = list(dict.fromkeys(run["notes"]))
        current = [j for j in candidates.values() if j["provider"] == source and
                   (not company or j["tenant"] == company) and not expired(j) and not j["closed"]]
        run["candidates"] = len(current)
        run["with_jd"] = sum(bool(j["jd"]) for j in current)

    active, filtered, expired_count = [], {}, 0
    for item in candidates.values():
        if item["closed"]:
            filtered["来源已关闭"] = filtered.get("来源已关闭", 0) + 1
        elif expired(item):
            expired_count += 1
        elif reason := preference_check(item, opts):
            filtered[reason] = filtered.get(reason, 0) + 1
        else:
            active.append(item)
    order_matches(active)
    report = {
        "time": job_catalog.now(), "keywords": opts["keywords"], "cities": opts["cities"],
        "runs": runs, "known": sum(j["known"] for j in active), "expired": expired_count, "filtered": filtered,
        "jobs": active, "new": sum(j["first"] and j["internship"] for j in active),
    }
    unavailable = [item["url"] for item in candidates.values() if item["closed"] or expired(item)]
    return report, {"seen": sorted(seen.union(j["job_id"] for j in active if j["internship"])),
                    "cache": cached, "unavailable": unavailable}


def write_summary(report, path):
    # 使用纯文本展示外部文案，避免把岗位描述当作 HTML 或 Markdown 执行。
    lines = [f"实习发现    {report['time']}", " / ".join(report["cities"] + report["keywords"]),
             f"首次发现实习候选 {report['new']} 个，已入库或已追踪 {report['known']} 个，"
             f"已过期 {report['expired']} 个。大厂与外企优先，搜索不会自动入库或投递。", ""]
    if report.get("filtered"):
        lines.append("偏好排除  " + " · ".join(f"{k} {v} 条" for k, v in report["filtered"].items()))
    for r in report["runs"]:
        status = {"ok": "已检查", "partial": "覆盖不完整", "error": "失败"}[r["status"]]
        counts = f"初筛 {r['candidates']} 条，有 JD {r['with_jd']} 条" if "candidates" in r else ""
        lines.append(f"{COMPANY_NAMES.get(r['name'], r['name'])}   {status}   读取 {r['received']} 条   {counts}   {' '.join(r['notes'])}".rstrip())
    for job in report["jobs"]:
        state = ("首次发现" if job["first"] else "曾预览") if job["internship"] else "性质待核验"
        if job.get("known"):
            state = "已追踪" if job.get("tracked") else "已入库"
        lines.extend(["", "─" * 38, f"【{state}】{job['company']} · {job['title']} · {job['location']}",
                      "   ".join(str(job[k]) + unit for k, unit in (
                          ("salary", ""), ("degree", ""), ("daysPerWeek", " 天/周"), ("months", " 个月"),
                          ("deadline", " 截止")) if job.get(k)),
                      *[" · ".join(tags) for tags in (job.get("highlights"), job.get("checks")) if tags],
                      *([job["match_reason"]] if job.get("match_reason") else []),
                      job["url"], job["jd"] or "暂未取得岗位描述"])
    if web := report.get("web"):
        lines.extend(["", f"公开搜索 · 待核验 {len(web['links'])} 条，合并或排除重复 {web['duplicates']} 条。"
                      "未打开目标页面，不计入新增岗位。"])
        for run in web["runs"]:
            status = {"ok": f"读取 {run['received']} 条", "error": "失败", "skipped": "未查询"}[run["status"]]
            lines.append(f"{run['name']} · {status} · 初筛 {run['matched']} 条  {run['note']}".rstrip())
        for lead in web["links"]:
            label = "缓存" if lead["cached"] else "本轮"
            lines.extend([f"【{label}】{lead['company']} · {lead['title']} · {lead['city']} · {lead['checked_at']}",
                          lead["url"]])
    if boss := report.get("boss"):
        lines.extend(["", f"BOSS 索引 {boss['checked_at']}   单岗 {boss['details']}，聚合页 {boss['groups']}。"
                      "仅列出相关标题，未核验。"])
        lines.extend(f"{item['title']}  {item['url']}" for item in boss["links"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")


def save_campus_index(records):
    links = campus.indexed_links(records)
    if not links:
        raise ValueError("没有可识别的实习链接，已保留旧索引")
    ROOT.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=ROOT, encoding="utf-8", mode="w", delete=False) as tmp:
        json.dump({"time": job_catalog.now(), "links": links}, tmp, ensure_ascii=False, indent=2)
    Path(tmp.name).replace(ROOT / "campus-index.json")
    return len(links)


def campus_index(report=None):
    path = ROOT / "campus-index.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        opts = settings()
        links = campus.indexed_links(data["links"])
        selected = [r for r in links if any(
            campus.matches(r["title"], r["city"], keyword, city, internship=True, international=True)
            for city in opts["cities"] for keyword in opts["keywords"])
            and not any(w.casefold() in r["company"].casefold() for w in opts["exclude_companies"])
            and not any(w.casefold() in r["title"].casefold() for w in opts["exclude_keywords"])]
        if report:
            shown = {web_index.identity(r) for r in report["jobs"] + (report.get("web") or {}).get("links", [])}
            selected = [r for r in selected if web_index.identity(r) not in shown]
        return {"time": data["time"], "count": len(links), "links": selected}
    except (KeyError, TypeError, ValueError, OSError):
        return None


def latest():
    path = ROOT / "latest.json"
    if not path.is_file():
        return None
    report = json.loads(path.read_text(encoding="utf-8"))
    order_matches(report.get("jobs", []))
    return report


def save(report, history):
    ROOT.mkdir(parents=True, exist_ok=True)
    for name, payload in (("latest", report), ("history", history)):
        with NamedTemporaryFile(dir=ROOT, encoding="utf-8", mode="w", delete=False) as tmp:
            json.dump(payload, tmp, ensure_ascii=False, indent=2)
        Path(tmp.name).replace(ROOT / f"{name}.json")
    with NamedTemporaryFile(dir=ROOT, delete=False) as tmp:
        text_path = Path(tmp.name)
    try:
        write_summary(report, text_path)
        text_path.replace(ROOT / "latest.txt")
    finally:
        text_path.unlink(missing_ok=True)


def merge_search(report, history, opts, previous, progress):
    """保留直读 JD。搜索结果只作为独立线索，不进入岗位历史、评分或投递队列。"""
    if not opts.get("web_sources"):
        return
    runs, links, history["web_cache"] = web_index.refresh(opts, previous.get("web_cache", {}), progress)
    seen = {web_index.identity(job) for job in report["jobs"]}
    seen.update(web_index.identity({"url": url}) for url in history.get("unavailable", []))
    if links and config.APPLICATION_DB.is_file():
        uri = config.APPLICATION_DB.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            for (url,) in db.execute("SELECT url FROM job_sources WHERE url LIKE 'https://%'"):
                try:
                    seen.add(web_index.identity({"url": url}))
                except (ValueError, IndexError):
                    continue
    unique = []
    for link in sorted(links, key=lambda r: r["cached"]):
        key = web_index.identity(link)
        if key not in seen:
            unique.append(link)
            seen.add(key)
    report["web"] = {"runs": runs, "links": unique, "duplicates": len(links) - len(unique)}
    if boss := report.get("boss"):
        report["boss"] = {**boss, "links": [r for r in boss["links"] if web_index.identity(r) not in seen]}


def run(params, progress, *, index=None):
    scheduled = params.get("scheduled") is True
    if scheduled:
        at = settings().get("daily_at")
        if not at or datetime.now().strftime("%H:%M") < at:
            return {"skipped": "未开启或未到计划时间"}
    with discovery_runtime.claim(ROOT) as acquired:
        if not acquired:
            if scheduled:
                return {"skipped": "已有搜索正在进行"}
            raise RuntimeError("已有搜索正在进行，请等待简报更新")
        opts = settings()
        if scheduled:
            # 在锁内再次校验，后台任务可能在看板排队时已经完成。
            state = discovery_runtime.read(ROOT)
            if state.get("status") == "running":
                state["status"] = "interrupted"
            schedule_info = schedule_status(opts["daily_at"], datetime.now(), latest(), state)
            if not schedule_info or not schedule_info["due"]:
                return {"skipped": "无需重复执行"}
        record = {"started_at": job_catalog.now(), "status": "running", "scheduled": scheduled}
        discovery_runtime.record(ROOT, record)
        try:
            result = _run_search(opts, progress, index)
        except Exception as exc:
            discovery_runtime.record(ROOT, {**record, "status": "failed", "finished_at": job_catalog.now(),
                                             "error_type": type(exc).__name__})
            raise
        discovery_runtime.record(ROOT, {**record, "status": "partial" if result["partial"] else "succeeded",
                                        "finished_at": job_catalog.now(), "new": result["new"]})
        return result


def _run_search(opts, progress, index):
    old = latest() or {}
    path = ROOT / "history.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if (not isinstance(data, dict) or not isinstance(data.get("cache", {}), dict)
                or not isinstance(data.get("seen", []), list)):
            raise ValueError
    except ValueError as exc:
        raise ValueError("搜索历史损坏，请先核对 history.json，已保留原文件并暂停联网") from exc
    report, history = scan(opts, data, progress=progress)
    same_search = all(old.get(k) == report[k] for k in ("cities", "keywords"))
    report["boss"] = index if index is not None else (old.get("boss") if same_search else None)
    merge_search(report, history, opts, data, progress)
    web = report.get("web", {})
    stats = {"new": report["new"], "known": report["known"], "runs": report["runs"],
             "web_leads": len(web.get("links", [])),
             "partial": any(r["status"] != "ok" for r in report["runs"] + web.get("runs", []))}
    if all(r["status"] == "error" for r in report["runs"]) and not any(
            not link.get("cached") for link in web.get("links", [])):
        from .local_files import atomic_json
        atomic_json(ROOT / "last-failure.json", {"time": report["time"], "runs": report["runs"]})
        raise RuntimeError("来源均失败，已保留上次简报。请检查来源状态。")
    save(report, history)
    return stats


def schedule_status(target, current, report, task):
    """调度和界面共用判定。重启时只补未开始的搜索，访问失败或中断不自动重试。"""
    if not target:
        return None
    today = current.date()
    day = today.isoformat()
    stamp = task.get("finished_at") or task.get("started_at") or task.get("created_at") or ""
    status = task.get("status")
    active = status in {"running", "queued"}
    attempted = stamp.startswith(day) and (status != "interrupted" or bool(task.get("started_at")))
    report_time = (report or {}).get("time", "")
    reported = report_time.startswith(day)
    # 计划之前完成的普通手动试搜不占计划。失败、部分覆盖或中断仍禁止当日自动重试。
    if (status == "succeeded" and task.get("scheduled", (task.get("params") or {}).get("scheduled")) is False
            and stamp[:16] < f"{day} {target}"):
        attempted = False
        if report_time[:16] < f"{day} {target}":
            reported = False
    done = reported or attempted
    due = not (active or done) and current.strftime("%H:%M") >= target
    message = "等待今天的计划" if not due else "已到计划时间，等待补跑"
    if active:
        message = "正在搜索" if status == "running" else "已排队"
    elif done:
        message = "今天已有简报"
        if attempted and stamp >= (report or {}).get("time", ""):
            message = {"failed": "本次搜索失败，今天不会自动重试",
                       "interrupted": "搜索中断，请检查后手动重试",
                       "partial": "本次搜索覆盖不完整，请查看来源"}.get(status, message)
        elif reported and any(r.get("status") != "ok" for r in report.get("runs", [])):
            message = "今天已有简报，部分来源覆盖不完整"
    next_day = today + timedelta(days=int(done or active))
    return {"message": message, "due": due, "next": f"{next_day} {target}"}


def schedule(at, submit, now=datetime.now, sleep=time.sleep, last_task=dict):
    """服务运行期间检查，入队失败五分钟后重试，网站失败不会自动重试。"""
    last_day = ""
    retry = None
    while True:
        current = now()
        day = current.strftime("%Y-%m-%d")
        target = at() if callable(at) else at
        if target and day != last_day and current.strftime("%H:%M") >= target and (not retry or current >= retry):
            try:
                if schedule_status(target, current, latest(), discovery_runtime.recent(ROOT, last_task()))["due"]:
                    submit("discover_preview", {"scheduled": True})
                    last_day = day
            except (OSError, ValueError, RuntimeError) as exc:
                retry = current + timedelta(minutes=5)
                print(f"定时发现未能入队（{type(exc).__name__}），5 分钟后再检查")
        sleep(60)


def public_preview(keys, *, opts=None):
    """独立预览公开索引，不改变每日简报、缓存或定时状态。"""
    opts = settings() if opts is None else opts
    if not keys or set(keys) - web_index.SITES.keys():
        raise ValueError("请指定有效的公开搜索来源")
    with discovery_runtime.claim(ROOT) as acquired:
        if not acquired:
            raise RuntimeError("已有搜索正在进行，请稍后再试")
        report = {"jobs": []}
        previous = latest() or {}
        if (previous.get("cities"), previous.get("keywords")) == (opts["cities"], opts["keywords"]):
            report["jobs"] = previous.get("jobs", [])
        merge_search(report, {}, dict(opts, web_sources=list(dict.fromkeys(keys))), {}, lambda _: None)
        return report["web"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--due", action="store_true", help="仅到达已启用的每日搜索时间且当天未执行时生成预览")
    parser.add_argument("--status", action="store_true", help="只查看定时配置和最近一次运行结果，不联网")
    parser.add_argument("--boss-index", help="搜索引擎标题与 URL 数组的 JSON 文件，- 表示标准输入")
    parser.add_argument("--boss-queries", action="store_true", help="仅输出供搜索引擎使用的查询，不发请求")
    parser.add_argument("--campus-index", help="仅更新受限官网公开线索，UTF-8 JSON 数组文件或 -，不发请求")
    parser.add_argument("--campus-queries", action="store_true", help="按关键词和城市生成官网公开搜索词，不联网")
    parser.add_argument("--web-only", nargs="+", choices=list(web_index.SITES),
                        help="只查指定公开索引，例如 --web-only boss xiaomi。只输出 JSON，不覆盖简报")
    args = parser.parse_args()
    if args.web_only:
        if sum(bool(v) for v in vars(args).values()) != 1:
            parser.error("--web-only 应单独使用")
        result = public_preview(args.web_only)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if any(run["status"] != "ok" for run in result["runs"]):
            raise SystemExit(2)
        return
    if args.due or args.status:
        if sum(bool(v) for v in vars(args).values()) != 1:
            parser.error("--due 或 --status 应单独使用")
        if args.status:
            at = settings().get("daily_at")
            state = discovery_runtime.recent(ROOT)
            result = {"daily_at": at, "last": state, "schedule": schedule_status(at, datetime.now(), latest(), state)}
        else:
            result = run({"scheduled": True}, lambda _: None)
        if sys.stdout is not None:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.campus_queries:
        opts = settings()
        print(json.dumps(list(campus.index_queries(opts["keywords"], opts["cities"])), ensure_ascii=False, indent=2))
        return
    if args.campus_index:
        raw = sys.stdin.read() if args.campus_index == "-" else Path(args.campus_index).read_text(encoding="utf-8-sig")
        print(f"已更新 {save_campus_index(json.loads(raw))} 条官网索引，未访问网站或写入正式库")
        return
    if args.boss_queries:
        opts = settings()
        print(json.dumps([f'site:zhipin.com "{city}" "{keyword}" "实习"'
                          for city in opts["cities"] for keyword in opts["keywords"]], ensure_ascii=False))
        return
    index = None
    if args.boss_index:
        raw = sys.stdin.read() if args.boss_index == "-" else Path(args.boss_index).read_text(encoding="utf-8-sig")
        index = boss_index(json.loads(raw), settings())
    print(json.dumps(run({}, print, index=index), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
