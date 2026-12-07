"""下载代理：把远端直链以流的方式中转给浏览器。

为什么必须代理而不是把直链丢给前端：
1. 平台 CDN 普遍校验 Referer / UA，直连 403；
2. 直链带签名且有时效，暴露后会被盗链；
3. 需要附加 Content-Disposition 才能正确命名文件。
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import AsyncIterator
from urllib.parse import urljoin

import httpx
from fastapi import HTTPException

from . import config
from .security import UnsafeURLError, assert_safe_url

# 可续传的网络异常：连接被重置、读取超时、对端提前关闭等
_RESUMABLE_ERRORS = (httpx.TransportError,)

logger = logging.getLogger(__name__)


@dataclass
class ProxyTarget:
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    filename: str = "video.mp4"
    inline: bool = False
    expires_at: float = 0.0


class TokenStore:
    """进程内短时凭证表：token -> 真实直链。

    直链只存在于服务端，前端拿不到，从源头杜绝盗链与直链扩散。
    单机 MVP 足够；多实例部署时替换为 Redis 即可。
    """

    def __init__(self, ttl: float) -> None:
        self._ttl = ttl
        self._items: dict[str, ProxyTarget] = {}

    def put(self, target: ProxyTarget) -> str:
        self._purge()
        token = secrets.token_urlsafe(24)
        target.expires_at = time.time() + self._ttl
        self._items[token] = target
        return token

    def get(self, token: str) -> ProxyTarget | None:
        self._purge()
        target = self._items.get(token)
        if target and target.expires_at > time.time():
            return target
        return None

    def _purge(self) -> None:
        now = time.time()
        expired = [k for k, v in self._items.items() if v.expires_at <= now]
        for k in expired:
            self._items.pop(k, None)


async def _open_with_redirects(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
) -> tuple[httpx.Response, str]:
    """手动跟随重定向，并对每一跳重新做 SSRF 校验。"""
    current = url
    for _ in range(config.MAX_REDIRECTS + 1):
        await assert_safe_url(current)
        request = client.build_request("GET", current, headers=headers)
        response = await client.send(request, stream=True)

        if response.is_redirect:
            location = response.headers.get("location")
            await response.aclose()
            if not location:
                raise HTTPException(status_code=502, detail="远端返回空重定向")
            current = urljoin(current, location)
            continue

        return response, current

    raise HTTPException(status_code=502, detail="重定向次数过多")


async def open_media_stream(
    target: ProxyTarget, range_header: str | None
) -> tuple[httpx.Response, AsyncIterator[bytes]]:
    """打开远端媒体流，返回 (响应头来源, 字节迭代器)。"""
    timeout = httpx.Timeout(
        connect=config.HTTP_CONNECT_TIMEOUT,
        read=config.HTTP_READ_TIMEOUT,
        write=config.HTTP_READ_TIMEOUT,
        pool=config.HTTP_CONNECT_TIMEOUT,
    )
    client = httpx.AsyncClient(
        timeout=timeout, follow_redirects=False, trust_env=False, proxy=config.HTTP_PROXY
    )

    headers = {
        "User-Agent": config.DESKTOP_UA,
        "Accept": "*/*",
        **target.headers,
    }
    if range_header:
        headers["Range"] = range_header

    try:
        response, _ = await _open_with_redirects(client, target.url, headers)
    except UnsafeURLError as exc:
        await client.aclose()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(status_code=502, detail=f"拉取远端视频失败: {exc}") from exc

    if response.status_code >= 400:
        status = response.status_code
        logger.warning("上游拒绝: HTTP %s %s", status, target.url[:120])
        await response.aclose()
        await client.aclose()
        raise HTTPException(status_code=502, detail=f"远端响应异常: HTTP {status}")

    start_offset = _range_start(range_header)

    async def body() -> AsyncIterator[bytes]:
        received = start_offset
        current = response
        retries = 0
        try:
            while True:
                # 续传时若服务端忽略 Range 返回 200，需要手动跳过已发送的字节
                skip = received if (received and current.status_code == 200) else 0
                interrupted = False

                try:
                    async for chunk in current.aiter_raw():
                        if skip:
                            if len(chunk) <= skip:
                                skip -= len(chunk)
                                continue
                            chunk = chunk[skip:]
                            skip = 0
                        received += len(chunk)
                        if received > config.MAX_DOWNLOAD_BYTES:
                            raise HTTPException(status_code=413, detail="文件超过大小上限")
                        yield chunk
                except _RESUMABLE_ERRORS:
                    interrupted = True
                finally:
                    await current.aclose()

                if not interrupted:
                    return

                retries += 1
                if retries > config.STREAM_RETRIES:
                    raise HTTPException(
                        status_code=502, detail="上游连接多次中断，请重新解析后重试"
                    )

                # 带上已接收的偏移续传，避免整段重下
                retry_headers = {**headers, "Range": f"bytes={received}-"}
                current = None
                for open_attempt in range(config.STREAM_RETRIES):
                    try:
                        current, _ = await _open_with_redirects(
                            client, target.url, retry_headers
                        )
                        break
                    except _RESUMABLE_ERRORS:
                        await asyncio.sleep(0.4 * (open_attempt + 1))
                if current is None:
                    raise HTTPException(status_code=502, detail="上游连接中断且无法续传")
                if current.status_code == 416:  # 已经传完
                    await current.aclose()
                    return
                if current.status_code >= 400:
                    status = current.status_code
                    await current.aclose()
                    raise HTTPException(
                        status_code=502, detail=f"续传失败: HTTP {status}"
                    )
        finally:
            await client.aclose()

    return response, body()


def _range_start(range_header: str | None) -> int:
    """从 Range 头解析出起始字节，用于续传时对齐偏移。"""
    if not range_header:
        return 0
    match = re.match(r"bytes=(\d+)-", range_header.strip())
    return int(match.group(1)) if match else 0
