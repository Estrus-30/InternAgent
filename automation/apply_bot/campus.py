"""Dashboard 官网实习发现；只读公开招聘数据，不复用登录态。"""
from __future__ import annotations

import json
import re
import subprocess
from urllib.parse import urlencode, urlsplit

from . import config, public_campus

BOARDS = json.loads((config.AUTOMATION_DIR / "campus_sources.json").read_text(encoding="utf-8"))
CITIES = {"上海": "Shanghai", "北京": "Beijing", "深圳": "Shenzhen", "广州": "Guangzhou",
          "杭州": "Hangzhou", "成都": "Chengdu", "南京": "Nanjing", "武汉": "Wuhan",
          "苏州": "Suzhou", "西安": "Xi'an", "天津": "Tianjin", "重庆": "Chongqing",
          "合肥": "Hefei", "大连": "Dalian", "厦门": "Xiamen", "青岛": "Qingdao", "无锡": "Wuxi"}
TERMS = {"数据分析": ("数分", "data analyst", "data analysis", "data analytics", "data insights", "data insight", "analytics intern"),
         "商业分析": ("商业智能", "business analyst", "business analysis", "business analytics", "business intelligence", "BI"),
         "数据科学": ("data scientist", "data science"), "软件开发": ("software developer", "software development", "software engineer"),
         "软件工程": ("software engineer", "software engineering"), "产品经理": ("product manager", "product management"),
         "市场营销": ("marketing",), "机器学习": ("machine learning",), "人工智能": ("artificial intelligence", "AI"),
         "审计": ("audit",), "咨询": ("consulting", "consultant"), "税务": ("tax",),
         "供应链": ("supply chain",), "人力资源": ("human resources", "hr intern"),
         "运营": ("operations",), "财务": ("finance", "financial"), "实习": ("intern", "internship"), "实习生": ("intern", "internship")}


def contains_term(text, term):
    # 英文缩写必须独立出现，避免 AI 命中 Training、Intern 命中 Internal。
    if term.isascii():
        pattern = r"[\s_/-]+".join(map(re.escape, term.split()))
        return bool(pattern and re.search(r"(?<![a-z0-9])" + pattern + r"(?![a-z0-9])", text, re.I))
    return term.casefold() in text.casefold()


def title_match(title, keyword, internship):
    role = (re.sub(r"实习生?$", "", keyword).strip() if internship else keyword) or keyword
    if internship and role in {"实习", "实习生"}:
        return "来源或标题标明实习"
    if contains_term(title, role):
        return f"标题命中「{role}」"
    for word in TERMS.get(role, ()):
        if contains_term(title, word):
            return f"同义词「{word}」匹配「{role}」"
    return ""


def matches(title, location, keyword, city, *, international=False, internship=False):
    city = city.removesuffix("市")
    return bool(city and any(contains_term(location, v) for v in (city, CITIES.get(city, city)))
                and title_match(title, keyword, internship))


def public_entry_board(url: str) -> str:
    """允许只读检查的单岗页。Workday 必须同时匹配登记的公司域名与招聘站点。"""
    if re.fullmatch(r"https://join\.qq\.com/post_detail\.html\?postid=[0-9]+", url):
        return "tencent_campus"
    if re.fullmatch(r"https://zhaopin\.meituan\.com/web/position/detail\?jobUnionId=[0-9]+", url):
        return "meituan"
    for key, board in BOARDS.items():
        if board["mode"] != "workday" or not url.startswith(board["url"] + "/job/"):
            continue
        suffix = url[len(board["url"] + "/job/"):]
        if (re.fullmatch(r"(?:[a-zA-Z0-9_.%~-]+/)*[a-zA-Z0-9_.%~-]+_[a-zA-Z0-9-]+", suffix)
                and not re.search(r"\.\.|(?:^|/)\./|%(?![a-f0-9]{2})|%(?:2e|2f|5c|25)", suffix, re.I)):
            return key
    return ""


def request(bun, action, company, value, target):
    if company not in BOARDS or BOARDS[company]["mode"] == "link":
        raise RuntimeError("此公司仅提供官网入口")
    def call(command, param, path):
        p = subprocess.run([bun, "run", str(config.AUTOMATION_DIR / "campus_search.ts"),
                            command, company, param, path], cwd=config.WORKSPACE, timeout=100,
                           stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8")
        result = json.loads(p.stdout)
        if p.returncode or result.get("error"):
            raise RuntimeError(str(result.get("error") or "官网读取中止")[:150])
        return result

    board = BOARDS[company]
    if board["mode"] in {"public_list", "research"}:
        def read(url):
            return public_campus.public_html(url, call)
        if company == "baidu" and action == "search":
            return public_campus.baidu_search(board, value, read)
        if company == "microsoft":
            if action == "detail":
                return public_campus.research_detail(value, target, read)
            return public_campus.research_jobs(board, target, read)
        raise RuntimeError("未登记的公开职位页")
    if board["mode"] not in {"page", "moka_page", "bili_page", "ey_page", "huawei_page"}:
        return call(action, value, target)
    entry = board["url"]
    if board["mode"] == "moka_page":
        if action == "detail":
            if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", value) or target != entry + "#/job/" + value:
                raise RuntimeError("官网详情地址与岗位不符")
            url = target
        else:
            url = entry + "#/jobs"
            if value not in {"实习", "实习生"}:
                url += "?" + urlencode({"keyword": value})
    elif company == "huawei" and action == "detail":
        if not re.fullmatch(r"[0-9]+", value) or target != "https://career.huawei.com/cn/job-details?advertisementId=" + value:
            raise RuntimeError("华为详情地址与岗位不符")
        url = target
    elif board["mode"] in {"bili_page", "huawei_page"}:
        url = entry
    elif board["mode"] == "ey_page":
        url = entry + "?" + urlencode({"q": "intern", "locationsearch": target})
    elif action == "detail":
        if not value.isdecimal() or target != f"{entry}/{value}/detail":
            raise RuntimeError("官网详情地址与岗位不符")
        url = target
    elif company == "alibaba":
        url = entry
    else:
        url = entry + "?" + urlencode({"keywords": value})
    call("check", "", url)
    from playwright.sync_api import Error, sync_playwright
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=config.BROWSER_CHANNEL, headless=True)
            try:
                page = browser.new_page(locale="zh-CN")
                return read_page(page, company, url, action, value)
            finally:
                browser.close()
    except Error as exc:
        raise RuntimeError("官网页面未就绪或结构已变，已停止该来源") from exc


def read_page(page, company, url, action, value):
    board = BOARDS[company]
    page.set_default_timeout(13000)
    blocked = []
    lists = []
    details = {}
    def watch(response):
        if company == "bilibili" and urlsplit(response.url).path == "/api/campus/position/positionList":
            lists.append(response)
        host = urlsplit(response.url).hostname
        huawei_api = company == "huawei" and host == "apigw-dgg-b0.huawei.com"
        if huawei_api:
            path = urlsplit(response.url).path
            prefix = "/api/apig/channelhw/recruitmentPosition/pub/"
            if path == prefix + "getJobPage":
                lists.append(response)
            elif path in {prefix + "getRecruitmentPositionDetail", prefix + "getPositionIntentionList"}:
                details[path.removeprefix(prefix)] = response
        if (response.status in {401, 403, 405, 429} and
                (host == urlsplit(url).hostname or huawei_api) and
                response.request.resource_type in {"document", "xhr", "fetch"}):
            blocked.append(response.status)
    page.on("response", watch)

    def check():
        if blocked:
            raise RuntimeError(f"官网 HTTP {blocked[0]}，已停止")
        correct_page = page.url == url if company == "huawei" and action == "detail" else page.url.startswith(board["url"])
        if not correct_page or re.search(
                r"安全验证|人机验证|请先登录|登录后查看|访问受限|访问频繁|verify you are human",
                page.locator("body").inner_text(), re.I):
            raise RuntimeError("官网跳转、登录或验证限制，已停止")

    navigation = page.goto(url, wait_until="domcontentloaded", timeout=25000)
    if not navigation or navigation.status >= 400:
        raise RuntimeError("官网导航失败，已停止")
    page.wait_for_timeout(1100)
    check()
    if company == "huawei":
        if action == "detail":
            for _ in range(45):
                if len(details) == 2:
                    break
                page.wait_for_timeout(200)
                check()
            result = huawei_detail(value, details)
            check()
            return result
        return huawei_pages(page, lists, check)
    if board["mode"] == "moka_page":
        if action == "detail":
            desc = page.locator('[class*="job-description-"]').first.inner_text().strip()
            check()
            if not desc or page.url.split("?")[0] != url:
                raise RuntimeError("官网未显示该岗位 JD")
            return {"id": value, "description": desc}
        page.wait_for_function("""() => document.querySelector("a[href*='#/job/'] .no-adaptive-tooltip") ||
            /(?:^|\\s)0\\s*结果|未找到相关职位/.test(document.body.innerText)""")
        check()
        # 排除“最新职位”侧栏的单行链接，它们没有地点，也不属于本次检索。
        cards = page.locator("a[href*='#/job/']:has(.no-adaptive-tooltip)").evaluate_all("""nodes => nodes.map(a => ({
          url: a.href.split('?')[0],
          lines: a.innerText.split('\\n').map(x=>x.trim()).filter(Boolean),
          info: Array.from(a.querySelectorAll('.no-adaptive-tooltip'), x=>x.innerText.trim())
        }))""")
        return moka_cards(company, cards)

    if company == "bilibili":
        if not lists:
            with page.expect_response(lambda r: urlsplit(r.url).path == "/api/campus/position/positionList"):
                pass
        check()
        response = lists[-1]
        query = response.request.post_data_json
        data = response.json()
        if query.get("positionTypeList") != ["2"] or data.get("code") != 0:
            raise RuntimeError("哔哩哔哩未返回校园实习列表")
        result = data.get("data") or {}
        if not isinstance(result.get("list"), list) or not isinstance(result.get("total"), int):
            raise RuntimeError("哔哩哔哩列表格式变化")
        jobs = []
        for row in result["list"]:
            ident = str(row.get("id"))
            if ident.isdecimal() and row.get("positionName") and row.get("workLocation"):
                jobs.append(dict(id=ident, title=row["positionName"], location=row["workLocation"],
                                 company=board["name"], company_id=company, internship=True,
                                 url="https://jobs.bilibili.com/campus/positions/" + ident,
                                 description=row.get("positionDescription") or ""))
        return {"results": jobs, "meta": {"fetched": len(result["list"]), "complete": result["total"] == len(jobs)}}

    if company == "ey":
        page.wait_for_function("""() => document.querySelector('tr.data-row') ||
            /no jobs|no results|no open positions/i.test(document.body.innerText)""")
        check()
        rows = page.locator("tr.data-row").evaluate_all("""nodes=>nodes.map(n=>({
            title: n.querySelector('.jobTitle-link')?.textContent.trim(),
            url: n.querySelector('.jobTitle-link')?.href.split('?')[0],
            location: n.querySelector('.colLocation')?.textContent.trim()
        }))""")
        jobs = []
        for row in rows:
            match = re.fullmatch(r"https://careers\.ey\.com/ey/job/[^/]+/(\d+)/?", row.get("url") or "")
            if not match or not row.get("location") or not row.get("title"):
                raise RuntimeError("安永职位卡片结构变化")
            if re.search(r"\bintern(ship)?\b|实习", row["title"], re.I):
                jobs.append(dict(**row, id=match[1], company=board["name"], company_id=company, internship=True))
        return {"results": jobs, "meta": {"fetched": len(rows), "complete": False,
                "warnings": ["只读首批标题和城市，详情请在原岗位核验"]}}

    if action == "detail":
        page.get_by_text("职位要求", exact=True).first.wait_for()
        check()
        text = page.locator("body").inner_text()
        jd = re.search(r"职位描述\s*(.+?职位要求\s*.+?)(?:\n(?:投递职位|立即投递|申请职位|分享职位|相关推荐|推荐职位|职位推荐|关于我们|关注我们|公司介绍|👋)|$)", text, re.S)
        if not jd or urlsplit(page.url).path != urlsplit(url).path:
            raise RuntimeError("未能确认官网 JD")
        return {"id": value, "description": jd[1].strip()}

    if company == "alibaba":
        # 仅通过公开页面选择项目、输入搜索词。由网站自身加载列表，不读取请求凭据。
        def list_response(r):
            u = urlsplit(r.url)
            return u.hostname == "campus-talent.alibaba.com" and u.path == "/position/search"
        with page.expect_response(list_response):
            page.get_by_text("阿里巴巴日常实习生", exact=True).first.click()
        check()
        search = page.get_by_placeholder("搜索职位或工作地点").first
        search.fill(value)
        with page.expect_response(list_response) as pending:
            search.press("Enter")
        check()
        payload = pending.value.json()
        data = payload.get("content") or {}
        if not payload.get("success") or not isinstance(data.get("datas"), list):
            raise RuntimeError("阿里职位列表未返回有效数据")
        results = []
        for row in data["datas"]:
            if row.get("status") != "recruit" or "实习" not in str(row.get("batchName")):
                continue
            ident = str(row.get("id"))
            if ident.isdecimal():
                results.append(dict(id=ident, title=row["name"], location="/".join(row.get("workLocations") or []),
                                    company=board["name"], company_id=company, internship=True,
                                    url=board["url"] + "/" + ident,
                                    description="\n".join(filter(None, (row.get("description"), row.get("requirement"))))))
        fetched = len(data["datas"])
        if fetched and not results:
            raise RuntimeError("阿里实习批次未能核实")
        return {"results": results, "meta": {"fetched": fetched, "complete": data["totalCount"] <= fetched}}

    cards = page.locator('a[data-id] .positionItem')
    page.wait_for_function("""() => document.querySelector('a[data-id] .positionItem') ||
        /开启新的工作[（(]0[）)]|暂无相关职位|暂未找到相关职位/.test(document.body.innerText)""")
    check()
    records = cards.evaluate_all("""els => els.map(el => ({
      id: el.closest('a').dataset.id, url: el.closest('a').href.split('?')[0],
      title: el.querySelector('.positionItem-title-text')?.innerText,
      parts: Array.from(el.querySelectorAll('.positionItem-subTitle > span'), n=>n.innerText)
    }))""")
    results = []
    for row in records:
        parts = row["parts"]
        if not parts or not row.get("title") or row["url"] != f"{board['url']}/{row['id']}/detail":
            raise RuntimeError("官网职位卡片格式变化")
        if not any("实习" in p or "ByteIntern" in p for p in parts[1:]) or "正式" in parts:
            continue
        results.append(dict(id=row["id"], title=row["title"], location=parts[0], company=board["name"],
                            company_id=company, internship=True, url=row["url"]))
    return {"results": results, "meta": {"fetched": len(records), "complete": False,
            "warnings": ["仅检查当前可见的首批卡片"]}}


def huawei_detail(key, details):
    """只读页面自行加载的公开方向。招聘广告 ID 和岗位 ID 是两个不同的编号。"""
    def payload(name, field, expected):
        response = details.get(name)
        if (not response or response.status != 200 or
                str(response.request.post_data_json.get(field)) != expected):
            raise RuntimeError("华为岗位请求与详情编号不符")
        result = response.json()
        if result.get("status") != "SUCCESS":
            raise RuntimeError("华为未返回可核实的岗位详情")
        return result.get("data")

    info = payload("getRecruitmentPositionDetail", "advertisementId", key)
    if (not isinstance(info, dict) or str(info.get("advertisementId")) != key or
            info.get("scenarioName") != "实习生" or not str(info.get("jobId")).isdecimal()):
        raise RuntimeError("华为详情不属于该实习岗位")
    job_id = str(info["jobId"])
    sections = []
    if "getPositionIntentionList" in details:
        rows = payload("getPositionIntentionList", "jobId", job_id)
        if not isinstance(rows, list):
            raise RuntimeError("华为方向列表格式变化")
        for row in rows:
            if str(row.get("jobId")) != job_id:
                raise RuntimeError("华为方向不属于该岗位")
            title = public_campus.plain(row.get("positionIntention") or "")
            cities = [place.get("jobPlaceName") for place in row.get("fullJobPlaceList") or []]
            location = "/".join(dict.fromkeys(filter(None, cities))) or row.get("jobPlaceName")
            duties = public_campus.plain(row.get("jobResponsibilities") or "")
            needs = public_campus.plain(row.get("jobDemand") or "")
            if title and duties and needs:
                sections.append(f"【{title}】{location or '地点待核实'}\n岗位职责\n{duties}\n岗位要求\n{needs}")
    if not sections:
        duties = public_campus.plain(info.get("mainBusiness") or "")
        needs = public_campus.plain(info.get("jobRequire") or "")
        if not duties or not needs or "详见岗位意向" in duties + needs:
            raise RuntimeError("华为未显示可核实的岗位职责和要求")
        sections.append(f"岗位职责\n{duties}\n岗位要求\n{needs}")
    return {"id": key, "description": "\n\n".join(sections)}


def huawei_rows(response, number):
    query = response.request.post_data_json
    payload = response.json()
    data = payload.get("data") or {}
    info, rows = data.get("pageVO") or {}, data.get("result")
    if (response.status != 200 or payload.get("status") != "SUCCESS" or query.get("jobType") != "CR"
            or query.get("recruitmentType") != ["INTERN"] or query.get("curPage") != number
            or info.get("curPage") != number or not isinstance(info.get("totalRows"), int)
            or not isinstance(rows, list) or (info["totalRows"] and not rows)):
        raise RuntimeError("华为未确认实习批次或页码")
    jobs = []
    for row in rows:
        key = str(row.get("advertisementId"))
        if (row.get("scenarioName") != "实习生" or not key.isdecimal()
                or not row.get("workPlace") or not row.get("jobName")):
            continue
        jobs.append(dict(id=key, title=row["jobName"], company_id="huawei", company=BOARDS["huawei"]["name"],
                         location=row["workPlace"], date=row.get("lastUpdateDate"), internship=True,
                         url="https://career.huawei.com/cn/job-details?advertisementId=" + key))
    return jobs, len(rows), info["totalRows"]


def huawei_pages(page, lists, check):
    from playwright.sync_api import Error
    jobs, fetched, stopped = {}, 0, False
    notes = []
    for number in range(1, 6):
        try:
            if number > 1:
                page.wait_for_timeout(900)
                check()
                page.locator('ul[data-tag="pager-item-content"]').get_by_text(str(number), exact=True).click()
            for _ in range(45):
                check()
                if len(lists) >= number:
                    break
                page.wait_for_timeout(200)
            if len(lists) != number:
                raise RuntimeError("华为未返回唯一的实习列表")
            rows, size, total = huawei_rows(lists[-1], number)
            check()
        except (Error, ValueError, RuntimeError, AttributeError, TypeError) as exc:
            if not fetched:
                raise RuntimeError(str(exc) if isinstance(exc, RuntimeError) else "华为实习列表不可用") from exc
            notes.append(str(exc) if isinstance(exc, RuntimeError) else "华为翻页中止")
            stopped = True
            break
        jobs.update((j["id"], j) for j in rows)
        fetched += size
        if fetched >= total:
            break
    if len(jobs) != total:
        notes.append(f"核实 {len(jobs)} / {total} 条")
    return {"results": list(jobs.values()), "meta": {"complete": not notes, "fetched": fetched,
            "warnings": notes, "stopped": stopped}}


def moka_cards(company, cards):
    """仅读取职位卡片的标题和结构化地点，避免在短描述中误匹配城市。"""
    board = BOARDS[company]
    results = []
    missing = 0
    for card in cards:
        match = re.fullmatch(re.escape(board["url"]) + r"#/job/([a-f0-9-]{36})", card["url"])
        lines = card["lines"]
        title = next((t for t in lines if t not in {"急", "热", "急招", "热招", "置顶"}), "")
        if not match or not title:
            raise RuntimeError("官网职位链接或标题格式变化")
        # 三个站点的 CSS 类名不同，地点在最后一个分隔符之后，不能从下方的 JD 摘要猜测。
        sep = max((i for i, t in enumerate(lines) if t == "|"), default=-1)
        info = lines[1:sep] if sep > 0 else card["info"]
        location = lines[sep+1] if 0 < sep < len(lines)-1 else ""
        if not re.search(r"市|省|区|县|远程|全国|香港|澳门|新加坡|上海|北京|深圳|广州|杭州|Shanghai|Beijing", location, re.I):
            missing += 1
            continue
        if "实习" not in info and not re.search(r"实习|\bintern(ship)?\b", title, re.I):
            continue
        if any(t in {"全职", "社招", "应届生"} for t in info):
            continue
        published = next((t[4:] for t in card["lines"] if re.fullmatch(r"发布于 \d{4}-\d\d-\d\d", t)), None)
        results.append(dict(id=match[1], title=title, location=location, company=board["name"],
                            company_id=company, internship=True, url=card["url"], date=published))
    notes = ["仅检查官网首批职位卡片"]
    if missing:
        notes.append(f"跳过 {missing} 条无法核实地点的记录")
    return {"results": results, "meta": {"fetched": len(cards), "complete": False, "warnings": notes}}


# 仅接收外部公开索引中的岗位链接，不访问目标站点。
INDEX_ROUTES = {
    "baidu": r"/jobs/detail/INTERN/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",
    "bytedance": r"/campus/position/[0-9]+/detail",
    "xiaomi": r"/internship/position/[0-9]+/detail",
    "huawei": r"/cn/job-details\?advertisementId=[0-9]+",
    "pdd": r"/campus/intern/detail\?positionId=" + public_campus.UUID.pattern,
    "apple": r"/(?:zh-cn|en-us)/details/[0-9]+(?:-[0-9]+)?/[a-z0-9-]+",
    "tesla": r"/careers/search/job/(?:[a-z0-9-]+-)?[0-9]+",
}


def index_queries(keywords, cities):
    """只生成搜索词，外部索引不读取账号或个人档案。"""
    for key in INDEX_ROUTES:
        host = urlsplit(BOARDS[key]["url"]).hostname
        for city in cities:
            for keyword in keywords:
                term = re.sub(r"实习生?$", "", keyword).strip()
                location, kind = city, "实习"
                if key in {"apple", "tesla"}:
                    location = CITIES.get(city.removesuffix("市"), city)
                    kind = "Intern"
                    term = {"数据分析": "Data Analyst", "商业分析": "Business Analyst",
                            "数据科学": "Data Science", "机器学习": "Machine Learning"}.get(term, term)
                words = [w.replace('"', '') for w in (location, kind, term) if w]
                yield {"company": key, "query": f"site:{host} " + " ".join(f'"{w}"' for w in words)}


def indexed_links(records):
    if not isinstance(records, list) or len(records) > 100:
        raise ValueError("官网索引须为最多 100 条的数组")
    links = {}
    for row in records:
        if not isinstance(row, dict):
            continue
        url = str(row.get("url") or "").split("#")[0]
        title = " ".join(str(row.get("title") or "").split())[:120]
        city = " ".join(str(row.get("city") or "").split())[:60]
        if not title or not city:
            continue
        for key, path in INDEX_ROUTES.items():
            host = urlsplit(BOARDS[key]["url"]).netloc
            clean = url.split("&")[0] if key in {"huawei", "pdd"} else url.split("?")[0]
            if not re.fullmatch(re.escape("https://" + host) + path, clean):
                continue
            if key in {"bytedance", "huawei"} and "实习" not in title:
                continue
            if key in {"apple", "tesla"} and not re.search(r"\bintern(?:ship)?\b|实习", title, re.I):
                continue
            links.setdefault(clean, dict(company=BOARDS[key]["name"], title=title, city=city, url=clean))
            break
    return list(links.values())
