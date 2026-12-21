"""门户适配器注册表：URL → 适配器。"""
from __future__ import annotations

from .base import PortalAdapter
from .bytedance import BytedanceAdapter
from .shixiseng import ShixisengAdapter
from .tencent import TencentAdapter
from .nowcoder import NowcoderAdapter
from .boss import BossAdapter
from .xiaohongshu import XiaohongshuAdapter
from .bilibili import BilibiliAdapter
from .zhaopin import ZhaopinAdapter
from .hotjob import HotjobAdapter
from .generic import GenericFormAdapter
from .moka import MokaAdapter

ADAPTERS: list[type[PortalAdapter]] = [
    BytedanceAdapter,
    ShixisengAdapter,
    TencentAdapter,
    NowcoderAdapter,
    BossAdapter,
    XiaohongshuAdapter,
    BilibiliAdapter,
    ZhaopinAdapter,
    HotjobAdapter,
    MokaAdapter,
    GenericFormAdapter,
]

_BY_NAME = {a.name: a for a in ADAPTERS}


def adapter_for_url(url: str) -> PortalAdapter | None:
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or parts.username is not None or port not in (None, 443):
        return None
    for a in ADAPTERS:
        inst = a()
        if a is MokaAdapter:
            if inst.company(url):
                return inst
            continue
        for pattern in inst.url_patterns:
            host, _, path = pattern.partition("/")
            if ((parts.hostname == host or parts.hostname.endswith("." + host))
                    and (not path or parts.path.startswith("/" + path))):
                return inst
    return None


def adapter_for_name(name: str) -> PortalAdapter | None:
    cls = _BY_NAME.get(name)
    return cls() if cls else None


def portal_names() -> list[str]:
    return list(_BY_NAME.keys())
