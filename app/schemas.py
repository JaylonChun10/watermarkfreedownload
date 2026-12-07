"""接口出入参模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ParseRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048, description="视频分享链接或分享文案")


class ResolvedMedia(BaseModel):
    """对外返回的解析结果（不包含真实直链，只给带签名的代理地址）。"""

    platform: str
    title: str
    author: str | None = None
    duration: float | None = Field(None, description="秒")
    cover_url: str | None = None
    download_url: str
    filename: str
    quality: str | None = None
