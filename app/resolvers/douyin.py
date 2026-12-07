"""抖音解析器。

原理：抖音分享页里内嵌了完整的作品 JSON，其中 video.play_addr 指向
未加水印的 mp4；历史版本的 playwm（带水印）只需把路径中的 playwm
换成 play 即可拿到无水印版本。全程无需登录、无需 a_bogus 签名。

兜底链路：
  1. 分享页 HTML 内嵌 JSON（_ROUTER_DATA / RENDER_DATA）—— 最稳定
  2. 旧版 iteminfo 接口 —— 部分作品仍可用
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterator
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from .. import config
from ..security import UnsafeURLError, assert_safe_url, is_allowed_share_host
from .base import MediaResult, ResolveError, extract_url, probe_media, safe_name

_AWEME_RE = re.compile(
    r"(?:/video/|/note/|/share/video/|/share/note/|/slides/|modal_id=)(\d{5,})"
)


async def _follow_share_link(client: httpx.AsyncClient, url: str) -> str:
    """展开 v.douyin.com 短链，逐跳校验域名与 IP。"""
    current = url
    for _ in range(config.MAX_REDIRECTS + 1):
        host = urlsplit(current).hostname or ""
        if not is_allowed_share_host(host):
            raise ResolveError(f"不支持的域名: {host}")
        await assert_safe_url(current)

        response = await client.get(current, follow_redirects=False)
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                raise ResolveError("短链重定向缺少目标地址")
            current = urljoin(current, location)
            continue
        return str(response.url)

    raise ResolveError("短链重定向次数过多")


def _find_video_item(data: Any) -> dict[str, Any] | None:
    """在任意嵌套结构中定位含有 video.play_addr / video.uri 的作品对象。"""
    stack: list[Any] = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            video = node.get("video")
            if isinstance(video, dict) and ("play_addr" in video or "uri" in video):
                return node
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return None


def _extract_embedded_json(html: str) -> Any | None:
    # 新版结构：window._ROUTER_DATA = {...}
    match = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*;?\s*</script>", html, re.S)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    # 旧版结构：<script id="RENDER_DATA" type="application/json">URL 编码 JSON</script>
    match = re.search(
        r'<script[^>]+id="RENDER_DATA"[^>]*>(.*?)</script>', html, re.S
    )
    if match:
        try:
            return json.loads(unquote(match.group(1)))
        except json.JSONDecodeError:
            pass

    return None


def _dewatermark(url: str) -> str:
    """playwm -> play，并去掉显式水印参数。"""
    url = re.sub(r"/playwm(?=[/?])", "/play", url)
    url = re.sub(r"[?&]watermark=1", "", url)
    return url


def _dedupe(items: Iterator[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


_RATIO_ORDER = ("1080p", "720p", "540p")


def _with_ratio(url: str, ratio: str) -> str:
    """改写 CDN 的 ratio 参数，向平台索取指定清晰度的转码流。"""
    if "ratio=" in url:
        return re.sub(r"ratio=[^&]*", f"ratio={ratio}", url)
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}ratio={ratio}&line=0"


def _candidate_urls(video: dict[str, Any]) -> list[str]:
    """按「高清优先」展开候选直链。

    抖音的 play_addr 默认只给 720p（甚至 540p）转码流，但同一条视频 ID
    在 CDN 上通常还存在更高档位，通过改写 ratio 即可拿到。因此对每个
    基础直链分别生成 1080p / 720p / 540p 三个候选，由高到低逐个探测。
    """
    raw: list[str] = []
    for bit_rate in video.get("bit_rate") or []:
        if isinstance(bit_rate, dict):
            raw.extend((bit_rate.get("play_addr") or {}).get("url_list") or [])
    raw.extend((video.get("play_addr") or {}).get("url_list") or [])

    uri = video.get("uri")
    if isinstance(uri, str) and uri:
        raw.append(f"https://aweme.snssdk.com/aweme/v1/play/?video_id={uri}&ratio=1080p&line=0")

    candidates: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        base = _dewatermark(item)
        for ratio in _RATIO_ORDER:
            candidates.append(_with_ratio(base, ratio))
    return _dedupe(iter(candidates))


def _first_cover(video: dict[str, Any]) -> str | None:
    for key in ("origin_cover", "cover", "dynamic_cover"):
        cover = video.get(key)
        if isinstance(cover, dict):
            for url in cover.get("url_list") or []:
                if isinstance(url, str):
                    return url
    return None


async def _build_result(
    client: httpx.AsyncClient, item: dict[str, Any], aweme_id: str
) -> MediaResult:
    video = item.get("video") or {}
    candidates = _candidate_urls(video)
    if not candidates:
        raise ResolveError("作品未包含可下载的视频流（可能是图文或已删除）")

    headers = {
        "Referer": "https://www.douyin.com/",
        "User-Agent": config.DESKTOP_UA,
    }

    chosen: tuple[str, tuple[int, int] | None] | None = None
    for url in candidates[:6]:
        chosen = await probe_media(client, url, headers)
        if chosen:
            break
    if chosen is None:
        raise ResolveError("视频直链均不可用，作品可能已删除或受地区限制")

    media_url, dimensions = chosen

    author = None
    author_obj = item.get("author")
    if isinstance(author_obj, dict):
        author = author_obj.get("nickname")

    duration_raw = video.get("duration")
    duration = duration_raw / 1000 if isinstance(duration_raw, (int, float)) else None

    title = (item.get("desc") or "").strip() or f"douyin_{aweme_id}"

    return MediaResult(
        platform="douyin",
        title=title,
        media_url=media_url,
        headers=headers,
        filename=f"{safe_name(title, 'douyin_video')}.mp4",
        author=author,
        duration=duration,
        cover_url=_first_cover(video),
        quality=f"{dimensions[0]}×{dimensions[1]}" if dimensions else None,
    )


async def _fetch_share_page(client: httpx.AsyncClient, aweme_id: str) -> dict[str, Any]:
    for kind in ("video", "note", "slides"):
        page_url = f"https://www.iesdouyin.com/share/{kind}/{aweme_id}/"
        try:
            await assert_safe_url(page_url)
            response = await client.get(
                page_url,
                headers={"User-Agent": config.MOBILE_UA, "Referer": "https://www.douyin.com/"},
            )
        except (httpx.HTTPError, UnsafeURLError):
            continue

        if response.status_code != 200:
            continue
        if len(response.content) > config.MAX_SHARE_PAGE_BYTES:
            continue

        data = _extract_embedded_json(response.text)
        if data is None:
            continue
        item = _find_video_item(data)
        if item:
            return item

    raise ResolveError("分享页未找到视频数据，作品可能已删除或需要登录")


async def _fetch_legacy_api(client: httpx.AsyncClient, aweme_id: str) -> dict[str, Any]:
    api = (
        "https://www.iesdouyin.com/web/api/v2/aweme/iteminfo/"
        f"?item_ids={aweme_id}"
    )
    await assert_safe_url(api)
    response = await client.get(api, headers={"User-Agent": config.MOBILE_UA})
    response.raise_for_status()
    payload = response.json()
    item_list = payload.get("item_list") or []
    if not item_list:
        raise ResolveError("旧版接口未返回作品数据")
    return item_list[0]


async def resolve(raw_text: str) -> MediaResult:
    url = extract_url(raw_text)

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(config.PARSE_TIMEOUT),
        follow_redirects=False,
        trust_env=False,
        proxy=config.HTTP_PROXY,
    ) as client:
        expanded = await _follow_share_link(client, url)

        match = _AWEME_RE.search(expanded)
        if not match:
            raise ResolveError("无法从链接中识别作品 ID")
        aweme_id = match.group(1)

        try:
            item = await _fetch_share_page(client, aweme_id)
        except ResolveError:
            item = await _fetch_legacy_api(client, aweme_id)

        return await _build_result(client, item, aweme_id)
