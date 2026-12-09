"""文件用途：提供默认生成参数，并为密码保护的生成调试台签发短期访问令牌。"""

from __future__ import annotations

import hmac
import os
import secrets
import tempfile
import time
from pathlib import Path

from pydantic import BaseModel, SecretStr

from .config import ProviderMode
from .prompt_templates import load_prompt_templates

DEFAULT_IMAGE_WIDTH = 2560
DEFAULT_IMAGE_HEIGHT = 1440
DEFAULT_VIDEO_WIDTH = 1920
DEFAULT_VIDEO_HEIGHT = 1080
CAT_IDLE_VIDEO_DURATION = 3
# 灵动按键新增壁纸动作的默认时长（秒，最少 3 秒），按动作幅度与往返节奏区分。
WALLPAPER_ACTION_DURATIONS: dict[str, int] = {
    "poke": 3,
    "belly-rub": 6,
    "lick-left-paw": 4,
    "lick-right-paw": 4,
    "yarn-ball": 6,
    "cat-teaser": 5,
}
# 猫咪 NFC 互动动画时长按宠物动画需求规格对齐。
CAT_WALLPAPER_ACTION_DURATIONS: dict[str, int] = {
    "poke": 4,
    "belly-rub": 6,
    "lick-left-paw": 4,
    "lick-right-paw": 4,
    "yarn-ball": 8,
    "cat-teaser": 5,
}


def default_wallpaper_video_duration(species: str, stage: str, fallback: int = 4) -> int:
    """返回壁纸视频阶段的默认时长（秒）；猫咪待机与 NFC 动作按各自规范区分时长。"""
    if species == "cat":
        if stage == "idle-video":
            return CAT_IDLE_VIDEO_DURATION
        if stage in CAT_WALLPAPER_ACTION_DURATIONS:
            return CAT_WALLPAPER_ACTION_DURATIONS[stage]
    if stage in WALLPAPER_ACTION_DURATIONS:
        return WALLPAPER_ACTION_DURATIONS[stage]
    return fallback


def default_generation_settings(provider: ProviderMode, *, templates: dict | None = None) -> dict:
    """按供应商 provider 和默认提示词 templates 返回默认生成配置。"""
    if templates is None:
        templates = load_prompt_templates()
    return {
        "provider": provider,
        "image_width": DEFAULT_IMAGE_WIDTH,
        "image_height": DEFAULT_IMAGE_HEIGHT,
        "video_width": DEFAULT_VIDEO_WIDTH,
        "video_height": DEFAULT_VIDEO_HEIGHT,
        "prompts": {species: templates[f"wallpaper.{species}"] for species in ("cat", "dog")},
        "prompt_templates": templates,
    }


class SettingsLogin(BaseModel):
    """调试台解锁请求，password 为用户在页面输入的密码。"""

    password: SecretStr


class SettingsAccess:
    """用配置密码或本地生成密码认证，令牌仅在本次进程中有效。"""

    def __init__(self, data_dir: Path, password: str):
        self._password = (password or self._load_password(data_dir / "settings-password")).encode()
        self._key = secrets.token_bytes(32)  # 签名密钥仅存在于服务进程内。

    @staticmethod
    def _load_password(path: Path) -> str:
        if not path.exists():
            # 完整写入后再发布，避免并发启动读取到只写了一半的口令。
            with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8") as file:
                file.write(secrets.token_urlsafe(18) + "\n")
                file.flush()
                try:
                    os.link(file.name, path)
                except FileExistsError:
                    pass
        return path.read_text(encoding="utf-8").strip()

    def unlock(self, password: str) -> str | None:
        """验证输入的 password，返回 30 分钟有效的令牌，错误时返回 None。"""
        if not self._password or not hmac.compare_digest(password.encode(), self._password):
            return None
        payload = f"{int(time.time()) + 1800}.{secrets.token_hex(16)}"
        signature = hmac.digest(self._key, payload.encode(), "sha256").hex()
        return f"{payload}.{signature}"

    def allows(self, authorization: str) -> bool:
        """验证 Authorization 请求头的签名和有效期，返回是否可访问调试台。"""
        prefix, _, token = authorization.partition(" ")
        expires, sep, signed = token.partition(".")
        if prefix != "Bearer" or not sep or len(expires) > 12 or not expires.isascii() or not expires.isdecimal():
            return False
        payload, _, signature = token.rpartition(".")
        if not signed or not signature.isascii():
            return False
        expected = hmac.digest(self._key, payload.encode(), "sha256").hex()
        return int(expires) > time.time() and hmac.compare_digest(signature, expected)
