"""文件用途：定义宠物壁纸生成接口和供应商工厂，包含 Mock 和可灵实现。"""

from __future__ import annotations

import asyncio
import base64
import re
import shutil
import time
from functools import partial
from io import BytesIO
from math import ceil
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal
from urllib.parse import quote, urlparse

import httpx
from PIL import Image, ImageOps

from .comfyui_workflows import adapt_video_tail_prompt
from .config import Settings
from .decoration import (
    PORTRAIT_IMAGE_SIZE,
    Decoration,
    adapt_dog_zone_prompt,
    compose_decoration,
    portrait_prompt,
    render_saved_idle_prompt,
    styled_idle_prompt,
    styled_video_prompt,
)

PersistRemoteFn = Callable[[dict], Awaitable[None]]
ProgressFn = Callable[[str, int], Awaitable[None]]
BeforeSubmitFn = Callable[[], Awaitable[None]]

# 待机、左侧、中央、右侧的阶段名、提示词键及进度与 ComfyUI 对齐。
KLING_VIDEO_STAGES = (
    ("idle-video", "idle", 40),
    ("left", "left", 55),
    ("center", "center", 70),
    ("right", "right", 85),
)
KLING_IMAGE_REFS = ("<<<image_1>>>", "<<<image_2>>>")
KLING_IMAGE_4_REFS = ("@image_1", "@image_2")
KLING_OMNI_IMAGE_PROMPT_MAX_CHARS = 2500
KLING_3_VIDEO_PROMPT_MAX_CHARS = 3072
KLING_4_IMAGE_PROMPT_LIMITS = (50_000, 21_000)  # 英文和非英文字符的配额，混写时按比例合计。
KLING_4_VIDEO_PROMPT_LIMITS = (26_000, 11_000)

_PICTURE_1_RE = re.compile(r"<\s*Picture\s*1\s*>|(?<![A-Za-z0-9_])Picture\s*1(?![A-Za-z0-9_])")
_PICTURE_2_RE = re.compile(r"<\s*Picture\s*2\s*>|(?<![A-Za-z0-9_])Picture\s*2(?![A-Za-z0-9_])")
_IMAGE_PICTURE_1_RE = re.compile(r"<\s*Picture\s*1\s*>")
_IMAGE_PICTURE_2_RE = re.compile(r"<\s*Picture\s*2\s*>")
_AT_IMAGE_1_RE = re.compile(r"@image_1(?![A-Za-z0-9_])")
_AT_IMAGE_2_RE = re.compile(r"@image_2(?![A-Za-z0-9_])")
_FIRST_FRAME_REF_RE = re.compile(
    r"首帧[ \t]*(?:<\s*Picture\s*1\s*>|(?<![A-Za-z0-9_])Picture\s*1(?![A-Za-z0-9_])|@start(?![A-Za-z0-9_]))[ \t]*(?![A-Za-z0-9_])"
)
_LAST_FRAME_REF_RE = re.compile(
    r"尾帧[ \t]*(?:<\s*Picture\s*2\s*>|(?<![A-Za-z0-9_])Picture\s*2(?![A-Za-z0-9_])|@end(?![A-Za-z0-9_]))[ \t]*(?![A-Za-z0-9_])"
)
_AT_START_RE = re.compile(r"@start(?![A-Za-z0-9_])")
_AT_END_RE = re.compile(r"@end(?![A-Za-z0-9_])")
_SECOND_IMAGE_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_])Picture\s*2(?![A-Za-z0-9_])|<<<image_2>>>|@image_2(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


class ProviderError(Exception):
    """表示生成过程中可呈现给用户的错误信息。"""

    def __init__(self, message: str, resumable: bool = False):
        super().__init__(message)
        self.resumable = resumable


def validate_image_reference_prompt(prompt: str, *, has_secondary: bool) -> None:
    """校验 prompt 对第二参考图的引用与 has_secondary 一致，无返回值。"""
    if not has_secondary and _SECOND_IMAGE_REF_RE.search(prompt):
        raise ProviderError("提示词引用了第二张参考图，请选择第二张图或移除该引用")


def validate_kling_video_tail_prompt(prompt: str, mode: Literal["same", "custom", "none"]) -> None:
    """校验手动输入的 prompt 与尾帧 mode 匹配，无返回值。"""
    if mode == "none" and (_PICTURE_2_RE.search(prompt) or _AT_END_RE.search(prompt) or "尾帧参考图" in prompt):
        raise ProviderError("仅首帧模式无法使用尾帧参考图引用，请调整提示词或切换尾帧模式")
    if adapt_video_tail_prompt(prompt, mode) != prompt:
        raise ProviderError("提示词要求首尾共用同一张图，请调整提示词或切换尾帧模式")


def validate_kling_prompt_length(prompt: str, *, model: str, media_type: Literal["image", "video"]) -> None:
    """按可灵 model 和 media_type 校验最终发送的 prompt 长度，无返回值。"""
    label = "图片" if media_type == "image" else "视频"
    if model == "kling-4.0":
        limits = KLING_4_IMAGE_PROMPT_LIMITS if media_type == "image" else KLING_4_VIDEO_PROMPT_LIMITS
        english_limit, other_limit = limits
        english_chars = sum(character.isascii() for character in prompt)
        other_chars = len(prompt) - english_chars
        if english_chars * other_limit + other_chars * english_limit > english_limit * other_limit:
            raise ProviderError(
                f"可灵 4.0 {label}提示词过长（纯英文最多 {english_limit} 字符，"
                f"非英文最多 {other_limit} 字符，混写按比例计）"
            )
        return
    limit = KLING_OMNI_IMAGE_PROMPT_MAX_CHARS if media_type == "image" else KLING_3_VIDEO_PROMPT_MAX_CHARS
    if len(prompt) > limit:
        raise ProviderError(f"可灵{label}提示词（含自动补充文字）不能超过 {limit} 字符")


def normalize_kling_image_refs(prompt: str, *, model_name: str = "kling-v3-omni") -> str:
    """将图片提示词中的参考图占位符统一转换为目标可灵生图模型对应的引用格式。"""
    is_v4 = model_name == "kling-4.0"
    pet_ref, acc_ref = KLING_IMAGE_4_REFS if is_v4 else KLING_IMAGE_REFS
    prompt = _IMAGE_PICTURE_1_RE.sub(pet_ref, prompt)
    prompt = _IMAGE_PICTURE_2_RE.sub(acc_ref, prompt)
    if is_v4:
        prompt = prompt.replace(KLING_IMAGE_REFS[0], pet_ref).replace(KLING_IMAGE_REFS[1], acc_ref)
    else:
        prompt = _AT_IMAGE_1_RE.sub(pet_ref, prompt)
        prompt = _AT_IMAGE_2_RE.sub(acc_ref, prompt)
    return prompt


def normalize_comfyui_image_refs(prompt: str) -> str:
    """将图片提示词中的可灵或非标准参考图占位符统一转换为 ComfyUI 的 <Picture 1>/<Picture 2>。"""
    prompt = _IMAGE_PICTURE_1_RE.sub("<Picture 1>", prompt)
    prompt = _IMAGE_PICTURE_2_RE.sub("<Picture 2>", prompt)
    prompt = prompt.replace(KLING_IMAGE_REFS[0], "<Picture 1>").replace(KLING_IMAGE_REFS[1], "<Picture 2>")
    prompt = _AT_IMAGE_1_RE.sub("<Picture 1>", prompt)
    prompt = _AT_IMAGE_2_RE.sub("<Picture 2>", prompt)
    return prompt


def format_kling_image_prompt(
    prompt: str, *, has_accessory: bool = False, model_name: str = "kling-v3-omni",
) -> str:
    """返回可灵图片提示词。prompt 为原文，has_accessory 表示是否提供第二张配饰参考图。"""
    is_v4 = model_name == "kling-4.0"
    pet_ref, acc_ref = KLING_IMAGE_4_REFS if is_v4 else KLING_IMAGE_REFS
    prompt = normalize_kling_image_refs(prompt.strip(), model_name=model_name)
    if pet_ref not in prompt:
        prefix = f"{pet_ref} 为宠物参考图，{acc_ref} 为装饰物参考图。" if has_accessory else f"{pet_ref} 为宠物参考图。"
        prompt = prefix + prompt
    validate_image_reference_prompt(prompt, has_secondary=has_accessory)
    validate_kling_prompt_length(prompt, model=model_name, media_type="image")
    return prompt


def build_kling_image_payload(
    *,
    model_name: str,
    prompt: str,
    primary_b64: str,
    secondary_b64: str | None = None,
    resolution: str = "2k",
    aspect_ratio: str = "16:9",
    n: int = 1,
    result_type: str = "single",
    external_task_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """按可灵图片模型构造接口路径与请求体（kling-4.0 使用 /image-generation/kling-4.0）。"""
    if model_name == "kling-4.0":
        contents: list[dict[str, Any]] = [
            {"type": "prompt", "text": prompt},
            {"type": "refer_image", "id": "image_1", "url": primary_b64},
        ]
        if secondary_b64 is not None:
            contents.append({"type": "refer_image", "id": "image_2", "url": secondary_b64})
        settings_obj: dict[str, Any] = {
            "result_type": result_type,
            "resolution": resolution,
            "aspect_ratio": aspect_ratio,
        }
        if result_type == "series":
            settings_obj["series_amount"] = max(2, min(10, n))
        else:
            settings_obj["n"] = min(9, max(1, n))
        return "/image-generation/kling-4.0", {"contents": contents, "settings": settings_obj}

    images = [{"image": primary_b64}]
    if secondary_b64 is not None:
        images.append({"image": secondary_b64})
    payload: dict[str, Any] = {
        "model_name": model_name,
        "prompt": prompt,
        "resolution": resolution,
        "aspect_ratio": aspect_ratio,
        "n": n,
        "image_list": images,
        "result_type": result_type,
    }
    if external_task_id:
        payload["external_task_id"] = external_task_id
    return "/v1/images/omni-image", payload


def parse_kling4_task_outputs(
    data: Any,
    task_id: str,
    expected_type: Literal["image", "video"],
    safe_message_fn: Callable[[object], str],
) -> tuple[str, list[str], str]:
    """解析可灵 4.0 /tasks 查询结果列表，返回状态、对应类型的产物 URL 列表和脱敏消息。"""
    label = "图片" if expected_type == "image" else "视频"
    if not isinstance(data, list):
        raise ProviderError(f"可灵{label}查询结构异常", True)
    task = next(
        (item for item in data if isinstance(item, dict) and str(item.get("id") or item.get("task_id") or "") == task_id),
        None,
    )
    if not task:
        raise ProviderError(f"未在可灵查询到该{label}任务", True)
    state = str(task.get("status") or task.get("task_status") or "")
    outputs = task.get("outputs") or []
    if expected_type == "image":
        urls = [
            str(item["url"])
            for item in outputs
            if isinstance(item, dict) and item.get("type") in (None, "image") and item.get("url")
        ]
    else:
        urls = [
            str(item["url"])
            for item in outputs
            if isinstance(item, dict) and item.get("type") == "video" and item.get("url")
        ]
    msg = safe_message_fn(task.get("message") or task.get("task_status_msg") or "")
    return state, urls, msg


def normalize_kling_video_prompt(
    prompt: str,
    *,
    model: str = "kling-3.0",
    last_frame_mode: Literal["same", "custom", "none"] = "same",
) -> str:
    """将视频提示词中的参考帧占位符转换为目标可灵视频模型对应的写法。"""
    prompt = adapt_video_tail_prompt(prompt, last_frame_mode)
    if last_frame_mode == "none":
        prompt = prompt.replace("尾帧参考图", "末尾画面").replace("沿用首尾帧的", "沿用首帧的")
    if model == "kling-4.0":
        if last_frame_mode == "none":
            prompt = _LAST_FRAME_REF_RE.sub("末尾画面", prompt)
            prompt = _PICTURE_1_RE.sub("@start", prompt)
            prompt = _PICTURE_2_RE.sub("末尾画面", prompt)
            prompt = _AT_END_RE.sub("末尾画面", prompt)
            prompt = prompt.replace("首帧参考图", "@start")
            return prompt
        prompt = _PICTURE_1_RE.sub("@start", prompt)
        prompt = _PICTURE_2_RE.sub("@end", prompt)
        prompt = prompt.replace("首帧参考图", "@start").replace("尾帧参考图", "@end")
        return prompt

    end_phrase = "末尾画面" if last_frame_mode == "none" else "尾帧"
    end_ref = "末尾画面" if last_frame_mode == "none" else "尾帧参考图"
    prompt = _FIRST_FRAME_REF_RE.sub("首帧", prompt)
    prompt = _LAST_FRAME_REF_RE.sub(end_phrase, prompt)
    prompt = _PICTURE_1_RE.sub("首帧参考图", prompt)
    prompt = _PICTURE_2_RE.sub(end_ref, prompt)
    prompt = _AT_START_RE.sub("首帧参考图", prompt)
    prompt = _AT_END_RE.sub(end_ref, prompt)
    return prompt


def normalize_comfyui_video_prompt(prompt: str) -> str:
    """将视频提示词中的可灵参考帧占位符统一转换为 ComfyUI 的 <Picture 1>/<Picture 2>。"""
    prompt = _AT_START_RE.sub("<Picture 1>", prompt)
    prompt = _AT_END_RE.sub("<Picture 2>", prompt)
    prompt = prompt.replace("首帧参考图", "<Picture 1>").replace("尾帧参考图", "<Picture 2>")
    return prompt


def format_kling_video_prompt(
    prompt: str,
    *,
    model: str = "kling-3.0",
    last_frame_mode: Literal["same", "custom", "none"] = "same",
) -> str:
    """保留 prompt 中的动作原文，按 model 与尾帧模式规范引用并补充静音约束，返回图生视频提示词。"""
    prompt = normalize_kling_video_prompt(prompt.strip(), model=model, last_frame_mode=last_frame_mode)
    if not any(keyword in prompt for keyword in ("背景音乐", "对话", "静音")):
        prompt += "\n无字幕、无背景音乐、无对话。"
    if model == "kling-4.0":
        if last_frame_mode == "none":
            if not _AT_START_RE.search(prompt):
                prompt = "@start为首帧。\n" + prompt
        elif not (_AT_START_RE.search(prompt) or _AT_END_RE.search(prompt)):
            header = (
                "@start为首帧，@end为尾帧，两者为同一张待机图。\n"
                if last_frame_mode == "same"
                else "@start为首帧，@end为尾帧。\n"
            )
            prompt = header + prompt
    validate_kling_prompt_length(prompt, model=model, media_type="video")
    return prompt


def _pad_kling_image(image: Image.Image, min_edge: int) -> Image.Image:
    width, height = image.size
    target_w = max(width, min_edge, ceil(height / 2.5))
    target_h = max(height, min_edge, ceil(width / 2.5))
    if (target_w, target_h) == image.size:
        return image
    padded = Image.new("RGB", (target_w, target_h), (255, 255, 255))
    padded.paste(image, ((target_w - width) // 2, (target_h - height) // 2))
    return padded


def _encode_kling_image(
    path: Path, *, flatten_rgba: bool = False, min_edge: int = 300, max_bytes: int = 10 * 1024 * 1024,
) -> str:
    """读取 path 并返回合规的纯 Base64。flatten_rgba 强制铺白底，min_edge 和 max_bytes 限制尺寸与体积。"""
    try:
        with Image.open(path) as source:
            width, height = source.size
            transparent = "A" in source.getbands() or "a" in source.getbands() or "transparency" in source.info
            if (
                not flatten_rgba and not transparent and source.format in {"JPEG", "PNG"}
                and min(width, height) >= min_edge and 0.4 <= width / height <= 2.5
                and path.stat().st_size <= max_bytes
            ):
                return base64.b64encode(path.read_bytes()).decode("ascii")
            if transparent or flatten_rgba:
                white = Image.new("RGBA", source.size, (255, 255, 255, 255))
                white.alpha_composite(source.convert("RGBA"))
                image = white.convert("RGB")
            else:
                image = source.convert("RGB")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ProviderError(f"无法读取可灵参考图：{path.name}") from exc

    if max(width, height) < 320:
        scale = 360 / max(width, height)
        image = image.resize((max(1, round(width * scale)), max(1, round(height * scale))), Image.Resampling.LANCZOS)
    image = _pad_kling_image(image, max(320, min_edge))

    with BytesIO() as png:
        image.save(png, format="PNG")
        if png.tell() <= max_bytes:
            return base64.b64encode(png.getbuffer()).decode("ascii")

    # 先保留空间分辨率压缩 JPEG，再缩小过大的图片，始终保留合规短边和比例。
    while True:
        for quality in (95, 85, 70, 50, 30):
            with BytesIO() as jpeg:
                image.save(jpeg, format="JPEG", quality=quality, optimize=True)
                if jpeg.tell() <= max_bytes:
                    return base64.b64encode(jpeg.getbuffer()).decode("ascii")
        shortest = min(image.size)
        if shortest <= min_edge:
            raise ProviderError(f"可灵参考图无法压缩至 {max_bytes} 字节以内：{path.name}")
        scale = max(0.75, min_edge / shortest)
        image = _pad_kling_image(
            image.resize(tuple(round(edge * scale) for edge in image.size), Image.Resampling.LANCZOS), min_edge,
        )


class BaseGenerationProvider:
    """生成供应商抽象接口，约定正面照、确认后的动画与旧版整套生成的返回结构。"""

    async def close(self) -> None:
        return None

    async def cancel(self, job: dict) -> None:
        """通知远端供应商中止未完成任务；默认无需额外操作。"""
        return None

    async def generate(
        self,
        job: dict,
        pet: dict,
        output_dir: Path,
        persist_remote: PersistRemoteFn,
        update_progress: ProgressFn,
    ) -> tuple[Path, dict[str, Path]]:
        """执行 job 与 pet 的生成阶段；回调记录进度，返回图像路径及视频路径映射。

        正面照阶段只输出图像。确认后用原照与装扮生成待机图，供视频阶段参考。
        """
        raise NotImplementedError


class MockGenerationProvider(BaseGenerationProvider):
    """基于本地归档样例素材的模拟生成供应商，支持分段进度、重启续传与失败注入。"""

    STAGE_PROGRESS = {
        "idle": 25,
        "left": 50,
        "center": 72,
        "right": 90,
        "validating": 96,
    }

    def __init__(self, settings: Settings):
        self.settings = settings

    async def generate(
        self,
        job: dict,
        pet: dict,
        output_dir: Path,
        persist_remote: PersistRemoteFn,
        update_progress: ProgressFn,
    ) -> tuple[Path, dict[str, Path]]:
        """用本地素材和可控延迟模拟 job 的阶段，返回产出图像与视频的路径。"""
        output_dir.mkdir(parents=True, exist_ok=True)
        species = pet["species"]
        sample_dir = self.settings.assets_dir / "samples" / species
        if not sample_dir.is_dir():
            raise ProviderError(f"缺少 {species} 样例素材目录，请先运行素材准备脚本")

        options = job.get("mock_options") or {}
        total_delay = float(options.get("delay_seconds", self.settings.mock_delay_seconds))
        total_delay = max(0.05, min(total_delay, 120.0))
        fail_stage = options.get("fail_stage")
        fail_message = str(options.get("fail_message") or "模拟生成失败，请重试")

        if job.get("portrait_only"):
            await update_progress("portrait", 45)
            await asyncio.sleep(min(total_delay / 4, 1.0))
            if fail_stage in {"portrait", "any"}:
                raise ProviderError(fail_message)
            target = output_dir / "portrait-source.png"
            artwork = self.settings.assets_dir / "decoration" / f"mock-{species}.webp"
            with Image.open(artwork) as source:
                pet_image = ImageOps.contain(source.convert("RGBA"), (820, 820), Image.Resampling.LANCZOS)
            image = Image.new("RGBA", PORTRAIT_IMAGE_SIZE)
            image.alpha_composite(pet_image, ((image.width - pet_image.width) // 2, image.height - pet_image.height))
            image.save(target)
            return target, {}

        remote = dict(job.get("remote_tasks") or {})
        stages = [
            ("idle", sample_dir / "idle.jpg", output_dir / "idle.jpg"),
            ("left", sample_dir / "left.mp4", output_dir / "left.mp4"),
            ("center", sample_dir / "center.mp4", output_dir / "center.mp4"),
            ("right", sample_dir / "right.mp4", output_dir / "right.mp4"),
        ]
        decoration = job.get("decoration")
        idle_path = output_dir / "idle.jpg"
        if decoration:
            idle_path = output_dir / "idle.png"
            stages[0] = ("idle", Path(job["photo_path"]), idle_path)
            stages.insert(1, ("idle-video", idle_path, output_dir / "idle-video.mp4"))
        per_stage_delay = total_delay / len(stages)

        for stage_key, src_file, dst_file in stages:
            record = remote.get(stage_key, {})
            if record.get("state") == "complete" and dst_file.is_file():
                continue

            if not src_file.is_file():
                raise ProviderError(f"样例素材文件缺失: {src_file.name}")

            if not record.get("provider_id"):
                record = {
                    "state": "running",
                    "provider_id": f"mock-{job['id'][:8]}-{stage_key}",
                }
                remote[stage_key] = record
                await persist_remote(remote)

            await update_progress(stage_key, self.STAGE_PROGRESS.get(stage_key, 25))
            await asyncio.sleep(per_stage_delay)

            if fail_stage in {stage_key, "any"}:
                record["state"] = "failed"
                remote[stage_key] = record
                await persist_remote(remote)
                raise ProviderError(fail_message)

            if stage_key == "idle" and decoration:
                with Image.open(src_file) as source:
                    pet_image = ImageOps.contain(source.convert("RGBA"), (960, 800), Image.Resampling.LANCZOS)
                layer = Image.new("RGBA", (1920, 1080))
                layer.alpha_composite(pet_image, ((layer.width - pet_image.width) // 2, (layer.height - pet_image.height) // 2))
                compose_decoration(layer, self.settings.assets_dir, Decoration.model_validate(decoration)).save(dst_file)
            elif stage_key == "idle-video":
                await self._make_mock_idle(src_file, dst_file)
            else:
                shutil.copyfile(src_file, dst_file)
            record["state"] = "complete"
            remote[stage_key] = record
            await persist_remote(remote)

        await update_progress("validating", self.STAGE_PROGRESS["validating"])
        return (
            idle_path,
            {
                "left": output_dir / "left.mp4",
                "center": output_dir / "center.mp4",
                "right": output_dir / "right.mp4",
                **({"idle-video": output_dir / "idle-video.mp4"} if decoration else {}),
            },
        )

    async def _make_mock_idle(self, source: Path, target: Path) -> None:
        temporary = target.with_suffix(".part")
        process = await asyncio.create_subprocess_exec(
            "ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", str(source), "-t", "2",
            "-vf", "scale=960:-2", "-r", "25", "-an", "-c:v", "libx264", "-threads", "2",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-f", "mp4", str(temporary),
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            if await process.wait():
                raise ProviderError("模拟待机视频生成失败")
            temporary.replace(target)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
            temporary.unlink(missing_ok=True)


class KlingGenerationProvider(BaseGenerationProvider):
    """通过可灵生成正面照，确认装扮后用同一张待机图生成四段视频。client 可注入 API 客户端。"""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.settings = settings
        self.client = client or httpx.AsyncClient(timeout=90)

    async def close(self) -> None:
        """关闭 API 客户端；无需参数，无返回值。"""
        await self.client.aclose()

    def _safe_message(self, value: object) -> str:
        text = str(value)
        if self.settings.kling_api_key:
            text = text.replace(self.settings.kling_api_key, "[已隐藏]")
        return re.sub(r"https?://\S+", "[远端链接]", text)[:240]

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        if not self.settings.kling_api_key:
            raise ProviderError("未配置 KLING_API_KEY，无法调用可灵生成服务")
        try:
            response = await self.client.request(
                method,
                self.settings.kling_base_url + path,
                headers={"Authorization": f"Bearer {self.settings.kling_api_key}"},
                **kwargs,
            )
        except httpx.HTTPError as exc:
            if method == "POST":
                raise ProviderError("提交可灵任务时网络连接中断，请先核对控制台后再重试") from exc
            raise ProviderError("查询可灵任务网络异常，请稍后重试", True) from exc

        if response.status_code >= 500 or response.status_code == 408:
            if method == "POST":
                raise ProviderError(f"可灵提交接口异常（HTTP {response.status_code}），请核对控制台")
            raise ProviderError(f"可灵查询暂不可用（HTTP {response.status_code}）", True)
        if response.status_code >= 400:
            raise ProviderError(f"可灵拒绝请求（HTTP {response.status_code}），请检查密钥与额度")

        try:
            payload = response.json()
            if not isinstance(payload, dict) or "code" not in payload:
                raise ValueError("响应格式无效")
        except ValueError as exc:
            raise ProviderError("可灵响应无法解析", method == "GET") from exc

        if str(payload.get("code")) != "0":
            raise ProviderError(
                f"可灵返回错误 {payload.get('code')}：{self._safe_message(payload.get('message', '请求失败'))}",
                method == "GET",
            )
        return payload

    async def _submit_idle(
        self, photo_path: Path, external_id: str, prompt: str, *,
        before_submit: BeforeSubmitFn, accessory_path: Path | None = None,
        aspect_ratio: str = "16:9", model_name: str = "kling-v3-omni",
        resolution: str = "2k", auto_format_prompt: bool = True, flatten_secondary_rgba: bool = True,
    ) -> str:
        if auto_format_prompt:
            prompt = format_kling_image_prompt(prompt, has_accessory=bool(accessory_path), model_name=model_name)
        primary_b64 = await asyncio.to_thread(_encode_kling_image, photo_path)
        secondary_b64 = (
            await asyncio.to_thread(_encode_kling_image, accessory_path, flatten_rgba=flatten_secondary_rgba)
            if accessory_path
            else None
        )
        path, payload = build_kling_image_payload(
            model_name=model_name,
            prompt=prompt,
            primary_b64=primary_b64,
            secondary_b64=secondary_b64,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            n=1,
            result_type="single",
            external_task_id=external_id,
        )
        await before_submit()
        result = await self._request("POST", path, json=payload)
        data = result.get("data") or {}
        task_id = data.get("id") if model_name == "kling-4.0" else data.get("task_id")
        if not task_id:
            raise ProviderError("可灵图片响应缺少 task_id")
        return str(task_id)

    async def _query_idle(self, task_id: str) -> tuple[str, str | None, str]:
        result = await self._request("GET", f"/v1/images/omni-image/{quote(task_id, safe='')}")
        task = result.get("data")
        if not isinstance(task, dict):
            raise ProviderError("可灵图片查询结构异常", True)
        state = task.get("task_status")
        images = (task.get("task_result") or {}).get("images") or []
        url = images[0].get("url") if images else None
        msg = self._safe_message(task.get("task_status_msg", ""))
        return str(state or ""), str(url) if url else None, msg

    async def _query_idle_4_0(self, task_id: str) -> tuple[str, str | None, str]:
        result = await self._request("GET", "/tasks", params={"task_ids": task_id})
        state, urls, msg = parse_kling4_task_outputs(result.get("data"), task_id, "image", self._safe_message)
        return state, urls[0] if urls else None, msg

    async def _submit_action_video(
        self, idle_path: Path, prompt: str, *,
        model: str, duration: int, resolution: str, before_submit: BeforeSubmitFn,
        auto_format_prompt: bool = True, multi_shot: bool = False,
    ) -> str:
        if auto_format_prompt:
            prompt = format_kling_video_prompt(prompt, model=model)
        encoded = await asyncio.to_thread(_encode_kling_image, idle_path)
        # 严格复用同一张待机图作为首帧与尾帧
        first_frame = {"type": "first_frame", "url": encoded}
        last_frame = {"type": "last_frame", "url": encoded}
        settings = {"duration": duration, "resolution": resolution}
        if model == "kling-4.0":
            first_frame["id"] = "start"
            last_frame["id"] = "end"
        else:
            settings["multi_shot"] = multi_shot
        contents = [{"type": "prompt", "text": prompt}, first_frame, last_frame]
        await before_submit()
        result = await self._request("POST", f"/image-to-video/{model}", json={"contents": contents, "settings": settings})
        task_id = (result.get("data") or {}).get("id")
        if not task_id:
            raise ProviderError("可灵视频响应缺少任务 ID")
        return str(task_id)

    async def _query_video(self, task_id: str) -> tuple[str, str | None, str]:
        result = await self._request("GET", "/tasks", params={"task_ids": task_id})
        state, urls, msg = parse_kling4_task_outputs(result.get("data"), task_id, "video", self._safe_message)
        return state, urls[0] if urls else None, msg

    async def _download_file(self, kind: str, url: str, target_stem: Path) -> Path:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username:
            raise ProviderError("供应商返回的下载地址格式不合法")
        limit = 100 * 1024 * 1024 if kind == "video" else 15 * 1024 * 1024
        tmp = target_stem.with_suffix(".part")
        try:
            async with httpx.AsyncClient(timeout=120, follow_redirects=True) as downloader:
                async with downloader.stream("GET", url) as resp:
                    resp.raise_for_status()
                    total = 0
                    with tmp.open("wb") as handle:
                        async for chunk in resp.aiter_bytes():
                            total += len(chunk)
                            if total > limit:
                                raise ProviderError("下载成品体积超出限制")
                            handle.write(chunk)
            if kind == "video":
                with tmp.open("rb") as handle:
                    header = handle.read(32)
                if len(header) < 12 or header[4:8] != b"ftyp":
                    raise ProviderError("下载的视频文件不是有效 MP4")
                final_path = target_stem.with_suffix(".mp4")
            else:
                with Image.open(tmp) as img:
                    img.verify()
                    fmt = img.format
                if fmt not in {"JPEG", "PNG"}:
                    raise ProviderError("下载的待机图不是 JPEG 或 PNG")
                final_path = target_stem.with_suffix(".png" if fmt == "PNG" else ".jpg")
            tmp.replace(final_path)
            return final_path
        finally:
            tmp.unlink(missing_ok=True)

    async def _poll_and_download(
        self,
        kind: str,
        task_id: str,
        target_stem: Path,
        query_fn,
    ) -> Path:
        deadline = time.monotonic() + self.settings.kling_task_timeout
        consecutive_errors = 0
        while time.monotonic() < deadline:
            try:
                state, url, msg = await query_fn(task_id)
                consecutive_errors = 0
            except ProviderError as exc:
                consecutive_errors += 1
                if not exc.resumable or consecutive_errors >= 5:
                    raise
                await asyncio.sleep(self.settings.kling_poll_seconds)
                continue

            if state in {"succeed", "succeeded"}:
                if not url:
                    raise ProviderError("任务已完成但下载地址尚未就绪", True)
                return await self._download_file(kind, url, target_stem)
            if state == "failed":
                raise ProviderError(msg or "可灵生成失败")
            if state not in {"submitted", "processing"}:
                raise ProviderError(f"可灵返回未知状态: {state}", True)
            await asyncio.sleep(self.settings.kling_poll_seconds)
        raise ProviderError("等待可灵生成超时，请稍后重试恢复查询", True)

    async def generate(
        self,
        job: dict,
        pet: dict,
        output_dir: Path,
        persist_remote: PersistRemoteFn,
        update_progress: ProgressFn,
    ) -> tuple[Path, dict[str, Path]]:
        """按 job 快照和 pet 物种生成或恢复任务，回调保存状态和进度，返回成品图与各段视频的本地路径。"""
        from .generation_settings import default_generation_settings, default_wallpaper_video_duration
        from .prompt_templates import load_prompt_templates

        output_dir.mkdir(parents=True, exist_ok=True)
        remote = dict(job.get("remote_tasks") or {})
        species = pet["species"]
        config = job.get("generation_config") or default_generation_settings(
            "kling", templates=load_prompt_templates(self.settings.prompts_path),
        )
        templates = config.get("prompt_templates")
        presets = config.get("presets", {})
        saved_prompts = config.get("prompts") or {}
        prompts = saved_prompts.get(species, saved_prompts)
        if not all(prompts.get(key) for key in ("image", "idle", "left", "center", "right")):
            templates = templates or load_prompt_templates(self.settings.prompts_path)
            defaults = templates[f"wallpaper.{species}"]
            prompts = {key: prompts.get(key) or value for key, value in defaults.items()}
        current_progress = job.get("progress", 0)
        state_lock = asyncio.Lock()

        async def advance(stage: str, progress: int) -> None:
            nonlocal current_progress
            async with state_lock:
                if progress > current_progress:
                    await update_progress(stage, progress)
                    current_progress = progress

        async def save_record(stage: str, **fields) -> None:
            async with state_lock:
                remote[stage] = {**remote.get(stage, {}), **fields}
                await persist_remote(remote)

        async def save_submission(stage: str, provider_id: str) -> None:
            # 已收到任务 ID 时，即使兄弟阶段失败触发取消，也要先保存该 ID。
            saving = asyncio.create_task(save_record(stage, state="running", provider_id=provider_id))
            try:
                await asyncio.shield(saving)
            except asyncio.CancelledError:
                await saving
                raise

        # 正面照单独记录，确认装扮后用原照重新生成横屏待机图。
        portrait_only = job.get("portrait_only")
        decoration = job.get("decoration")
        if templates is None and (portrait_only or decoration):
            templates = load_prompt_templates(self.settings.prompts_path)
        image_stage = "portrait" if portrait_only else "idle"
        if not portrait_only:
            for stage, _, _ in KLING_VIDEO_STAGES:
                record = remote.get(stage, {})
                if record.get("state") == "submitting" and not record.get("provider_id"):
                    raise ProviderError(f"{stage} 动作提交时服务中断，请核对控制台后再重新生成")

        image_record = remote.get(image_stage, {})
        idle_path: Path | None = None
        if image_record.get("state") == "complete" and image_record.get("file"):
            candidate = output_dir / image_record["file"]
            if candidate.is_file():
                idle_path = candidate

        # 模型字段加入快照之前，正式生图任务一律使用 Omni 协议。
        image_settings = presets.get(image_stage, {})
        image_model = image_settings.get("model_name", config.get("kling_image_model", "kling-v3-omni"))
        image_refs = KLING_IMAGE_4_REFS if image_model == "kling-4.0" else KLING_IMAGE_REFS
        if idle_path is None:
            await advance(image_stage, 20)
            provider_id = image_record.get("provider_id")
            if not provider_id:
                if image_record.get("state") == "submitting":
                    name = "正面照" if portrait_only else "待机图"
                    raise ProviderError(f"{name}提交时服务中断，请先在可灵控制台确认后再重新发起")
                prompt = image_settings.get("prompt", prompts["image"])
                accessory_path = None
                if portrait_only:
                    if "prompt" not in image_settings:
                        prompt = portrait_prompt(prompt, species, image_ref=image_refs[0], templates=templates)
                else:
                    if "prompt" in image_settings:
                        choices = decoration or {"background": image_settings.get("background", "blue"), "accessory": "none"}
                        prompt = render_saved_idle_prompt(
                            prompt, **choices, image_refs=image_refs, apply_decoration=bool(decoration), templates=templates,
                        )
                    elif decoration:
                        prompt = styled_idle_prompt(prompt, decoration, species, image_refs=image_refs, templates=templates)
                    if decoration and decoration["accessory"] != "none":
                        accessory_path = self.settings.assets_dir / "decoration" / f"{decoration['accessory']}.webp"
                external_id = f"{job['id']}-{image_stage}"
                provider_id = await self._submit_idle(
                    Path(job["photo_path"]), external_id, prompt,
                    before_submit=partial(save_record, image_stage, state="submitting", external_id=external_id),
                    accessory_path=accessory_path,
                    aspect_ratio=image_settings.get("aspect_ratio", "1:1" if portrait_only else "16:9"),
                    model_name=image_model,
                    resolution=image_settings.get("resolution", "2k"),
                    auto_format_prompt=image_settings.get("auto_format_prompt", True),
                    flatten_secondary_rgba=image_settings.get("flatten_secondary_rgba", True),
                )
                await save_submission(image_stage, provider_id)

            query_idle_fn = self._query_idle_4_0 if image_model == "kling-4.0" else self._query_idle
            idle_path = await self._poll_and_download(
                "image", provider_id, output_dir / image_stage, query_idle_fn
            )
            await save_record(image_stage, state="complete", file=idle_path.name)

        if portrait_only:
            return idle_path, {}

        model = config.get("kling_video_model", self.settings.kling_video_model)
        resolution = config.get("kling_video_resolution", self.settings.kling_video_resolution)
        duration = config.get("kling_video_duration", self.settings.kling_video_duration)
        video_slots = asyncio.Semaphore(self.settings.kling_video_concurrency)

        async def render_video(stage: str, prompt_key: str, progress: int) -> Path:
            record = remote.get(stage, {})
            if record.get("state") == "complete" and record.get("file"):
                existing = output_dir / record["file"]
                if existing.is_file():
                    return existing

            async with video_slots:
                await advance(stage, progress)
                provider_id = record.get("provider_id")
                if not provider_id:
                    saved = presets.get(stage, {})
                    prompt = saved.get("prompt", prompts[prompt_key])
                    if "prompt" not in saved:
                        prompt = adapt_dog_zone_prompt(
                            prompt, prompt_key, idle_path, species=species,
                            templates=templates, prompts_path=self.settings.prompts_path,
                        )
                    if decoration:
                        prompt = styled_video_prompt(prompt, templates=templates)
                    stage_duration = (
                        default_wallpaper_video_duration(species, stage, duration)
                        if duration == Settings.kling_video_duration
                        else duration
                    )
                    provider_id = await self._submit_action_video(
                        idle_path, prompt, model=saved.get("model", model),
                        resolution=saved.get("resolution", resolution), duration=saved.get("duration", stage_duration),
                        auto_format_prompt=saved.get("auto_format_prompt", True), multi_shot=saved.get("multi_shot", False),
                        before_submit=partial(
                            save_record, stage, state="submitting", external_id=f"{job['id']}-{stage}",
                        ),
                    )
                    await save_submission(stage, provider_id)

                video_path = await self._poll_and_download(
                    "video", provider_id, output_dir / stage, self._query_video
                )
                await save_record(stage, state="complete", file=video_path.name)
                return video_path

        tasks = [asyncio.create_task(render_video(*stage)) for stage in KLING_VIDEO_STAGES]
        try:
            videos = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return idle_path, {stage: path for (stage, _, _), path in zip(KLING_VIDEO_STAGES, videos)}


def build_provider(settings: Settings) -> BaseGenerationProvider:
    """根据运行配置 settings 创建并返回网页 Demo 的生成供应商实例。"""
    if settings.provider == "mock":
        return MockGenerationProvider(settings)
    if settings.provider == "kling":
        return KlingGenerationProvider(settings)
    if settings.provider == "comfyui":
        from .comfyui import ComfyUIGenerationProvider

        return ComfyUIGenerationProvider(settings)
    raise ValueError(f"不支持的供应商模式: {settings.provider}")
