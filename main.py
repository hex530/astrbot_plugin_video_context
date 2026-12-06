from __future__ import annotations

import asyncio
import base64
import glob
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

import aiohttp

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Video
from astrbot.api.star import Context, Star, register
from astrbot.core.agent.message import TextPart

PLUGIN_NAME = "astrbot_plugin_video_context"
MIMO_CONFIG = "/AstrBot/data/config/astrbot_plugin_mimostt_config.json"

URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
DEFAULT_DOMAINS = (
    "bilibili.com",
    "b23.tv",
    "xiaohongshu.com",
    "xhslink.com",
)


@register(
    PLUGIN_NAME,
    "夕小柠",
    "通用视频理解：下载/读取视频，转写音频并抽取关键帧给模型看",
    "1.0.0",
)
class VideoContextPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config

    # ---------- 配置 ----------

    def _c(self, key: str, default=None):
        try:
            value = self.config.get(key, default)
        except Exception:
            value = default
        return default if value is None else value

    def _domains(self) -> tuple[str, ...]:
        raw = str(self._c("link_domains", "") or "")
        if not raw.strip():
            return DEFAULT_DOMAINS
        parts = [p.strip().lower() for p in re.split(r"[,，\s]+", raw) if p.strip()]
        return tuple(parts) or DEFAULT_DOMAINS

    def _asr_config(self) -> tuple[str, str, str, str]:
        base = str(self._c("asr_api_base", "") or "").strip().rstrip("/")
        key = str(self._c("asr_api_key", "") or "").strip()
        model = str(self._c("asr_model", "") or "").strip()
        lang = str(self._c("asr_language", "zh") or "zh").strip() or "zh"
        if not (base and key and model):
            try:
                conf = json.load(open(MIMO_CONFIG, encoding="utf-8-sig"))
                base = base or str(conf.get("api_base") or "").rstrip("/")
                key = key or str(conf.get("api_key") or "")
                model = model or str(conf.get("model") or "")
                if not self._c("asr_model", ""):
                    lang = str(conf.get("language") or lang)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[视频理解] 读取 ASR 配置失败: {exc}")
        # MiMo 插件里的 model 有时被填成了聊天模型；ASR 只认 *asr* 模型。
        if model and "asr" not in model.lower():
            model = "mimo-v2.5-asr"
        return base, key, model, lang

    # ---------- 主流程 ----------

    @filter.on_llm_request()
    async def on_llm_request(self, event: AstrMessageEvent, req):
        if not bool(self._c("enable", True)):
            return
        if event.get_extra("video_context_attempted"):
            return
        try:
            event.set_extra("video_context_attempted", True)
            sources = await self._collect_sources(event)
            if not sources:
                return
            timeout = max(10, int(self._c("process_timeout_sec", 120) or 120))
            try:
                block = await asyncio.wait_for(
                    self._process_sources(sources, event), timeout=timeout
                )
            except asyncio.TimeoutError:
                block = "[视频理解超时，未能完成转写]"
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[视频理解] 处理失败: {exc}")
                return
            if not block:
                return
            part = TextPart(text=block)
            mark = getattr(part, "mark_as_temp", None)
            if callable(mark):
                try:
                    part = mark() or part
                except Exception:
                    pass
            req.extra_user_content_parts.append(part)
            logger.info(f"[视频理解] 已附加上下文 {len(block)} 字")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[视频理解] 处理异常: {exc}")

    async def _collect_sources(self, event: AstrMessageEvent) -> list[tuple[str, str]]:
        """返回 [(本地路径或URL, 来源标签)]。"""
        sources: list[tuple[str, str]] = []
        max_videos = max(1, int(self._c("max_videos", 1) or 1))
        if bool(self._c("auto_direct_video", True)):
            try:
                comps = event.message_obj.message or []
            except Exception:
                comps = []
            for comp in comps:
                if not isinstance(comp, Video):
                    continue
                try:
                    path = await comp.convert_to_file_path()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"[视频理解] 视频下载失败: {exc}")
                    path = comp.path or comp.file or comp.url or ""
                if path:
                    try:
                        max_mb = max(5, int(self._c("max_download_mb", 80) or 80))
                        if os.path.isfile(str(path)) and os.path.getsize(str(path)) > max_mb * 1024 * 1024:
                            logger.info(f"[视频理解] 视频超过 {max_mb}MB，跳过: {path}")
                        else:
                            sources.append((str(path), "视频"))
                    except OSError:
                        sources.append((str(path), "视频"))
                if len(sources) >= max_videos:
                    return sources
        if bool(self._c("auto_link_video", True)) and len(sources) < max_videos:
            text = ""
            try:
                text = str(event.message_str or "")
            except Exception:
                pass
            domains = self._domains()
            for url in URL_RE.findall(text):
                url = url.rstrip("，。！？；;,.!?)]}>\"'")
                low = url.lower()
                if any(d in low for d in domains):
                    sources.append((url, "链接视频"))
                    break
        return sources

    async def _process_sources(
        self, sources: list[tuple[str, str]], event: AstrMessageEvent
    ) -> str:
        blocks = []
        for source, label in sources[: max(1, int(self._c("max_videos", 1) or 1))]:
            text = await self._process_one(source, label)
            if text:
                blocks.append(text)
        return "\n\n".join(blocks)

    async def _process_one(self, source: str, label: str) -> str:
        tmp = Path(tempfile.mkdtemp(prefix="vidctx_"))
        try:
            local = await self._ensure_local(source, tmp)
            if not local:
                return ""
            duration = await self._duration(local)
            if duration <= 0:
                return ""
            limit = max(1, int(self._c("max_duration_sec", 120) or 120))
            use_duration = min(duration, float(limit))
            lines = [f"[视频理解 · {label}]", f"时长: {use_duration:.1f}s"]
            transcript = await self._transcribe(local, use_duration, tmp)
            if transcript:
                lines.append("音频转写:\n" + transcript[:2000])
            frames = await self._frames(local, use_duration, tmp)
            captions = []
            for idx, (ts, frame) in enumerate(frames, start=1):
                caption = await self._caption(frame)
                if caption:
                    captions.append(f"{ts:.1f}s: {caption}")
            if captions:
                lines.append("关键画面:\n" + "\n".join(captions))
            if len(lines) <= 2:
                return ""
            return "\n".join(lines)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    async def _ensure_local(self, source: str, tmp: Path) -> str | None:
        if os.path.isfile(source):
            return source
        if not source.startswith(("http://", "https://")):
            return None
        ytdlp = str(self._c("ytdlp_path", "/usr/local/bin/yt-dlp") or "yt-dlp")
        max_mb = max(5, int(self._c("max_download_mb", 80) or 80))
        out_tpl = str(tmp / "%(id)s.%(ext)s")
        cmd = [
            ytdlp,
            "--no-warnings",
            "--no-playlist",
            "--max-filesize",
            f"{max_mb}M",
            "-f",
            "bv*[height<=480]+ba/b[height<=480]/b",
            "-o",
            out_tpl,
            source,
        ]
        cookies = str(self._c("cookies_file", "") or "").strip()
        if cookies and os.path.isfile(cookies):
            cmd[1:1] = ["--cookies", cookies]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=90)
            if proc.returncode != 0:
                logger.warning(
                    f"[视频理解] yt-dlp 失败: {stderr.decode(errors='replace')[:300]}"
                )
                return None
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[视频理解] 下载失败: {exc}")
            return None
        files = [
            f
            for f in glob.glob(str(tmp / "*"))
            if os.path.isfile(f) and not f.endswith((".part", ".ytdl"))
        ]
        return files[0] if files else None

    async def _duration(self, path: str) -> float:
        ffprobe = str(self._c("ffprobe_path", "/usr/bin/ffprobe") or "ffprobe")
        try:
            proc = await asyncio.create_subprocess_exec(
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
            return float(out.decode().strip() or 0)
        except Exception:
            return 0.0

    async def _transcribe(self, video: str, duration: float, tmp: Path) -> str:
        base, key, model, lang = self._asr_config()
        if not (base and key and model):
            logger.info("[视频理解] ASR 未配置，跳过转写")
            return ""
        wav = str(tmp / "audio.wav")
        ffmpeg = str(self._c("ffmpeg_path", "/usr/bin/ffmpeg") or "ffmpeg")
        try:
            proc = await asyncio.create_subprocess_exec(
                ffmpeg,
                "-y",
                "-i",
                video,
                "-t",
                f"{duration:.2f}",
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                wav,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.communicate(), timeout=60)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[视频理解] 抽取音频失败: {exc}")
            return ""
        if not os.path.isfile(wav) or os.path.getsize(wav) <= 1024:
            return ""
        try:
            data = base64.b64encode(Path(wav).read_bytes()).decode("ascii")
            payload = {
                "model": model,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "input_audio",
                                "input_audio": {"data": f"data:audio/wav;base64,{data}"},
                            }
                        ],
                    }
                ],
                "asr_options": {"language": lang},
            }
            timeout = aiohttp.ClientTimeout(total=60)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    f"{base}/chat/completions",
                    json=payload,
                    headers={"api-key": key, "Content-Type": "application/json"},
                ) as resp:
                    text = await resp.text()
                    if resp.status >= 400:
                        logger.warning(
                            f"[视频理解] ASR HTTP {resp.status}: {text[:200]}"
                        )
                        return ""
                    result = json.loads(text)
            choices = result.get("choices") or []
            if not choices:
                return ""
            content = (choices[0].get("message") or {}).get("content") or ""
            if isinstance(content, list):
                content = "".join(
                    str(p.get("text", ""))
                    for p in content
                    if isinstance(p, dict)
                )
            return str(content).strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[视频理解] 转写失败: {exc}")
            return ""

    async def _frames(
        self, video: str, duration: float, tmp: Path
    ) -> list[tuple[float, str]]:
        count = max(0, int(self._c("max_frames", 3) or 0))
        if count <= 0 or duration <= 0:
            return []
        ffmpeg = str(self._c("ffmpeg_path", "/usr/bin/ffmpeg") or "ffmpeg")
        width = max(240, int(self._c("frame_width", 640) or 640))
        points = []
        for i in range(count):
            if count == 1:
                points.append(duration * 0.5)
            else:
                points.append(duration * (0.1 + 0.8 * i / (count - 1)))
        out = []
        for idx, ts in enumerate(points, start=1):
            path = str(tmp / f"frame_{idx}.jpg")
            cmd = [
                ffmpeg,
                "-y",
                "-ss",
                f"{ts:.2f}",
                "-i",
                video,
                "-frames:v",
                "1",
                "-vf",
                f"scale='min({width},iw)':-2",
                "-q:v",
                "3",
                path,
            ]
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(proc.communicate(), timeout=20)
                if os.path.isfile(path) and os.path.getsize(path) > 512:
                    out.append((ts, path))
            except Exception:
                continue
        return out

    async def _caption(self, frame: str) -> str:
        provider_id = str(self._c("vision_provider_id", "") or "").strip()
        if not provider_id:
            return ""
        try:
            provider = self.context.get_provider_by_id(provider_id)
        except Exception:
            provider = None
        if provider is None:
            logger.info(f"[视频理解] 视觉模型不存在: {provider_id}")
            return ""
        try:
            data = base64.b64encode(Path(frame).read_bytes()).decode("ascii")
            prompt = str(
                self._c(
                    "vision_prompt",
                    "用一句中文描述这张视频截图里能看到的画面和正在发生的事，"
                    "只描述画面，不要猜测听不到的内容。",
                )
            )
            resp = await asyncio.wait_for(
                provider.text_chat(
                    prompt=prompt,
                    image_urls=[f"data:image/jpeg;base64,{data}"],
                ),
                timeout=30,
            )
            return str(getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[视频理解] 画面描述失败: {exc}")
            return ""


    async def terminate(self):
        return
