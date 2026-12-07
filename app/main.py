"""FastAPI 应用入口。"""

from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import config
from .rate_limit import RateLimiter
from .resolvers import resolve
from .resolvers.base import ResolveError
from .schemas import ParseRequest, ResolvedMedia
from .security import UnsafeURLError
from .stream import ProxyTarget, TokenStore, open_media_stream

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("wfd")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

app = FastAPI(title="无水印视频下载", version="1.0.0", docs_url="/api/docs")
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

_store = TokenStore(ttl=config.DOWNLOAD_TOKEN_TTL)
_limiter = RateLimiter(config.RATE_LIMIT_CALLS, config.RATE_LIMIT_WINDOW)


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _content_disposition(filename: str, inline: bool = False) -> str:
    fallback = filename.encode("ascii", "ignore").decode() or "video.mp4"
    fallback = fallback.replace('"', "")
    disposition = "inline" if inline else "attachment"
    return f'{disposition}; filename="{fallback}"; filename*=UTF-8\'\'{quote(filename)}'


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/parse", response_model=ResolvedMedia)
async def parse(payload: ParseRequest, request: Request) -> ResolvedMedia:
    if not _limiter.allow(_client_ip(request)):
        raise HTTPException(status_code=429, detail="请求过于频繁，请稍后再试")

    try:
        media = await resolve(payload.url)
    except ResolveError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except UnsafeURLError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # 兜底，避免把栈信息暴露给前端
        logger.exception("解析异常: %s", exc)
        raise HTTPException(status_code=500, detail="解析失败，请稍后重试") from exc

    token = _store.put(
        ProxyTarget(url=media.media_url, headers=media.headers, filename=media.filename)
    )

    cover_url = None
    if media.cover_url:
        cover_token = _store.put(
            ProxyTarget(
                url=media.cover_url,
                # 各平台图片防盗链规则不同，必须沿用该平台解析出的 Referer/UA
                headers=dict(media.headers),
                filename="cover.jpg",
                inline=True,
            )
        )
        cover_url = f"/api/cover/{cover_token}"

    return ResolvedMedia(
        platform=media.platform,
        title=media.title,
        author=media.author,
        duration=media.duration,
        cover_url=cover_url,
        download_url=f"/api/download/{token}",
        filename=media.filename,
        quality=media.quality,
    )


@app.get("/api/download/{token}")
async def download(token: str, request: Request) -> StreamingResponse:
    target = _store.get(token)
    if target is None:
        raise HTTPException(status_code=404, detail="下载链接已过期，请重新解析")

    response, body = await open_media_stream(target, request.headers.get("range"))
    headers = {
        "Content-Disposition": _content_disposition(target.filename),
        "Accept-Ranges": response.headers.get("accept-ranges", "bytes"),
        "Cache-Control": "no-store",
    }
    for name in ("content-length", "content-range"):
        if name in response.headers:
            headers[name.title()] = response.headers[name]

    return StreamingResponse(
        body,
        status_code=response.status_code,
        media_type=response.headers.get("content-type", "application/octet-stream"),
        headers=headers,
    )


@app.get("/api/cover/{token}")
async def cover(token: str, request: Request) -> StreamingResponse:
    target = _store.get(token)
    if target is None:
        raise HTTPException(status_code=404, detail="封面已过期")

    response, body = await open_media_stream(target, None)

    # 上游若返回防盗链页面/错误页，按失败处理，避免前端显示裂图
    content_type = (response.headers.get("content-type") or "").lower()
    if not content_type.startswith("image/"):
        await response.aclose()
        logger.warning("封面非图片响应: %s -> %s", target.url[:80], content_type or "unknown")
        raise HTTPException(status_code=502, detail="封面地址返回了非图片内容")

    return StreamingResponse(
        body,
        status_code=response.status_code,
        media_type=content_type,
        headers={
            "Content-Disposition": _content_disposition(target.filename, inline=True),
            "Cache-Control": "private, max-age=300",
        },
    )
