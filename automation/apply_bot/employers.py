"""简报和岗位库共用的企业优先名单。未识别的公司仍照常展示。"""
import re
from functools import lru_cache

from .campus import BOARDS

# 优先范围以项目已登记的大厂、外企和专业服务公司为基础。
TENANTS = set(BOARDS) | {"deepseek", "zhipu", "minimax", "moonshot"}
ALIASES = {
    "腾讯", "腾讯科技", "Tencent", "京东集团", "网易集团", "哔哩哔哩", "Bilibili",
    "阿里", "阿里云", "蚂蚁", "淘宝", "天猫", "华为技术", "字节", "抖音", "TikTok",
    "快手科技", "滴滴出行", "大疆创新", "美团点评", "小米集团", "百度在线",
    "微软", "Microsoft", "DeepSeek", "深度求索", "智谱AI", "智谱", "MiniMax", "月之暗面",
    "IBM", "SAP", "Google", "谷歌", "高通", "Qualcomm", "西门子", "Siemens", "博世", "Bosch",
    "家得宝", "The Home Depot", "耐克", "Nike", "沃尔玛", "Walmart", "欧莱雅", "L'Oréal",
    "麦肯锡", "BCG", "贝恩", "埃森哲", "Accenture", "汇丰", "HSBC", "摩根士丹利",
}
for board in BOARDS.values():
    cn, _, en = board["name"].partition(" ")
    ALIASES.update(filter(None, (board["name"], cn, en)))
ALIASES = {name.casefold() for name in ALIASES}


@lru_cache(maxsize=2048)
def priority_company(company):
    name = (company or "").strip().casefold()
    if name in ALIASES:
        return True
    # 只接受完整别名或常见公司全称，避免把“腾讯项目外包”等当成腾讯。
    short = re.sub(r"(?:股份)?有限公司$|有限责任公司$|集团$", "", name)
    short = re.sub(r"[（(](?:中国|上海|北京|深圳|广州|杭州)[）)]", "", short)
    short = re.sub(r"^(?:北京|上海|深圳|广州|杭州)市?", "", short)
    return short in ALIASES or short.removesuffix("科技") in ALIASES


def priority(job):
    return (job.get("provider") == "tencent"
            or (job.get("provider") == "company" and job.get("tenant") in TENANTS)
            or priority_company(job.get("company")))
