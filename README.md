# 无水印视频下载

一个自部署的多平台视频解析与下载服务。粘贴分享链接即可获得平台原始直链，支持透明代理下载、断点续传与 SSRF 防护。

> 仅用于个人学习与研究，请勿用于商业用途或大规模抓取。下载内容的版权归原作者所有。

---

## 功能特性

- **多平台解析**：抖音、B站、小红书、快手、X（Twitter）专用解析器，YouTube 等站点由 yt-dlp 兜底
- **无水印直链**：抖音 `playwm → play`、小红书取 `originVideoKey`、快手优先 `mainMvUrls`
- **X（Twitter）支持**：调用公开 syndication 接口取回推文数据，直选最高码率 mp4，兼容 `x.com`、`twitter.com` 与 `t.co` 短链
- **真实分辨率校验**：拉取文件头并解析 MP4 `tkhd`，返回真实宽高而非参数猜测
- **透明代理下载**：直链只留在服务端，前端只拿到短时效令牌；支持 `Range`，可拖动进度条
- **断点续传**：上游 CDN 中途断流时自动用 `Range` 续传，最多重试 3 次
- **SSRF 防护**：协议 / 主机名 / IP 字面量 / DNS 解析结果四层校验，重定向逐跳复检
- **限流**：单 IP 每分钟最多 10 次解析
- **单文件上限**：800 MB
- **响应式前端**：浅色 Linear 风格，桌面 / 平板 / 手机均适配

---

## 支持平台

| 平台 | 入口链接示例 | 实现方式 | 备注 |
|---|---|---|---|
| 抖音 | `v.douyin.com/xxx`、分享文案 | 专用解析器 | 自动提升到 1080P 转码流 |
| B站 | `bilibili.com/video/BVxxx`、`b23.tv/xxx` | 专用解析器 | 支持 BV/av、多 P |
| 小红书 | `xhslink.com/xxx`、`xiaohongshu.com/explore/xxx` | 专用解析器 | 仅视频笔记，图文不支持 |
| 快手 | `v.kuaishou.com/xxx`、`kuaishou.com/short-video/xxx` | 专用解析器 | 优先无水印 `mainMvUrls` |
| X（Twitter） | `x.com/用户名/status/xxx`、`twitter.com/...`、`t.co/xxx` | 专用解析器 | 直取最高码率 mp4；仅公开推文 |
| YouTube 等 | 标准视频页 | yt-dlp | 境外站点需配置代理 |

**微信视频号不支持**：平台没有公开媒体接口，需要登录态且未开放解析能力。

---

## 快速开始

### 环境要求

- Python 3.11+
- 可访问目标平台 CDN 的网络

### 安装与运行

```bash
python -m pip install -r requirements.txt
python run.py
```

打开 <http://127.0.0.1:8000> 即可使用。

如果需要访问境外站点，启动前显式指定代理：

```powershell
# PowerShell
$env:WFD_PROXY="http://127.0.0.1:7890"
python run.py
```

```bash
# bash
export WFD_PROXY="http://127.0.0.1:7890"
python run.py
```

> 服务端**不继承系统代理**（`trust_env=False`）。系统代理常指向调试端口，无脑继承会导致所有请求失败，因此代理必须显式配置。

---

## 环境变量

| 变量 | 作用 | 默认 |
|---|---|---|
| `WFD_PROXY` | 出站 HTTP 代理，如 `http://127.0.0.1:7890` | 直连 |
| `WFD_BILI_COOKIE` | B站登录 Cookie，用于提升清晰度 | 匿名 |
| `WFD_XHS_COOKIE` | 小红书登录 Cookie | 匿名 |
| `WFD_KS_COOKIE` | 快手登录 Cookie | 匿名 |

Cookie 只从环境变量读取，不会写入代码或日志。

---

## 项目结构

```
.
├── app/
│   ├── main.py              # FastAPI 入口与路由
│   ├── config.py            # 全局配置（超时、上限、白名单、Cookie）
│   ├── security.py          # SSRF 校验（协议/主机/IP/DNS）
│   ├── stream.py            # 下载令牌存储、重定向跟随、断点续传
│   ├── rate_limit.py        # 基于 IP 的滑动窗口限流
│   ├── schemas.py           # 请求/响应模型
│   └── resolvers/
│       ├── __init__.py      # 域名路由与降级链
│       ├── base.py          # 公共契约、短链展开、媒体探测
│       ├── douyin.py        # 抖音
│       ├── bilibili.py      # B站
│       ├── xiaohongshu.py   # 小红书
│       ├── kuaishou.py      # 快手
│       ├── x.py             # X（Twitter）
│       └── ytdlp.py         # 通用兜底
├── web/
│   ├── index.html           # 首页
│   ├── style.css            # 设计系统与页面样式
│   └── app.js               # 解析交互与下载状态
├── requirements.txt
├── run.py                   # 本地启动入口
└── .gitignore
```

---

## API

### `POST /api/parse`

解析视频链接。

```bash
curl -X POST http://127.0.0.1:8000/api/parse \
  -H "Content-Type: application/json" \
  -d '{"url":"https://v.douyin.com/xxxxxx/"}'
```

X（Twitter）同样走该接口，支持推文链接与短链：

```bash
curl -X POST http://127.0.0.1:8000/api/parse \
  -H "Content-Type: application/json" \
  -d '{"url":"https://x.com/用户名/status/1234567890"}'
```

响应：

```json
{
  "platform": "douyin",
  "title": "视频标题",
  "author": "作者昵称",
  "duration": 164.42,
  "cover_url": "/api/cover/TOKEN",
  "download_url": "/api/download/TOKEN",
  "filename": "视频标题.mp4",
  "quality": "1080×1920"
}
```

错误码：

| 状态码 | 含义 |
|---|---|
| 422 | 链接无法解析（不支持、失效、需登录等），`detail` 为中文原因 |
| 429 | 触发限流（默认 10 次 / 分钟 / IP） |
| 400 | 链接未通过安全校验（内网地址、非法协议等） |

### `GET /api/download/{token}`

流式下载视频。令牌默认 10 分钟有效，支持 `Range` 请求（206）。

### `GET /api/cover/{token}`

代理视频封面，沿用对应平台的 `Referer` / `UA`，规避图片防盗链。

### `GET /api/health`

健康检查，返回 `{"status": "ok"}`。

交互式接口文档：<http://127.0.0.1:8000/api/docs>

---

## 请求流程

```
浏览器 ──POST /api/parse──▶ 解析器路由
                              │
                              ├─ 专用解析器（抖音/B站/小红书/快手/X）
                              └─ yt-dlp 兜底
                              │
                              ▼
                        校验直链 + 读取真实分辨率
                              │
                              ▼
                   生成短时效 token（真实直链不出服务端）
                              │
浏览器 ◀── download_url ──────┘
   │
   └─ GET /api/download/{token} ──▶ 带平台请求头流式转发（断流自动续传）
```

---

## 安全设计

- **SSRF 防护**：只允许 `http/https`；拒绝携带账号密码的 URL；拒绝 localhost、内网与保留地址的字面量及 DNS 解析结果；重定向每一跳都重新校验
- **不暴露直链**：返回给前端的只是服务端内存中的一次性令牌
- **令牌时效**：默认 600 秒
- **限流**：滑动窗口，单 IP 10 次 / 60 秒
- **资源上限**：单文件 800 MB，分享页 HTML 4 MB
- **无密钥入库**：代理与登录态全部来自环境变量

---

## 已知限制

1. **B站匿名最高 720P**。1080P 以上为 DASH 音视频分离流，需要 ffmpeg 合流；本项目只取合流单文件。配置 `WFD_BILI_COOKIE` 可提升可用档位。
2. **小红书仅支持视频笔记**，图文笔记会返回明确提示。
3. **x.com / YouTube 需要代理**。X 的解析接口与封面 / 视频分属 `cdn.syndication.twimg.com`、`pbs.twimg.com`、`video.twimg.com`，代理规则需覆盖 `*.twimg.com` 等资源域；`t.co → x.com` 跳转也需可达。
4. **X（Twitter）仅取推文中的第一个视频**。多视频推文当前只返回首个 mp4；若推文只提供 HLS 流，会降级给 yt-dlp 处理。
5. **作者烧录水印无法去除**。平台水印（可剥离图层）可以去掉；若作者在投稿时勾选「添加水印」，昵称与 logo 已烧进像素，任何工具都无法无损还原。
6. **`hidden` 类前端细节**：组件级 `display` 会覆盖 `[hidden]`，样式表已统一兜底。

---

## 常见问题

**Q：解析失败怎么办？**
先确认链接可公开访问；境外站点检查 `WFD_PROXY`；B站 触发风控可稍后重试或配置 Cookie。

**Q：下载中途断开？**
代理层已实现 `Range` 续传，重新点击下载即可从断点继续。若令牌过期，请重新解析。

**Q：为什么不提供多档画质选择？**
当前返回平台允许的最高可用档位。多档切换需要后端额外拉取并合流，未在本次范围内实现。

**Q：会上传或保存我的视频吗？**
不会。文件由浏览器直接从源站拉取，服务端只做转发。

---

## 免责声明

本项目仅供技术学习与研究使用。请遵守目标平台的服务条款与当地法律法规，不要用于商业用途、批量抓取或二次分发。因使用本项目产生的一切后果由使用者自行承担。
