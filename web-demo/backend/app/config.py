"""文件用途：读取网页 Demo 后端运行参数、数据目录与生成供应商配置。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast
from urllib.parse import urlparse

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parent.parent
WEB_DEMO_ROOT = BACKEND_ROOT.parent
REPO_ROOT = WEB_DEMO_ROOT.parent

ProviderMode = Literal["mock", "kling", "comfyui"]
KlingImageModel = Literal["kling-v3-omni", "kling-image-o1", "kling-4.0"]
KlingVideoModel = Literal["kling-3.0", "kling-4.0"]
KlingVideoResolution = Literal["720p", "1080p"]


def _resolve_path(raw: str | None, default: Path, base: Path) -> Path:
    if not raw:
        return default.resolve()
    candidate = Path(raw)
    return (candidate if candidate.is_absolute() else base / candidate).resolve()


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int_from_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} 必须是整数") from exc


def _comfyui_url(name: str, default: str = "") -> str:
    url = os.getenv(name, default).strip().rstrip("/")
    parsed = urlparse(url)
    if url or default:
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username or parsed.query or parsed.fragment):
            raise ValueError(f"{name} 必须是合法的 HTTP 或 HTTPS 地址")
    return url


@dataclass(frozen=True)
class Settings:
    """封装网页 Demo 后端配置；包含路径、供应商模式和凭据，密钥不出现在日志中。"""

    provider: ProviderMode = "mock"
    data_dir: Path = BACKEND_ROOT / "data"
    prompts_path: Path = BACKEND_ROOT / "prompts.json"
    assets_dir: Path = WEB_DEMO_ROOT / "assets"
    frontend_dist: Path = WEB_DEMO_ROOT / "frontend" / "dist"
    mock_delay_seconds: float = 2.0
    mock_controls_enabled: bool = True
    settings_password: str = field(default="", repr=False)  # 调试台解锁密码，可由环境变量覆盖。
    comfyui_base_url: str = "http://127.0.0.1:18188"  # 本机 SSH 转发入口。
    comfyui_secondary_base_url: str = ""  # 与主实例共用输入和输出目录的第二张 GPU 入口。
    comfyui_poll_seconds: float = 3.0
    comfyui_task_timeout: float = 1800.0
    comfyui_reference_max_bytes: int = 0  # 远端参考图的传输上限，0 表示沿用原文件。
    kling_api_key: str = field(default="", repr=False)
    kling_base_url: str = "https://api-beijing.klingai.com"
    kling_poll_seconds: float = 15.0
    kling_task_timeout: float = 1800.0
    max_upload_bytes: int = 10 * 1024 * 1024
    disable_worker_lock: bool = False
    kling_image_model: KlingImageModel = "kling-v3-omni"  # 新任务默认使用的生图模型。
    kling_video_model: KlingVideoModel = "kling-3.0"  # 新任务默认使用的图生视频模型。
    kling_video_resolution: KlingVideoResolution = "1080p"  # 新任务的成片分辨率。
    kling_video_duration: int = 4  # 两个模型在 Demo 中共用 3～15 秒的取值范围。
    kling_video_concurrency: int = 4  # 每个任务同时提交、查询和下载的视频数。

    def __post_init__(self) -> None:
        if self.kling_image_model not in {"kling-v3-omni", "kling-image-o1", "kling-4.0"}:
            raise ValueError("KLING_IMAGE_MODEL 仅支持 kling-v3-omni、kling-image-o1 或 kling-4.0")
        if self.kling_video_model not in {"kling-3.0", "kling-4.0"}:
            raise ValueError("KLING_VIDEO_MODEL 仅支持 kling-3.0 或 kling-4.0")
        if self.kling_video_resolution not in {"720p", "1080p"}:
            raise ValueError("KLING_VIDEO_RESOLUTION 仅支持 720p 或 1080p")
        if type(self.kling_video_duration) is not int or not 3 <= self.kling_video_duration <= 15:
            raise ValueError("KLING_VIDEO_DURATION 必须是 3～15 之间的整数")
        if type(self.kling_video_concurrency) is not int or not 1 <= self.kling_video_concurrency <= 4:
            raise ValueError("KLING_VIDEO_CONCURRENCY 必须是 1～4 之间的整数")

    @classmethod
    def from_env(cls) -> "Settings":
        """从 .env 与环境变量加载配置并校验合法性。"""
        load_dotenv(BACKEND_ROOT / ".env", override=False)
        provider_raw = os.getenv("DEMO_PROVIDER", "mock").strip().lower()
        if provider_raw not in {"mock", "kling", "comfyui"}:
            raise ValueError("DEMO_PROVIDER 仅支持 mock、kling 或 comfyui")
        provider: ProviderMode = provider_raw  # type: ignore[assignment]

        kling_base = os.getenv("KLING_BASE_URL", cls.kling_base_url).strip().rstrip("/")
        parsed_kling = urlparse(kling_base)
        if parsed_kling.scheme != "https" or not parsed_kling.hostname:
            raise ValueError("KLING_BASE_URL 必须是合法的 HTTPS 地址")

        comfyui_base = _comfyui_url("COMFYUI_BASE_URL", cls.comfyui_base_url)
        comfyui_secondary = _comfyui_url("COMFYUI_SECONDARY_BASE_URL")
        if comfyui_secondary == comfyui_base:
            raise ValueError("COMFYUI_SECONDARY_BASE_URL 必须使用独立的 ComfyUI 实例")

        mock_delay = max(0.05, float(os.getenv("DEMO_MOCK_DELAY_SECONDS", str(cls.mock_delay_seconds))))
        mock_controls = _parse_bool(os.getenv("DEMO_MOCK_CONTROLS"), default=True)

        return cls(
            provider=provider,
            data_dir=_resolve_path(os.getenv("DEMO_DATA_DIR"), BACKEND_ROOT / "data", BACKEND_ROOT),
            prompts_path=_resolve_path(os.getenv("DEMO_PROMPTS_PATH"), BACKEND_ROOT / "prompts.json", BACKEND_ROOT),
            assets_dir=_resolve_path(os.getenv("DEMO_ASSETS_DIR"), WEB_DEMO_ROOT / "assets", BACKEND_ROOT),
            frontend_dist=_resolve_path(
                os.getenv("DEMO_FRONTEND_DIST"), WEB_DEMO_ROOT / "frontend" / "dist", BACKEND_ROOT
            ),
            mock_delay_seconds=mock_delay,
            mock_controls_enabled=mock_controls,
            settings_password=os.getenv("DEMO_SETTINGS_PASSWORD", ""),
            comfyui_base_url=comfyui_base,
            comfyui_secondary_base_url=comfyui_secondary,
            comfyui_poll_seconds=max(0.5, float(os.getenv("COMFYUI_POLL_SECONDS", str(cls.comfyui_poll_seconds)))),
            comfyui_task_timeout=max(30.0, float(os.getenv("COMFYUI_TASK_TIMEOUT_SECONDS", str(cls.comfyui_task_timeout)))),
            comfyui_reference_max_bytes=max(0, int(os.getenv("COMFYUI_REFERENCE_MAX_BYTES", "0"))),
            kling_api_key=os.getenv("KLING_API_KEY", "").strip(),
            kling_base_url=kling_base,
            kling_poll_seconds=max(1.0, float(os.getenv("KLING_POLL_SECONDS", str(cls.kling_poll_seconds)))),
            kling_task_timeout=max(30.0, float(os.getenv("KLING_TASK_TIMEOUT_SECONDS", str(cls.kling_task_timeout)))),
            disable_worker_lock=_parse_bool(os.getenv("DEMO_DISABLE_WORKER_LOCK"), default=False),
            kling_image_model=cast(
                KlingImageModel, os.getenv("KLING_IMAGE_MODEL", cls.kling_image_model).strip()
            ),
            kling_video_model=cast(KlingVideoModel, os.getenv("KLING_VIDEO_MODEL", cls.kling_video_model).strip()),
            kling_video_resolution=cast(
                KlingVideoResolution, os.getenv("KLING_VIDEO_RESOLUTION", cls.kling_video_resolution).strip()
            ),
            kling_video_duration=_int_from_env("KLING_VIDEO_DURATION", cls.kling_video_duration),
            kling_video_concurrency=_int_from_env("KLING_VIDEO_CONCURRENCY", cls.kling_video_concurrency),
        )
