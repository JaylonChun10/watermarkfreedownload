"""解析器调度：按域名路由到专用解析器，失败时降级到 yt-dlp。"""

from __future__ import annotations

from urllib.parse import urlsplit

from ..security import assert_safe_url
from . import bilibili, douyin, kuaishou, x, xiaohongshu, ytdlp
from .base import MediaResult, ResolveError, extract_url, host_in

# (域名后缀集合, 专用解析器链)
_ROUTES = (
    (("douyin.com", "iesdouyin.com"), (douyin,)),
    (("bilibili.com", "b23.tv"), (bilibili,)),
    (("xiaohongshu.com", "xhslink.com", "rednote.com"), (xiaohongshu,)),
    (("kuaishou.com", "chenzhongtech.com", "gifshow.com", "kwai.com"), (kuaishou,)),
    (("x.com", "twitter.com", "t.co"), (x,)),
)

# 微信视频号：无公开解析接口，直接给出明确提示，避免无意义的重试
_WECHAT_HOSTS = ("channels.weixin.qq.com",)


async def resolve(raw_input: str) -> MediaResult:
    url = extract_url(raw_input)
    # 任何解析器都不允许直接请求未经校验的地址
    await assert_safe_url(url)

    host = (urlsplit(url).hostname or "").lower()

    if host_in(host, _WECHAT_HOSTS):
        raise ResolveError(
            "微信视频号需要登录态且平台未开放公开解析接口，暂不支持自动下载"
        )

    chain: tuple = ()
    for hosts, resolvers in _ROUTES:
        if host_in(host, hosts):
            chain = resolvers
            break

    errors: list[str] = []
    for resolver in chain:
        try:
            return await resolver.resolve(url)
        except Exception as exc:  # 专用解析器失败时继续尝试兜底
            errors.append(f"{resolver.__name__.split('.')[-1]}: {exc}")

    try:
        return await ytdlp.resolve(url)
    except Exception as exc:
        errors.append(f"ytdlp: {exc}")

    raise ResolveError("解析失败：" + "；".join(errors))
