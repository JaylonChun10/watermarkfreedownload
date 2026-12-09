"""x.com（Twitter）解析器。

原理：调用公开的 syndication 接口按推文 ID 取回推文 JSON，从
mediaDetails[].video_info.variants 中挑选码率最高的 mp4 直链。
该接口无需登录 Cookie，只能覆盖公开推文；失败时由调度层降级到 yt-dlp。
"""

from __future__ import annotations

import math
import re
from typing import Any, Iterator
from urllib.parse import urljoin, urlsplit

import httpx

from .. import config
from ..security import assert_safe_url
from .base import (
    MediaResult,
    ResolveError,
    extract_url,
    host_in,
    make_client,
    probe_media,
    safe_name,
)

_ALL_HOSTS = ("x.com", "twitter.com", "t.co")
_SHORT_HOSTS = ("t.co",)
_STATUS_RE = re.compile(r"/(?:status|statuses)/(\d+)")
_TEXT_URL_RE = re.compile(r"https?://\S+")
_SYNDICATION_URL = "https://cdn.syndication.twimg.com/tweet-result"

# t.co 多数情况下返回 200 + JS/meta 跳转页，而不是 3xx Location
_META_REFRESH_RE = re.compile(r"URL=([^\"'>\s]+)", re.I)
_LOCATION_RE = re.compile(r'location\.replace\(\s*"([^"]+)"\s*\)', re.I)

# 视频/封面资源托管在 video.twimg.com、pbs.twimg.com，统一带上 x.com 来源
_MEDIA_HEADERS = {
    "Referer": "https://x.com/",
    "User-Agent": config.DESKTOP_UA,
}

_NETWORK_HINT = (
    "无法连接 x.com（境外平台通常需要代理）。"
    "请设置环境变量 WFD_PROXY=http://127.0.0.1:端口 后重启服务"
)


def _api_headers() -> dict[str, str]:
    return {
        **_MEDIA_HEADERS,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
    }


def _token(tweet_id: str) -> str:
    """syndication 接口的 token 仅用于缓存区分，按社区惯用算法生成。"""
    try:
        value = (int(tweet_id) / 1e15) * math.pi
    except ValueError:
        return "x"
    token = f"{value:.6f}".replace("0", "").replace(".", "")
    return token or "x"


def _videos(data: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """依次产出推文中携带视频信息的媒体节点。"""
    media_details = data.get("mediaDetails")
    if isinstance(media_details, list):
        for item in media_details:
            if isinstance(item, dict) and (
                item.get("type") == "video" or "video_info" in item
            ):
                yield item

    video = data.get("video")
    if isinstance(video, dict):
        yield video


def _mp4_variants(media: dict[str, Any]) -> list[dict[str, Any]]:
    """取可直接下载的 mp4 变体，按码率从高到低排序（忽略 HLS 流）。"""
    variants = (media.get("video_info") or {}).get("variants") or []
    result: list[dict[str, Any]] = []
    for variant in variants:
        if not isinstance(variant, dict):
            continue
        url = variant.get("url")
        if not isinstance(url, str) or not url.startswith("http"):
            continue
        content_type = (variant.get("content_type") or "").lower()
        if content_type != "video/mp4" and ".mp4" not in url.split("?")[0]:
            continue
        result.append(variant)
    return sorted(result, key=lambda v: float(v.get("bitrate") or 0), reverse=True)


def _body_target(html: str) -> str | None:
    """从 t.co 的跳转页里抠出目标地址。"""
    match = _META_REFRESH_RE.search(html) or _LOCATION_RE.search(html)
    if not match:
        return None
    return match.group(1).replace("\\/", "/").replace("\\u0026", "&")


async def _expand_short_link(client: httpx.AsyncClient, url: str) -> str:
    """展开 t.co 短链，逐跳校验域名与 IP。"""
    current = url
    for _ in range(config.MAX_REDIRECTS + 1):
        host = (urlsplit(current).hostname or "").lower()
        if not host_in(host, _ALL_HOSTS):
            raise ResolveError(f"短链指向了不支持的域名: {host}")
        # 已经拿到 x.com / twitter.com 正式地址，无需再请求
        if not host_in(host, _SHORT_HOSTS):
            return current
        await assert_safe_url(current)

        response = await client.get(current, headers=_api_headers())
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                raise ResolveError("短链重定向缺少目标地址")
            current = urljoin(current, location)
            continue

        target = _body_target(response.text)
        if target:
            current = urljoin(current, target)
            continue
        return str(response.url)

    raise ResolveError("短链重定向次数过多")


async def _fetch_tweet(client: httpx.AsyncClient, tweet_id: str) -> dict[str, Any]:
    await assert_safe_url(_SYNDICATION_URL)
    response = await client.get(
        _SYNDICATION_URL,
        params={"id": tweet_id, "lang": "en", "token": _token(tweet_id)},
        headers=_api_headers(),
    )
    if response.status_code != 200:
        raise ResolveError(f"推文数据请求失败（HTTP {response.status_code}）")
    try:
        data = response.json()
    except ValueError as exc:
        raise ResolveError("推文数据不是有效 JSON") from exc
    if not isinstance(data, dict):
        raise ResolveError("推文数据格式异常")
    if data.get("__typename") == "TweetTombstone":
        raise ResolveError("该推文不可见（可能已删除、受保护或限制年龄访问）")
    return data


async def _build_result(
    client: httpx.AsyncClient, data: dict[str, Any], tweet_id: str
) -> MediaResult:
    media = next((item for item in _videos(data) if _mp4_variants(item)), None)
    if media is None:
        raise ResolveError("该推文不包含可下载的 mp4 视频（可能是图文、动图或直播）")

    variants = _mp4_variants(media)

    # 只返回实测可播放的直链，避免解析成功但下载 403
    chosen: tuple[str, tuple[int, int] | None] | None = None
    for variant in variants[:4]:
        chosen = await probe_media(client, variant["url"], _MEDIA_HEADERS)
        if chosen:
            break
    if chosen is None:
        raise ResolveError("视频直链均不可用，推文可能已被删除或受地区限制")

    media_url, dimensions = chosen

    info = media.get("video_info") or {}
    text = _TEXT_URL_RE.sub(" ", data.get("text") or "")
    title = re.sub(r"\s+", " ", text).strip() or f"x_{tweet_id}"

    user = data.get("user") or {}
    author = user.get("name") if isinstance(user, dict) else None

    duration_raw = info.get("duration_millis")
    duration = duration_raw / 1000 if isinstance(duration_raw, (int, float)) else None

    cover_url = media.get("media_url_https") or media.get("preview_image_url")

    return MediaResult(
        platform="x",
        title=title,
        media_url=media_url,
        headers=dict(_MEDIA_HEADERS),
        filename=f"{safe_name(title, 'x_video')}.mp4",
        author=author if isinstance(author, str) else None,
        duration=duration,
        cover_url=cover_url if isinstance(cover_url, str) else None,
        quality=f"{dimensions[0]}×{dimensions[1]}" if dimensions else None,
    )


async def resolve(raw_text: str) -> MediaResult:
    url = extract_url(raw_text)
    host = (urlsplit(url).hostname or "").lower()
    if not host_in(host, _ALL_HOSTS):
        raise ResolveError(f"不支持的域名: {host}")

    async with make_client() as client:
        try:
            expanded = url
            if host_in(host, _SHORT_HOSTS):
                expanded = await _expand_short_link(client, url)

            match = _STATUS_RE.search(expanded)
            if not match:
                raise ResolveError("链接中未找到推文 ID")
            tweet_id = match.group(1)

            data = await _fetch_tweet(client, tweet_id)
            return await _build_result(client, data, tweet_id)
        except httpx.HTTPError as exc:
            raise ResolveError(_NETWORK_HINT) from exc
