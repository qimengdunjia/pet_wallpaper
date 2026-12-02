"""文件用途：在本机识别宠物照片并生成带透明通道的桌宠图像。"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Literal

import cv2
import numpy as np
from PIL import Image, ImageOps


class DesktopPetPhotoError(ValueError):
    """表示照片中缺少可识别或可分离的宠物主体。"""


@dataclass(frozen=True)
class PetDetection:
    """保存识别到的物种以及该宠物在原照片上的边界框。"""

    species: Literal["cat", "dog", "bird"]
    box: tuple[int, int, int, int]  # 原图坐标，依次为左、上、右、下


class DesktopPetRenderer:
    """使用 NanoDet 识别宠物，并以识别框引导 GrabCut 提取桌宠前景。"""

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

    def render(self, photo: bytes, expected_species: str) -> bytes:
        """从 JPEG 照片提取档案物种对应的主体，返回裁切后的透明 PNG。"""
        with Image.open(io.BytesIO(photo)) as image:
            rgb = np.asarray(ImageOps.contain(image.convert("RGB"), (700, 700)))
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        detection = self._detect(bgr)
        if detection.species != expected_species:
            raise DesktopPetPhotoError("照片中的宠物类型与所选档案不一致，请换一张照片")

        left, top, right, bottom = detection.box
        height, width = bgr.shape[:2]
        pad = max(5, round(min(right - left, bottom - top) * 0.12))
        x, y = max(0, left - pad), max(0, top - pad)
        crop = bgr[y:min(height, bottom + pad), x:min(width, right + pad)]
        # 给贴近照片边缘的宠物留一圈背景样本，且不裁掉检测框里的耳尖或脚。
        crop = cv2.copyMakeBorder(crop, 4, 4, 4, 4, cv2.BORDER_REPLICATE)
        rect = (left - x + 3, top - y + 3, right - left + 2, bottom - top + 2)
        mask = np.zeros(crop.shape[:2], dtype=np.uint8)
        cv2.grabCut(crop, mask, rect, np.zeros((1, 65)), np.zeros((1, 65)), 4, cv2.GC_INIT_WITH_RECT)
        foreground = np.where((mask & 1) != 0, 255, 0).astype(np.uint8)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(foreground)
        if count <= 1:
            raise DesktopPetPhotoError("未能提取宠物主体，请换一张轮廓清晰的照片")
        main = int(stats[1:, cv2.CC_STAT_AREA].argmax()) + 1
        if stats[main, cv2.CC_STAT_AREA] < max(120, rect[2] * rect[3] * 0.16):
            raise DesktopPetPhotoError("未能提取完整的宠物主体，请换一张轮廓清晰的照片")

        alpha = cv2.GaussianBlur(np.where(labels == main, 255, 0).astype(np.uint8), (3, 3), 0)
        rgba = Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB))
        rgba.putalpha(Image.fromarray(alpha))
        result = rgba.crop(rgba.getbbox())
        result.thumbnail((540, 540), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        result.save(output, format="PNG", optimize=True)
        return output.getvalue()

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
