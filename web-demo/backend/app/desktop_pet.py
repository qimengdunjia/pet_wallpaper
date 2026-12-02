"""文件用途：识别宠物照片、调度桌宠模型素材生成并发布透明图片和视频。"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Literal

import cv2
import numpy as np
from PIL import Image

from .config import Settings
from .db import DemoDatabase
from .debug_runner import (
    DESKTOP_CHROMA, DESKTOP_VIDEO_SIZE, ComfyUIImageParams, ComfyUIVideoParams, DebugRunner,
    KlingImageParams, KlingVideoParams, PresetPromptRequest, build_preset_prompt,
)
from .media import AssetValidationError
from .providers import ProviderError

logger = logging.getLogger(__name__)

# 素材用途、调试台预设、主参考图来源。拖动视频采用专用姿势图作为首尾帧。
DESKTOP_STEPS = {
    "still": ("desktop-idle", "source"),
    "drag-pose": ("desktop-drag-pose", "still"),
    "idle": ("desktop-idle-video", "still"),
    "music": ("desktop-music", "still"),
    "click": ("desktop-click", "still"),
    "drag": ("desktop-drag", "drag-pose"),
}
DESKTOP_IMAGES = ("still", "drag-pose")
DESKTOP_VIDEOS = ("idle", "music", "click", "drag")
DESKTOP_IMAGE_SIZE = 512
DESKTOP_PRESETS = {"cat": "猫咪", "dog": "狗狗", "bird": "鹦鹉"}


class DesktopPetPhotoError(ValueError):
    """表示照片中缺少可识别或可分离的宠物主体。"""


@dataclass(frozen=True)
class PetDetection:
    """保存识别到的物种以及该宠物在原照片上的边界框。"""

    species: Literal["cat", "dog", "bird"]
    box: tuple[int, int, int, int]  # 原图坐标，依次为左、上、右、下


class DesktopPetRecognizer:
    """使用指定的 NanoDet 模型识别参考照片中的宠物物种。"""

    _INPUT_SIZE = 416
    _SPECIES = {14: "bird", 15: "cat", 16: "dog"}  # NanoDet 的 COCO 零基类别编号

    def __init__(self, model: Path):
        self._model = model
        self._net = None
        self._inference_lock = Lock()

    def recognize(self, photo: bytes) -> PetDetection:
        """识别 JPEG 照片中的猫、狗或鸟，返回物种与原图边界框。"""
        with Image.open(io.BytesIO(photo)) as image:
            return self._detect(cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR))

    def _detect(self, bgr: np.ndarray) -> PetDetection:
        height, width = bgr.shape[:2]
        scale = self._INPUT_SIZE / max(width, height)
        resized = cv2.resize(bgr, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
        scaled_height, scaled_width = resized.shape[:2]
        offset_x = (self._INPUT_SIZE - scaled_width) // 2
        offset_y = (self._INPUT_SIZE - scaled_height) // 2
        canvas = np.zeros((self._INPUT_SIZE, self._INPUT_SIZE, 3), dtype=np.float32)
        canvas[offset_y:offset_y + scaled_height, offset_x:offset_x + scaled_width] = resized
        canvas -= np.array([103.53, 116.28, 123.675], dtype=np.float32)
        canvas /= np.array([57.375, 57.12, 58.395], dtype=np.float32)
        with self._inference_lock:
            if self._net is None:
                self._net = cv2.dnn.readNetFromONNX(str(self._model))
            self._net.setInput(cv2.dnn.blobFromImage(canvas))
            outputs = self._net.forward(self._net.getUnconnectedOutLayersNames())

        # NanoDet 为每层输出 COCO 分类分数和四个离散边距分布。只解码得分最高的宠物框。
        classes = {head.shape[-2]: head.reshape(-1, 80) for head in outputs if head.shape[-1] == 80}
        boxes = {head.shape[-2]: head.reshape(-1, 4, 8) for head in outputs if head.shape[-1] == 32}
        pet_ids = list(self._SPECIES)
        best_score = 0.30
        best = None
        for count, scores in classes.items():
            candidates = scores[:, pet_ids]
            index, class_index = np.unravel_index(candidates.argmax(), candidates.shape)
            confidence = float(candidates[index, class_index])
            if confidence <= best_score:
                continue
            side = round(count ** 0.5)
            stride = min((8, 16, 32, 64), key=lambda value: abs(self._INPUT_SIZE / value - side))
            row, column = divmod(index, side)
            cx = column * stride + (stride - 1) / 2 - offset_x
            cy = row * stride + (stride - 1) / 2 - offset_y
            logits = boxes[count][index]
            weights = np.exp(logits - logits.max(axis=1, keepdims=True))
            left, top, right, bottom = (weights @ np.arange(8)) / weights.sum(axis=1) * stride
            box = (
                max(0, round((cx - left) / scale)),
                max(0, round((cy - top) / scale)),
                min(width, round((cx + right) / scale)),
                min(height, round((cy + bottom) / scale)),
            )
            if box[2] - box[0] >= 14 and box[3] - box[1] >= 14:
                best = PetDetection(self._SPECIES[pet_ids[class_index]], box)
                best_score = confidence
        if best is None:
            raise DesktopPetPhotoError("未识别到宠物，请换一张主体清晰的照片")
        return best


def _ffmpeg(args: list[str]) -> bytes:
    try:
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-y", "-filter_threads", "2", *args],
            capture_output=True, check=True, timeout=180,
        )
    except FileNotFoundError as exc:
        raise AssetValidationError("服务器缺少 FFmpeg，无法处理桌宠透明素材") from exc
    except (subprocess.SubprocessError, OSError) as exc:
        logger.warning("桌宠色幕处理失败：%s", getattr(exc, "stderr", None) or type(exc).__name__)
        raise AssetValidationError("桌宠透明素材处理失败") from exc
    return result.stdout


def _prepare_transparent(source: Path, target: Path, species: str) -> None:
    """将模型成品转为统一尺寸的透明 PNG 或 VP9 WebM，并检查主体和透明边缘。"""
    color = DESKTOP_CHROMA[species]
    channel = "blue" if species == "bird" else "green"
    size = DESKTOP_IMAGE_SIZE if target.suffix == ".png" else DESKTOP_VIDEO_SIZE
    filters = (
        f"scale={size}:{size}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
        f"pad={size}:{size}:(ow-iw)/2:(oh-ih)/2:color=0x{color},setsar=1,format=rgba,"
        f"colorkey=0x{color}:0.22:0.13,despill=type={channel}"
    )
    temporary = target.with_suffix(f".part{target.suffix}")
    args = ["-threads", "2", "-i", str(source), "-map", "0:v:0", "-vf", filters, "-an"]
    try:
        if target.suffix == ".png":
            _ffmpeg([*args, "-frames:v", "1", "-threads", "1", str(temporary)])
            with Image.open(temporary) as image:
                alphas = np.asarray(image.getchannel("A").resize((32, 32)))[None, ...]
        else:
            _ffmpeg([
                *args, "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0", "-crf", "28",
                "-cpu-used", "4", "-threads", "2", str(temporary),
            ])
            # FFmpeg 的原生 VP9 解码器忽略 Alpha。用 libvpx 解码并抽取成片的透明度。
            alpha_bytes = _ffmpeg([
                "-c:v", "libvpx-vp9", "-i", str(temporary), "-vf", "alphaextract,fps=2,scale=32:32",
                "-pix_fmt", "gray", "-threads", "1", "-f", "rawvideo", "-",
            ])
            alphas = np.frombuffer(alpha_bytes, dtype=np.uint8).reshape(-1, 32, 32)
        border = np.concatenate((alphas[:, 0], alphas[:, -1], alphas[:, 1:-1, 0], alphas[:, 1:-1, -1]), axis=1)
        if not len(alphas) or (np.mean(border < 64, axis=1) < 0.85).any() or (
            np.mean(alphas > 200, axis=(1, 2)) < 0.03
        ).any():
            raise AssetValidationError("模型成品缺少可分离的宠物主体或纯色色幕")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


class DesktopPetGenerator:
    """管理桌宠整套素材生成，复用持久化模型任务并在完整校验后一次发布。"""

    def __init__(self, settings: Settings, db: DemoDatabase, runner: DebugRunner):
        self.settings = settings
        self.db = db
        self.runner = runner
        self.provider = "kling" if settings.provider == "kling" else "comfyui"
        self.tasks: dict[str, asyncio.Task] = {}  # 本进程中每套素材只允许一个调度协程

    def preset_source(self, species: str) -> bytes:
        """读取指定物种的内置模型参考图，返回仅供模型使用的 JPEG 字节。"""
        if species != "bird":
            return (self.settings.assets_dir / "samples" / species / "sample-upload.jpg").read_bytes()
        with Image.open(self.settings.assets_dir / "desktop-pets" / "bird.webp") as image:
            rgba = image.convert("RGBA")
            background = Image.new("RGB", rgba.size, "white")
            background.paste(rgba, mask=rgba.getchannel("A"))
            output = io.BytesIO()
            background.save(output, format="JPEG", quality=95)
        return output.getvalue()

    def bundle_dir(self, session_id: str, pet_id: str, version: str) -> Path:
        """按会话、宠物和任务版本定位独立目录，发布成品存于其 media 子目录。"""
        return self.settings.data_dir / "desktop-pets" / session_id / pet_id / version

    def start(self) -> None:
        """恢复数据库中已接受的桌宠任务，无需参数。"""
        for job in self.db.list_desktop_jobs():
            self._enqueue(job)

    async def close(self) -> None:
        """停止本地调度，保留已落盘的生成进度供下次启动恢复。"""
        for task in self.tasks.values():
            task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)

    def submit(self, session_id: str, pet: dict, source: bytes, request_key: str) -> dict:
        """保存宠物参考照片并安排生成，返回会话下实际接受的任务。"""
        job_id = uuid.uuid4().hex
        folder = self.bundle_dir(session_id, pet["id"], job_id)
        folder.mkdir(parents=True)
        try:
            (folder / "source.jpg").write_bytes(source)
            presets = self.db.get_generation_presets(self.provider, pet["species"])
            snapshot = {preset: presets[preset] for preset, _ in DESKTOP_STEPS.values() if preset in presets}
            job = self.db.submit_desktop_job(
                session_id, pet["id"], job_id, request_key, pet["species"], self.provider, snapshot,
            )
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        if job["id"] != job_id:
            shutil.rmtree(folder, ignore_errors=True)
        self._enqueue(job)
        return job

    def _enqueue(self, job: dict) -> None:
        job_id = job["id"]
        if job["status"] not in {"queued", "running"} or job_id in self.tasks:
            return
        task = asyncio.create_task(self._generate(job))
        self.tasks[job_id] = task
        task.add_done_callback(lambda _: self.tasks.pop(job_id, None))

    def remove(self, session_id: str, pet_id: str) -> None:
        """清除已删除宠物的桌宠，正在执行的子任务收取结果后清理。"""
        if any(
            job["pet_id"] == pet_id and job["status"] in {"queued", "running"}
            for job in self.db.list_desktop_jobs(session_id)
        ):
            return
        self.db.delete_desktop_job(session_id, pet_id)
        folder = self.settings.data_dir / "desktop-pets" / session_id
        shutil.rmtree(folder / pet_id, ignore_errors=True)
        (folder / f"{pet_id}.png").unlink(missing_ok=True)

    def _profile_exists(self, job: dict) -> bool:
        return (
            job["pet_id"] == "default-dog" or job["pet_id"].startswith("preset-")
            or self.db.get_pet(job["session_id"], job["pet_id"]) is not None
        )

    async def _generate(self, job: dict) -> None:
        job_id = job["id"]
        folder = self.bundle_dir(job["session_id"], job["pet_id"], job_id)
        pending = folder / "pending"
        media = folder / "media"
        sources = {"source": folder / "source.jpg"}
        completed = job["completed_steps"]
        # 此命名空间含有冒号，用户会话解析器无法进入内部子任务历史。
        internal_session = f"desktop:{job_id}"
        error = None
        try:
            if not media.is_dir():
                pending.mkdir(exist_ok=True)
                for index, (slot, (preset, reference)) in enumerate(DESKTOP_STEPS.items()):
                    if not self._profile_exists(job):
                        # 重启后正在执行的子任务可能不是序列中的第一项。
                        for child in self.db.list_debug_runs(internal_session):
                            if child["status"] in {"queued", "running"}:
                                await self.runner.wait_for_run(child["id"])
                        break
                    run_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{internal_session}/{slot}").hex
                    run = self.db.get_debug_run(internal_session, run_id)
                    self.db.update_desktop_job(job_id, "running", completed)
                    is_image = slot in DESKTOP_IMAGES
                    if run is None:
                        self._create_model_run(job, run_id, internal_session, preset, is_image, sources[reference])
                    run = await self.runner.wait_for_run(run_id)
                    if run["status"] != "ready" or not run["output_files"]:
                        raise ProviderError(run["error_message"] or "模型任务未返回素材")
                    source = self.runner.resolve_data_path(run["output_files"][0]["rel_path"])
                    sources[slot] = source
                    target = pending / f"{slot}{'.png' if is_image else '.webm'}"
                    if not target.is_file():
                        await asyncio.to_thread(_prepare_transparent, source, target, job["species"])
                    completed = max(completed, index + 1)
                else:
                    pending.rename(media)
            if media.is_dir() and self._profile_exists(job):
                self.db.update_desktop_job(job_id, "ready", len(DESKTOP_STEPS))
        except (ProviderError, AssetValidationError, ValueError) as exc:
            error = str(exc)
        except Exception:
            logger.exception("桌宠生成任务 %s 发生异常", job_id)
            error = "桌宠生成时发生内部错误"
        if error is not None:
            self.db.update_desktop_job(job_id, "failed", completed, error)
        for run in self.db.list_debug_runs(internal_session):
            self.db.delete_debug_run(internal_session, run["id"])
            shutil.rmtree(self.settings.data_dir / "debug_runs" / run["id"], ignore_errors=True)
        (folder / "source.jpg").unlink(missing_ok=True)
        shutil.rmtree(pending, ignore_errors=True)
        if not self._profile_exists(job):
            self.db.delete_desktop_job(job["session_id"], job["pet_id"])
            self.remove(job["session_id"], job["pet_id"])

    def _create_model_run(
        self, job: dict, run_id: str, internal_session: str, preset: str, is_image: bool, primary: Path,
    ) -> None:
        provider = job["provider"]
        media_type = "image" if is_image else "video"
        model = self.settings.kling_image_model if is_image else self.settings.kling_video_model
        request = PresetPromptRequest(
            provider=provider, media_type=media_type, preset=preset, species=job["species"], model_name=model,
        )
        template = build_preset_prompt(request, {})
        params = {"prompt": template.get("source_prompt", template["prompt"])}
        if provider == "comfyui":
            endpoint = self.settings.comfyui_base_url
            param_model = ComfyUIImageParams if is_image else ComfyUIVideoParams
            params["base_url"] = endpoint
        else:
            endpoint = self.settings.kling_base_url
            param_model = KlingImageParams if is_image else KlingVideoParams
            if is_image:
                params["model_name"] = model
            else:
                params.update(model=model, duration=self.settings.kling_video_duration,
                              resolution=self.settings.kling_video_resolution)
        params.update(template["recommended_params"])
        # 每个子任务读取整套生成开始时的设置快照。
        params.update(json.loads(job.get("generation_presets_json") or "{}").get(preset, {}))
        self.db.create_debug_run(
            run_id=run_id, session_id=internal_session, provider=provider, media_type=media_type,
            preset_label=template["preset_label"], endpoint=endpoint, params=param_model.model_validate(params).model_dump(),
            input_files={"primary": {"rel_path": primary.relative_to(self.settings.data_dir).as_posix()}},
        )
