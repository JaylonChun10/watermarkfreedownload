"""B站解析器。

走公开的 view + playurl 接口：
  view     -> 标题、封面、cid、时长、UP 主
  playurl  -> 单文件直链（fnval=0 渐进式 durl）

说明：B站高画质（1080P 以上）多为 DASH 音视频分离流，需要 ffmpeg 合流，
本解析器只取 durl 里的合流文件；匿名身份通常最高 720P，配置
WFD_BILI_COOKIE 后可拿到登录身份允许的档位。
"""

from __future__ import annotations

import asyncio
import re
from urllib.parse import parse_qs, urlsplit

import httpx

from .. import config
from .base import (
    MediaResult,
    ResolveError,
    extract_url,
    follow_short_link,
    host_in,
    make_client,
    probe_media,
    safe_name,
)

_API_VIEW = "https://api.bilibili.com/x/web-interface/view"
_API_PLAYURL = "https://api.bilibili.com/x/player/playurl"
_BV_RE = re.compile(r"BV[0-9A-Za-z]{10}")
_AV_RE = re.compile(r"/av(\d+)", re.I)

_SHORT_HOSTS = ("b23.tv",)
_ALL_HOSTS = ("bilibili.com", "b23.tv")

_QUALITY = {
    127: "8K",
    126: "杜比视界",
    125: "HDR",
    120: "4K",
    116: "1080P60",
    112: "1080P+",
    80: "1080P",
    74: "720P60",
    64: "720P",
    32: "480P",
    16: "360P",
}


def _headers() -> dict[str, str]:
    headers = {
        "User-Agent": config.DESKTOP_UA,
        "Referer": "https://www.bilibili.com/",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Origin": "https://www.bilibili.com",
    }
    if config.BILI_COOKIE:
        headers["Cookie"] = config.BILI_COOKIE
    return headers


async def _bootstrap(client: httpx.AsyncClient) -> None:
    """先访问首页拿到 buvid3 等基础 Cookie，显著降低风控概率。"""
    try:
        await client.get("https://www.bilibili.com/", headers={"User-Agent": config.DESKTOP_UA})
    except httpx.HTTPError:
        pass


async def _api(client: httpx.AsyncClient, url: str, params: dict) -> dict:
    last_error = "未知错误"
    for attempt in range(3):
        try:
            response = await client.get(url, params=params, headers=_headers())
        except httpx.HTTPError as exc:
            last_error = f"网络错误: {exc}"
        else:
            if response.status_code == 200 and response.text.startswith("{"):
                payload = response.json()
                if payload.get("code") == 0:
                    return payload.get("data") or {}
                last_error = payload.get("message") or f"code={payload.get('code')}"
            else:
                last_error = f"HTTP {response.status_code}"
        # 风控多为瞬时状态，退避后重新引导 Cookie 再试
        await asyncio.sleep(0.6 * (attempt + 1))
        await _bootstrap(client)

    raise ResolveError(f"B站接口请求失败: {last_error}")


def _container(play_url: str, play: dict) -> str:
    """推断真实容器格式。

    注意 B站 playurl 的 data.format 是 "mp4720"/"flv720" 这种复合值，
    直接当扩展名会得到 xxx.mp4720，因此优先看直链本身的扩展名。
    """
    path = urlsplit(play_url).path.lower()
    for ext in ("flv", "mp4", "m4s"):
        if path.endswith("." + ext):
            return ext
    fmt = str(play.get("format") or "")
    return "flv" if fmt.startswith("flv") else "mp4"


async def resolve(raw_text: str) -> MediaResult:
    url = extract_url(raw_text)
    host = urlsplit(url).hostname or ""

    async with make_client() as client:
        await _bootstrap(client)

        final = url
        if host_in(host, _SHORT_HOSTS):
            final = await follow_short_link(client, url, _ALL_HOSTS)

        bv_match = _BV_RE.search(final)
        av_match = _AV_RE.search(urlsplit(final).path)
        if bv_match:
            params: dict = {"bvid": bv_match.group(0)}
        elif av_match:
            params = {"aid": int(av_match.group(1))}
        else:
            raise ResolveError("无法从链接中识别 B站视频 ID（BV/av 号）")

        view = await _api(client, _API_VIEW, params)
        bvid = view.get("bvid") or (bv_match.group(0) if bv_match else "")

        query = parse_qs(urlsplit(final).query)
        try:
            page_index = max(1, int((query.get("p") or ["1"])[0]))
        except ValueError:
            page_index = 1

        pages = view.get("pages") or []
        cid = view.get("cid")
        title = view.get("title") or "bilibili"
        if pages:
            index = min(page_index, len(pages)) - 1
            cid = pages[index].get("cid") or cid
            part = pages[index].get("part")
            if len(pages) > 1 and part:
                title = f"{title} - P{index + 1} {part}"

        play = await _api(
            client,
            _API_PLAYURL,
            {"bvid": bvid, "cid": cid, "qn": 80, "fnval": 0, "fnver": 0, "fourk": 1},
        )
        durl = play.get("durl") or []
        if not durl:
            raise ResolveError(
                "B站未返回可直接下载的合流文件（该视频只有 DASH 分离流，"
                "需配置 WFD_BILI_COOKIE 或部署 ffmpeg 合流）"
            )

        media_url = durl[0].get("url")
        if not media_url:
            raise ResolveError("B站未返回有效直链")

        cdn_headers = {
            "Referer": "https://www.bilibili.com/",
            "User-Agent": config.DESKTOP_UA,
        }
        dimensions = None
        probed = await probe_media(client, media_url, cdn_headers)
        if probed:
            media_url, dimensions = probed

        quality = _QUALITY.get(play.get("quality"))
        if not quality and dimensions:
            quality = f"{dimensions[0]}×{dimensions[1]}"
        if quality and dimensions and "×" not in quality:
            quality = f"{quality} · {dimensions[0]}×{dimensions[1]}"

        cover = view.get("pic")
        if isinstance(cover, str) and cover.startswith("http://"):
            cover = "https://" + cover[len("http://"):]

        author_obj = view.get("owner") or {}
        duration = view.get("duration")
        container = _container(media_url, play)

        return MediaResult(
            platform="bilibili",
            title=title,
            media_url=media_url,
            headers=cdn_headers,
            filename=f"{safe_name(title, 'bilibili')}.{container}",
            author=author_obj.get("name"),
            duration=duration if isinstance(duration, (int, float)) else None,
            cover_url=cover if isinstance(cover, str) else None,
            quality=quality,
        )
