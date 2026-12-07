"""快手解析器。

分享链接（v.kuaishou.com）展开后拿到作品 ID，再用移动端分享页
（v.m.chenzhongtech.com/fw/photo/{id}）读取 window.INIT_STATE：

  photo.mainMvUrls[].url -> 多路 CDN 直链（无水印）
  photo.photoUrl         -> 主播放地址

快手风控较严，若返回空数据通常需要配置 WFD_KS_COOKIE 或稍后重试。
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from .. import config
from .base import (
    MediaResult,
    ResolveError,
    extract_url,
    follow_short_link,
    host_in,
    load_script_json,
    make_client,
    probe_media,
    safe_name,
    walk_dicts,
)

_SHORT_HOSTS = ("v.kuaishou.com", "k.kwai.com", "v.kwai.com")
_ALL_HOSTS = ("kuaishou.com", "chenzhongtech.com", "gifshow.com", "kwai.com")
_PHOTO_RE = re.compile(r"/(?:short-video|fw/photo|photo)/([0-9A-Za-z_-]{6,})")
_MOBILE_HOST = "https://v.m.chenzhongtech.com"


def _headers(referer: str = "https://www.kuaishou.com/") -> dict[str, str]:
    headers = {
        "User-Agent": config.MOBILE_UA,
        "Referer": referer,
        "Accept": "text/html,application/xhtml+xml,*/*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    if config.KS_COOKIE:
        headers["Cookie"] = config.KS_COOKIE
    return headers


def _find_photo(state: dict) -> dict | None:
    for node in walk_dicts(state):
        if node.get("mainMvUrls") or node.get("photoUrl"):
            return node
    return None


def _video_candidates(photo: dict) -> list[str]:
    candidates: list[str] = []
    for item in photo.get("mainMvUrls") or []:
        if isinstance(item, dict) and isinstance(item.get("url"), str):
            candidates.append(item["url"])
    photo_url = photo.get("photoUrl")
    if isinstance(photo_url, str) and photo_url:
        candidates.append(photo_url)
    if isinstance(photo_url, list):
        candidates.extend(u for u in photo_url if isinstance(u, str))

    seen: set[str] = set()
    ordered = []
    for item in candidates:
        if item and item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def _first_cover(photo: dict) -> str | None:
    for item in photo.get("coverUrls") or []:
        if isinstance(item, dict) and isinstance(item.get("url"), str):
            return item["url"]
    cover = photo.get("coverUrl")
    return cover if isinstance(cover, str) else None


async def resolve(raw_text: str) -> MediaResult:
    url = extract_url(raw_text)
    host = urlsplit(url).hostname or ""

    async with make_client() as client:
        final = url
        if host_in(host, _SHORT_HOSTS):
            final = await follow_short_link(client, url, _ALL_HOSTS, _headers())

        photo_match = _PHOTO_RE.search(final) or _PHOTO_RE.search(url)
        if not photo_match:
            raise ResolveError("无法从链接中识别快手作品 ID")
        photo_id = photo_match.group(1)

        page_url = f"{_MOBILE_HOST}/fw/photo/{photo_id}"
        response = await client.get(page_url, headers=_headers())

        state = load_script_json(response.text, r"window\.INIT_STATE")
        if state is None:
            state = load_script_json(response.text, r"window\.__APOLLO_STATE__")
        if state is None:
            raise ResolveError("快手页面未返回作品数据，链接可能已过期或需要登录")

        photo = _find_photo(state)
        if photo is None:
            raise ResolveError("未在页面中找到视频信息，作品可能已删除或仅作者可见")

        candidates = _video_candidates(photo)
        if not candidates:
            raise ResolveError("该作品不包含可下载的视频流")

        cdn_headers = {
            "Referer": "https://www.kuaishou.com/",
            "User-Agent": config.DESKTOP_UA,
        }
        media_url = None
        dimensions = None
        for candidate in candidates[:4]:
            probed = await probe_media(client, candidate, cdn_headers)
            if probed:
                media_url, dimensions = probed
                break
        if media_url is None:
            media_url = candidates[0]

        duration_raw = photo.get("duration")
        duration = None
        if isinstance(duration_raw, (int, float)):
            duration = duration_raw / 1000 if duration_raw > 1000 else float(duration_raw)

        title = (photo.get("caption") or "").strip() or f"kuaishou_{photo_id}"
        if len(title) > 80:
            title = title[:80]

        return MediaResult(
            platform="kuaishou",
            title=title,
            media_url=media_url,
            headers=cdn_headers,
            filename=f"{safe_name(title, 'kuaishou_video')}.mp4",
            author=photo.get("userName") or photo.get("userEid"),
            duration=duration,
            cover_url=_first_cover(photo),
            quality=f"{dimensions[0]}×{dimensions[1]}" if dimensions else None,
        )
