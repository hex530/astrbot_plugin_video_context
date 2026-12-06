# astrbot_plugin_video_context（视频理解）

> 让模型看懂视频内容
> 版本：1.0.0 ｜ 作者：夕小柠

## 简介

收到视频附件或受支持的视频链接时，插件会自动下载视频、转写音频、抽取关键帧，并把结果作为临时上下文交给模型，让模型能够理解视频里讲了什么、画面里有什么。

## 功能

| 功能 | 说明 |
| --- | --- |
| 直接视频 | 处理聊天中直接发送的视频附件 |
| 链接视频 | 支持 B 站、小红书等链接，域名可在配置中增删 |
| 音频转写 | 调用 ASR 接口把音频转成文字 |
| 关键帧 | 抽取若干帧交给视觉模型描述画面 |
| 限额保护 | 可限制时长、帧数、下载体积与处理超时 |
| 依赖检测 | 依赖 ffmpeg、ffprobe、yt-dlp，路径均可配置 |

## 依赖

- `ffmpeg` / `ffprobe`：音视频处理
- `yt-dlp`：链接视频下载
- 一个可用的 ASR 接口（默认读取 MiMo 插件配置，也可单独填写）

## 安装

1. 把插件目录放到 AstrBot 的 `data/plugins/` 下。
2. 确认服务器已安装 `ffmpeg`、`ffprobe`、`yt-dlp`。
3. 重启 AstrBot，按需填写 ASR 与视觉模型配置。

## 配置

| 配置项 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `enable` | bool | true | 总开关 |
| `auto_direct_video` | bool | true | 处理直接发送的视频 |
| `auto_link_video` | bool | true | 处理视频链接 |
| `link_domains` | string | `bilibili.com,b23.tv,xiaohongshu.com,xhslink.com` | 识别为视频链接的域名，逗号分隔 |
| `max_videos` | int | 1 | 单条消息最多处理几个视频 |
| `max_duration_sec` | int | 120 | 最多处理前多少秒 |
| `max_frames` | int | 3 | 抽取关键帧数量，0 表示只做音频转写 |
| `frame_width` | int | 640 | 关键帧最大宽度 |
| `vision_provider_id` | string | 空 | 关键帧视觉模型渠道 ID，留空则只做音频转写 |
| `vision_prompt` | text | 内置文案 | 关键帧描述提示词 |
| `process_timeout_sec` | int | 120 | 单次视频处理超时 |
| `max_download_mb` | int | 80 | 链接视频最大下载体积（MB） |
| `cookies_file` | string | 空 | yt-dlp cookies 文件路径，部分平台需要登录 Cookie |
| `asr_api_base` / `asr_api_key` / `asr_model` | string | 空 | ASR 接口配置，留空自动读取 MiMo 插件配置 |
| `asr_language` | string | `zh` | 转写语言 |
| `ffmpeg_path` / `ffprobe_path` / `ytdlp_path` | string | 系统路径 | 可执行文件路径 |

## 注意事项

- 小红书等平台可能受风控影响，需要配置 `cookies_file` 才能下载。
- 长视频只处理前 `max_duration_sec` 秒，避免拖慢回复。
- 视频处理会消耗额外的时间与模型调用，建议按需调整限额。

## 作者与反馈

- 作者：夕小柠
- QQ：3678238280
- 插件群：720440381
