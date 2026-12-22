"""按明确措辞补齐 JD 字段。只在展示和筛选时合并，保留来源原值。"""
import re
import unicodedata

_NUM = r"(?:[1-9]\d?|[一二两三四五六七八九十])"
_RANGE = rf"({_NUM})(?:[-~至到–—]({_NUM}))?"
_DAYS = re.compile(rf"(?:每周|一周|周出勤)(?:能|可|到岗|出勤|实习|工作|保证|确保|至少|不少于|不低于|最低|需|须|要求|:)*{_RANGE}天"
                   rf"|(?<![\d.]){_RANGE}天(?:/周|每周)|(?<![\d.]){_RANGE}days?(?:per|/)week", re.I)
_MONTHS = re.compile(rf"(?:实习(?:期|时间|时长|周期|期限)?|连续实习)(?:为|:|需|须|能|可|达到|保证|至少|不少于|不低于|最少|持续|连续|要求)*{_RANGE}个?月"
                     rf"|(?<![\d.]){_RANGE}个?月(?:以上)?(?:的)?实习(?:期|时长|时间|周期)"
                     rf"|(?:internship(?:duration|period)?(?::|of|for)?|commit(?:ment)?(?:to|of|for)?(?:atleast)?){_RANGE}months?", re.I)
_PAY = r"(?<![\d.,])(\d{2,4})(?:[-~至到–—](\d{2,4}))?"
_DEGREE = re.compile(r"(?:学历(?:要求)?[:为]?|全日制|在读|(?=大专|本科|硕士|博士|研究生))"
                     r"(大专|本科|硕士|博士|研究生)(?:生)?(?:及?以上|及更高|及以上学历|在读|学历|或以上|在校生|及以上在读)")


def _number(raw):
    if raw.isdecimal():
        return int(raw)
    return 2 if raw == "两" else "一二三四五六七八九十".index(raw) + 1


def _duration(pattern, clause, maximum):
    if re.search(r"优先|更佳|最好|建议|经验|经历|补贴|不超过|最多|以内|可选|不要求|不限|希望|期待|preferred|optional|upto|atmost|不足|无需|不强制|不超过", clause, re.I):
        return
    for match in pattern.finditer(clause):
        if match.start() and clause[match.start()-1] in "-~至到–—":
            continue
        values = [_number(s) for s in match.groups() if s]
        if values[0] <= values[-1] <= maximum:
            yield values[0]


def extract(text):
    fields = {k: set() for k in ("daysPerWeek", "months", "salary", "degree")}
    normalized = unicodedata.normalize("NFKC", str(text or "")[:100000])
    for line in re.split(r"[\r\n。;!?]|(?<!\d),|,(?!\d)", normalized):
        clause = re.sub(r"\s+", "", line)
        if not re.search(r"优先|加分|更佳|希望|经验|经历|建议|以内|最多|不超过|不要求|无需", clause):
            if re.search(r"实习(?:期|周期|时长|时间)?(?:至少|不少于|需|要求|为|:)*半年(?:以上)?(?!前)", clause):
                fields["months"].add(6)
        fields["daysPerWeek"].update(_duration(_DAYS, clause, 7))
        fields["months"].update(_duration(_MONTHS, clause, 24))
        if not re.search(r"优先|更佳|不限|最好|加分|或(?!以上)|/|、|不要求", clause):
            fields["degree"].update(_DEGREE.findall(clause))
            if degree := re.search(r"学历(?:要求)?[:为]?(大专|本科|硕士|博士|研究生)$", clause):
                fields["degree"].add(degree[1])
        if re.search(r"餐|交通|住宿|房补|津贴|报销|奖金|补助|补贴|月薪|时薪|每月|元/月|元/小时|最高|起薪|封顶|面议|元起|不同学历", clause):
            continue
        for pattern in (_PAY + r"元?/(?:天|日)", r"(?:日薪|每天薪资|每日薪资)[:为]?" + _PAY + r"(?:元(?![/每])|$)"):
            for lo, hi in re.findall(pattern, clause):
                if 10 <= int(lo) <= int(hi or lo):
                    fields["salary"].add(lo + ("-" + hi if hi else "") + "元/天")
    return {k: next(iter(v)) for k, v in fields.items() if len(v) == 1}


# 办公方式仅按明确表述归类。招聘流程、技术名词、团队协作不算远程许可。
_REMOTE = re.compile(
    r"(?:远程|线上|居家|在家)(?:办公|实习|工作|上班)|(?:全程|纯)(?:线上|远程)(?=$|[\s,。;、/)!.])|(?:支持|接受|允许|可以|可)(?:全程|全职|完全)?(?:远程|线上|居家)(?=$|[\s,。;、/)!.])"
    r"|(?:工作(?:模式|方式|地点)|办公(?:模式|方式))[:为]?\s*(?:远程|线上|居家|remote)(?=$|[\s,。;、/)!.])"
    r"|\b(?:fully remote|100% remote|work(?:ing)? (?:from home|remotely)|remote (?:intern(?:ship)?|position|role|work|job)|wfh)\b")
_DENIED = re.compile(
    r"(?:不(?:能|可以?|支持|接受|允许|提供|考虑|开放)|无法|谢绝|禁止|非)(?:任何|全程|完全|纯)?(?:远程|线上|居家|在家)"
    r"|(?:远程|线上|居家)(?:办公|实习|工作)?(?:不支持|不可|不接受|不允许)"
    r"|\b(?:no (?:remote|wfh|work from home)|not (?:a |fully )?remote|(?:remote(?: work)?|wfh|working from home) (?:is )?not (?:available|allowed|supported|possible|an option|permitted))\b")
_ONSITE = re.compile(
    r"(?:现场|线下|坐班|驻场)(?:办公|实习|工作)|(?:必须|要求|仅限|需|须)(?:线下|现场|坐班|驻场|到岗办公)"
    r"|\b(?:on[- ]?site(?: only)?|in[- ]office only)\b")
_HYBRID = re.compile(
    r"(?:每周|每月)(?:需|可|至少)?(?:远程|居家办公)[一二两三四五1-5]天|混合(?:办公|实习|工作)|(?:部分|半|每周(?:可)?[一二两三四五1-5]天(?:可)?)(?:远程|线上实习|居家办公)"
    r"|(?:线上[+和与]线下|线上线下结合|远程[+和与]现场)(?:办公|实习|工作)|\bhybrid (?:work|role|internship|position|schedule)\b")
_ATTENDANCE = re.compile(r"每周(?:至少|需|须|必须|有){0,2}(?:[一二两三四五1-5]天)?(?:到岗|到场|到公司|坐班|线下办公|现场办公)")


def work_mode(raw, title, location, jd):
    """与 SQLite 过滤共用，冲突或不明确时返回空值。"""
    def clean(value):
        return unicodedata.normalize("NFKC", str(value or "")[:100000]).lower().strip()

    mode, role, place, text = map(clean, (raw, title, location, jd))
    body = "\n".join((mode, role, place, text))
    body = re.sub(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[\u4e00-\u9fff])", "", body)
    body = re.sub(r"(?:远程|线上|线下|现场)(?:面试|笔试|培训|会议|沟通|协作|系统|课程|业务|活动|投递|申请)|\b(?:remote|on[- ]?site) (?:sensing|interview|access|support|desktop)\b", " ", body)
    if not re.search(r"远程|线上|在家|居家|线下|现场|坐班|驻场|混合|到岗|remote|hybrid|on[- ]?site|office|home|wfh", body):
        return ""
    tokens = {part.strip() for v in (mode, role, place) for part in re.split(r"[/|,;()\[\]【】·]", v)}
    if re.search(r"\bremote\b", place):
        tokens.add("remote")
    hybrid = bool(tokens & {"混合", "混合办公", "hybrid"} or _HYBRID.search(body))
    onsite = bool(tokens & {"现场", "线下", "坐班", "驻场", "onsite", "on-site"} or _ONSITE.search(body))
    remote = bool(tokens & {"远程", "线上", "居家", "remote"} or _REMOTE.search(body))
    if _DENIED.search(body) or re.search(r"不(?:支持|接受|允许)混合", body):
        return "" if hybrid else "现场办公"
    if hybrid or (remote and _ATTENDANCE.search(body)):
        return "混合办公"
    if onsite:
        return "" if remote else "现场办公"
    return "可远程" if remote else ""


# 即使允许居家办公，也不能推断求职者能从其他城市参加。
_REGIONAL_LIMIT = re.compile(
    r"(?:仅限|仅接受|仅招|只招|限招|只接受|要求|需|须|必须)(?:在|居住在|位于|常驻|人在)?(?:本地|本市|当地|同城)"
    r"|(?:仅限|限于|仅接受|只接受|仅招|只招|限招|需常驻|必须在|需居住在|需在)[\u4e00-\u9fff]{2,8}(?:地区|市内|在校|高校|学生|本地|居住|办公)"
    r"|(?:本地|同城|本市)(?:学生|同学|候选人)?(?:限定|才可|方可)|(?:不可|不支持|不接受|谢绝)异地"
    r"|(?:需|须|要求|仅限)(?:人在|常驻|居住在|目前在|现居|身处)[\u4e00-\u9fff]{2,6}(?:[\s,。;!]|$)"
    r"|(?:每周|每月|定期|不定期|偶尔|首周|第一周|前期|入职时|入职当天|每季度)[^,。;!?\n]{0,8}(?:到岗|出勤到场)"
    r"|(?:定期|每周|每月|偶尔|不定期|第一周|首周|前期|入职时|入职当天|每季度|须|必须|需要|需)"
    r"[^,。;!?\n]{0,12}(?:线下办公|到公司|到岗办公|到场|到办公室|来公司|现场办公|到岗[一二两三四五1-5]天|坐班)"
    r"|\b(?:must (?:be (?:based |located )?in|reside in|live in)|local candidates only|"
    r"(?:us|uk|usa|canada|india)[ -]only|days? (?:a |per )?week in (?:the )?office)\b", re.I)


def remote_eligible(job):
    if job.get("work_mode") != "可远程":
        return False
    text = "\n".join(str(job.get(k) or "") for k in ("title", "source_work_mode", "jd"))
    text = unicodedata.normalize("NFKC", text)[:100000]
    text = re.sub(r"(?:无需|不需要|不必|不用)(?:定期|每周|每月)?(?:到岗|到公司|到办公室|到场|坐班)", "", text)
    return not _REGIONAL_LIMIT.search(text)


def supplement(item, jd, *, catalog=False):
    item["work_mode"] = work_mode(item.get("work_mode"), item.get("title"), item.get("location"), jd)
    aliases = {"daysPerWeek": "days_per_week", "salary": "salary_raw"} if catalog else {}
    inferred = []
    for field, value in extract(jd).items():
        key = aliases.get(field, field)
        if item.get(key) in (None, "", 0):
            item[key] = value
            inferred.append({"daysPerWeek": "每周天数", "months": "实习时长", "salary": "薪资", "degree": "学历"}[field])
    if inferred:
        item["inferred_fields"] = inferred
