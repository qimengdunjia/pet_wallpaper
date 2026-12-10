"""文件用途：为网页 Demo 调试台提供 ComfyUI 与可灵的图片/视频独立调试执行引擎、参数模型与预设辅助。"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import shutil
import time
import uuid
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any, Literal, get_args
from urllib.parse import quote, urlparse

import httpx
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field, StringConstraints, model_validator

from .comfyui import _compress_reference, _flatten_rgba_to_white, _queue_prompt_ids
from .comfyui_workflows import (
    CLIP,
    DEFAULT_IMAGE_UNET,
    DEFAULT_IMAGE_VAE,
    DEFAULT_VIDEO_LORA,
    DEFAULT_VIDEO_SAMPLE_SIZE,
    DEFAULT_VIDEO_SIGMAS,
    DEFAULT_VIDEO_UNET,
    DEFAULT_VIDEO_VAE,
    FPS,
    OUTPUT_NODE,
    align_h3_video_frames,
    ComfyUIImageParams,
    ComfyUIVideoParams,
)
from .config import KlingImageModel, KlingVideoModel, KlingVideoResolution, Settings
from .db import DemoDatabase
from .decoration import (
    ACCESSORY_NAMES,
    Accessory,
    BACKGROUND_NAMES,
    BACKGROUNDS,
    PORTRAIT_IMAGE_SIZE,
    adapt_dog_zone_prompt,
    portrait_prompt,
    render_saved_idle_prompt,
    styled_idle_prompt,
    styled_video_prompt,
)
from .generation_settings import (
    CAT_IDLE_VIDEO_DURATION,
    CAT_WALLPAPER_ACTION_DURATIONS,
    WALLPAPER_ACTION_DURATIONS,
    default_wallpaper_video_duration,
)
from .media import AssetValidationError, inspect_image, inspect_video
from .prompt_templates import load_prompt_templates
from .providers import (
    KLING_IMAGE_4_REFS,
    KLING_IMAGE_REFS,
    ProviderError,
    _PICTURE_1_RE,
    _PICTURE_2_RE,
    _encode_kling_image,
    build_kling_image_payload,
    format_kling_image_prompt,
    format_kling_video_prompt,
    normalize_comfyui_image_refs,
    normalize_comfyui_video_prompt,
    normalize_kling_image_refs,
    normalize_kling_video_prompt,
    parse_kling4_task_outputs,
    validate_image_reference_prompt,
    validate_kling_prompt_length,
    validate_kling_video_tail_prompt,
)

logger = logging.getLogger(__name__)

DebugProvider = Literal["comfyui", "kling"]
DebugMediaType = Literal["image", "video"]
DebugScene = Literal["wallpaper", "desktop"]
DebugSpecies = Literal["cat", "dog", "bird", "multi"]
DebugPreset = Literal[
    "portrait", "idle", "idle-video", "left", "center", "right",
    "poke", "belly-rub", "lick-left-paw", "lick-right-paw", "yarn-ball", "cat-teaser",
    "desktop-idle", "desktop-drag-pose", "desktop-idle-video", "desktop-music", "desktop-click", "desktop-drag",
]

DESKTOP_IMAGE_PRESETS = {"desktop-idle", "desktop-drag-pose"}
DESKTOP_VIDEO_SIZE = 384
DESKTOP_VIDEO_DURATION = 4
DESKTOP_DRAG_VIDEO_DURATION = 3
DESKTOP_SPECIES_NAMES = {"cat": "猫咪", "dog": "狗狗", "bird": "鸟"}
WALLPAPER_SPECIES_NAMES = {"cat": "猫咪", "dog": "狗狗", "multi": "多宠"}
WALLPAPER_VIDEO_SLOTS = {
    "idle-video": ("idle", "待机动画"),
    "left": ("left", "左侧交互"),
    "center": ("center", "中央交互"),
    "right": ("right", "右侧交互"),
    "poke": ("poke", "戳一戳"),
    "belly-rub": ("belly-rub", "摸肚子"),
    "lick-left-paw": ("lick-left-paw", "舔左前爪"),
    "lick-right-paw": ("lick-right-paw", "舔右前爪"),
    "yarn-ball": ("yarn-ball", "扔毛线球"),
    "cat-teaser": ("cat-teaser", "逗猫"),
}
WALLPAPER_FULL_BODY_VIDEO_PRESETS = {"belly-rub", "yarn-ball", "cat-teaser"}
WALLPAPER_COMFYUI_EXTRA_PARAMS: dict[tuple[str, str], dict[str, Any]] = {
    ("cat", "poke"): {"soundscape": "Soft, gentle, rhythmic cat purring sound synchronized with the squinting and relaxed breathing."},
    ("cat", "lick-left-paw"): {"soundscape": "Soft, gentle cat paw-licking sound synchronized with the tongue motions."},
    ("cat", "lick-right-paw"): {"soundscape": "Soft, gentle cat paw-licking sound synchronized with the tongue motions."},
    ("cat", "yarn-ball"): {"soundscape": "Soft yarn ball landing thud, light cat paws running, and playful pouncing sound."},
    ("dog", "poke"): {"soundscape": "Soft, gentle, contented breathing and quiet cozy rumble."},
    ("multi", "poke"): {"soundscape": "Soft, gentle, rhythmic purring and relaxed cozy breathing."},
}
DESKTOP_CHROMA = {"cat": "00FF00", "dog": "00FF00", "bird": "0000FF"}  # 蓝幕保留鹦鹉的绿色羽毛
DESKTOP_VIDEO_LABELS = {
    "desktop-idle-video": "待机动作",
    "desktop-music": "音乐播放",
    "desktop-click": "点击宠物",
    "desktop-drag": "拖动宠物",
}

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


def validate_http_endpoint(raw: str) -> str:
    """校验并返回去除末尾斜杠的 HTTP/HTTPS 端点地址。"""
    url = raw.strip().rstrip("/")
    parsed = urlparse(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("ComfyUI 地址必须是合法的 HTTP 或 HTTPS URL，且不能包含凭据或查询参数")
    return url


def _sanitize_for_storage(value: Any) -> Any:
    """将请求体中的超长 base64 字段替换为脱敏摘要，便于前端查看调试请求结构。"""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            if key in {"image", "url"} and isinstance(item, str) and len(item) > 256 and not item.startswith("http"):
                sanitized[key] = f"<base64 {len(item)} chars>"
            else:
                sanitized[key] = _sanitize_for_storage(item)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_for_storage(item) for item in value]
    return value


def _replace_placeholders(value: Any, mapping: dict[str, str]) -> Any:
    """在自定义 ComfyUI workflow JSON 中替换 {{PRIMARY_IMAGE}} 等占位符。"""
    if isinstance(value, dict):
        return {k: _replace_placeholders(v, mapping) for k, v in value.items()}
    if isinstance(value, list):
        return [_replace_placeholders(item, mapping) for item in value]
    if isinstance(value, str):
        result = value
        for placeholder, replacement in mapping.items():
            result = result.replace(placeholder, replacement)
        return result
    return value


def _inspect_debug_image(path: Path) -> dict:
    """读取调试图片元数据，兼容 JPEG/PNG/WEBP。"""
    try:
        return inspect_image(path)
    except AssetValidationError:
        with Image.open(path) as img:
            width, height = img.size
            fmt = (img.format or path.suffix.lstrip(".")).lower()
        return {
            "format": fmt,
            "mime": f"image/{'jpeg' if fmt == 'jpg' else fmt}",
            "width": width,
            "height": height,
            "size_bytes": path.stat().st_size,
        }


def save_uploaded_debug_image(content: bytes, target_dir: Path, stem: str) -> Path:
    """校验上传图片并按原格式无损落盘到调试输入目录。"""
    if not content:
        raise ValueError("上传的参考图为空")
    try:
        with Image.open(BytesIO(content)) as img:
            img.verify()
        with Image.open(BytesIO(content)) as img:
            fmt = (img.format or "").upper()
            width, height = img.size
            if width <= 0 or height <= 0:
                raise ValueError("图片尺寸无效")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("无法解析参考图，请上传有效的 PNG、JPEG 或 WEBP 图片") from exc

    ext_map = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
    ext = ext_map.get(fmt)
    if not ext:
        raise ValueError("调试参考图仅支持 JPEG、PNG 或 WEBP 格式")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{stem}{ext}"
    target.write_bytes(content)
    return target


class KlingImageParams(BaseModel):
    """可灵图片生成调试参数。"""

    prompt: str = Field(min_length=1, max_length=50_000)
    auto_format_prompt: bool = True
    model_name: str = Field(default="kling-v3-omni", min_length=1, max_length=120)
    resolution: str = Field(default="2k", min_length=1, max_length=32)
    aspect_ratio: str = Field(default="16:9", min_length=1, max_length=32)
    n: int = Field(default=1, ge=1, le=10)
    result_type: str = Field(default="single", min_length=1, max_length=32)
    flatten_secondary_rgba: bool = True
    extra_payload: dict[str, Any] | None = None

    @model_validator(mode="after")
    def check_count_bounds(self) -> "KlingImageParams":
        is_series_v4 = self.model_name == "kling-4.0" and self.result_type == "series"
        if not is_series_v4 and self.n > 9:
            raise ValueError("single 模式生成张数 n 必须在 1～9 之间")
        return self


class KlingVideoParams(BaseModel):
    """可灵图生视频调试参数。"""

    prompt: str = Field(min_length=1, max_length=26_000)
    auto_format_prompt: bool = True
    model: str = Field(default="kling-3.0", min_length=1, max_length=120)
    resolution: str = Field(default="1080p", min_length=1, max_length=32)
    duration: int = Field(default=4, ge=3, le=15)
    last_frame_mode: Literal["same", "custom", "none"] = "same"
    multi_shot: bool = False
    extra_settings: dict[str, Any] | None = None

    def final_prompt(self) -> str:
        """按当前模型和尾帧模式校验并返回实际发送的提示词，无需参数。"""
        if self.auto_format_prompt:
            return format_kling_video_prompt(
                self.prompt, model=self.model, last_frame_mode=self.last_frame_mode,
            )
        prompt = self.prompt.strip()
        validate_kling_video_tail_prompt(prompt, self.last_frame_mode)
        validate_kling_prompt_length(prompt, model=self.model, media_type="video")
        return prompt


def build_debug_kling_image_request(
    params: KlingImageParams, primary: str, secondary: str | None, run_id: str,
) -> tuple[str, dict]:
    """按参数、参考图与任务 ID 构造并校验最终可灵生图接口路径和请求体。"""
    model = params.model_name
    is_v4 = model == "kling-4.0"
    extra = params.extra_payload or {}
    prompt = params.prompt.strip()
    if params.auto_format_prompt and ("contents" if is_v4 else "prompt") not in extra:
        images = extra.get("image_list")
        has_secondary = len(images) >= 2 if not is_v4 and isinstance(images, list) else secondary is not None
        prompt = format_kling_image_prompt(prompt, has_accessory=has_secondary, model_name=model)
    path, payload = build_kling_image_payload(
        model_name=model, prompt=prompt, primary_b64=primary, secondary_b64=secondary,
        resolution=params.resolution, aspect_ratio=params.aspect_ratio, n=params.n,
        result_type=params.result_type, external_task_id=f"dbg-{run_id}",
    )
    for key, value in extra.items():
        if is_v4 and key == "settings" and isinstance(value, dict):
            payload["settings"].update(value)
        else:
            payload[key] = value

    if is_v4:
        contents = payload.get("contents")
        if not isinstance(contents, list) or any(not isinstance(entry, dict) for entry in contents):
            raise ProviderError("可灵生图 contents 必须是对象数组")
        prompts = [entry.get("text") for entry in contents if entry.get("type") == "prompt"]
        has_secondary = any(
            entry.get("id") == "image_2" and entry.get("type") in {"refer_image", "element"} for entry in contents
        )
    else:
        prompts = [payload.get("prompt")]
        images = payload.get("image_list")
        has_secondary = isinstance(images, list) and len(images) >= 2
    for text in prompts:
        if not isinstance(text, str) or not text.strip():
            raise ProviderError("可灵生图提示词必须是非空文本")
        validate_image_reference_prompt(text, has_secondary=has_secondary)
        validate_kling_prompt_length(text, model=model, media_type="image")
    return path, payload


def validate_debug_prompt(
    params: ComfyUIImageParams | ComfyUIVideoParams | KlingImageParams | KlingVideoParams, *,
    has_secondary: bool, run_id: str,
) -> None:
    """建任务前按 params、第二图存在情况及 run_id 校验将要发送的提示词，无返回值。"""
    if isinstance(params, KlingImageParams):
        build_debug_kling_image_request(params, "primary", "secondary" if has_secondary else None, run_id)
    elif isinstance(params, KlingVideoParams):
        params.final_prompt()
    elif params.custom_workflow:
        same_frame = isinstance(params, ComfyUIVideoParams) and params.use_same_last_frame
        if not (has_secondary or same_frame) and "{{SECONDARY_IMAGE}}" in json.dumps(params.custom_workflow):
            raise ProviderError("自定义工作流引用了第二张图，请选择第二张图或移除占位符")
    elif isinstance(params, ComfyUIImageParams):
        validate_image_reference_prompt(params.prompt, has_secondary=has_secondary)


def validate_debug_species(scene: DebugScene, species: DebugSpecies) -> None:
    """校验场景 scene 是否支持选择 species，组合无效时抛出 ValueError。"""
    if scene == "desktop" and species == "multi":
        raise ValueError("多宠预设仅用于壁纸")
    if scene == "wallpaper" and species == "bird":
        raise ValueError("鸟类预设仅用于桌宠")


class GenerationOptionsTarget(BaseModel):
    """按供应商、媒体类型、用途与物种定位一份生成设置。"""

    provider: DebugProvider
    media_type: DebugMediaType
    preset: DebugPreset
    species: DebugSpecies = "cat"

    @model_validator(mode="after")
    def check_preset(self) -> "GenerationOptionsTarget":
        """校验预设的媒体类型与场景支持的主体，返回当前请求。"""
        image_presets = {"portrait", "idle", *DESKTOP_IMAGE_PRESETS}
        if self.media_type != ("image" if self.preset in image_presets else "video"):
            raise ValueError("预设用途与媒体类型不匹配")
        validate_debug_species("desktop" if self.preset.startswith("desktop-") else "wallpaper", self.species)
        return self


class GenerationOptionsQuery(GenerationOptionsTarget):
    """查询指定用途的生成设置，待机图可附带当前选用的预置配饰。"""

    accessory: Accessory = "none"


class ResetGenerationOptionRequest(GenerationOptionsQuery):
    """按提示词或参数单独重置已保存的默认设置，恢复默认。"""

    kind: Literal["prompt", "params"]


class PresetPromptRequest(GenerationOptionsTarget):
    """为壁纸与桌宠构造指定供应商的内置源模板。"""

    background: Literal["cream", "pink", "blue", "lavender"] = "blue"
    accessory: Literal["none", "bow-tie", "bandana", "glasses", "santa-hat"] = "none"
    include_decoration_constraint: bool = True
    model_name: str | None = None
    last_frame_mode: Literal["same", "custom", "none"] = "same"


class FormatGenerationPromptRequest(BaseModel):
    """按传入模型与尾帧模式重新显示调试提示词。"""

    prompt: str = Field(min_length=1, max_length=50_000)
    media_type: DebugMediaType
    model_name: str
    last_frame_mode: Literal["same", "custom", "none"] = "same"

    def formatted(self) -> str:
        """返回适合当前可灵模型的引用格式。"""
        if self.media_type == "image":
            return normalize_kling_image_refs(self.prompt, model_name=self.model_name)
        return normalize_kling_video_prompt(self.prompt, model=self.model_name, last_frame_mode=self.last_frame_mode)


class SaveGenerationOptionRequest(GenerationOptionsTarget):
    """保存目标用途的提示词或参数，name 为空时写入对应场景的生成默认值。"""

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] | None = None
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50_000)] | None = None
    params: dict[str, Any] | None = None

    @model_validator(mode="after")
    def check_option(self) -> "SaveGenerationOptionRequest":
        """确认提示词与参数只提交一项，返回校验后的请求。"""
        if (self.prompt is None) == (self.params is None):
            raise ValueError("请单独保存提示词或参数")
        return self

    def parameters(self, values: dict, *, active: bool) -> dict:
        """校验 values 中的模型字段，并返回与提示词独立的参数。"""
        model = generation_parameter_model(self)
        values = dict(values)
        automatic_seed = model is ComfyUIVideoParams and values.get("seed") is None
        if automatic_seed:
            values.pop("seed", None)
        params = model.model_validate(values)
        fields = {"prompt"}
        if active:
            self._validate_active_parameters(params)
            fields.update({"base_url", "custom_workflow", "extra_payload", "extra_settings"})
        stored = params.model_dump(exclude=fields)
        if automatic_seed:
            if active:
                stored.pop("seed", None)
            else:
                stored["seed"] = None
        return stored

    def _validate_active_parameters(self, params: BaseModel) -> None:
        """校验 params 中的图片数量、参考帧及请求覆盖是否适用于实际生成流程。"""
        if isinstance(params, (ComfyUIImageParams, ComfyUIVideoParams)) and params.custom_workflow:
            raise ValueError("保存生效参数前请清空自定义 Workflow JSON")
        if isinstance(params, ComfyUIVideoParams):
            if not params.use_same_last_frame:
                raise ValueError("生效视频参数需首尾帧使用同一张图")
            if params.model_frames is not None and align_h3_video_frames(params.model_frames) != params.model_frames:
                raise ValueError("模型帧数必须符合 17k+5，可留空自动对齐")
        if isinstance(params, KlingImageParams):
            if params.model_name not in get_args(KlingImageModel):
                raise ValueError("请选择生成流程支持的可灵生图模型")
            if params.extra_payload:
                raise ValueError("保存生效参数前请清空附加请求参数 JSON")
            if params.n != 1 or params.result_type != "single":
                raise ValueError("生效图片参数需使用单图模式，生成数量为 1")
        if isinstance(params, KlingVideoParams):
            if params.model not in get_args(KlingVideoModel) or params.resolution not in get_args(KlingVideoResolution):
                raise ValueError("请选择生成流程支持的可灵视频模型和分辨率")
            if params.last_frame_mode != "same":
                raise ValueError("生效视频参数需首尾帧使用同一张图")
            if params.extra_settings:
                raise ValueError("保存生效参数前请清空附加视频设置 JSON")


def generation_parameter_model(target: GenerationOptionsTarget):
    """为 target 返回供应商和媒体类型对应的参数模型。"""
    if target.provider == "comfyui":
        return ComfyUIImageParams if target.media_type == "image" else ComfyUIVideoParams
    return KlingImageParams if target.media_type == "image" else KlingVideoParams


def validate_active_generation_prompt(
    target: GenerationOptionsTarget, values: dict, *, templates: dict[str, dict[str, str]] | None = None,
) -> None:
    """校验 target 和 values 对应的实际提示词，壁纸另校验 templates 加入的装扮约束。"""
    values = dict(values)
    if values.get("seed") is None:
        values.pop("seed", None)
    params = generation_parameter_model(target).model_validate(values)
    validate_debug_prompt(params, has_secondary=False, run_id="default")
    if target.preset.startswith("desktop-"):
        return
    if isinstance(params, KlingImageParams) and target.preset == "idle":
        refs = KLING_IMAGE_4_REFS if params.model_name == "kling-4.0" else KLING_IMAGE_REFS
        for color in BACKGROUNDS:
            for accessory in ACCESSORY_NAMES:
                styled = render_saved_idle_prompt(
                    params.prompt, color, accessory, image_refs=refs, apply_decoration=True, templates=templates,
                )
                validate_debug_prompt(params.model_copy(update={"prompt": styled}),
                                      has_secondary=accessory != "none", run_id="default")
    elif isinstance(params, KlingVideoParams):
        styled = styled_video_prompt(
            params.prompt,
            templates=templates,
            full_body=target.preset in WALLPAPER_FULL_BODY_VIDEO_PRESETS,
        )
        validate_debug_prompt(params.model_copy(update={"prompt": styled}), has_secondary=False, run_id="default")


def _build_desktop_preset(req: PresetPromptRequest, templates: dict[str, str]) -> dict[str, Any]:
    """按请求的物种和动作返回方形色幕预设，以及供应商对应的参考帧参数。"""
    name = DESKTOP_SPECIES_NAMES[req.species]
    source_prompt = templates[req.preset]
    if req.preset in DESKTOP_IMAGE_PRESETS:
        refs = KLING_IMAGE_4_REFS if req.model_name == "kling-4.0" else KLING_IMAGE_REFS
        reference = refs[0] if req.provider == "kling" else "<Picture 1>"
        drag_pose = req.preset == "desktop-drag-pose"
        image_label = "拖动姿势图" if drag_pose else "待机图"
        return {
            "prompt": source_prompt.format(image_ref=reference),
            "recommended_params": {"width": 1024, "height": 1024} if req.provider == "comfyui" else {"aspect_ratio": "1:1"},
            "secondary_source": None,
            "preset_label": f"桌宠 · {image_label} · {name}",
        }

    label = DESKTOP_VIDEO_LABELS[req.preset]
    dragging = req.preset == "desktop-drag"
    duration = DESKTOP_DRAG_VIDEO_DURATION if dragging else DESKTOP_VIDEO_DURATION
    prompt = source_prompt
    if req.provider == "kling":
        prompt = normalize_kling_video_prompt(
            source_prompt, model=req.model_name or "kling-3.0", last_frame_mode="same" if dragging else req.last_frame_mode,
        )
    return {
        "prompt": prompt,
        "source_prompt": source_prompt,
        "recommended_params": (
            {
                "sample_width": DESKTOP_VIDEO_SIZE,
                "sample_height": DESKTOP_VIDEO_SIZE,
                "output_width": DESKTOP_VIDEO_SIZE,
                "output_height": DESKTOP_VIDEO_SIZE,
                "duration_seconds": float(duration),
            }
            if req.provider == "comfyui" else {"duration": duration}
        ),
        "secondary_source": None,
        "preset_label": f"桌宠 · {label} · {name}",
    }


def build_preset_prompt(
    req: PresetPromptRequest,
    current_settings: dict,
) -> dict[str, Any]:
    """根据请求 req 和默认配置 current_settings，返回调试提示词与推荐参数。"""
    templates = current_settings.get("prompt_templates")
    if templates is None:
        templates = load_prompt_templates()
    if req.preset.startswith("desktop-"):
        return _build_desktop_preset(req, templates[f"desktop.{req.species}"])

    label = WALLPAPER_SPECIES_NAMES[req.species]
    kling_refs = KLING_IMAGE_4_REFS if req.model_name == "kling-4.0" else KLING_IMAGE_REFS
    image_refs = kling_refs if req.provider == "kling" else ("<Picture 1>", "<Picture 2>")
    prompts = current_settings["prompts"]
    if req.media_type == "image":
        image_prompt = prompts[req.species]["image"] if req.species != "multi" else ""
        if req.preset == "portrait":
            prompt = portrait_prompt(image_prompt, req.species, image_ref=image_refs[0], templates=templates)
            recommended: dict[str, Any] = (
                {"width": PORTRAIT_IMAGE_SIZE[0], "height": PORTRAIT_IMAGE_SIZE[1]}
                if req.provider == "comfyui"
                else {"aspect_ratio": "1:1"}
            )
            return {
                "prompt": prompt,
                "recommended_params": recommended,
                "secondary_source": None,
                "preset_label": f"正面照 · {label}",
            }
        # 待机图 (16:9)
        decoration = {"background": req.background, "accessory": req.accessory}
        prompt = styled_idle_prompt(image_prompt, decoration, req.species, image_refs=image_refs, templates=templates)
        recommended = (
            {"width": current_settings["image_width"], "height": current_settings["image_height"]}
            if req.provider == "comfyui"
            else {"aspect_ratio": "16:9"}
        )
        return {
            "prompt": prompt,
            "recommended_params": recommended,
            "secondary_source": f"accessory:{req.accessory}" if req.accessory != "none" else None,
            "preset_label": (
                f"待机图 · {label} · "
                f"{BACKGROUND_NAMES[req.background]} · {ACCESSORY_NAMES[req.accessory]}"
            ),
        }

    prompt_key, slot_name = WALLPAPER_VIDEO_SLOTS.get(req.preset, ("idle", req.preset))
    base = (
        templates["wallpaper.multi"][prompt_key]
        if req.species == "multi" else prompts[req.species][prompt_key]
    )
    source_prompt = (
        styled_video_prompt(
            base,
            templates=templates,
            full_body=req.preset in WALLPAPER_FULL_BODY_VIDEO_PRESETS,
        )
        if req.include_decoration_constraint
        else base
    )
    prompt = source_prompt
    if req.provider == "kling":
        prompt = normalize_kling_video_prompt(
            prompt,
            model=req.model_name or "kling-3.0",
            last_frame_mode=req.last_frame_mode,
        )
    default_duration = default_wallpaper_video_duration(req.species, req.preset)
    if req.provider == "comfyui":
        recommended = {
            "output_width": current_settings["video_width"],
            "output_height": current_settings["video_height"],
            "duration_seconds": float(default_duration),
            **WALLPAPER_COMFYUI_EXTRA_PARAMS.get((req.species, req.preset), {}),
        }
    else:
        has_custom_duration = (
            (req.species == "cat" and req.preset == "idle-video")
            or req.preset in WALLPAPER_ACTION_DURATIONS
            or (req.species == "cat" and req.preset in CAT_WALLPAPER_ACTION_DURATIONS)
        )
        recommended = {"duration": default_duration} if has_custom_duration else {}
    return {
        "prompt": prompt,
        "source_prompt": source_prompt,  # 保留原文，切换模型时无需反向转换已渲染的文字。
        "recommended_params": recommended,
        "secondary_source": None,
        "preset_label": f"{slot_name} · {label}",
    }


def build_generation_options(
    target: GenerationOptionsTarget, settings: Settings, defaults: dict, saved: dict, *,
    accessory: Accessory = "none",
) -> dict[str, Any]:
    """合并指定用途的默认设置与已保存字段，返回编辑用提示词、原文、参数及自定义状态。"""
    is_image = target.media_type == "image"
    background = saved.get("background", "blue")
    initial = {}
    if target.provider == "comfyui":
        initial["base_url"] = settings.comfyui_base_url
    elif is_image:
        initial["model_name"] = settings.kling_image_model
    else:
        initial.update(model=settings.kling_video_model, resolution=settings.kling_video_resolution,
                       duration=settings.kling_video_duration)

    model_name = saved.get("model_name", initial.get("model_name")) if is_image else saved.get("model", initial.get("model"))
    template = build_preset_prompt(PresetPromptRequest(
        **target.model_dump(include={"provider", "species", "media_type", "preset"}),
        model_name=model_name, background=background, accessory=accessory,
        include_decoration_constraint=False,
    ), defaults)
    has_saved_prompt = "prompt" in saved
    has_saved_params = any(key not in {"prompt", "background"} for key in saved)
    source = saved["prompt"] if has_saved_prompt else template.get("source_prompt", template["prompt"])
    if has_saved_prompt and target.preset == "idle":
        refs = (
            (KLING_IMAGE_4_REFS if model_name == "kling-4.0" else KLING_IMAGE_REFS)
            if target.provider == "kling"
            else ("<Picture 1>", "<Picture 2>")
        )
        source = render_saved_idle_prompt(
            source, background, accessory, image_refs=refs, apply_decoration=accessory != "none",
            templates=defaults.get("prompt_templates"),
        )

    overrides = {key: value for key, value in saved.items() if key not in {"prompt", "background"}}
    automatic_seed = (
        target.provider == "comfyui" and not is_image
        and not target.preset.startswith("desktop-") and saved.get("seed") is None
    )
    if automatic_seed:
        overrides.pop("seed", None)
    options = generation_parameter_model(target).model_validate({
        **initial, **template["recommended_params"], **overrides, "prompt": source,
    }).model_dump(exclude={"prompt"})
    if automatic_seed:
        options["seed"] = None  # 壁纸视频未指定 Seed 时随任务生成。

    prompt = source
    if target.provider == "kling" and options["auto_format_prompt"]:
        prompt = FormatGenerationPromptRequest(
            prompt=source, media_type=target.media_type, model_name=model_name,
            last_frame_mode=options.get("last_frame_mode", "same"),
        ).formatted()
    return {
        "prompt": prompt,
        "source_prompt": source,
        "params": options,
        "label": template["preset_label"],
        "custom_prompt": False,
        "custom_params": has_saved_params,
    }


def apply_generation_option_update(
    body: SaveGenerationOptionRequest, settings: Settings, defaults: dict, saved: dict,
) -> dict:
    """用当前设置 saved 校验保存请求；提示词直接返回生效条目，参数返回相对默认参数的差异项。"""
    builtin = build_generation_options(body, settings, defaults, {})
    current = build_generation_options(body, settings, defaults, saved)
    is_multi = body.species == "multi"
    if body.prompt is not None:
        background = saved.get("background", "blue")
        color = f"{BACKGROUNDS[background]}（{BACKGROUND_NAMES[background]}）"
        prompt_for_check = (
            body.prompt.replace(color, "{background}").replace("{{BACKGROUND}}", "{background}")
            if body.preset == "idle" else body.prompt
        )
        if not is_multi:
            validate_active_generation_prompt(
                body, {**current["params"], "prompt": prompt_for_check}, templates=defaults.get("prompt_templates"),
            )
        stored_prompt = (
            format_prompt_for_provider(prompt_for_check, provider="comfyui", media_type=body.media_type)
            if body.provider == "kling"
            else prompt_for_check
        )
        return {"prompt": stored_prompt, "background": background} if body.preset == "idle" else {"prompt": stored_prompt}

    params = body.parameters(
        {**current["params"], **body.params, "prompt": current["source_prompt"]},
        active=not is_multi,
    )
    kept_prompt = {key: saved[key] for key in ("prompt", "background") if key in saved}
    diff_params = {
        key: value for key, value in params.items()
        if value != builtin["params"].get(key)
    }
    next_saved = {**kept_prompt, **diff_params}
    if not is_multi:
        updated = build_generation_options(body, settings, defaults, next_saved)
        validate_active_generation_prompt(
            body, {**updated["params"], "prompt": next_saved.get("prompt", updated["source_prompt"])},
            templates=defaults.get("prompt_templates"),
        )
    return diff_params


def other_debug_provider(provider: DebugProvider) -> DebugProvider:
    """返回与 provider 对应的另一个调试台供应商分支。"""
    return "kling" if provider == "comfyui" else "comfyui"


def _target_prompt_format_options(
    provider: DebugProvider, media_type: DebugMediaType, settings: Settings, saved: dict,
) -> tuple[str | None, Literal["same", "custom", "none"]]:
    """解析目标供应商当前生效的模型名与视频尾帧模式，供跨分支提示词格式转换使用。"""
    if provider != "kling":
        return None, "same"
    if media_type == "image":
        return saved.get("model_name", settings.kling_image_model), "same"
    return saved.get("model", settings.kling_video_model), saved.get("last_frame_mode", "same")


def format_prompt_for_provider(
    prompt: str,
    *,
    provider: DebugProvider,
    media_type: DebugMediaType,
    model_name: str | None = None,
    last_frame_mode: Literal["same", "custom", "none"] = "same",
) -> str:
    """将提示词参考图/首尾帧占位符转换为目标供应商与媒体类型对应的格式。"""
    if provider == "comfyui":
        return normalize_comfyui_image_refs(prompt) if media_type == "image" else normalize_comfyui_video_prompt(prompt)
    if media_type == "image":
        return normalize_kling_image_refs(prompt, model_name=model_name or "kling-v3-omni")
    return normalize_kling_video_prompt(prompt, model=model_name or "kling-3.0", last_frame_mode=last_frame_mode)


def resolve_named_prompt_pair(
    target: GenerationOptionsTarget,
    prompt: str,
    settings: Settings,
    saved_by_provider: dict[DebugProvider, dict],
) -> dict[DebugProvider, str]:
    """为当前分支与另一分支生成各自对应格式的命名提示词，实现双向同步保存。"""
    other = other_debug_provider(target.provider)
    current_saved = saved_by_provider.get(target.provider, {})
    other_saved = saved_by_provider.get(other, {})
    current_model, current_tail = _target_prompt_format_options(
        target.provider, target.media_type, settings, current_saved,
    )
    other_model, other_tail = _target_prompt_format_options(
        other, target.media_type, settings, other_saved,
    )
    has_comfy_ref = bool(_PICTURE_1_RE.search(prompt) or _PICTURE_2_RE.search(prompt))
    if target.provider == "kling" and not has_comfy_ref:
        current_prompt = prompt
    else:
        current_prompt = format_prompt_for_provider(
            prompt,
            provider=target.provider,
            media_type=target.media_type,
            model_name=current_model,
            last_frame_mode=current_tail,
        )
    other_prompt = format_prompt_for_provider(
        prompt,
        provider=other,
        media_type=target.media_type,
        model_name=other_model,
        last_frame_mode=other_tail,
    )
    return {target.provider: current_prompt, other: other_prompt}


def build_named_generation_options(
    target: GenerationOptionsTarget,
    settings: Settings,
    saved: dict,
    current_prompts: dict,
    other_prompts: dict,
    named_params: dict,
    *,
    auto_format_prompt: bool = True,
) -> dict[str, dict]:
    """合并本分支与另一分支的命名提示词并按本分支格式转换，参数仍保持各自独立。"""
    model_name, last_frame_mode = _target_prompt_format_options(target.provider, target.media_type, settings, saved)
    prompts = dict(current_prompts)
    for name, text in other_prompts.items():
        if name not in prompts and isinstance(text, str):
            prompts[name] = format_prompt_for_provider(
                text,
                provider=target.provider,
                media_type=target.media_type,
                model_name=model_name,
                last_frame_mode=last_frame_mode,
            )
    if target.provider == "kling" and auto_format_prompt:
        formatted_prompts: dict[str, Any] = {}
        for name, text in prompts.items():
            if not isinstance(text, str):
                formatted_prompts[name] = text
                continue
            source = text
            other_text = other_prompts.get(name)
            if (
                target.media_type == "video"
                and model_name == "kling-4.0"
                and isinstance(other_text, str)
                and format_prompt_for_provider(
                    other_text,
                    provider="kling",
                    media_type="video",
                    model_name="kling-3.0",
                    last_frame_mode=last_frame_mode,
                )
                == text
            ):
                source = other_text
            formatted_prompts[name] = format_prompt_for_provider(
                source,
                provider="kling",
                media_type=target.media_type,
                model_name=model_name,
                last_frame_mode=last_frame_mode,
            )
        prompts = formatted_prompts
    return {
        "prompt": dict(sorted(prompts.items())),
        "params": named_params,
    }


def build_debug_meta(settings: Settings, current_generation_settings: dict) -> dict[str, Any]:
    """返回调试台初始化所需的默认值、模型建议、端点和预置素材清单。"""
    comfy_endpoints = [settings.comfyui_base_url]
    if settings.comfyui_secondary_base_url:
        comfy_endpoints.append(settings.comfyui_secondary_base_url)

    sample_sources = [
        {"id": "sample:cat", "label": "示例猫咪原照", "url": "/api/assets/samples/cat/upload"},
        {"id": "sample:dog", "label": "示例狗狗原照", "url": "/api/assets/samples/dog/upload"},
    ]
    if (settings.assets_dir / "default-wallpaper" / "idle.jpg").is_file():
        sample_sources.append(
            {"id": "sample:default-idle", "label": "默认狗狗待机图 (16:9)", "url": "/api/assets/default-wallpaper/idle"}
        )
    if (settings.assets_dir / "desktop-pets" / "bird.webp").is_file():
        sample_sources.append({"id": "sample:bird", "label": "示例桌宠鸟", "url": "/api/assets/desktop-pets/bird"})

    accessories = [
        {
            "id": key,
            "label": label,
            "source": f"accessory:{key}" if key != "none" else None,
            "thumbnail_url": f"/api/assets/decoration/{key}" if key != "none" else None,
        }
        for key, label in ACCESSORY_NAMES.items()
    ]
    backgrounds = [
        {"id": key, "label": BACKGROUND_NAMES[key], "color": color}
        for key, color in BACKGROUNDS.items()
    ]

    return {
        "comfyui": {
            "default_base_url": settings.comfyui_base_url,
            "endpoints": comfy_endpoints,
            "image_defaults": ComfyUIImageParams(
                base_url=settings.comfyui_base_url,
                prompt=current_generation_settings["prompts"]["cat"]["image"],
                width=current_generation_settings["image_width"],
                height=current_generation_settings["image_height"],
            ).model_dump(exclude={"custom_workflow"}),
            "video_defaults": ComfyUIVideoParams(
                base_url=settings.comfyui_base_url,
                prompt=current_generation_settings["prompts"]["cat"]["idle"],
                output_width=current_generation_settings["video_width"],
                output_height=current_generation_settings["video_height"],
                duration_seconds=float(CAT_IDLE_VIDEO_DURATION),
            ).model_dump(exclude={"custom_workflow"}),
            "suggested_models": {
                "image_unets": [DEFAULT_IMAGE_UNET],
                "video_unets": [DEFAULT_VIDEO_UNET],
                "loras": [DEFAULT_VIDEO_LORA],
                "clips": [CLIP],
                "image_vaes": [DEFAULT_IMAGE_VAE],
                "video_vaes": [DEFAULT_VIDEO_VAE],
                "samplers": ["euler", "euler_ancestral", "heun", "dpmpp_2m", "dpmpp_sde", "lcm", "uni_pc"],
                "schedulers": ["simple", "normal", "karras", "exponential", "sgm_uniform", "beta"],
                "weight_dtypes": ["default", "fp8_e4m3fn", "fp8_e4m3fn_fast", "fp8_e5m2"],
                "upscale_methods": ["bicubic", "bilinear", "lanczos", "area", "nearest-exact"],
                "crops": ["center", "disabled"],
            },
        },
        "kling": {
            "api_key_configured": bool(settings.kling_api_key),
            "base_url": settings.kling_base_url,
            "image_defaults": KlingImageParams(
                prompt=normalize_kling_image_refs(
                    current_generation_settings["prompts"]["cat"]["image"],
                    model_name=settings.kling_image_model,
                ),
                model_name=settings.kling_image_model,
            ).model_dump(exclude={"extra_payload"}),
            "video_defaults": KlingVideoParams(
                prompt=normalize_kling_video_prompt(
                    current_generation_settings["prompts"]["cat"]["idle"],
                    model=settings.kling_video_model,
                ),
                model=settings.kling_video_model,
                resolution=settings.kling_video_resolution,
                duration=(
                    CAT_IDLE_VIDEO_DURATION
                    if settings.kling_video_duration == Settings.kling_video_duration
                    else settings.kling_video_duration
                ),
            ).model_dump(exclude={"extra_settings"}),
            "suggested_models": {
                "image_models": ["kling-v3-omni", "kling-image-o1", "kling-4.0"],
                "image_resolutions": ["1k", "2k", "4k", "8k"],
                "aspect_ratios": ["16:9", "1:1", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9", "auto"],
                "result_types": ["single", "series"],
                "video_models": ["kling-3.0", "kling-4.0"],
                "video_resolutions": ["720p", "1080p"],
            },
        },
        "samples": sample_sources,
        "backgrounds": backgrounds,
        "accessories": accessories,
        "prompts": current_generation_settings["prompts"],
        "portrait_size": {"width": PORTRAIT_IMAGE_SIZE[0], "height": PORTRAIT_IMAGE_SIZE[1]},
    }


def _extract_choice_list(node_info: dict, input_name: str) -> list[str]:
    """从 ComfyUI /object_info 节点定义中提取可选下拉项。"""
    if not isinstance(node_info, dict):
        return []
    inputs = node_info.get("input") or {}
    for group in ("required", "optional"):
        spec = (inputs.get(group) or {}).get(input_name)
        if isinstance(spec, list) and spec:
            first = spec[0]
            if isinstance(first, list):
                return [str(item) for item in first if isinstance(item, (str, int, float))]
    return []


class DebugRunConflict(Exception):
    """表示任务当前无法确认取消，调用方应保留任务并继续查询。"""


class DebugRunner:
    """管理独立的 ComfyUI 与可灵调试任务队列、远端通信、文件存储与取消控制。"""

    def __init__(
        self,
        settings: Settings,
        db: DemoDatabase,
        *,
        comfyui_client: httpx.AsyncClient | None = None,
        kling_client: httpx.AsyncClient | None = None,
    ):
        self.settings = settings
        self.db = db
        self._comfyui_client = comfyui_client or httpx.AsyncClient(timeout=90, trust_env=False)
        self._kling_client = kling_client or httpx.AsyncClient(timeout=90)
        self._owns_comfyui_client = comfyui_client is None
        self._owns_kling_client = kling_client is None
        self._tasks: dict[str, asyncio.Task] = {}

    async def start(self) -> None:
        """启动持久化的未完成任务，无需参数，无返回值。"""
        for run in self.db.list_incomplete_debug_runs():
            self.enqueue(run["id"])

    async def close(self) -> None:
        """停止本地执行并保留任务状态供重启恢复，无需参数，无返回值。"""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        if self._owns_comfyui_client:
            await self._comfyui_client.aclose()
        if self._owns_kling_client:
            await self._kling_client.aclose()

    def _rel_path(self, path: Path) -> str:
        return path.resolve().relative_to(self.settings.data_dir.resolve()).as_posix()

    def resolve_data_path(self, stored_path: str) -> Path:
        base = self.settings.data_dir.resolve()
        candidate = (base / stored_path).resolve()
        if candidate != base and base not in candidate.parents:
            raise FileNotFoundError("非法文件路径")
        return candidate

    def resolve_source_image(self, session_id: str, source: str) -> Path:
        """解析参考图引用标识并返回对应的本地只读文件路径。"""
        if source == "sample:cat":
            path = self.settings.assets_dir / "samples" / "cat" / "sample-upload.jpg"
        elif source == "sample:dog":
            path = self.settings.assets_dir / "samples" / "dog" / "sample-upload.jpg"
        elif source == "sample:bird":
            path = self.settings.assets_dir / "desktop-pets" / "bird.webp"
        elif source == "sample:default-idle":
            path = self.settings.assets_dir / "default-wallpaper" / "idle.jpg"
        elif source.startswith("accessory:"):
            key = source.split(":", 1)[1]
            if key not in ACCESSORY_NAMES or key == "none":
                raise ValueError(f"未知的配饰标识: {key}")
            path = self.settings.assets_dir / "decoration" / f"{key}.webp"
        elif source.startswith("pet-original:"):
            pet_id = source.split(":", 1)[1]
            pet = self.db.get_pet(session_id, pet_id)
            if not pet or not pet.get("original_photo_path"):
                raise ValueError("所选宠物的原照不存在")
            path = self.resolve_data_path(pet["original_photo_path"])
        elif source.startswith("pet-idle:"):
            version_id = source.split(":", 1)[1]
            version = self.db.get_version_for_session(session_id, version_id)
            if not version:
                raise ValueError("所选宠物待机图版本不存在")
            path = self.resolve_data_path(version["idle_image_path"])
        elif source.startswith("debug-output:"):
            parts = source.split(":")
            if len(parts) != 3 or not parts[2].isdigit():
                raise ValueError("无效的调试产出引用格式")
            run = self.db.get_debug_run(session_id, parts[1])
            idx = int(parts[2])
            if not run or idx >= len(run["output_files"]):
                raise ValueError("引用的调试产出不存在")
            entry = run["output_files"][idx]
            if entry.get("kind") != "image":
                raise ValueError("只能引用图片类型的调试产出作为参考图")
            path = self.resolve_data_path(entry["rel_path"])
        elif source.startswith("debug-input:"):
            parts = source.split(":")
            if len(parts) != 3 or parts[2] not in {"primary", "secondary"}:
                raise ValueError("无效的调试输入引用格式")
            run = self.db.get_debug_run(session_id, parts[1])
            entry = (run or {}).get("input_files", {}).get(parts[2])
            if not entry:
                raise ValueError("引用的调试输入图不存在")
            path = self.resolve_data_path(entry["rel_path"])
        else:
            raise ValueError(f"不支持的参考图来源: {source}")

        if not path.is_file():
            raise ValueError(f"参考图文件不存在: {source}")
        return path

    def copy_source_to_run(self, source_path: Path, target_dir: Path, stem: str) -> Path:
        target_dir.mkdir(parents=True, exist_ok=True)
        ext = source_path.suffix.lower() or ".png"
        target = target_dir / f"{stem}{ext}"
        shutil.copyfile(source_path, target)
        return target

    async def inspect_comfyui(self, base_url: str) -> dict[str, Any]:
        """探测 ComfyUI 连通性、GPU 设备及模型/采样器选项。"""
        endpoint = validate_http_endpoint(base_url or self.settings.comfyui_base_url)
        try:
            stats_resp = await self._comfyui_client.get(f"{endpoint}/system_stats", timeout=5)
            if stats_resp.status_code >= 400:
                return {"online": False, "endpoint": endpoint, "error": f"ComfyUI 返回 HTTP {stats_resp.status_code}"}
            stats = stats_resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            return {"online": False, "endpoint": endpoint, "error": f"无法连接 ComfyUI：{exc}"}

        node_names = ("UNETLoader", "CLIPLoader", "VAELoader", "LoraLoaderModelOnly", "KSampler")

        async def fetch_node(name: str) -> tuple[str, dict]:
            try:
                resp = await self._comfyui_client.get(f"{endpoint}/object_info/{name}", timeout=5)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict):
                        return name, data.get(name) or {}
            except (httpx.HTTPError, ValueError):
                pass
            return name, {}

        fetched = dict(await asyncio.gather(*(fetch_node(name) for name in node_names)))
        devices = [
            {
                "name": str(dev.get("name", "")),
                "type": str(dev.get("type", "")),
                "vram_total_mb": round(int(dev.get("vram_total", 0)) / (1024 * 1024)),
                "vram_free_mb": round(int(dev.get("vram_free", 0)) / (1024 * 1024)),
            }
            for dev in (stats.get("devices") or [])
            if isinstance(dev, dict)
        ]
        return {
            "online": True,
            "endpoint": endpoint,
            "devices": devices,
            "models": {
                "unets": _extract_choice_list(fetched["UNETLoader"], "unet_name"),
                "weight_dtypes": _extract_choice_list(fetched["UNETLoader"], "weight_dtype"),
                "clips": _extract_choice_list(fetched["CLIPLoader"], "clip_name"),
                "clip_types": _extract_choice_list(fetched["CLIPLoader"], "type"),
                "vaes": _extract_choice_list(fetched["VAELoader"], "vae_name"),
                "loras": _extract_choice_list(fetched["LoraLoaderModelOnly"], "lora_name"),
                "samplers": _extract_choice_list(fetched["KSampler"], "sampler_name"),
                "schedulers": _extract_choice_list(fetched["KSampler"], "scheduler"),
            },
        }

    def enqueue(self, run_id: str) -> None:
        existing = self._tasks.get(run_id)
        if existing is not None and not existing.done():
            return
        task = asyncio.create_task(self._execute_run(run_id))
        self._tasks[run_id] = task

        def _cleanup(finished: asyncio.Task) -> None:
            if self._tasks.get(run_id) is finished:
                self._tasks.pop(run_id)

        task.add_done_callback(_cleanup)

    async def wait_for_run(self, run_id: str) -> dict:
        """执行或接续指定模型任务并返回终态，调用者取消等待时保留远端执行状态。"""
        run = self.db.get_debug_run_any(run_id)
        if run and run["status"] in {"queued", "running"}:
            self.enqueue(run_id)
            await asyncio.shield(self._tasks[run_id])
            run = self.db.get_debug_run_any(run_id)
        if run is None:
            raise ProviderError("模型任务记录不存在")
        return run

    async def cancel_run(self, session_id: str, run_id: str) -> dict | None:
        """按会话取消指定任务，返回最新记录，无法确认远端取消时抛出冲突。"""
        run = self.db.get_debug_run(session_id, run_id)
        if not run or run["status"] not in {"queued", "running"}:
            return run

        if run["provider"] == "kling" and (run.get("remote_task_id") or run["stage"] == "submitting"):
            raise DebugRunConflict("可灵任务已进入远端提交或执行阶段，调试台无法取消，任务将继续查询")
        if run["provider"] == "comfyui" and run.get("remote_task_id"):
            if run["stage"] == "submitting" and run_id in self._tasks:
                raise DebugRunConflict("ComfyUI 正在确认任务提交，请稍后取消")
            await self._cancel_comfyui_prompt(run["endpoint"], run["remote_task_id"])
            run = self.db.get_debug_run(session_id, run_id)
            if not run or run["status"] == "ready":
                return run

        run = self.db.update_debug_run(
            run_id, status="cancelled", stage="cancelled", error_message="已手动取消调试任务",
        )
        task = self._tasks.get(run_id)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return run

    async def delete_run(self, session_id: str, run_id: str) -> bool:
        """取消并删除会话下的指定任务及本地文件，返回是否找到并删除任务。"""
        await self.cancel_run(session_id, run_id)
        deleted = self.db.delete_debug_run(session_id, run_id)
        if not deleted:
            return False
        shutil.rmtree(self.settings.data_dir / "debug_runs" / run_id, ignore_errors=True)
        return True

    async def _cancel_comfyui_prompt(self, endpoint: str, prompt_id: str) -> None:
        async def read_queue() -> dict:
            return await self._comfy_json("GET", f"{endpoint}/queue", timeout=5)

        try:
            queue = await read_queue()
            if prompt_id in _queue_prompt_ids(queue.get("queue_pending")):
                response = await self._comfyui_client.post(
                    f"{endpoint}/queue", json={"delete": [prompt_id]}, timeout=5,
                )
                response.raise_for_status()
                queue = await read_queue()
            if prompt_id in _queue_prompt_ids(queue.get("queue_running")):
                response = await self._comfyui_client.post(
                    f"{endpoint}/interrupt", json={"prompt_id": prompt_id}, timeout=5,
                )
                response.raise_for_status()
            for _ in range(5):
                queue = await read_queue()
                active_ids = _queue_prompt_ids(queue.get("queue_running")) | _queue_prompt_ids(queue.get("queue_pending"))
                if prompt_id not in active_ids:
                    history = await self._comfy_json("GET", f"{endpoint}/history/{quote(prompt_id, safe='')}", timeout=5)
                    status = (history.get(prompt_id) or {}).get("status") or {}
                    if status.get("completed") and status.get("status_str") == "success":
                        raise DebugRunConflict("ComfyUI 已完成任务，调试台将继续收取成品")
                    return
                await asyncio.sleep(0.3)
        except (httpx.HTTPError, ProviderError, ValueError) as exc:
            raise DebugRunConflict("无法确认 ComfyUI 已取消任务，调试台将继续查询") from exc
        raise DebugRunConflict("ComfyUI 任务仍在队列中，调试台将继续查询")

    async def _execute_run(self, run_id: str) -> None:
        started = time.monotonic()
        run = self.db.get_debug_run_any(run_id)
        if not run or run["status"] not in {"queued", "running"}:
            return
        output_dir = self.settings.data_dir / "debug_runs" / run_id / "outputs"
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            if run["status"] == "queued":
                self.db.update_debug_run(run_id, status="running", stage="preparing", progress=10)
            if run["provider"] == "comfyui":
                outputs = await self._run_comfyui(run, output_dir)
            else:
                outputs = await self._run_kling(run, output_dir)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            self.db.update_debug_run(
                run_id,
                status="ready",
                stage="ready",
                progress=100,
                output_files=outputs,
                error_message=None,
                elapsed_ms=elapsed_ms,
            )
        except (ProviderError, AssetValidationError, ValueError) as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            self.db.update_debug_run(
                run_id,
                status="failed",
                stage="failed",
                error_message=str(exc),
                elapsed_ms=elapsed_ms,
            )
        except Exception:
            logger.exception("调试任务 %s 发生未预期异常", run_id)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            self.db.update_debug_run(
                run_id,
                status="failed",
                stage="failed",
                error_message="调试执行发生内部异常，请查看后端日志",
                elapsed_ms=elapsed_ms,
            )

    # ── ComfyUI 执行分支 ──────────────────────────────────────────────────────

    async def _comfy_json(self, method: str, url: str, **kwargs) -> dict:
        try:
            resp = await self._comfyui_client.request(method, url, **kwargs)
            if resp.status_code >= 400:
                detail = resp.text[:240].strip()
                raise ProviderError(
                    f"ComfyUI 接口返回 HTTP {resp.status_code}" + (f"：{detail}" if detail else ""),
                    resp.status_code >= 500 and method == "GET",
                )
            data = resp.json()
            if not isinstance(data, dict):
                raise ValueError("响应不是 JSON 对象")
            return data
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(f"无法连接或解析 ComfyUI 响应（{exc}）", method == "GET") from exc

    async def _comfy_upload(self, endpoint: str, path: Path, name: str, *, flatten_rgba: bool = False) -> str:
        mime = {".png": "image/png", ".webp": "image/webp"}.get(path.suffix.lower(), "image/jpeg")
        limit = self.settings.comfyui_reference_max_bytes
        if flatten_rgba:
            file_obj = await asyncio.to_thread(_flatten_rgba_to_white, path)
        elif limit and path.stat().st_size > limit:
            file_obj = await asyncio.to_thread(_compress_reference, path, limit)
            name = str(Path(name).with_suffix(".jpg"))
            mime = "image/jpeg"
        else:
            file_obj = path.open("rb")
        with file_obj:
            uploaded = await self._comfy_json(
                "POST",
                f"{endpoint}/upload/image",
                files={"image": (name, file_obj, mime)},
                data={"type": "input", "subfolder": "pet_wallpaper_debug", "overwrite": "true"},
            )
        returned_name = uploaded.get("name")
        subfolder = uploaded.get("subfolder") or ""
        if not isinstance(returned_name, str) or not returned_name:
            raise ProviderError("ComfyUI 上传图片响应缺少文件名")
        return f"{subfolder}/{returned_name}" if subfolder else returned_name

    async def _comfy_download(self, endpoint: str, item: dict, target: Path, *, is_video: bool) -> None:
        limit = 150 * 1024 * 1024 if is_video else 30 * 1024 * 1024
        tmp = target.with_suffix(".part")
        try:
            async with self._comfyui_client.stream(
                "GET",
                f"{endpoint}/view",
                params={
                    "filename": item["filename"],
                    "subfolder": item.get("subfolder", ""),
                    "type": item.get("type", "output"),
                },
            ) as resp:
                resp.raise_for_status()
                total = 0
                with tmp.open("wb") as handle:
                    async for chunk in resp.aiter_bytes():
                        total += len(chunk)
                        if total > limit:
                            raise ProviderError("ComfyUI 调试成品体积超出限制")
                        handle.write(chunk)
                if not total:
                    raise ProviderError("ComfyUI 调试成品为空")
            tmp.replace(target)
        except httpx.HTTPError as exc:
            raise ProviderError(f"下载 ComfyUI 成品失败：{exc}", True) from exc
        finally:
            tmp.unlink(missing_ok=True)

    async def _submit_comfyui(self, run: dict) -> str:
        run_id = run["id"]
        media_type = run["media_type"]
        raw_params = run["params"]
        inputs = run["input_files"]
        primary_entry = inputs.get("primary")
        if not primary_entry:
            raise ValueError("缺少主参考图")
        primary_path = self.resolve_data_path(primary_entry["rel_path"])
        secondary_entry = inputs.get("secondary")
        secondary_path = self.resolve_data_path(secondary_entry["rel_path"]) if secondary_entry else None

        if media_type == "image":
            params = ComfyUIImageParams.model_validate(raw_params)
            endpoint = validate_http_endpoint(params.base_url or self.settings.comfyui_base_url)
        else:
            params = ComfyUIVideoParams.model_validate(raw_params)
            endpoint = validate_http_endpoint(params.base_url or self.settings.comfyui_base_url)

        self.db.update_debug_run(run_id, stage="uploading", progress=20, endpoint=endpoint)
        primary_ref = await self._comfy_upload(endpoint, primary_path, f"dbg-{run_id}-primary{primary_path.suffix}")
        secondary_ref: str | None = None
        if secondary_path is not None:
            flatten = params.flatten_secondary_rgba if isinstance(params, ComfyUIImageParams) else False
            secondary_ref = await self._comfy_upload(
                endpoint, secondary_path, f"dbg-{run_id}-secondary{secondary_path.suffix}", flatten_rgba=flatten
            )

        prefix = f"pet_wallpaper_debug/{run_id}/{media_type}"
        if params.custom_workflow:
            placeholder_map = {"{{PRIMARY_IMAGE}}": primary_ref}
            if secondary_ref is not None:
                placeholder_map["{{SECONDARY_IMAGE}}"] = secondary_ref
            elif isinstance(params, ComfyUIVideoParams) and params.use_same_last_frame:
                placeholder_map["{{SECONDARY_IMAGE}}"] = primary_ref
            graph = _replace_placeholders(copy.deepcopy(params.custom_workflow), placeholder_map)
        elif isinstance(params, ComfyUIImageParams):
            graph = params.build_workflow(primary_ref, prefix, secondary_reference=secondary_ref)
        else:
            last_ref = None
            if not params.use_same_last_frame:
                if secondary_ref is None:
                    raise ValueError("已取消「首尾共用同一参考图」，请上传或选择尾帧参考图")
                last_ref = secondary_ref
            dog_slot = {
                "左侧交互 · 狗狗": "left",
                "中央交互 · 狗狗": "center",
                "右侧交互 · 狗狗": "right",
            }.get(run.get("preset_label", ""))
            if dog_slot:
                adapted = adapt_dog_zone_prompt(
                    params.prompt, dog_slot, primary_path, species="dog",
                    prompts_path=self.settings.prompts_path,
                )
                if adapted != params.prompt:
                    params = params.model_copy(update={"prompt": adapted})
            graph = params.build_workflow(primary_ref, prefix, last_frame_reference=last_ref)

        task_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"pet-wallpaper-debug/{run_id}"))
        self.db.update_debug_run(
            run_id,
            stage="submitting",
            progress=35,
            remote_task_id=task_id,
            request_payload={"endpoint": endpoint, "prompt_id": task_id, "workflow": graph},
        )
        queued = await self._comfy_json("POST", f"{endpoint}/prompt", json={"prompt": graph, "prompt_id": task_id})
        returned_id = queued.get("prompt_id")
        if not isinstance(returned_id, str) or not returned_id:
            raise ProviderError("ComfyUI 提交调试任务后未返回 prompt_id")
        self.db.update_debug_run(run_id, stage="polling", progress=50, remote_task_id=returned_id)
        return returned_id

    async def _run_comfyui(self, run: dict, output_dir: Path) -> list[dict]:
        run_id = run["id"]
        endpoint = run["endpoint"]
        returned_id = run.get("remote_task_id")
        if not returned_id:
            returned_id = await self._submit_comfyui(run)
        elif run["stage"] == "submitting":
            self.db.update_debug_run(run_id, stage="polling", progress=50)
        is_custom = bool(run["params"].get("custom_workflow"))
        deadline = time.monotonic() + self.settings.comfyui_task_timeout
        errors = 0
        is_video = run["media_type"] == "video"
        while time.monotonic() < deadline:
            try:
                history = await self._comfy_json("GET", f"{endpoint}/history/{quote(returned_id, safe='')}")
                task = history.get(returned_id)
                if task:
                    status = task.get("status") or {}
                    if status.get("status_str") == "error":
                        messages = status.get("messages") or []
                        detail = ""
                        for entry in messages:
                            if isinstance(entry, list) and len(entry) >= 2 and entry[0] == "execution_error":
                                err_info = entry[1] if isinstance(entry[1], dict) else {}
                                detail = str(err_info.get("exception_message") or "")[:200]
                                break
                        raise ProviderError(
                            f"ComfyUI 工作流执行失败（{returned_id}）" + (f"：{detail}" if detail else "")
                        )
                    outputs_map = task.get("outputs") or {}
                    candidate_nodes = (
                        [outputs_map[OUTPUT_NODE]]
                        if not is_custom and OUTPUT_NODE in outputs_map
                        else list(outputs_map.values())
                    )
                    matched: list[dict] = []
                    for node_out in candidate_nodes:
                        if not isinstance(node_out, dict):
                            continue
                        for key in ("videos", "images", "gifs"):
                            for item in node_out.get(key) or []:
                                if not isinstance(item, dict) or item.get("type") != "output":
                                    continue
                                fname = str(item.get("filename", "")).lower()
                                if is_video and fname.endswith(".mp4"):
                                    matched.append(item)
                                elif not is_video and Path(fname).suffix in IMAGE_EXTENSIONS:
                                    matched.append(item)
                    if matched:
                        self.db.update_debug_run(run_id, stage="downloading", progress=88)
                        results: list[dict] = []
                        for idx, item in enumerate(matched):
                            suffix = Path(str(item["filename"])).suffix.lower() or (".mp4" if is_video else ".png")
                            target = output_dir / f"output-{idx}{suffix}"
                            await self._comfy_download(endpoint, item, target, is_video=is_video)
                            meta = await asyncio.to_thread(
                                inspect_video if is_video else _inspect_debug_image, target
                            )
                            results.append({
                                "kind": "video" if is_video else "image",
                                "filename": target.name,
                                "rel_path": self._rel_path(target),
                                "remote_filename": item.get("filename"),
                                **meta,
                            })
                        return results
                    if status.get("completed"):
                        raise ProviderError("ComfyUI 已完成任务，但未产出匹配格式的文件")
                errors = 0
            except ProviderError as exc:
                errors += 1
                if not exc.resumable or errors >= 5:
                    raise
            await asyncio.sleep(self.settings.comfyui_poll_seconds)
        raise ProviderError(f"等待 ComfyUI 调试任务超时（{returned_id}）")

    # ── 可灵（Kling）执行分支 ─────────────────────────────────────────────────

    def _safe_kling_message(self, value: object) -> str:
        text = str(value)
        if self.settings.kling_api_key:
            text = text.replace(self.settings.kling_api_key, "[已隐藏]")
        return re.sub(r"https?://\S+", "[远端链接]", text)[:240]

    async def _kling_request(self, method: str, path: str, *, base_url: str | None = None, **kwargs) -> dict:
        if not self.settings.kling_api_key:
            raise ProviderError("未配置 KLING_API_KEY，无法调用可灵调试接口")
        try:
            resp = await self._kling_client.request(
                method,
                (base_url or self.settings.kling_base_url) + path,
                headers={"Authorization": f"Bearer {self.settings.kling_api_key}"},
                **kwargs,
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"连接可灵接口失败：{self._safe_kling_message(exc)}", method == "GET") from exc

        if resp.status_code >= 500 or resp.status_code == 408:
            raise ProviderError(f"可灵服务暂不可用（HTTP {resp.status_code}）", method == "GET")
        if resp.status_code >= 400:
            body_preview = self._safe_kling_message(resp.text)
            raise ProviderError(f"可灵拒绝请求（HTTP {resp.status_code}）：{body_preview}")

        try:
            payload = resp.json()
            if not isinstance(payload, dict) or "code" not in payload:
                raise ValueError("响应格式无效")
        except ValueError as exc:
            raise ProviderError("可灵响应无法解析", method == "GET") from exc

        if str(payload.get("code")) != "0":
            raise ProviderError(
                f"可灵返回错误 {payload.get('code')}：{self._safe_kling_message(payload.get('message', '请求失败'))}",
                method == "GET",
            )
        return payload

    async def _kling_download(self, kind: Literal["image", "video"], url: str, target_stem: Path) -> Path:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username:
            raise ProviderError("可灵返回的下载地址格式不合法")
        limit = 100 * 1024 * 1024 if kind == "video" else 20 * 1024 * 1024
        tmp = target_stem.with_suffix(".part")
        try:
            async with self._kling_client.stream("GET", url, follow_redirects=True, timeout=120) as resp:
                resp.raise_for_status()
                total = 0
                with tmp.open("wb") as handle:
                    async for chunk in resp.aiter_bytes():
                        total += len(chunk)
                        if total > limit:
                            raise ProviderError("下载可灵成品体积超出限制")
                        handle.write(chunk)
            if kind == "video":
                with tmp.open("rb") as handle:
                    header = handle.read(32)
                if len(header) < 12 or header[4:8] != b"ftyp":
                    raise ProviderError("下载的可灵视频不是有效 MP4")
                final_path = target_stem.with_suffix(".mp4")
            else:
                with Image.open(tmp) as img:
                    img.verify()
                    fmt = (img.format or "").upper()
                if fmt not in {"JPEG", "PNG", "WEBP"}:
                    raise ProviderError("下载的可灵图片格式不受支持")
                ext = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}[fmt]
                final_path = target_stem.with_suffix(ext)
            tmp.replace(final_path)
            return final_path
        except httpx.HTTPError as exc:
            raise ProviderError(f"下载可灵成品失败：{self._safe_kling_message(exc)}", True) from exc
        finally:
            tmp.unlink(missing_ok=True)

    async def _submit_kling(self, run: dict) -> str:
        run_id = run["id"]
        media_type = run["media_type"]
        inputs = run["input_files"]
        primary_entry = inputs.get("primary")
        if not primary_entry:
            raise ValueError("缺少主参考图")
        primary_path = self.resolve_data_path(primary_entry["rel_path"])
        secondary_entry = inputs.get("secondary")
        secondary_path = self.resolve_data_path(secondary_entry["rel_path"]) if secondary_entry else None

        if media_type == "image":
            params = KlingImageParams.model_validate(run["params"])
            is_v4 = params.model_name == "kling-4.0"
            primary_b64 = await asyncio.to_thread(_encode_kling_image, primary_path)
            secondary_b64 = (
                await asyncio.to_thread(
                    _encode_kling_image, secondary_path, flatten_rgba=params.flatten_secondary_rgba
                )
                if secondary_path is not None
                else None
            )
            path, payload = build_debug_kling_image_request(params, primary_b64, secondary_b64, run_id)

            self.db.update_debug_run(
                run_id,
                stage="submitting",
                progress=25,
                endpoint=self.settings.kling_base_url + path,
                request_payload={"method": "POST", "path": path, "body": _sanitize_for_storage(payload)},
            )
            submitted = await self._kling_request("POST", path, json=payload)
            data_obj = submitted.get("data") or {}
            task_id = data_obj.get("id") if is_v4 else data_obj.get("task_id")
            if not task_id:
                raise ProviderError("可灵图片接口响应缺少 task_id")
            task_id = str(task_id)
            self.db.update_debug_run(run_id, stage="polling", progress=45, remote_task_id=task_id)

            return task_id

        # Kling 视频生成
        params_v = KlingVideoParams.model_validate(run["params"])
        final_prompt = params_v.final_prompt()
        encoded_first = await asyncio.to_thread(_encode_kling_image, primary_path)
        first_frame: dict[str, Any] = {"type": "first_frame", "url": encoded_first}
        contents: list[dict[str, Any]] = [{"type": "prompt", "text": final_prompt}, first_frame]
        if params_v.last_frame_mode == "same":
            last_frame: dict[str, Any] = {"type": "last_frame", "url": encoded_first}
            if params_v.model == "kling-4.0":
                first_frame["id"] = "start"
                last_frame["id"] = "end"
            contents.append(last_frame)
        elif params_v.last_frame_mode == "custom":
            if secondary_path is None:
                raise ValueError("已选择自定义尾帧模式，请上传或选择尾帧参考图")
            encoded_last = await asyncio.to_thread(_encode_kling_image, secondary_path)
            last_frame = {"type": "last_frame", "url": encoded_last}
            if params_v.model == "kling-4.0":
                first_frame["id"] = "start"
                last_frame["id"] = "end"
            contents.append(last_frame)
        elif params_v.model == "kling-4.0":
            first_frame["id"] = "start"

        video_settings: dict[str, Any] = {"duration": params_v.duration, "resolution": params_v.resolution}
        if params_v.model != "kling-4.0":
            video_settings["multi_shot"] = params_v.multi_shot
        if params_v.extra_settings:
            video_settings.update(params_v.extra_settings)

        body = {"contents": contents, "settings": video_settings}
        path = f"/image-to-video/{quote(params_v.model, safe='')}"
        self.db.update_debug_run(
            run_id,
            stage="submitting",
            progress=25,
            endpoint=self.settings.kling_base_url + path,
            request_payload={"method": "POST", "path": path, "body": _sanitize_for_storage(body)},
        )
        submitted = await self._kling_request("POST", path, json=body)
        task_id = (submitted.get("data") or {}).get("id")
        if not task_id:
            raise ProviderError("可灵视频接口响应缺少任务 ID")
        task_id = str(task_id)
        self.db.update_debug_run(run_id, stage="polling", progress=45, remote_task_id=task_id)

        return task_id

    async def _run_kling(self, run: dict, output_dir: Path) -> list[dict]:
        run_id = run["id"]
        media_type = run["media_type"]
        task_id = run.get("remote_task_id")
        if not task_id:
            if run["stage"] == "submitting":
                raise ProviderError("无法确认重启前是否已提交可灵任务，请先核对可灵控制台")
            task_id = await self._submit_kling(run)
            run = self.db.get_debug_run_any(run_id) or run
        path = run["request_payload"].get("path", "")
        base_url = run["endpoint"].removesuffix(path) if path else self.settings.kling_base_url
        is_omni_image = media_type == "image" and run["params"].get("model_name") != "kling-4.0"
        label = "图片" if media_type == "image" else "视频"
        inspect = _inspect_debug_image if media_type == "image" else inspect_video
        deadline = time.monotonic() + self.settings.kling_task_timeout
        errors = 0
        while time.monotonic() < deadline:
            try:
                if is_omni_image:
                    polled = await self._kling_request(
                        "GET", f"/v1/images/omni-image/{quote(task_id, safe='')}", base_url=base_url,
                    )
                    task = polled.get("data")
                    if not isinstance(task, dict):
                        raise ProviderError("可灵图片查询结构异常", True)
                    state = str(task.get("task_status") or "")
                    msg = self._safe_kling_message(task.get("task_status_msg", ""))
                    images = (task.get("task_result") or {}).get("images") or []
                    urls = [str(item["url"]) for item in images if isinstance(item, dict) and item.get("url")]
                else:
                    polled = await self._kling_request(
                        "GET", "/tasks", base_url=base_url, params={"task_ids": task_id},
                    )
                    state, urls, msg = parse_kling4_task_outputs(
                        polled.get("data"), task_id, media_type, self._safe_kling_message,
                    )

                if state in {"succeed", "succeeded"}:
                    if not urls:
                        raise ProviderError(f"可灵{label}任务已完成，但下载地址为空", True)
                    self.db.update_debug_run(run_id, stage="downloading", progress=85)
                    results: list[dict] = []
                    for idx, url in enumerate(urls):
                        local_path = await self._kling_download(media_type, url, output_dir / f"output-{idx}")
                        meta = await asyncio.to_thread(inspect, local_path)
                        results.append({
                            "kind": media_type,
                            "filename": local_path.name,
                            "rel_path": self._rel_path(local_path),
                            **meta,
                        })
                    return results
                if state == "failed":
                    raise ProviderError(msg or f"可灵{label}生成失败")
                if state not in {"submitted", "processing"}:
                    raise ProviderError(f"可灵返回未知{label}任务状态: {state}", True)
                errors = 0
            except ProviderError as exc:
                errors += 1
                if not exc.resumable or errors >= 5:
                    raise
            await asyncio.sleep(self.settings.kling_poll_seconds)
        raise ProviderError(f"等待可灵{label}生成超时")
