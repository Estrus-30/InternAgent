"""按明确措辞补齐 JD 字段。只在展示和筛选时合并，保留来源原值。"""
import re
import unicodedata

_NUM = r"(?:[1-9]\d?|[一二两三四五六七八九十])"
_RANGE = rf"({_NUM})(?:[-~至到–—]({_NUM}))?"
_DAYS = re.compile(rf"(?:每周|一周|周出勤)(?:能|可|到岗|出勤|实习|工作|保证|确保|至少|不少于|最低|:)*{_RANGE}天"
                   rf"|(?<![\d.]){_RANGE}天(?:/周|每周)|(?<![\d.]){_RANGE}days?(?:per|/)week", re.I)
_MONTHS = re.compile(rf"(?:实习(?:期|时间|时长|周期|期限)?|连续实习)(?:为|:|需|须|能|可|达到|保证|至少|不少于|最少|持续|连续)*{_RANGE}个?月"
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
        fields["daysPerWeek"].update(_duration(_DAYS, clause, 7))
        fields["months"].update(_duration(_MONTHS, clause, 24))
        if not re.search(r"优先|更佳|不限|最好|加分|或(?!以上)|/|、|不要求", clause):
            fields["degree"].update(_DEGREE.findall(clause))
            if degree := re.search(r"学历(?:要求)?[:为]?(大专|本科|硕士|博士|研究生)$", clause):
                fields["degree"].add(degree[1])
        if re.search(r"餐|交通|住宿|房补|津贴|报销|奖金|补助|补贴|月薪|时薪|每月|元/月|元/小时|最高|起薪|封顶|面议|元起|不同学历", clause):
            continue
        for pattern in (_PAY + r"元?/(?:天|日)", r"日薪[:为]?" + _PAY + r"元(?![/每])"):
            for lo, hi in re.findall(pattern, clause):
                if 10 <= int(lo) <= int(hi or lo):
                    fields["salary"].add(lo + ("-" + hi if hi else "") + "元/天")
    return {k: next(iter(v)) for k, v in fields.items() if len(v) == 1}


def supplement(item, jd, *, catalog=False):
    aliases = {"daysPerWeek": "days_per_week", "salary": "salary_raw"} if catalog else {}
    inferred = []
    for field, value in extract(jd).items():
        key = aliases.get(field, field)
        if item.get(key) in (None, "", 0):
            item[key] = value
            inferred.append({"daysPerWeek": "每周天数", "months": "实习时长", "salary": "薪资", "degree": "学历"}[field])
    if inferred:
        item["inferred_fields"] = inferred
