"""解析器公共契约与通用工具。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpx

from .. import config
from ..security import assert_safe_url

_URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")
_TRAILING_JUNK = "，。、）》】」』\"'）)]}>,.;:!?"


class ResolveError(Exception):
    """平台解析失败（可降级到其它解析器）。"""


def extract_url(text: str) -> str:
    """从分享文案中抠出第一个链接，并去掉尾随的中英文标点。"""
    match = _URL_RE.search(text or "")
    if not match:
        raise ResolveError("未在输入中找到有效链接")
    return match.group(0).rstrip(_TRAILING_JUNK)


def safe_name(title: str, fallback: str = "video") -> str:
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", title or "").strip(" .")
    return name[:80] or fallback


def make_client(timeout: float | None = None) -> httpx.AsyncClient:
    """统一的出站客户端：不继承系统代理，直连或走显式配置的 WFD_PROXY。"""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout or config.PARSE_TIMEOUT),
        follow_redirects=False,
        trust_env=False,
        proxy=config.HTTP_PROXY,
    )


def host_in(host: str, allowed: tuple[str, ...] | set[str]) -> bool:
    host = (host or "").lower()
    return any(host == a or host.endswith("." + a) for a in allowed)


async def follow_short_link(
    client: httpx.AsyncClient,
    url: str,
    allowed_hosts: tuple[str, ...],
    headers: dict[str, str] | None = None,
) -> str:
    """展开短链，逐跳校验域名与 IP，返回最终地址。"""
    current = url
    request_headers = headers or {"User-Agent": config.DESKTOP_UA}

    for _ in range(config.MAX_REDIRECTS + 1):
        host = urlsplit(current).hostname or ""
        if not host_in(host, allowed_hosts):
            raise ResolveError(f"不支持的域名: {host}")
        await assert_safe_url(current)

        response = await client.get(current, headers=request_headers)
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                raise ResolveError("短链重定向缺少目标地址")
            current = urljoin(current, location)
            continue
        return str(response.url)

    raise ResolveError("短链重定向次数过多")


# ---------------- 媒体直链探测 ----------------

_PROBE_BYTES = 256 * 1024


def peek_resolution(head: bytes) -> tuple[int, int] | None:
    """从 MP4 的 tkhd box 读取真实宽高（16.16 定点数）。"""
    pos = 0
    while True:
        idx = head.find(b"tkhd", pos)
        if idx < 0:
            return None
        start = idx - 4
        if start < 0:
            pos = idx + 4
            continue
        size = int.from_bytes(head[start:start + 4], "big")
        if 84 <= size <= 200 and start + size <= len(head):
            width = int.from_bytes(head[start + size - 8:start + size - 4], "big") >> 16
            height = int.from_bytes(head[start + size - 4:start + size], "big") >> 16
            if width and height:
                return width, height
        pos = idx + 4


async def probe_media(
    client: httpx.AsyncClient, url: str, headers: dict[str, str]
) -> tuple[str, tuple[int, int] | None] | None:
    """轻量校验：只拉取文件头，确认可播放并读出真实分辨率。"""
    probe_headers = {**headers, "Range": f"bytes=0-{_PROBE_BYTES - 1}"}
    try:
        async with client.stream(
            "GET", url, headers=probe_headers, follow_redirects=True
        ) as response:
            if response.status_code not in (200, 206):
                return None
            content_type = (response.headers.get("content-type") or "").lower()
            if "video" not in content_type and "octet-stream" not in content_type:
                return None
            head = b""
            async for chunk in response.aiter_raw():
                head += chunk
                if len(head) >= _PROBE_BYTES:
                    break
    except httpx.HTTPError:
        return None

    if len(head) < 1024:
        return None
    return url, peek_resolution(head)


def load_script_json(html: str, marker: str) -> dict | None:
    """提取页面里 `marker = {...}</script>` 形式的内嵌 JSON。

    部分平台（快手）会把 JSON 直接写进 script，其中可能含 JS 的
    undefined 字面量，这里统一替换成 null 再解析。
    """
    pattern = rf"{marker}\s*=\s*(\{{.*?\}})\s*;?\s*</script>"
    match = re.search(pattern, html, re.S)
    if not match:
        return None
    raw = re.sub(r"\bundefined\b", "null", match.group(1))
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def walk_dicts(node, max_nodes: int = 20000):
    """深度优先遍历任意嵌套结构中的所有 dict。"""
    stack = [node]
    visited = 0
    while stack and visited < max_nodes:
        current = stack.pop()
        visited += 1
        if isinstance(current, dict):
            yield current
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)


@dataclass
class MediaResult:
    platform: str
    title: str
    media_url: str
    headers: dict[str, str] = field(default_factory=dict)
    filename: str = "video.mp4"
    author: str | None = None
    duration: float | None = None
    cover_url: str | None = None
    quality: str | None = None
