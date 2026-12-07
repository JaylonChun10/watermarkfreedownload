"""yt-dlp 通用解析器：覆盖 YouTube / TikTok / Twitter / B站 等主流站点。

注意：yt-dlp 输出 DASH 分离流（音视频分开）时无法直接给出单一 mp4 直链，
这里只挑选已合流的渐进式格式。需要最高画质时应改为后端调用 ffmpeg 合流。
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from .. import config
from .base import MediaResult, ResolveError

_YDl_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "skip_download": True,
    "noplaylist": True,
    "socket_timeout": 20,
    "extract_flat": False,
}


def _safe_name(title: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", title).strip(" .")
    return name[:80] or "video"


def _pick_progressive(info: dict[str, Any]) -> dict[str, Any] | None:
    best: dict[str, Any] | None = None
    best_score = (-1.0, -1.0)
    for fmt in info.get("formats") or []:
        url = fmt.get("url")
        if not isinstance(url, str) or not url.startswith("http"):
            continue
        if fmt.get("vcodec") in (None, "none") or fmt.get("acodec") in (None, "none"):
            continue
        if fmt.get("protocol") not in (None, "http", "https"):
            continue
        score = (float(fmt.get("height") or 0), float(fmt.get("tbr") or 0))
        if score > best_score:
            best, best_score = fmt, score
    return best


_NETWORK_HINTS = ("Domain Not Found", "timed out", "getaddrinfo", "nodename", "Connection refused")


def _pick_thumbnail(info: dict[str, Any]) -> str | None:
    """取封面。

    部分提取器（如 Twitter/x.com）只返回 thumbnails 列表而不给 thumbnail，
    这里统一兜底，并按面积挑最大的一张。
    """
    url = info.get("thumbnail")
    if isinstance(url, str) and url.startswith("http"):
        return url

    candidates = [
        t for t in (info.get("thumbnails") or [])
        if isinstance(t, dict) and isinstance(t.get("url"), str) and t["url"].startswith("http")
    ]
    if not candidates:
        return None
    best = max(candidates, key=lambda t: (t.get("width") or 0) * (t.get("height") or 0))
    return best["url"]


def _extract_sync(url: str) -> MediaResult:
    try:
        import yt_dlp
    except ImportError as exc:  # pragma: no cover
        raise ResolveError("未安装 yt-dlp，无法解析该平台") from exc

    try:
        opts = dict(_YDl_OPTS)
        if config.HTTP_PROXY:
            opts["proxy"] = config.HTTP_PROXY
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:  # yt-dlp 抛出的异常类型很杂
        text = str(exc)
        if any(hint in text for hint in _NETWORK_HINTS):
            raise ResolveError(
                "无法连接该站点（x.com / YouTube 等境外平台通常需要代理）。"
                "请设置环境变量 WFD_PROXY=http://127.0.0.1:端口 后重启服务"
            ) from exc
        raise ResolveError(f"yt-dlp 解析失败: {text}") from exc

    if not isinstance(info, dict):
        raise ResolveError("yt-dlp 未返回有效信息")
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise ResolveError("播放列表为空")
        info = entries[0]

    fmt = _pick_progressive(info)
    media_url = fmt.get("url") if fmt else info.get("url")
    if not isinstance(media_url, str) or not media_url.startswith("http"):
        raise ResolveError("该作品未提供可直接下载的合流格式（可能需要 ffmpeg 合流）")

    title = info.get("title") or info.get("id") or "video"
    ext = (fmt or {}).get("ext") or info.get("ext") or "mp4"

    headers = dict((fmt or {}).get("http_headers") or {})
    if info.get("http_headers"):
        headers = {**info["http_headers"], **headers}
    # 过短的 UA（如裸 "Mozilla/5.0"）容易被图片 CDN 拒绝，统一换成完整桌面 UA
    if len(headers.get("User-Agent") or "") < 40:
        headers["User-Agent"] = config.DESKTOP_UA

    quality = None
    if fmt and fmt.get("height"):
        quality = f"{fmt['height']}p"

    return MediaResult(
        platform=info.get("extractor_key") or info.get("extractor") or "generic",
        title=title,
        media_url=media_url,
        headers=headers,
        filename=f"{_safe_name(title)}.{ext}",
        author=info.get("uploader") or info.get("channel"),
        duration=info.get("duration"),
        cover_url=_pick_thumbnail(info),
        quality=quality,
    )


async def resolve(url: str) -> MediaResult:
    return await asyncio.to_thread(_extract_sync, url)
