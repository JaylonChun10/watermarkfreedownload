"""小红书解析器。

分享短链（xhslink.com）展开后得到笔记页，页面内嵌 window.__INITIAL_STATE__，
其中 note.video 保存了视频流：

  video.consumer.originVideoKey -> 原始视频（最优先，无水印）
  video.media.stream.h264/h265/av1[].masterUrl -> 各编码的播放流

小红书对匿名访问限制较严，若分享链接缺少 xsec_token 或需要登录，
可通过环境变量 WFD_XHS_COOKIE 注入登录态。
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx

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

_SHORT_HOSTS = ("xhslink.com",)
_ALL_HOSTS = ("xiaohongshu.com", "xhslink.com", "rednote.com")
_NOTE_RE = re.compile(r"/(?:explore|discovery/item|item|video)/([0-9a-fA-F]{24})")
_ORIGIN_CDN = "https://sns-video-bd.xhscdn.com/"


def _headers(referer: str = "https://www.xiaohongshu.com/") -> dict[str, str]:
    headers = {
        "User-Agent": config.DESKTOP_UA,
        "Referer": referer,
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept": "text/html,application/json,*/*",
    }
    if config.XHS_COOKIE:
        headers["Cookie"] = config.XHS_COOKIE
    return headers


def _find_note(state: dict, note_id: str) -> dict | None:
    for node in walk_dicts(state):
        if node.get("noteId") == note_id and ("video" in node or "imageList" in node):
            return node
    # 部分版本没有 noteId 字段，退化为结构特征匹配
    for node in walk_dicts(state):
        if "video" in node and ("desc" in node or "title" in node) and "user" in node:
            return node
    return None


def _video_candidates(note: dict) -> list[str]:
    candidates: list[str] = []
    video = note.get("video") or {}

    origin_key = (video.get("consumer") or {}).get("originVideoKey") or video.get("originVideoKey")
    if isinstance(origin_key, str) and origin_key:
        candidates.append(_ORIGIN_CDN + origin_key.lstrip("/"))

    stream = ((video.get("media") or {}).get("stream")) or {}
    for codec in ("h264", "h265", "av1"):
        for item in stream.get(codec) or []:
            if isinstance(item, dict) and isinstance(item.get("masterUrl"), str):
                candidates.append(item["masterUrl"])

    for key in ("masterUrl", "url"):
        if isinstance(video.get(key), str):
            candidates.append(video[key])

    seen: set[str] = set()
    ordered = []
    for item in candidates:
        if item and item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def _first_cover(note: dict) -> str | None:
    for image in note.get("imageList") or []:
        if not isinstance(image, dict):
            continue
        for key in ("urlDefault", "urlPre", "url"):
            value = image.get(key)
            if isinstance(value, str) and value:
                return value
    return None


async def resolve(raw_text: str) -> MediaResult:
    url = extract_url(raw_text)
    host = urlsplit(url).hostname or ""

    async with make_client() as client:
        final = url
        if host_in(host, _SHORT_HOSTS):
            final = await follow_short_link(
                client, url, _ALL_HOSTS, {"User-Agent": config.DESKTOP_UA}
            )

        note_match = _NOTE_RE.search(final) or _NOTE_RE.search(url)
        if not note_match:
            raise ResolveError("无法从链接中识别小红书笔记 ID")
        note_id = note_match.group(1)

        response = await client.get(final, headers=_headers())
        if "/login" in str(response.url):
            raise ResolveError(
                "小红书要求登录后才能访问该笔记（常见于分享链接缺少 xsec_token），"
                "可配置环境变量 WFD_XHS_COOKIE 后重试"
            )

        state = load_script_json(response.text, r"window\.__INITIAL_STATE__")
        if state is None:
            raise ResolveError("小红书页面未返回笔记数据，链接可能已失效")

        note = _find_note(state, note_id)
        if note is None:
            raise ResolveError("未在页面中找到笔记内容，该笔记可能已删除或仅作者可见")

        candidates = _video_candidates(note)
        if not candidates:
            raise ResolveError("该笔记为图文作品，暂不支持下载")

        cdn_headers = {
            "Referer": "https://www.xiaohongshu.com/",
            "User-Agent": config.DESKTOP_UA,
        }
        media_url = None
        dimensions = None
        for candidate in candidates[:4]:
            try:
                probed = await probe_media(client, candidate, cdn_headers)
            except httpx.HTTPError:
                probed = None
            if probed:
                media_url, dimensions = probed
                break
        if media_url is None:
            media_url = candidates[0]

        video = note.get("video") or {}
        duration = (video.get("capa") or {}).get("duration") or video.get("duration")
        title = (note.get("title") or note.get("desc") or "").strip() or f"xhs_{note_id}"
        if len(title) > 80:
            title = title[:80]

        return MediaResult(
            platform="xiaohongshu",
            title=title,
            media_url=media_url,
            headers=cdn_headers,
            filename=f"{safe_name(title, 'xhs_video')}.mp4",
            author=(note.get("user") or {}).get("nickname"),
            duration=float(duration) if isinstance(duration, (int, float)) else None,
            cover_url=_first_cover(note),
            quality=f"{dimensions[0]}×{dimensions[1]}" if dimensions else None,
        )
