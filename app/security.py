"""SSRF 防护。

核心原则：用户输入的任何 URL 都不能直接丢给 httpx / yt-dlp 去请求。
必须先做「协议 + 端口 + 主机名 + 解析后 IP」多层校验。

设计权衡：
- 明确指向本机/内网的主机名与 IP 一律拒绝；
- 域名会尝试本地解析，只要有一个解析结果落在内网就拒绝（防 DNS 指向内网）；
- 本地解析失败时放行，交由下游（可能经过系统代理）处理 —— 因为
  在代理环境下，DNS 往往由代理解析，本地解析失败不代表目标非法。
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import urllib.request
from urllib.parse import urlsplit

from . import config

logger = logging.getLogger("wfd.security")

_BLOCKED_HOST_SUFFIXES = (
    "localhost",
    ".localhost",
    ".local",
    ".internal",
    ".intranet",
    ".corp",
    ".home.arpa",
)


class UnsafeURLError(ValueError):
    """URL 未通过安全校验。"""


def _is_public_ip(raw: str) -> bool:
    addr = ipaddress.ip_address(raw)
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


async def assert_safe_url(url: str) -> str:
    """校验 URL 可安全请求；不合法则抛 UnsafeURLError。返回主机名。"""
    try:
        parts = urlsplit(url)
    except ValueError as exc:  # 畸形 URL
        raise UnsafeURLError("URL 格式不合法") from exc

    if parts.scheme not in ("http", "https"):
        raise UnsafeURLError("仅支持 http/https 链接")
    if parts.username or parts.password:
        raise UnsafeURLError("URL 不允许携带认证信息")

    host = parts.hostname
    if not host:
        raise UnsafeURLError("URL 缺少主机名")

    try:
        port = parts.port or 443
    except ValueError as exc:
        raise UnsafeURLError("URL 端口不合法") from exc

    bare = host.lower().strip("[]")

    # 1. 直接给了 IP：必须是公网 IP
    try:
        addr = ipaddress.ip_address(bare)
    except ValueError:
        addr = None
    if addr is not None:
        if not _is_public_ip(str(addr)):
            raise UnsafeURLError("禁止访问内网/保留地址")
        return bare

    # 2. 明显指向本机的名字
    if any(bare == s or bare.endswith(s) for s in _BLOCKED_HOST_SUFFIXES):
        raise UnsafeURLError("禁止访问本机/内网域名")

    # 3. 域名解析结果逐个校验
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, bare, port, 0, socket.SOCK_STREAM
        )
    except socket.gaierror:
        logger.warning("本地无法解析 %s，交由下游连同代理解析", bare)
        return bare

    for info in infos:
        ip = info[4][0]
        if not _is_public_ip(ip):
            raise UnsafeURLError(f"域名 {bare} 解析到非公网地址，已拦截")

    return bare


def system_proxy() -> str | None:
    """读取系统代理配置，便于排查解析失败是否由代理引起。"""
    proxies = urllib.request.getproxies()
    return proxies.get("https") or proxies.get("http")


def is_allowed_share_host(host: str) -> bool:
    host = (host or "").lower()
    return any(host == h or host.endswith("." + h) for h in config.DOUYIN_SHARE_HOSTS)


def is_allowed_media_host(host: str) -> bool:
    host = (host or "").lower()
    return any(host.endswith(suffix) for suffix in config.DOUYIN_MEDIA_HOST_SUFFIXES)
