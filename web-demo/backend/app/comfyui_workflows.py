"""文件用途：将算法区已部署的 MiniMax H3 生图和 Pika H3 工作流组装为 ComfyUI API 执行图。"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

CLIP = "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
DEFAULT_IMAGE_UNET = "minimax_h3_image_pruned_int8_convrot.safetensors"
DEFAULT_IMAGE_VAE = "minimax_h3_image_vae_fp16.safetensors"
DEFAULT_VIDEO_UNET = "minimax_h3_fl2va_pruned_fp8_scaled.safetensors"
DEFAULT_VIDEO_LORA = "pika_h3_flex_fl2va_v1_bf16.safetensors"
DEFAULT_VIDEO_VAE = "minimax_h3_video_vae_fp16.safetensors"
DEFAULT_VIDEO_SIGMAS = "1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0"
DEFAULT_VIDEO_SAMPLE_SIZE = (1344, 768)
FPS = 24
OUTPUT_NODE = "save"

# 仅改写明确要求首尾共用参考图的指令，保留回到起始姿态等动作要求。
_FIRST_REFERENCE = r"(?:<\s*Picture\s*1\s*>|Picture\s*1|@start(?![A-Za-z0-9_])|首帧参考图)"
_LAST_REFERENCE = r"(?:<\s*Picture\s*2\s*>|Picture\s*2|@end(?![A-Za-z0-9_])|尾帧参考图)"
_SAME_IMAGE = rf"同一[张幅]\s*(?:{_FIRST_REFERENCE}|待机图|参考图片?|图片|图像|图)"
_FIRST_AND_LAST = (
    rf"(?:视频)?(?:首尾帧|首帧(?:\s*{_FIRST_REFERENCE})?"
    rf"\s*(?:与|和|、|及)\s*尾帧(?:\s*{_LAST_REFERENCE})?)"
)
_SHARED_FRAME_HEADER_RE = re.compile(r"@start\s*为首帧[，,]\s*@end\s*为尾帧[，,]\s*两者为同一张待机图[。.]?\s*")
_SHARED_FRAME_DIRECTIVE_RE = re.compile(
    rf"{_FIRST_AND_LAST}"
    rf"\s*(?:(?:必须|应当|应|均|都)\s*)?(?:是|为|使用|共用|复用)\s*{_SAME_IMAGE}"
    rf"|(?:使用|复用)\s*{_SAME_IMAGE}\s*(?:作为|约束)\s*(?:视频)?首尾帧",
)


def _node(class_type: str, **inputs) -> dict:
    return {"class_type": class_type, "inputs": inputs}


def align_h3_video_frames(frames: int) -> int:
    """将目标帧数向上对齐到 MiniMax H3 合法的 17k+5 序列长度。"""
    target = max(5, int(frames))
    return target + (5 - target % 17) % 17


def adapt_video_tail_prompt(prompt: str, mode: Literal["same", "custom", "none"]) -> str:
    """按尾帧模式修正 prompt 中明确共用首尾参考的指令，返回保留动作描述的原始格式提示词。"""
    if mode == "same":
        return prompt
    prompt = _SHARED_FRAME_HEADER_RE.sub("", prompt)
    if mode == "custom":
        directive = "首帧 <Picture 1> 与尾帧 <Picture 2> 分别使用各自的参考图"
    else:
        directive = "仅约束首帧 <Picture 1>"
    return _SHARED_FRAME_DIRECTIVE_RE.sub(directive, prompt)


def image_workflow(
    reference: str, prompt: str, size: tuple[int, int], seed: int, prefix: str,
    *,
    accessory_reference: str | None = None,
    unet_name: str = DEFAULT_IMAGE_UNET,
    weight_dtype: str = "default",
    clip_name: str = CLIP,
    clip_type: str = "minimax",
    clip_device: str = "default",
    vae_name: str = DEFAULT_IMAGE_VAE,
    steps: int = 6,
    cfg: float = 1,
    sampler_name: str = "euler",
    scheduler: str = "simple",
    denoise: float = 1,
    auto_prefix_prompt: bool = True,
) -> dict:
    """组装生图节点，reference 为用户原照，accessory_reference 为可选装饰参考图。"""
    width, height = size
    if not auto_prefix_prompt or prompt.startswith("<Picture 1>"):
        full_prompt = prompt
    elif accessory_reference:
        full_prompt = f"<Picture 1> 为宠物参考图，<Picture 2> 为装饰物参考图。{prompt}"
    else:
        full_prompt = f"<Picture 1> 为宠物参考图。{prompt}"
    graph = {
        "reference": _node("LoadImage", image=reference),
        "model": _node("UNETLoader", unet_name=unet_name, weight_dtype=weight_dtype),
        "clip": _node("CLIPLoader", clip_name=clip_name, type=clip_type, device=clip_device),
        "vae": _node("VAELoader", vae_name=vae_name),
        "conditioning": _node("MiniMaxH3ImageConditioning", clip=["clip", 0], vae=["vae", 0],
                              prompt=full_prompt, width=width, height=height,
                              **{"images.image_1": ["reference", 0]}),
        "negative": _node("ConditioningZeroOut", conditioning=["conditioning", 0]),
        "sample": _node("KSampler", model=["model", 0], positive=["conditioning", 0], negative=["negative", 0],
                        latent_image=["conditioning", 1], seed=seed, steps=steps, cfg=cfg, sampler_name=sampler_name,
                        scheduler=scheduler, denoise=denoise),
        "decode": _node("VAEDecode", samples=["sample", 0], vae=["vae", 0]),
        OUTPUT_NODE: _node("SaveImage", images=["decode", 0], filename_prefix=prefix),
    }
    if accessory_reference:
        graph["accessory_reference"] = _node("LoadImage", image=accessory_reference)
        graph["conditioning"]["inputs"]["images.image_2"] = ["accessory_reference", 0]
    return graph


def video_workflow(
    reference: str, prompt: str, size: tuple[int, int], seed: int, prefix: str,
    *,
    last_frame_reference: str | None = None,
    sample_size: tuple[int, int] = DEFAULT_VIDEO_SAMPLE_SIZE,
    fps: int = FPS,
    duration_seconds: float = 4.0,
    model_frames: int | None = None,
    unet_name: str = DEFAULT_VIDEO_UNET,
    weight_dtype: str = "default",
    lora_name: str | None = DEFAULT_VIDEO_LORA,
    lora_strength: float = 1,
    clip_name: str = CLIP,
    clip_type: str = "minimax",
    clip_device: str = "default",
    vae_name: str = DEFAULT_VIDEO_VAE,
    sampler_name: str = "lcm",
    sigmas: str = DEFAULT_VIDEO_SIGMAS,
    upscale_method: str = "bicubic",
    crop: str = "center",
    resample_strategy: str = "uniform",
    wrap_timeline: bool = True,
    soundscape: str = "None.",
    non_diegetic_music: str = "None.",
) -> dict:
    """返回由模型生成全部画面帧的视频执行图，默认与线上 4 秒待机/动作规格一致。"""
    width, height = size
    sample_width, sample_height = sample_size
    frames = max(1, round(duration_seconds * fps))
    resolved_model_frames = int(model_frames) if model_frames is not None else align_h3_video_frames(frames)
    if wrap_timeline:
        if last_frame_reference is not None:
            prompt = adapt_video_tail_prompt(prompt, "custom")
        timeline = (
            "How the reference pictures align with the target video — Picture 1 (from Shot 1) aligns with the "
            f"0.00-second mark; Picture 2 (from Shot 1) aligns with the {(resolved_model_frames - 1) / fps:.2f}-second mark.\n\n"
            f"integrated_multimodal_description: [Shot 1] {prompt}\n\n"
            f"overall_soundscape: {soundscape}\nnon_diegetic_music: {non_diegetic_music}"
        )
    else:
        timeline = prompt
    scale = {"width": width, "height": height, "upscale_method": upscale_method, "crop": crop}
    graph = {
        "reference": _node("LoadImage", image=reference),
        # 先将参考图等比居中裁切到采样尺寸，避免节点对首帧拉伸、对尾帧裁切。
        "scale_reference": _node("ImageScale", image=["reference", 0], width=sample_width, height=sample_height,
                                 upscale_method=upscale_method, crop=crop),
        "model": _node("UNETLoader", unet_name=unet_name, weight_dtype=weight_dtype),
        "clip": _node("CLIPLoader", clip_name=clip_name, type=clip_type, device=clip_device),
        "vae": _node("VAELoader", vae_name=vae_name),
    }
    last_frame_input = ["scale_reference", 0]
    if last_frame_reference:
        graph["last_reference"] = _node("LoadImage", image=last_frame_reference)
        graph["scale_last_reference"] = _node(
            "ImageScale", image=["last_reference", 0], width=sample_width, height=sample_height,
            upscale_method=upscale_method, crop=crop,
        )
        last_frame_input = ["scale_last_reference", 0]

    guider_model = ["model", 0]
    if lora_name:
        graph["lora"] = _node(
            "LoraLoaderModelOnly", model=["model", 0], lora_name=lora_name, strength_model=lora_strength,
        )
        guider_model = ["lora", 0]

    graph.update({
        "conditioning": _node("MiniMaxH3ImageToVideo", clip=["clip", 0], vae=["vae", 0], prompt=timeline,
                              width=sample_width, height=sample_height, length=resolved_model_frames,
                              first_frame=["scale_reference", 0], last_frame=last_frame_input),
        "noise": _node("RandomNoise", noise_seed=seed),
        "guider": _node("BasicGuider", model=guider_model, conditioning=["conditioning", 0]),
        "sampler": _node("KSamplerSelect", sampler_name=sampler_name),
        "sigmas": _node("ManualSigmas", sigmas=sigmas),
        "sample": _node("SamplerCustomAdvanced", noise=["noise", 0], guider=["guider", 0], sampler=["sampler", 0],
                        sigmas=["sigmas", 0], latent_image=["conditioning", 1]),
        "decode": _node("VAEDecode", samples=["sample", 0], vae=["vae", 0]),
        "preview": _node("CreateVideo", images=["decode", 0], fps=fps),
        "resample": _node("VideoFrameSample", video=["preview", 0], num_frames=frames, strategy=resample_strategy, seed=0),
        "components": _node("GetVideoComponents", video=["resample", 0]),
        # 首尾与中间帧统一使用模型解码结果，避免静态参考图带来的清晰度突变。
        "scale_frames": _node("ImageScale", image=["components", 0], **scale),
        "video": _node("CreateVideo", images=["scale_frames", 0], fps=fps),
        OUTPUT_NODE: _node("SaveVideo", video=["video", 0], filename_prefix=prefix, format="mp4", **{"format.codec": "h264"}),
    })
    return graph


class ComfyUIImageParams(BaseModel):
    """ComfyUI 图片生成调试参数。"""

    base_url: str = ""
    prompt: str = Field(min_length=1, max_length=6000)
    auto_prefix_prompt: bool = True
    width: int = Field(default=2560, ge=128, le=4096)
    height: int = Field(default=1440, ge=128, le=4096)
    seed: int = Field(default=49, ge=0, le=2**63 - 1)
    steps: int = Field(default=6, ge=1, le=100)
    cfg: float = Field(default=1.0, ge=0.0, le=30.0)
    sampler_name: str = Field(default="euler", min_length=1, max_length=120)
    scheduler: str = Field(default="simple", min_length=1, max_length=120)
    denoise: float = Field(default=1.0, ge=0.0, le=1.0)
    unet_name: str = Field(default=DEFAULT_IMAGE_UNET, min_length=1, max_length=260)
    weight_dtype: str = Field(default="default", min_length=1, max_length=64)
    clip_name: str = Field(default=CLIP, min_length=1, max_length=260)
    clip_type: str = Field(default="minimax", min_length=1, max_length=64)
    clip_device: str = Field(default="default", min_length=1, max_length=64)
    vae_name: str = Field(default=DEFAULT_IMAGE_VAE, min_length=1, max_length=260)
    flatten_secondary_rgba: bool = True
    custom_workflow: dict[str, Any] | None = None

    @field_validator("width", "height")
    @classmethod
    def check_multiple_of_8(cls, value: int) -> int:
        if value % 8 != 0:
            raise ValueError("图片宽高必须是 8 的倍数（MiniMax H3 推荐 32 的倍数）")
        return value


    def build_workflow(self, reference: str, prefix: str, *, secondary_reference: str | None = None) -> dict:
        """按当前图片参数、主参考图与可选配饰图构建执行图，prefix 用于输出文件命名。"""
        return image_workflow(
            reference,
            self.prompt,
            (self.width, self.height),
            self.seed,
            prefix,
            accessory_reference=secondary_reference,
            unet_name=self.unet_name,
            weight_dtype=self.weight_dtype,
            clip_name=self.clip_name,
            clip_type=self.clip_type,
            clip_device=self.clip_device,
            vae_name=self.vae_name,
            steps=self.steps,
            cfg=self.cfg,
            sampler_name=self.sampler_name,
            scheduler=self.scheduler,
            denoise=self.denoise,
            auto_prefix_prompt=self.auto_prefix_prompt,
        )


class ComfyUIVideoParams(BaseModel):
    """ComfyUI 视频生成调试参数。"""

    base_url: str = ""
    prompt: str = Field(min_length=1, max_length=6000)
    wrap_timeline: bool = True
    soundscape: str = Field(default="None.", max_length=300)
    non_diegetic_music: str = Field(default="None.", max_length=300)
    use_same_last_frame: bool = True
    sample_width: int = Field(default=DEFAULT_VIDEO_SAMPLE_SIZE[0], ge=128, le=4096)
    sample_height: int = Field(default=DEFAULT_VIDEO_SAMPLE_SIZE[1], ge=128, le=4096)
    output_width: int = Field(default=1920, ge=128, le=4096)
    output_height: int = Field(default=1080, ge=128, le=4096)
    fps: int = Field(default=FPS, ge=1, le=60)
    duration_seconds: float = Field(default=4.0, ge=0.5, le=20.0)
    model_frames: int | None = Field(default=None, ge=5, le=512)
    seed: int = Field(default=49, ge=0, le=2**63 - 1)
    sampler_name: str = Field(default="lcm", min_length=1, max_length=120)
    sigmas: str = Field(default=DEFAULT_VIDEO_SIGMAS, min_length=1, max_length=500)
    upscale_method: str = Field(default="bicubic", min_length=1, max_length=64)
    crop: str = Field(default="center", min_length=1, max_length=64)
    resample_strategy: str = Field(default="uniform", min_length=1, max_length=64)
    unet_name: str = Field(default=DEFAULT_VIDEO_UNET, min_length=1, max_length=260)
    weight_dtype: str = Field(default="default", min_length=1, max_length=64)
    lora_name: str = Field(default=DEFAULT_VIDEO_LORA, max_length=260)
    lora_strength: float = Field(default=1.0, ge=-5.0, le=5.0)
    clip_name: str = Field(default=CLIP, min_length=1, max_length=260)
    clip_type: str = Field(default="minimax", min_length=1, max_length=64)
    clip_device: str = Field(default="default", min_length=1, max_length=64)
    vae_name: str = Field(default=DEFAULT_VIDEO_VAE, min_length=1, max_length=260)
    custom_workflow: dict[str, Any] | None = None

    @field_validator("sample_width", "sample_height", "output_width", "output_height")
    @classmethod
    def check_even_dimensions(cls, value: int) -> int:
        if value % 2 != 0:
            raise ValueError("视频采样和输出宽高必须是偶数")
        return value

    def build_workflow(self, reference: str, prefix: str, *, last_frame_reference: str | None = None) -> dict:
        """按当前视频参数、首帧与可选尾帧构建执行图，prefix 用于输出文件命名。"""
        return video_workflow(
            reference,
            self.prompt,
            (self.output_width, self.output_height),
            self.seed,
            prefix,
            last_frame_reference=last_frame_reference,
            sample_size=(self.sample_width, self.sample_height),
            fps=self.fps,
            duration_seconds=self.duration_seconds,
            model_frames=self.model_frames,
            unet_name=self.unet_name,
            weight_dtype=self.weight_dtype,
            lora_name=self.lora_name.strip() or None,
            lora_strength=self.lora_strength,
            clip_name=self.clip_name,
            clip_type=self.clip_type,
            clip_device=self.clip_device,
            vae_name=self.vae_name,
            sampler_name=self.sampler_name,
            sigmas=self.sigmas,
            upscale_method=self.upscale_method,
            crop=self.crop,
            resample_strategy=self.resample_strategy,
            wrap_timeline=self.wrap_timeline,
            soundscape=self.soundscape,
            non_diegetic_music=self.non_diegetic_music,
        )
