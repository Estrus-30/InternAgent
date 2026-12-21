"""公开搜索索引。只向固定的搜索服务发送查询，不打开任何返回的链接。"""
from __future__ import annotations

import json
import re
import time
from http.client import HTTPException
from datetime import datetime, timedelta
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from . import campus, job_catalog
from .public_campus import NoRedirect

SITES = {
    "baidu": "talent.baidu.com/jobs/detail/INTERN/",
    "xiaomi": "xiaomi.jobs.f.mioffice.cn/internship/position/",
    "bytedance": "jobs.bytedance.com/campus/position/",
    "huawei": "career.huawei.com/cn/job-details",
    "apple": "jobs.apple.com/en-us/details/",
    "pdd": "careers.pddglobalhr.com/campus/intern/detail",
    "tesla": "www.tesla.com/careers/search/job/",
    "boss": "zhipin.com/job_detail/",
}
NAMES = {k: campus.BOARDS[k]["name"] if k != "boss" else "BOSS 直聘" for k in SITES}
ENDPOINT = "https://mcp.exa.ai/mcp"
CAP = 1_000_000
ENGLISH = {"数据分析": "Data Analyst", "商业分析": "Business Analyst", "数据科学": "Data Science",
           "机器学习": "Machine Learning", "人工智能": "Artificial Intelligence",
           "产品经理": "Product Manager", "软件开发": "Software Engineer", "运营": "Operations"}


def make_query(key, opts):
    cities = [s.removesuffix("市") for s in opts["cities"]]
    roles = list(dict.fromkeys(re.sub(r"实习生?$", "", s).strip() for s in opts["keywords"]))
    kind = "实习生"
    if key in {"apple", "tesla"}:
        cities = [campus.CITIES.get(c, c) for c in cities]
        roles = [ENGLISH.get(s, s) for s in roles]
        kind = "Intern"
    def terms(values):
        parts = ['"' + x.replace('"', '') + '"' for x in values if x]
        return "(" + " OR ".join(parts) + ")" if len(parts) > 1 else "".join(parts)
    return f"site:{SITES[key]} {terms(cities)} {terms(roles)} {kind}"


def parse_response(raw):
    # Exa 支持 JSON 和 SSE。只读固定字段，不执行结果中的指令。
    packets = [x[5:].strip() for x in raw.splitlines() if x.startswith("data:")] or [raw]
    messages = [json.loads(s) for s in packets if s and s != "[DONE]"]
    answer = next((m for m in messages if isinstance(m, dict) and m.get("id") == 1), {})
    result = answer.get("result") or {}
    if answer.get("error") or result.get("isError"):
        message = str(result.get("content", "")) + str(answer.get("error", ""))
        if re.search(r"rate limit|quota|too many requests", message, re.I):
            raise RuntimeError("搜索服务限流或额度不足")
        raise RuntimeError("搜索服务返回错误，本轮停止查询")
    records = []
    for part in result.get("content") or []:
        if part.get("type") != "text":
            continue
        body = part["text"].replace("\r\n", "\n").strip()
        if re.fullmatch(r"No (?:search )?results found[.!]?", body, re.I):
            continue
        if re.search(r"^(?:rate limit|access denied|unauthorized|.*?MCP rate limit)", body, re.I):
            raise RuntimeError("搜索服务限流或拒绝访问")
        chunks = re.split(r"\n+---\n+(?=Title:)", body)
        for chunk in chunks:
            match = re.match(r"Title:[ \t]*([^\n]*)\nURL:[ \t]*(https?://\S+)(?:\n|$)", chunk)
            if not match:
                raise RuntimeError("搜索返回格式变化")
            records.append({"title": match[1].strip(), "url": match[2],
                            "snippet": chunk[match.end():][:2500]})
    if not result.get("content") or len(records) > 30:
        raise RuntimeError("搜索服务返回异常")
    return records


def search(query):
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "web_search_exa", "arguments": {"query": query, "numResults": 10,
        "objective": "仅搜索已有公开索引，优先返回标题匹配的在招实习单岗详情、职位名称及工作城市。排除聚合页和社招。"}}}
    request = Request(ENDPOINT, data=json.dumps(payload).encode(), headers={
        "User-Agent": "InternAgent/1.0", "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json"})
    try:
        with build_opener(NoRedirect).open(request, timeout=18) as response:
            data = response.read(CAP + 1)
            if response.status != 200 or len(data) > CAP:
                raise RuntimeError("搜索响应异常或过大")
    except HTTPError as exc:
        exc.close()
        raise RuntimeError(f"搜索服务 HTTP {exc.code}") from exc
    return parse_response(data.decode("utf-8"))


def extract(key, record, opts, rejected=None):
    def reject(reason):
        if rejected is not None:
            rejected[reason] = rejected.get(reason, 0) + 1
        return None

    title, url = record["title"], record["url"]
    snippet = record.get("snippet", "")
    if re.search(r"已下线|已截止|已停止招聘|职位已关闭|岗位已过期|no longer (?:accepting|available)|position (?:is )?closed", title + snippet, re.I):
        return reject("已关闭")
    employer = ""
    if key == "boss":
        # 公开索引标题常包含公司名。避免把“上海某公司”当成工作地点。
        parts = re.fullmatch(r"「(.+?)招聘」_(.{1,80}?)招聘[-_ ]*BOSS直聘", title, re.I)
        if parts:
            employer = parts[2].strip()
            if any(x.casefold() in employer.casefold() for x in opts.get("exclude_companies", [])):
                return reject("公司被排除")
            snippet = snippet.replace(title, "").replace(employer, "")
            title = parts[1].strip()
    # 只从标题和职位头部取地点，不从任职要求、公司介绍或搜索词推断。
    header = re.split(r"工作职责|岗位职责|岗位要求|职位描述|职位要求|职责要求|任职要求|Job Description|Responsibilities", snippet, 1, re.I)[0][:420]
    if key == "boss":
        header = re.split("公司基本信息|查看所有职位|公司介绍|客户公司", header, 1)[0]
    if key == "baidu":
        found = re.search(r"(?m)^\s*([^\n]{1,90}[（(]J\d+[）)])\s*$", header)
        if found:
            title = found[1]
    if key == "pdd":
        found = re.search(r"(?m)^([^\n]{1,55}实习生[^\n]{0,25})$", header)
        if found:
            title = found[1]
    if key == "xiaomi":
        title = title.split(" - 小米实习生招聘")[0].strip()
    if re.search(r"社招|非实习|全职招聘|高级|资深", title):
        return reject("社招或高级岗位")
    if any(w.casefold() in title.casefold() for w in opts["exclude_keywords"]):
        return reject("标题排除词")
    if key == "boss" and not re.search(r"实习|\bintern(ship)?\b", title, re.I):
        return reject("未明确实习")
    cities = []
    for city in opts["cities"]:
        name = city.removesuffix("市")
        if (name in title + "\n" + header or
                re.search(r"(?<![A-Za-z])" + re.escape(campus.CITIES.get(name, name)) + r"(?![A-Za-z])",
                          title + "\n" + header, re.I)):
            cities.append(city)
    if not cities:
        return reject("地点不符或未知")
    location = "、".join(cities)
    if not any(campus.matches(title, location, keyword, city, internship=True, international=True)
               for city in cities for keyword in opts["keywords"]):
        return reject("岗位方向不符")
    if key == "boss":
        m = re.fullmatch(r"https://(?:(?:www|m)\.)?zhipin\.com/job_detail/([\w-]+)\.html(?:[?#].*)?", url, re.ASCII)
        if not m:
            return reject("非单岗链接")
        return {"title": title[:120], "url": "https://www.zhipin.com/job_detail/" + m[1] + ".html",
                "city": location, "company": employer or NAMES[key]}
    links = campus.indexed_links([{"title": title, "city": location, "url": url}])
    if links and links[0]["company"] == NAMES[key]:
        return links[0]
    return reject("未核实官网链接")


def identity(link):
    """同一官网不同跟踪参数、语言版本或标题改写按来源岗位号去重。"""
    url = urlsplit(link["url"])
    if url.hostname == "jobs.apple.com" and "/details/" in url.path:
        return ("apple", url.path.split("/details/", 1)[1].split("/")[0])
    if url.hostname == "www.tesla.com":
        return ("tesla", url.path.rsplit("-", 1)[-1].split("/")[-1])
    if url.hostname in {"zhipin.com", "m.zhipin.com", "www.zhipin.com"}:
        return ("boss", url.path)
    if url.hostname == "careers.pddglobalhr.com":
        return (url.hostname, url.query.split("&")[0])
    if url.hostname == "career.huawei.com":
        return (url.hostname, url.query.split("&")[0])
    return (url.hostname, url.path)


def refresh(opts, previous, progress, *, fetch=None, sleep=time.sleep):
    """每站一次，限流或服务异常后不再请求。只复用条件一致、七日内的成功结果。"""
    fetch = fetch or search
    next_cache, runs, links = {}, [], []
    stop = ""
    started = time.monotonic()
    # 未搜过的来源优先，其次按上次成功时间轮换，避免每次只覆盖前几家。
    def signature(key):
        return [make_query(key, opts), opts["keywords"], opts["cities"], opts["exclude_keywords"], opts["exclude_companies"]]

    def last_checked(key):
        old = previous.get(key, {})
        return old.get("time", "") if old.get("signature") == signature(key) else ""

    for key in sorted(opts["web_sources"], key=last_checked):
        if any(x.casefold() in NAMES[key].casefold() for x in opts["exclude_companies"]):
            continue
        query = make_query(key, opts)
        name = NAMES[key]
        run = {"name": name, "status": "ok", "received": 0, "matched": 0, "note": ""}
        runs.append(run)
        entry = None
        if not stop and len(runs) > 4:
            stop = "本轮已查询 4 个来源，将轮换查询"
        if not stop and time.monotonic() - started > 90:
            stop = "本轮公开搜索已达时间上限"
        skipped = bool(stop)
        if not stop:
            progress("搜索公开索引 · " + name)
            if len(runs) > 1:
                sleep(1.2)
            try:
                records = fetch(query)
                run["received"] = len(records)
                matches = []
                rejected = {}
                for record in records:
                    if link := extract(key, record, opts, rejected):
                        matches.append(link)
                if rejected:
                    summary = "，".join(f"{reason} {count}" for reason, count in rejected.items())
                    run["note"] = f"初筛匹配 {len(matches)} 条，排除原因为{summary}"
                entry = {"signature": signature(key), "time": job_catalog.now(), "links": matches}
            except (RuntimeError, OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError) as exc:
                stop = str(exc)[:70] if isinstance(exc, RuntimeError) else f"搜索服务不可用或响应异常（{type(exc).__name__}）"
        if not entry:
            run.update(status="skipped" if skipped else "error", note=stop)
            old = previous.get(key, {})
            if old.get("signature") == signature(key):
                try:
                    age = datetime.now().date() - datetime.fromisoformat(old["time"]).date()
                    if timedelta(0) <= age <= timedelta(days=7):
                        entry = old
                        run.update(note=f"{stop}，使用 {old['time']} 缓存")
                except (KeyError, ValueError, TypeError):
                    pass
        if entry:
            next_cache[key] = entry
            run["matched"] = len(entry["links"])
            links.extend({**r, "checked_at": entry["time"], "cached": run["status"] != "ok"}
                         for r in entry["links"])
    return runs, links, next_cache
