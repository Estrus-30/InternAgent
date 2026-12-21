"""只解析公开职位页已有的内容，不执行网页脚本，也不带登录状态。"""
import html
import json
import re
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

MS_JOB = "https://www.microsoft.com/en-us/research/opportunity/"
MS_CITIES = {"Beijing": "243628", "Shanghai": "243738", "Suzhou": "256438", "Hong Kong": "268566"}
UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def public_html(url, call):
    call("check", "", url)  # 与其他官网共用 Bun 的白名单和 robots 检查。
    time.sleep(0.5)
    request = Request(url, headers={"User-Agent": "OfferHarvester/1.0 (personal public job search)",
                                    "Accept": "text/html"})
    try:
        with build_opener(NoRedirect).open(request, timeout=20) as response:
            if response.status != 200 or response.headers.get_content_type() != "text/html":
                raise RuntimeError("官网没有返回职位网页")
            data = response.read(4_000_001)
    except HTTPError as exc:
        exc.close()
        raise RuntimeError(f"官网 HTTP {exc.code}，已停止该来源") from exc
    if len(data) > 4_000_000:
        raise RuntimeError("官网页面超过读取上限")
    page = data.decode("utf-8")
    if re.search(r"人机验证|安全验证|请先登录|登录后查看|访问频繁|verify you are human|cf-chl|acw_sc__v2|<title>Access denied", page, re.I):
        raise RuntimeError("官网需要登录或安全验证，已停止")
    return page


def baidu_search(board, keyword, read):
    # 公开列表接受 search；pageNum 不影响首屏。翻页服务要求授权，不调用。
    term = "" if keyword in {"实习", "实习生"} else keyword.strip()
    url = board["url"] + ("&" + urlencode({"search": term}) if term else "")
    return baidu_jobs(read(url), board["name"], term)


def baidu_jobs(page, name, term=""):
    # 官网初始状态也有一份无关的社招详情，只取实习列表。绝不 eval 内嵌代码。
    state = re.search(r"window\.__INITIAL_DATA__\s*=\s*(\{.*?\});\s*window\.prefix", page, re.S)
    if not state:
        raise RuntimeError("百度未返回公开职位列表")
    raw = re.sub(r'"(?:[^"\\]|\\.)*"|:undefined(?=[,}])',
                 lambda m: ":null" if m[0] == ":undefined" else m[0], state[1])
    listing = json.loads(raw).get("listData", {})
    if (listing.get("keyWord") or "") != term:
        raise RuntimeError("百度未使用指定关键词，无法确认搜索结果")
    rows, total = listing.get("listDetailData"), listing.get("total")
    if (listing.get("recruitType") != "INTERN" or listing.get("pageNum") != 1 or
            not isinstance(rows, list) or not isinstance(total, int) or total < len(rows) or (total and not rows)):
        raise RuntimeError("百度实习列表格式变化")
    jobs = []
    for row in rows:
        key = row.get("postId", "")
        if not UUID.fullmatch(key) or "实习" not in row.get("projectType", "") or not row.get("name") or not row.get("workPlace"):
            continue
        jobs.append(dict(id=key, title=row["name"], location=row["workPlace"], company_id="baidu",
                         company=name, internship=True, date=row.get("updateDate") or row.get("publishDate"),
                         url="https://talent.baidu.com/jobs/detail/INTERN/" + key,
                         description="\n".join(filter(None, (row.get("workContent"), row.get("serviceCondition"))))))
    notes = [f"「{term or '实习'}」仅检查公开首页 {len(rows)} / {total} 条，后续分页需要授权"] if len(rows) < total else []
    if len(jobs) != len(rows):
        notes.append("跳过无法确认实习项目或字段不全的职位")
    return {"results": jobs, "meta": {"fetched": len(rows), "warnings": notes, "complete": not notes}}


def plain(fragment):
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", fragment)).split())


def research_list(page, city, name, start):
    for facet in ("234821", MS_CITIES[city]):
        if not re.search(r'<input\b[^>]*id="tax-' + facet + r'"[^>]*\bchecked\b', page):
            raise RuntimeError("微软研究院未确认城市或实习筛选条件")
    count = re.search(r"Showing\s+(\d+)\s*-\s*(\d+)\s+of\s+(\d+)\s+results?", page)
    cards = re.findall(r'<article\b[^>]*card--job-opportunity[^>]*>(.*?)</article>', page, re.S)
    # 末页仍显示整页区间，例如 Showing 11 - 20 of 13 results，实际只有 3 条。
    if (not count or int(count[1]) != start or not cards
            or min(int(count[2]), int(count[3])) != start + len(cards) - 1):
        raise RuntimeError("微软研究院未返回可核实的职位列表")
    jobs = []
    for card in cards:
        link = re.search(r'<a href="' + re.escape(MS_JOB) + r'([a-z0-9-]+)/"[^>]*>(.*?)</a>', card, re.S)
        loc = re.search(r'class="card__locations"[^>]*>(.*?)</div>', card, re.S)
        date = re.search(r'<time\b[^>]*datetime="(\d{4}-\d{2}-\d{2})"', card)
        if not link or not loc:
            continue
        title = plain(link[2])
        location = plain(loc[1]).partition(":")[2].strip()
        if city not in location or not re.search(r"\bintern(?:ship)?\b|实习", title, re.I):
            continue
        jobs.append(dict(id=link[1], title=title, location=location, date=date[1] if date else None,
                         company=name, company_id="microsoft", internship=True, url=MS_JOB + link[1] + "/"))
    return jobs, len(cards), int(count[3])


def research_jobs(board, city, read):
    notes = ["仅覆盖微软研究院，较早发布的岗位需核验有效性"]
    if city not in MS_CITIES:
        return {"results": [], "meta": {"complete": False, "warnings": ["研究院未配置该城市筛选项"]}}
    jobs, fetched, stopped = {}, 0, False
    for number in (1, 2):
        params = {"pg": number} if number > 1 else {}
        params.update({"facet[tax][msr-job-opportunity-type][0]": "234821",
                       "facet[tax][msr-city][0]": MS_CITIES[city], "sort_by": "most-recent"})
        try:
            page = read(board["url"] + "?" + urlencode(params))
            rows, size, total = research_list(page, city, board["name"], fetched + 1)
        except (RuntimeError, OSError, ValueError) as exc:
            if not fetched:
                raise
            stopped = True
            notes.append(str(exc)[:140] if isinstance(exc, RuntimeError) else "读取下一页失败")
            break
        fetched += size
        jobs.update((j["id"], j) for j in rows)
        if fetched >= total:
            break
    if fetched < total or len(jobs) != fetched:
        notes.append(f"核实 {len(jobs)} / {total} 条，已排除重复或无法核验的岗位")
    return {"results": list(jobs.values()), "meta": {"fetched": fetched, "complete": False,
            "warnings": notes, "stopped": stopped}}


def research_detail(key, url, read):
    if not re.fullmatch(r"[a-z0-9-]+", key) or url != MS_JOB + key + "/":
        raise RuntimeError("微软研究院详情地址与岗位不符")
    page = read(url)
    if f'<link rel="canonical" href="{url}"' not in page:
        raise RuntimeError("微软研究院详情链接不符")
    main = page.partition("<main ")[2].partition("</main>")[0]
    blocks = re.findall(r'<(?:p|ul) class="wp-block-(?:paragraph|list)"[^>]*>(.*?)</(?:p|ul)>', main, re.S)
    description = "\n".join(plain(part) for part in blocks if plain(part))
    if not re.search(r"\bintern(?:ship)?\b|实习", description, re.I) or len(description) < 100:
        raise RuntimeError("未确认微软研究院实习详情")
    return {"id": key, "description": description}
