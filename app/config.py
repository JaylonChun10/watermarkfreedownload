"""全局配置。所有魔法数字与域名白名单集中在此，便于审计。"""

from __future__ import annotations

import os

# ---- 出站代理 ----
# 服务端默认直连，不继承桌面系统代理（系统代理常指向沙箱/调试端口，会导致全部请求失败）。
# 需要科学上网或企业代理时，显式设置环境变量 WFD_PROXY=http://127.0.0.1:7890
HTTP_PROXY: str | None = os.getenv("WFD_PROXY") or None

# ---- 可选登录态 ----
# 留空则匿名解析。匿名可拿到平台允许的最高档位，登录后通常能提升清晰度。
BILI_COOKIE: str | None = os.getenv("WFD_BILI_COOKIE") or None
XHS_COOKIE: str | None = os.getenv("WFD_XHS_COOKIE") or None
KS_COOKIE: str | None = os.getenv("WFD_KS_COOKIE") or None

# ---- 网络身份 ----
# 移动端 UA：抖音分享页只对移动端 UA 返回完整的内嵌 JSON
MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
    "Mobile/15E148 Safari/604.1"
)
DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# ---- 超时（秒）----
HTTP_CONNECT_TIMEOUT = 10.0
HTTP_READ_TIMEOUT = 30.0
PARSE_TIMEOUT = 15.0

# ---- 资源上限 ----
MAX_REDIRECTS = 5
MAX_DOWNLOAD_BYTES = 800 * 1024 * 1024  # 单文件 800MB 上限，防止被当免费图床
MAX_SHARE_PAGE_BYTES = 4 * 1024 * 1024  # 分享页 HTML 上限
# 上游 CDN 中途断流时的续传次数（B站 PCDN 节点经常在几百 KB 处掉线）
STREAM_RETRIES = 3

# ---- 下载凭证有效期（秒）----
DOWNLOAD_TOKEN_TTL = 600

# ---- 限流：每个 IP 在窗口内允许的解析次数 ----
RATE_LIMIT_CALLS = 10
RATE_LIMIT_WINDOW = 60.0

# ---- 平台域名白名单 ----
# 仅这些域名允许作为「分享链接」入口被跟随重定向，避免解析器成为通用 SSRF 跳板
DOUYIN_SHARE_HOSTS = {
    "v.douyin.com",
    "www.douyin.com",
    "douyin.com",
    "www.iesdouyin.com",
    "iesdouyin.com",
    "m.douyin.com",
}

# 无水印直链所在的 CDN 域名后缀（抖音系）
DOUYIN_MEDIA_HOST_SUFFIXES = (
    ".douyin.com",
    ".iesdouyin.com",
    ".snssdk.com",
    ".douyinvod.com",
    ".douyinpic.com",
    ".bytecdn.cn",
    ".bytedance.com",
    ".pstatp.com",
    ".ixigua.com",
)

# 允许的端口：不限制。部分平台 CDN（如 B站 PCDN）使用 4483 等非标准端口，
# 真正的 SSRF 风险由「禁止内网/保留 IP」兜底，端口白名单只会误伤合法链路。
