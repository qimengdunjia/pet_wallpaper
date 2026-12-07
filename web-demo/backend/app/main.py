"""文件用途：网页 Demo FastAPI 主应用，提供宠物档案、幂等生成、任务恢复、媒体范围读取与同源前端托管。"""

from __future__ import annotations

import asyncio
import io
import json
import re
import shutil
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from .config import Settings
from .db import DemoDatabase, GenerationKeyConflict
from .debug_runner import (
    ComfyUIImageParams,
    ComfyUIVideoParams,
    DebugMediaType,
    DebugProvider,
    DebugPreset,
    DebugRunConflict,
    DebugRunner,
    DebugScene,
    DebugSpecies,
    KlingImageParams,
    KlingVideoParams,
    FormatGenerationPromptRequest,
    GenerationOptionsQuery,
    GenerationOptionsTarget,
    ResetGenerationOptionRequest,
    SaveGenerationOptionRequest,
    apply_generation_option_update,
    build_debug_meta,
    build_generation_options,
    build_named_generation_options,
    other_debug_provider,
    resolve_named_prompt_pair,
    save_uploaded_debug_image,
    validate_debug_prompt,
    validate_debug_species,
    validate_http_endpoint,
)
from .decoration import (
    BACKGROUNDS, THUMBNAILS, Accessory, Background, Decoration,
    compose_decoration, styled_video_prompt,
)
from .desktop_pet import (
    DESKTOP_IMAGES, DESKTOP_PRESETS, DESKTOP_STEPS, DESKTOP_VIDEOS,
    DesktopPetGenerator, DesktopPetPhotoError, DesktopPetRecognizer,
)
from .generation_settings import SettingsAccess, SettingsLogin, default_generation_settings
from .media import PhotoValidationError, inspect_image, inspect_video, normalize_photo
from .prompt_templates import (
    PromptStore, active_prompt_entry, load_prompt_templates, merge_prompt_overrides, prompt_scope, shared_prompt_templates,
)
from .providers import (
    BaseGenerationProvider,
    ProviderError,
    format_kling_image_prompt,
    format_kling_video_prompt,
    validate_image_reference_prompt,
)
from .worker import GenerationWorker

SESSION_COOKIE = "pet_demo_session"
SEAT_KEY_URL = "ws://192.168.4.1/ws"  # 浏览器直连按键热点，与安卓项目的默认固件地址一致。
DEFAULT_WALLPAPER_PET_ID = "default-dog"
DEFAULT_WALLPAPER_VERSION_ID = "default-dog-v1"
DEFAULT_WALLPAPER_TIMESTAMP = "2026-11-23T00:00:00+00:00"
Species = Literal["cat", "dog"]
Gender = Literal["弟弟", "妹妹", "未设置"]
PetName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
OptionalText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)]


class CreatePetRequest(BaseModel):
    species: Species
    name: OptionalText = ""
    gender: Gender = "未设置"
    breed: OptionalText = ""


class UpdatePetRequest(BaseModel):
    name: PetName | None = None
    gender: Gender | None = None
    breed: OptionalText | None = None


class CurrentWallpaperRequest(BaseModel):
    pet_id: str = Field(min_length=1, max_length=64)
    version_id: str = Field(min_length=1, max_length=64)


class ProductionProviderRequest(BaseModel):
    """指定要切换的生成场景 scene 及其实际供应商 provider。"""

    scene: DebugScene
    provider: DebugProvider


class ConfirmDecorationItem(Decoration):
    """为一只宠物指定待确认的任务 ID、背景与配饰。"""

    job_id: str = Field(min_length=1, max_length=64)


class ConfirmDecorationsRequest(BaseModel):
    """一次确认单宠或双宠的装扮选择。"""

    choices: list[ConfirmDecorationItem] = Field(min_length=1, max_length=2)


class CancelDecorationsRequest(BaseModel):
    """提交要取消的正面照任务列表。"""

    job_ids: list[str] = Field(min_length=1, max_length=2)


def resolve_session_id(request: Request) -> str:
    """从请求头、查询参数或演示会话 Cookie 提取并清洗会话标识。"""
    raw = (
        request.headers.get("X-Demo-Session")
        or request.query_params.get("session")
        or request.cookies.get(SESSION_COOKIE)
        or "default"
    )
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", raw)[:64]
    return cleaned or "default"


def _session_suffix(session_id: str) -> str:
    return f"?session={session_id}" if session_id != "default" else ""


def _default_pet_name(species: Species, existing_pets: list[dict]) -> str:
    prefix = "猫咪" if species == "cat" else "狗狗"
    count = sum(1 for item in existing_pets if item["species"] == species) + 1
    return f"{prefix} {count}"


def serialize_version(version: dict, session_id: str = "default") -> dict:
    """将数据库素材版本转换为对外清单（含格式、分辨率、帧率和时长）。"""
    vid = version["id"]
    suffix = _session_suffix(session_id)
    actions = {}
    for slot in ("left", "center", "right"):
        meta = dict(version["actions"][slot])
        meta.pop("file_path", None)
        actions[slot] = {
            "url": f"/api/media/versions/{vid}/{slot}{suffix}",
            **meta,
        }
    assets = {
        "version_id": vid,
        "version_number": version["version_number"],
        "created_at": version["created_at"],
        "idle_image": {
            "url": f"/api/media/versions/{vid}/idle{suffix}",
            **version["idle_meta"],
        },
        "actions": actions,
    }
    if video := version["actions"].get("idle-video"):
        assets["idle_video"] = {
            **{key: value for key, value in video.items() if key != "file_path"},
            "url": f"/api/media/versions/{vid}/idle-video{suffix}",
        }
    return assets


def serialize_job(job: dict, db: DemoDatabase, session_id: str = "default") -> dict:
    """转换生成任务公开结构，就绪时附该版本素材清单。"""
    assets = None
    if job["status"] == "ready" and job.get("version_id"):
        version = db.get_version(job["version_id"])
        if version:
            assets = serialize_version(version, session_id)
    return {
        "id": job["id"],
        "pet_id": job["pet_id"],
        "idempotency_key": job["idempotency_key"],
        "provider": job["provider"],
        "status": job["status"],
        "stage": job["stage"],
        "progress": job["progress"],
        "version_id": job["version_id"],
        "error_message": job["error_message"],
        "staged": job["staged"],
        "decoration": job["decoration"],
        "preview_url": (
            f"/api/media/generations/{job['id']}/preview{_session_suffix(session_id)}"
            if job["portrait_path"] and job["status"] != "cancelled" else None
        ),
        "assets": assets,
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
    }


def serialize_pet(pet: dict, db: DemoDatabase, session_id: str = "default") -> dict:
    """转换宠物档案公开结构，附可用素材版本及最近一次生成任务。"""
    suffix = _session_suffix(session_id)
    active_assets = None
    if pet.get("active_version_id"):
        version = db.get_version(pet["active_version_id"])
        if version:
            active_assets = serialize_version(version, session_id)
    latest_job = None
    if pet.get("latest_job_id"):
        job = db.get_job_any(pet["latest_job_id"])
        if job:
            latest_job = serialize_job(job, db, session_id)
    return {
        "id": pet["id"],
        "species": pet["species"],
        "name": pet["name"],
        "gender": pet["gender"],
        "breed": pet["breed"],
        "original_photo_url": f"/api/media/pets/{pet['id']}/original{suffix}" if pet.get("original_photo_path") else None,
        "active_version_id": pet["active_version_id"],
        "latest_job_id": pet["latest_job_id"],
        "active_assets": active_assets,
        "latest_job": latest_job,
        "created_at": pet["created_at"],
        "updated_at": pet["updated_at"],
    }


def _load_assets_manifest(assets_dir: Path) -> dict:
    manifest_file = assets_dir / "manifest.json"
    if manifest_file.is_file():
        return json.loads(manifest_file.read_text(encoding="utf-8"))
    return {"transitions": {}, "samples": {}}


def _strip_asset_meta(meta: dict | None, fallback_loader) -> dict:
    cleaned = dict(meta) if meta else fallback_loader()
    cleaned.pop("path", None)
    cleaned.pop("origin", None)
    return cleaned


def _build_default_wallpaper(assets_dir: Path, manifest: dict) -> dict | None:
    """构造预置默认狗狗壁纸清单（含动态待机与三热区交互视频）；文件缺失时返回 None。"""
    base_dir = assets_dir / "default-wallpaper"
    idle_img = base_dir / "idle.jpg"
    idle_vid = base_dir / "idle.mp4"
    action_files = {slot: base_dir / f"{slot}.mp4" for slot in ("left", "center", "right")}
    if not idle_img.is_file() or not idle_vid.is_file() or not all(p.is_file() for p in action_files.values()):
        return None

    dw = manifest.get("default_wallpaper") or {}
    manifest_actions = dw.get("actions") or {}
    assets = {
        "version_id": DEFAULT_WALLPAPER_VERSION_ID,
        "version_number": 1,
        "created_at": DEFAULT_WALLPAPER_TIMESTAMP,
        "idle_image": {
            "url": "/api/assets/default-wallpaper/idle",
            **_strip_asset_meta(dw.get("idle_image"), lambda: inspect_image(idle_img)),
        },
        "idle_video": {
            "url": "/api/assets/default-wallpaper/idle-video",
            **_strip_asset_meta(dw.get("idle_video"), lambda: inspect_video(idle_vid)),
        },
        "actions": {
            slot: {
                "url": f"/api/assets/default-wallpaper/{slot}",
                **_strip_asset_meta(manifest_actions.get(slot), lambda p=path: inspect_video(p)),
            }
            for slot, path in action_files.items()
        },
    }
    pet = {
        "id": DEFAULT_WALLPAPER_PET_ID,
        "species": dw.get("species", "dog"),
        "name": dw.get("name", "默认狗狗"),
        "gender": dw.get("gender", "未设置"),
        "breed": dw.get("breed", "默认壁纸"),
        "is_default": True,
        "original_photo_url": "/api/assets/default-wallpaper/idle",
        "active_version_id": DEFAULT_WALLPAPER_VERSION_ID,
        "latest_job_id": None,
        "active_assets": assets,
        "latest_job": None,
        "created_at": DEFAULT_WALLPAPER_TIMESTAMP,
        "updated_at": DEFAULT_WALLPAPER_TIMESTAMP,
    }
    return {
        "pet_id": DEFAULT_WALLPAPER_PET_ID,
        "version_id": DEFAULT_WALLPAPER_VERSION_ID,
        "updated_at": DEFAULT_WALLPAPER_TIMESTAMP,
        "pet": pet,
        "assets": assets,
    }


def serialize_debug_run(run: dict, session_id: str = "default") -> dict:
    """将数据库中的调试任务转换为前端可消费的结构，隐藏内部路径并补充媒体链接与复用标识。"""
    run_id = run["id"]
    suffix = _session_suffix(session_id)
    inputs: dict[str, dict] = {}
    for slot, entry in (run.get("input_files") or {}).items():
        if not isinstance(entry, dict) or not entry.get("filename"):
            continue
        cleaned = {k: v for k, v in entry.items() if k != "rel_path"}
        cleaned["url"] = f"/api/debug/media/{run_id}/inputs/{entry['filename']}{suffix}"
        cleaned["source_ref"] = f"debug-input:{run_id}:{slot}"
        inputs[slot] = cleaned

    outputs: list[dict] = []
    for idx, entry in enumerate(run.get("output_files") or []):
        if not isinstance(entry, dict) or not entry.get("filename"):
            continue
        cleaned = {k: v for k, v in entry.items() if k != "rel_path"}
        cleaned["url"] = f"/api/debug/media/{run_id}/outputs/{entry['filename']}{suffix}"
        if cleaned.get("kind") == "image":
            cleaned["source_ref"] = f"debug-output:{run_id}:{idx}"
        outputs.append(cleaned)

    params = dict(run["params"])
    scene = params.pop("_debug_scene", "wallpaper")  # 老任务没有场景字段，按壁纸调试记录读取。
    preset = params.pop("_debug_preset", None)  # 记录图片用途，供结果一键复用。
    species = params.pop("_debug_species", None)  # 历史任务可缺少主体选项。
    return {
        "id": run_id,
        "provider": run["provider"],
        "media_type": run["media_type"],
        "scene": scene,
        "preset": preset,
        "species": species,
        "preset_label": run["preset_label"],
        "status": run["status"],
        "stage": run["stage"],
        "progress": run["progress"],
        "endpoint": run["endpoint"],
        "remote_task_id": run["remote_task_id"],
        "params": params,
        "request_payload": run["request_payload"],
        "inputs": inputs,
        "outputs": outputs,
        "error_message": run["error_message"],
        "elapsed_ms": run["elapsed_ms"],
        "created_at": run["created_at"],
        "updated_at": run["updated_at"],
    }


def create_app(
    settings: Settings | None = None,
    provider: BaseGenerationProvider | None = None,
    debug_runner: DebugRunner | None = None,
) -> FastAPI:
    """构造独立 FastAPI 实例；支持注入自定义配置、测试供应商与调试执行器。"""
    config = settings or Settings.from_env()
    db = DemoDatabase(config.data_dir / "demo.sqlite3")
    prompt_store = PromptStore(config.data_dir)
    worker = GenerationWorker(config, db, provider)
    runner = debug_runner or DebugRunner(config, db)
    settings_access = SettingsAccess(config.data_dir, config.settings_password)
    desktop_recognizer = DesktopPetRecognizer(config.assets_dir / "desktop-pets" / "nanodet.onnx")
    desktop_generator = DesktopPetGenerator(config, db, runner)

    def production_providers() -> dict[str, str]:
        """返回两个场景当前的实际供应商，未切换的场景使用启动配置。"""
        return {
            "wallpaper": config.provider,
            "desktop": "kling" if config.provider == "kling" else "comfyui",
            **db.get_production_providers(),
        }

    def require_settings_token(authorization: str = "", query_token: str = "") -> None:
        header_val = authorization or (f"Bearer {query_token}" if query_token else "")
        if not settings_access.allows(header_val):
            raise HTTPException(401, "请先输入设置密码解锁调试台")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            await worker.start()
            with prompt_store.locked():
                db.migrate_prompt_settings(prompt_store.import_legacy)
            await runner.start()
            desktop_generator.start()
            yield
        finally:
            await desktop_generator.close()
            await runner.close()
            await worker.close()
            db.close()

    app = FastAPI(title="宠物交互壁纸网页 Demo", lifespan=lifespan)
    app.state.settings = config
    app.state.db = db
    app.state.worker = worker
    app.state.debug_runner = runner

    @app.middleware("http")
    async def demo_security_and_session(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            host = request.headers.get("host")
            if origin and host and urlparse(origin).netloc != host:
                return JSONResponse({"detail": "仅允许同源操作"}, status_code=403)
            if request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "禁止跨站请求"}, status_code=403)

        response = await call_next(request)
        if (
            not request.cookies.get(SESSION_COOKIE)
            and not request.headers.get("X-Demo-Session")
            and not request.query_params.get("session")
        ):
            response.set_cookie(SESSION_COOKIE, "default", httponly=False, samesite="lax", path="/")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if (
            request.url.path.startswith("/api/media/")
            or request.url.path.startswith("/api/assets/")
            or request.url.path.startswith("/api/debug/media/")
        ):
            response.headers.setdefault("Accept-Ranges", "bytes")
        else:
            response.headers.setdefault("Cache-Control", "no-store")
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
            f"style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self' {SEAT_KEY_URL}; frame-ancestors 'none'; base-uri 'self'"
        )
        return response

    @app.get("/api/config")
    def get_config():
        """返回后端运行模式、Mock 演示控制开关、过场视频清单与默认壁纸。"""
        manifest = _load_assets_manifest(config.assets_dir)
        transitions = manifest.get("transitions", {})
        intro = transitions.get("intro", {})
        loop = transitions.get("loop", {})
        mode = production_providers()["wallpaper"]
        return {
            "provider": mode,
            "mock_controls_enabled": mode == "mock" and config.mock_controls_enabled,
            "seat_key_url": SEAT_KEY_URL,
            "default_mock_delay_seconds": config.mock_delay_seconds,
            "max_upload_mb": config.max_upload_bytes // 1024 // 1024,
            "decoration_backgrounds": BACKGROUNDS,
            "transitions": {
                "intro": {**intro, "url": "/api/assets/transitions/intro-3s.mp4"} if intro else None,
                "loop": {**loop, "url": "/api/assets/transitions/chase-loop-7s.mp4"} if loop else None,
            },
            "sample_uploads": {
                "cat": "/api/assets/samples/cat/upload",
                "dog": "/api/assets/samples/dog/upload",
            },
            "default_wallpaper": _build_default_wallpaper(config.assets_dir, manifest),
        }

    @app.post("/api/settings/unlock")
    def unlock_settings(login: SettingsLogin):
        """验证密码，返回调试台短期访问令牌。"""
        token = settings_access.unlock(login.password.get_secret_value())
        if token is None:
            raise HTTPException(401, "设置密码错误")
        return {"token": token}

    # ── 生成调试台 API（支持 ComfyUI 与可灵的所有图片/视频分支调试） ────────────

    @app.get("/api/debug/meta")
    def get_debug_meta(authorization: str = Header(default="")):
        """返回 ComfyUI 与可灵的默认模型、参数、预置提示词及参考图列表。"""
        require_settings_token(authorization)
        return {
            **build_debug_meta(
                config, default_generation_settings(config.provider, templates=load_prompt_templates(config.data_dir)),
            ),
            "production_providers": production_providers(),
        }

    @app.put("/api/debug/production-provider")
    def set_production_provider(body: ProductionProviderRequest, authorization: str = Header(default="")):
        """用授权请求 body 切换指定场景，返回两种场景当前的供应商及模拟控制状态。"""
        require_settings_token(authorization)
        if body.provider == "kling" and not config.kling_api_key:
            raise HTTPException(422, "请先在后端配置可灵 API 密钥")
        db.save_production_provider(body.scene, body.provider)
        providers = production_providers()
        return {
            "production_providers": providers,
            "mock_controls_enabled": providers["wallpaper"] == "mock" and config.mock_controls_enabled,
        }

    @app.post("/api/debug/generation-options")
    def get_debug_generation_options(body: GenerationOptionsQuery, authorization: str = Header(default="")):
        """返回当前选择的壁纸或桌宠默认值，以及跨分支同步的命名提示词和本分支命名参数。"""
        require_settings_token(authorization)
        scope = prompt_scope(body.provider, body.species, body.preset)
        with prompt_store.locked():
            catalog = prompt_store.read()
            saved = {
                **db.get_generation_presets(body.provider, body.species).get(body.preset, {}),
                **active_prompt_entry(catalog, body.species, body.preset).get(body.provider, {}),
            }
        defaults = default_generation_settings(body.provider, templates=shared_prompt_templates(catalog))
        built = build_generation_options(body, config, defaults, saved, accessory=body.accessory)
        other = other_debug_provider(body.provider)
        named = build_named_generation_options(
            body,
            config,
            saved,
            catalog["named"].get(scope, {}),
            catalog["named"].get(prompt_scope(other, body.species, body.preset), {}),
            db.get_named_generation_params(body.provider, body.species, body.preset),
            auto_format_prompt=bool(built["params"].get("auto_format_prompt", True)),
        )
        return {**built, "named": named}

    @app.post("/api/debug/prompt-format")
    def format_debug_generation_prompt(body: FormatGenerationPromptRequest, authorization: str = Header(default="")):
        """根据试用的可灵模型调整提示词引用格式，返回转换后的文本。"""
        require_settings_token(authorization)
        return {"prompt": body.formatted()}

    @app.put("/api/debug/generation-options")
    def save_debug_generation_option(body: SaveGenerationOptionRequest, authorization: str = Header(default="")):
        """分别持久化提示词和参数差异项；命名提示词在 ComfyUI 与可灵分支间自动转换格式并双向同步。"""
        require_settings_token(authorization)
        try:
            if body.prompt is not None:
                with prompt_store.edit() as catalog:
                    if body.name is None:
                        entry = active_prompt_entry(catalog, body.species, body.preset)
                        saved_params = db.get_generation_presets(body.provider, body.species).get(body.preset, {})
                        defaults = default_generation_settings(body.provider, templates=shared_prompt_templates(catalog))
                        updated = apply_generation_option_update(
                            body, config, defaults, {**saved_params, **entry.get(body.provider, {})},
                        )
                        if updated:
                            entry[body.provider] = updated
                        else:
                            entry.pop(body.provider, None)
                    else:
                        other = other_debug_provider(body.provider)
                        saved_by_provider = {
                            provider: db.get_generation_presets(provider, body.species).get(body.preset, {})
                            for provider in (body.provider, other)
                        }
                        pair = resolve_named_prompt_pair(body, body.prompt, config, saved_by_provider)
                        for provider, prompt in pair.items():
                            key = prompt_scope(provider, body.species, body.preset)
                            catalog["named"].setdefault(key, {})[body.name] = prompt
            elif body.name is None:
                with prompt_store.locked():
                    catalog = prompt_store.read()
                    defaults = default_generation_settings(body.provider, templates=shared_prompt_templates(catalog))
                    active = active_prompt_entry(catalog, body.species, body.preset).get(body.provider, {})
                    db.update_generation_params(
                        body.provider, body.species, body.preset,
                        lambda saved: apply_generation_option_update(body, config, defaults, {**saved, **active}),
                    )
            else:
                value = body.parameters({**body.params, "prompt": "调试参数"}, active=False)
                db.save_named_generation_params(body.provider, body.species, body.preset, body.name, value)
        except ValidationError as exc:
            raise HTTPException(422, exc.errors()[0]["msg"]) from exc
        except (ValueError, ProviderError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return get_debug_generation_options(
            GenerationOptionsQuery(**body.model_dump(include={"provider", "media_type", "preset", "species", "accessory"})),
            authorization,
        )

    @app.post("/api/debug/generation-options/reset")
    def reset_debug_generation_option(body: ResetGenerationOptionRequest, authorization: str = Header(default="")):
        """恢复提示词共用版本或当前默认参数。"""
        require_settings_token(authorization)
        if body.kind == "prompt":
            with prompt_store.edit() as catalog:
                active_prompt_entry(catalog, body.species, body.preset).pop(body.provider, None)
        else:
            with prompt_store.locked():
                db.update_generation_params(body.provider, body.species, body.preset, lambda saved: {})
        return get_debug_generation_options(
            GenerationOptionsQuery(**body.model_dump(include={"provider", "media_type", "preset", "species", "accessory"})),
            authorization,
        )

    @app.get("/api/debug/comfyui/info")
    async def get_debug_comfyui_info(base_url: str = "", authorization: str = Header(default="")):
        """探测指定 ComfyUI 服务的连通性、GPU 设备及可用模型和采样器列表。"""
        require_settings_token(authorization)
        try:
            return await runner.inspect_comfyui(base_url)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/debug/runs")
    def list_debug_runs(request: Request, authorization: str = Header(default="")):
        """列出当前会话的调试历史记录。"""
        require_settings_token(authorization)
        session_id = resolve_session_id(request)
        runs = db.list_debug_runs(session_id)
        return {"runs": [serialize_debug_run(item, session_id) for item in runs]}

    @app.get("/api/debug/runs/{run_id}")
    def get_debug_run(request: Request, run_id: str, authorization: str = Header(default="")):
        """查询单次调试任务的状态、参数、请求详情与生成结果。"""
        require_settings_token(authorization)
        session_id = resolve_session_id(request)
        run = db.get_debug_run(session_id, run_id)
        if not run:
            raise HTTPException(404, "调试任务不存在")
        return {"run": serialize_debug_run(run, session_id)}

    @app.post("/api/debug/runs", status_code=202)
    async def submit_debug_run(
        request: Request,
        provider: DebugProvider = Form(...),
        media_type: DebugMediaType = Form(...),
        scene: DebugScene = Form(default="wallpaper"),
        params_json: str = Form(...),
        preset: DebugPreset | None = Form(default=None),
        species: DebugSpecies | None = Form(default=None),
        preset_label: str = Form(default=""),
        primary_source: str | None = Form(default=None),
        secondary_source: str | None = Form(default=None),
        primary_file: UploadFile | None = File(default=None),
        secondary_file: UploadFile | None = File(default=None),
        authorization: str = Header(default=""),
    ):
        """提交一次独立的 ComfyUI 或可灵图片/视频调试生成任务。"""
        require_settings_token(authorization)
        session_id = resolve_session_id(request)

        try:
            raw_params = json.loads(params_json)
            if not isinstance(raw_params, dict):
                raise ValueError("params_json 必须是 JSON 对象")
        except ValueError as exc:
            raise HTTPException(422, f"调试参数 JSON 格式无效：{exc}") from exc

        try:
            if preset:
                if preset.startswith("desktop-") != (scene == "desktop"):
                    raise ValueError("生成用途与当前场景不匹配")
                GenerationOptionsTarget(provider=provider, media_type=media_type, preset=preset, species=species or "cat")
            elif species:
                validate_debug_species(scene, species)
            if provider == "comfyui" and media_type == "image":
                validated_params = ComfyUIImageParams.model_validate(raw_params)
                endpoint = validate_http_endpoint(validated_params.base_url or config.comfyui_base_url)
                normalized_params = validated_params.model_dump()
                normalized_params["base_url"] = endpoint
            elif provider == "comfyui" and media_type == "video":
                validated_params = ComfyUIVideoParams.model_validate(raw_params)
                endpoint = validate_http_endpoint(validated_params.base_url or config.comfyui_base_url)
                normalized_params = validated_params.model_dump()
                normalized_params["base_url"] = endpoint
            elif provider == "kling" and media_type == "image":
                if not config.kling_api_key:
                    raise HTTPException(422, "请先在后端配置 KLING_API_KEY")
                validated_params = KlingImageParams.model_validate(raw_params)
                endpoint = config.kling_base_url
                normalized_params = validated_params.model_dump()
            else:
                if not config.kling_api_key:
                    raise HTTPException(422, "请先在后端配置 KLING_API_KEY")
                validated_params = KlingVideoParams.model_validate(raw_params)
                endpoint = config.kling_base_url
                normalized_params = validated_params.model_dump()
        except ValidationError as exc:
            first_msg = exc.errors()[0].get("msg", "参数校验失败") if exc.errors() else "参数校验失败"
            raise HTTPException(422, f"调试参数不合法：{first_msg}") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

        if scene == "desktop" and preset == "desktop-drag":
            if (provider == "comfyui" and not normalized_params["use_same_last_frame"]) or (
                provider == "kling" and normalized_params["last_frame_mode"] != "same"
            ):
                raise HTTPException(422, "拖动宠物视频的首尾帧需复用同一张拖动姿势图")
            source = (primary_source or "").strip()
            if primary_file is None and source.startswith("debug-output:"):
                source_id = source.split(":", 2)[1]
                source_run = db.get_debug_run(session_id, source_id)
                if source_run and (
                    source_run["params"].get("_debug_preset") == "desktop-idle"
                    or source_run["preset_label"].startswith("桌宠 · 待机图")
                ):
                    raise HTTPException(422, "请为拖动视频选择拖动姿势图，当前参考图是待机图")

        run_id = uuid.uuid4().hex
        try:
            validate_debug_prompt(
                validated_params,
                has_secondary=secondary_file is not None or bool(secondary_source and secondary_source.strip()),
                run_id=run_id,
            )
        except ProviderError as exc:
            raise HTTPException(422, str(exc)) from exc
        run_dir = config.data_dir / "debug_runs" / run_id
        inputs_dir = run_dir / "inputs"
        input_files: dict[str, dict] = {}

        async def _store_input(
            slot: Literal["primary", "secondary"],
            upload: UploadFile | None,
            source: str | None,
            *,
            required: bool,
        ) -> None:
            if upload is not None:
                try:
                    content = await upload.read(config.max_upload_bytes + 1)
                    if len(content) > config.max_upload_bytes:
                        raise HTTPException(413, f"上传参考图不能超过 {config.max_upload_bytes // 1024 // 1024} MB")
                    saved_path = await asyncio.to_thread(save_uploaded_debug_image, content, inputs_dir, slot)
                    label = upload.filename or f"{slot}{saved_path.suffix}"
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
                finally:
                    await upload.close()
                input_files[slot] = {
                    "filename": saved_path.name,
                    "rel_path": runner._rel_path(saved_path),
                    "label": label[:120],
                }
            elif source and source.strip():
                try:
                    src_path = runner.resolve_source_image(session_id, source.strip())
                    saved_path = await asyncio.to_thread(runner.copy_source_to_run, src_path, inputs_dir, slot)
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
                input_files[slot] = {
                    "filename": saved_path.name,
                    "rel_path": runner._rel_path(saved_path),
                    "label": source.strip(),
                }
            elif required:
                raise HTTPException(422, "请上传或选择一张主参考图（宠物原照或视频首帧）")

        try:
            await _store_input("primary", primary_file, primary_source, required=True)
            need_secondary = (
                (provider == "comfyui" and media_type == "video" and not normalized_params["use_same_last_frame"])
                or (provider == "kling" and media_type == "video" and normalized_params["last_frame_mode"] == "custom")
            )
            await _store_input("secondary", secondary_file, secondary_source, required=need_secondary)
        except Exception:
            shutil.rmtree(run_dir, ignore_errors=True)
            raise

        if scene == "desktop":
            # 场景随历史参数落盘，供应商请求仍由现有参数模型组装。
            normalized_params["_debug_scene"] = scene
        if preset:
            normalized_params["_debug_preset"] = preset
        if species:
            normalized_params["_debug_species"] = species
        run = db.create_debug_run(
            run_id=run_id,
            session_id=session_id,
            provider=provider,
            media_type=media_type,
            preset_label=preset_label.strip()[:120],
            endpoint=endpoint,
            params=normalized_params,
            input_files=input_files,
        )
        runner.enqueue(run_id)
        return {"run": serialize_debug_run(run, session_id)}

    @app.post("/api/debug/runs/{run_id}/cancel")
    async def cancel_debug_run(request: Request, run_id: str, authorization: str = Header(default="")):
        """取消运行中的调试任务。"""
        require_settings_token(authorization)
        session_id = resolve_session_id(request)
        try:
            run = await runner.cancel_run(session_id, run_id)
        except DebugRunConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        if not run:
            raise HTTPException(404, "调试任务不存在")
        return {"run": serialize_debug_run(run, session_id)}

    @app.delete("/api/debug/runs/{run_id}")
    async def delete_debug_run(request: Request, run_id: str, authorization: str = Header(default="")):
        """删除历史调试记录及对应磁盘文件。"""
        require_settings_token(authorization)
        session_id = resolve_session_id(request)
        try:
            deleted = await runner.delete_run(session_id, run_id)
        except DebugRunConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        if not deleted:
            raise HTTPException(404, "调试任务不存在")
        return {"deleted_run_id": run_id}

    @app.get("/api/debug/media/{run_id}/{kind}/{filename}")
    def get_debug_media(
        request: Request,
        run_id: str,
        kind: Literal["inputs", "outputs"],
        filename: str,
        token: str = "",
        authorization: str = Header(default=""),
    ):
        """读取调试任务的输入/输出媒体文件，支持 Header 或查询令牌鉴权与 Range 请求。"""
        require_settings_token(authorization, token)
        if "/" in filename or "\\" in filename or filename in {".", ".."}:
            raise HTTPException(400, "非法文件名")
        session_id = resolve_session_id(request)
        run = db.get_debug_run(session_id, run_id)
        if not run:
            raise HTTPException(404, "调试任务不存在")
        rel_path = f"debug_runs/{run_id}/{kind}/{filename}"
        try:
            path = runner.resolve_data_path(rel_path)
        except FileNotFoundError as exc:
            raise HTTPException(400, "非法文件路径") from exc
        if not path.is_file():
            raise HTTPException(404, "媒体文件不存在")
        mime_map = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
            ".mp4": "video/mp4",
        }
        return FileResponse(path, media_type=mime_map.get(path.suffix.lower(), "application/octet-stream"))

    @app.get("/api/assets/manifest")
    def get_assets_manifest():
        return _load_assets_manifest(config.assets_dir)

    @app.get("/api/assets/transitions/{filename}")
    def get_transition_asset(filename: str):
        allowed = {
            "intro-3s.mp4": config.assets_dir / "transitions" / "intro-3s.mp4",
            "chase-loop-7s.mp4": config.assets_dir / "transitions" / "chase-loop-7s.mp4",
        }
        target = allowed.get(filename)
        if not target or not target.is_file():
            raise HTTPException(404, "过场素材不存在")
        return FileResponse(target, media_type="video/mp4")

    @app.get("/api/assets/default-wallpaper/{slot}")
    def get_default_wallpaper_asset(slot: Literal["idle", "idle-video", "left", "center", "right"]):
        allowed = {
            "idle": (config.assets_dir / "default-wallpaper" / "idle.jpg", "image/jpeg"),
            "idle-video": (config.assets_dir / "default-wallpaper" / "idle.mp4", "video/mp4"),
            "left": (config.assets_dir / "default-wallpaper" / "left.mp4", "video/mp4"),
            "center": (config.assets_dir / "default-wallpaper" / "center.mp4", "video/mp4"),
            "right": (config.assets_dir / "default-wallpaper" / "right.mp4", "video/mp4"),
        }
        target, media_type = allowed[slot]
        if not target.is_file():
            raise HTTPException(404, "默认壁纸素材不存在")
        if slot == "idle":
            manifest = _load_assets_manifest(config.assets_dir)
            meta = (manifest.get("default_wallpaper") or {}).get("idle_image")
            media_type = _strip_asset_meta(meta, lambda: inspect_image(target)).get("mime", media_type)
        return FileResponse(target, media_type=media_type)

    @app.get("/api/assets/samples/{species}/upload")
    def get_sample_upload(species: Species):
        target = config.assets_dir / "samples" / species / "sample-upload.jpg"
        if not target.is_file():
            raise HTTPException(404, "示例照片不存在")
        return FileResponse(target, media_type="image/jpeg")

    @app.get("/api/assets/decoration/{asset}")
    def get_decoration_thumbnail(asset: str):
        """按选项标识读取原稿中的透明缩略图。"""
        if asset not in THUMBNAILS:
            raise HTTPException(404, "装扮素材不存在")
        target = config.assets_dir / "decoration" / f"{asset}.webp"
        if not target.is_file():
            raise HTTPException(404, "装扮素材不存在")
        return FileResponse(target, media_type="image/webp")

    @app.get("/api/pets")
    def list_pets(request: Request):
        session_id = resolve_session_id(request)
        pets = db.list_pets(session_id)
        return {"pets": [serialize_pet(pet, db, session_id) for pet in pets]}

    @app.post("/api/pets", status_code=201)
    def create_pet(request: Request, body: CreatePetRequest):
        session_id = resolve_session_id(request)
        existing = db.list_pets(session_id)
        name = body.name or _default_pet_name(body.species, existing)
        pet = db.create_pet(session_id, body.species, name, body.gender, body.breed)
        return {"pet": serialize_pet(pet, db, session_id)}

    @app.patch("/api/pets/{pet_id}")
    def update_pet(request: Request, pet_id: str, body: UpdatePetRequest):
        session_id = resolve_session_id(request)
        pet = db.update_pet(
            session_id,
            pet_id,
            name=body.name,
            gender=body.gender,
            breed=body.breed,
        )
        if not pet:
            raise HTTPException(404, "宠物档案不存在")
        return {"pet": serialize_pet(pet, db, session_id)}

    @app.delete("/api/pets/{pet_id}")
    async def delete_pet(request: Request, pet_id: str):
        """删除宠物档案，取消进行中的生成任务并清理磁盘上的上传照片与版本素材。"""
        if pet_id == DEFAULT_WALLPAPER_PET_ID:
            raise HTTPException(400, "默认壁纸不可删除")
        session_id = resolve_session_id(request)
        deleted = db.delete_pet(session_id, pet_id)
        if not deleted:
            raise HTTPException(404, "宠物档案不存在")

        await worker.cancel_jobs(deleted["jobs"])

        shutil.rmtree(config.data_dir / "uploads" / pet_id, ignore_errors=True)
        desktop_generator.remove(session_id, pet_id)
        for job_id in deleted["job_ids"]:
            shutil.rmtree(config.data_dir / "versions" / job_id, ignore_errors=True)
        for rel_path in deleted["photo_paths"]:
            try:
                worker.resolve_data_path(rel_path).unlink(missing_ok=True)
            except FileNotFoundError:
                pass

        return {"deleted_pet_id": pet_id, "was_current": deleted["was_current"]}

    @app.post("/api/generations")
    async def submit_generation(
        request: Request,
        pet_id: str = Form(...),
        photo: UploadFile | None = File(None),
        idempotency_key: str | None = Form(None),
        idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
        mock_delay_seconds: float | None = Form(None),
        mock_fail: bool = Form(False),
        mock_fail_stage: str | None = Form(None),
        mock_fail_message: str | None = Form(None),
        require_decoration: bool = Form(False),
        retry_from_job_id: str | None = Form(None),
    ):
        """存档照片并异步发起生成任务；相同幂等键返回原任务而不重复建单。"""
        session_id = resolve_session_id(request)
        pet = db.get_pet(session_id, pet_id)
        if not pet:
            raise HTTPException(404, "宠物档案不存在")

        idem_key = (idempotency_key or idempotency_header or "").strip()
        if not idem_key:
            raise HTTPException(422, "请提供 idempotency_key 以防止重复提交")
        if len(idem_key) > 128:
            raise HTTPException(422, "idempotency_key 长度不能超过 128")

        def reuse_job(existing_job: dict) -> JSONResponse:
            if existing_job["pet_id"] != pet_id:
                raise HTTPException(409, "幂等键已绑定其他宠物，请勿复用")
            return JSONResponse(
                {
                    "reused": True,
                    "job": serialize_job(existing_job, db, session_id),
                    "pet": serialize_pet(db.get_pet(session_id, pet_id) or pet, db, session_id),
                },
                status_code=200,
            )

        existing_job = db.get_job_by_idempotency(session_id, idem_key)
        if existing_job:
            return reuse_job(existing_job)

        retry_job = None
        if retry_from_job_id:
            retry_job = db.get_job(session_id, retry_from_job_id)
            if not retry_job or retry_job["pet_id"] != pet_id:
                raise HTTPException(404, "原生成任务不存在")
            if retry_job["status"] != "failed" or photo is not None:
                raise HTTPException(409, "只能使用原照片重试失败的生成任务")
            if pet["latest_job_id"] != retry_job["id"]:
                raise HTTPException(409, "该宠物已有更新的生成任务")

        # 读取并先存档照片（未传新照片时，允许复用该宠物上次已存档的原照发起重试）
        saved_rel_photo: str
        new_upload_path: Path | None = None
        stored_photo = retry_job["photo_path"] if retry_job else pet.get("original_photo_path")
        if photo is not None:
            try:
                raw_bytes = await photo.read(config.max_upload_bytes + 1)
                if len(raw_bytes) > config.max_upload_bytes:
                    raise HTTPException(413, f"上传照片不能超过 {config.max_upload_bytes // 1024 // 1024} MB")
                normalized = await asyncio.to_thread(normalize_photo, raw_bytes)
            except PhotoValidationError as exc:
                raise HTTPException(422, str(exc)) from exc
            finally:
                await photo.close()

            upload_name = f"{uuid.uuid4().hex}.jpg"
            upload_dir = config.data_dir / "uploads" / pet_id
            upload_dir.mkdir(parents=True, exist_ok=True)
            new_upload_path = upload_dir / upload_name
            saved_rel_photo = f"uploads/{pet_id}/{upload_name}"
        elif stored_photo:
            existing_file = worker.resolve_data_path(stored_photo)
            if not existing_file.is_file():
                raise HTTPException(422, "原宠物照片已丢失，请重新上传一张清晰正面照")
            saved_rel_photo = stored_photo
        else:
            raise HTTPException(422, "请上传一张清晰的宠物正面照")

        mode = retry_job["provider"] if retry_job else production_providers()["wallpaper"]
        mock_options: dict = {}
        if mode == "mock" and config.mock_controls_enabled:
            if mock_delay_seconds is not None:
                mock_options["delay_seconds"] = max(0.05, min(float(mock_delay_seconds), 120.0))
            if mock_fail or mock_fail_stage:
                mock_options["fail_stage"] = mock_fail_stage or "center"
                if mock_fail_message:
                    mock_options["fail_message"] = mock_fail_message[:120]

        generation_config = None
        if retry_job:
            generation_config = retry_job["generation_config"]
        elif mode != "mock":
            # 保存提示词与参数快照，供装扮确认、查询恢复及失败重试复用。
            species = pet["species"]
            with prompt_store.locked():
                catalog = prompt_store.read()
                saved_params = db.get_generation_presets(mode, species)
            selected = default_generation_settings(mode, templates=shared_prompt_templates(catalog))
            presets = merge_prompt_overrides(
                catalog, mode, species, saved_params, ("portrait", "idle", "idle-video", "left", "center", "right"),
            )
            generation_config = {
                "prompts": selected["prompts"][species],
                "presets": presets,
                **{key: selected[key] for key in ("image_width", "image_height", "video_width", "video_height")},
            }
            if require_decoration:
                generation_config["prompt_templates"] = {
                    key: section for key, section in selected["prompt_templates"].items()
                    if key in {"portrait", f"idle.{species}", "decoration"} or key.startswith("accessory.")
                }
            if mode == "comfyui":
                generation_config["comfyui_base_url"] = config.comfyui_base_url
                if not require_decoration and "prompt" not in presets.get("idle", {}):
                    try:
                        validate_image_reference_prompt(generation_config["prompts"]["image"], has_secondary=False)
                    except ProviderError as exc:
                        raise HTTPException(422, str(exc)) from exc
            if mode == "kling":
                generation_config.update(
                    kling_image_model=config.kling_image_model,
                    kling_video_model=config.kling_video_model,
                    kling_video_resolution=config.kling_video_resolution,
                    kling_video_duration=config.kling_video_duration,
                )
                # 在任何可灵步骤提交前校验正式链路可能使用的自定义提示词。
                try:
                    prompts = generation_config["prompts"]
                    if not require_decoration and "prompt" not in presets.get("idle", {}):
                        format_kling_image_prompt(prompts["image"], model_name=config.kling_image_model)
                    for slot in ("idle", "left", "center", "right"):
                        if ("idle-video" if slot == "idle" else slot) in presets:
                            continue
                        prompt = (
                            styled_video_prompt(prompts[slot], templates=generation_config["prompt_templates"])
                            if require_decoration else prompts[slot]
                        )
                        format_kling_video_prompt(prompt, model=config.kling_video_model)
                except ProviderError as exc:
                    raise HTTPException(422, str(exc)) from exc

        try:
            if new_upload_path is not None:
                new_upload_path.write_bytes(normalized)
            job = db.create_generation_job(
                session_id=session_id,
                pet_id=pet_id,
                idempotency_key=idem_key,
                provider=mode,
                photo_path=saved_rel_photo,
                mock_options=mock_options,
                generation_config=generation_config,
                staged=retry_job["staged"] if retry_job else require_decoration,
                portrait_path=retry_job["portrait_path"] if retry_job else None,
                decoration=retry_job["decoration"] if retry_job else None,
            )
        except Exception as exc:
            if new_upload_path is not None:
                new_upload_path.unlink(missing_ok=True)
            if isinstance(exc, GenerationKeyConflict):
                return reuse_job(exc.job)
            raise
        worker.enqueue(job["id"])
        updated_pet = db.get_pet(session_id, pet_id) or pet
        return JSONResponse(
            {
                "reused": False,
                "job": serialize_job(job, db, session_id),
                "pet": serialize_pet(updated_pet, db, session_id),
            },
            status_code=202,
        )

    @app.post("/api/generations/confirm")
    async def confirm_decorations(request: Request, body: ConfirmDecorationsRequest):
        """确认会话内的装扮，开始排队生成待机图和动画，返回最新状态。"""
        session_id = resolve_session_id(request)
        choices = {item.job_id: item.model_dump(exclude={"job_id"}) for item in body.choices}
        if len(choices) != len(body.choices):
            raise HTTPException(422, "请为每个任务提供一份装扮选择")
        try:
            jobs = db.confirm_decorations(session_id, choices)
        except (LookupError, ValueError) as exc:
            raise HTTPException(404 if isinstance(exc, LookupError) else 409, str(exc)) from exc
        for job in jobs:
            if job["status"] == "queued":
                worker.enqueue(job["id"])
        return {"jobs": [serialize_job(job, db, session_id) for job in jobs]}

    @app.post("/api/generations/cancel-decoration")
    async def cancel_decorations(request: Request, body: CancelDecorationsRequest):
        """取消尚未确认装扮的任务，返回取消后的任务状态。"""
        session_id = resolve_session_id(request)
        try:
            jobs, active = db.cancel_decoration_jobs(session_id, list(dict.fromkeys(body.job_ids)))
        except (LookupError, ValueError) as exc:
            raise HTTPException(404 if isinstance(exc, LookupError) else 409, str(exc)) from exc
        await worker.cancel_jobs(active)
        return {"jobs": [serialize_job(job, db, session_id) for job in jobs]}

    @app.get("/api/media/generations/{job_id}/preview")
    def get_decoration_preview(
        request: Request, job_id: str, background: Background = "blue", accessory: Accessory = "none",
    ):
        """读取当前会话的正面照并即时合成预览，不提交新的生成任务。"""
        job = db.get_job(resolve_session_id(request), job_id)
        if not job or not job["portrait_path"] or job["status"] == "cancelled":
            raise HTTPException(404, "正面照尚未就绪")
        path = worker.resolve_data_path(job["portrait_path"])
        if not path.is_file():
            raise HTTPException(404, "正面照文件不存在")
        with Image.open(path) as source:
            # 装扮页左列预览框接近 1:1，按长边限幅避免每次请求传输过大的原图；正面照不叠加配饰预览。
            source.thumbnail((960, 960), Image.Resampling.LANCZOS)
            image = compose_decoration(source.convert("RGBA"), config.assets_dir, Decoration(
                background=background, accessory="none",
            ))
        buffer = io.BytesIO()
        image.save(buffer, format="WEBP", quality=91)
        return Response(buffer.getvalue(), media_type="image/webp")

    @app.get("/api/generations")
    def list_generations(request: Request):
        session_id = resolve_session_id(request)
        jobs = db.list_jobs(session_id)
        return {"jobs": [serialize_job(item, db, session_id) for item in jobs]}

    @app.get("/api/generations/{job_id}")
    def get_generation(request: Request, job_id: str):
        session_id = resolve_session_id(request)
        job = db.get_job(session_id, job_id)
        if not job:
            raise HTTPException(404, "生成任务不存在")
        return {"job": serialize_job(job, db, session_id)}

    @app.get("/api/current-wallpaper")
    def get_current_wallpaper(request: Request):
        session_id = resolve_session_id(request)
        record = db.get_current_wallpaper(session_id)
        if not record:
            return {"current": None}
        pet = db.get_pet(session_id, record["pet_id"])
        version = db.get_version_for_session(session_id, record["version_id"])
        if not pet or not version:
            return {"current": None}
        return {
            "current": {
                "pet_id": pet["id"],
                "version_id": version["id"],
                "updated_at": record["updated_at"],
                "pet": serialize_pet(pet, db, session_id),
                "assets": serialize_version(version, session_id),
            }
        }

    @app.put("/api/current-wallpaper")
    def put_current_wallpaper(request: Request, body: CurrentWallpaperRequest):
        session_id = resolve_session_id(request)
        if body.pet_id == DEFAULT_WALLPAPER_PET_ID:
            if body.version_id != DEFAULT_WALLPAPER_VERSION_ID:
                raise HTTPException(422, "所选默认壁纸版本不存在")
            default_wp = _build_default_wallpaper(config.assets_dir, _load_assets_manifest(config.assets_dir))
            if not default_wp:
                raise HTTPException(404, "默认壁纸素材不存在")
            db.clear_current_wallpaper(session_id)
            return {"current": default_wp}
        pet = db.get_pet(session_id, body.pet_id)
        if not pet:
            raise HTTPException(404, "目标宠物不存在")
        version = db.get_version_for_session(session_id, body.version_id)
        if not version or version["pet_id"] != pet["id"]:
            raise HTTPException(422, "所选素材版本不存在或不属于该宠物")
        if not version["validated"]:
            raise HTTPException(422, "素材版本尚未通过完整性校验")
        saved = db.set_current_wallpaper(session_id, pet["id"], version["id"])
        return {
            "current": {
                "pet_id": pet["id"],
                "version_id": version["id"],
                "updated_at": saved["updated_at"],
                "pet": serialize_pet(pet, db, session_id),
                "assets": serialize_version(version, session_id),
            }
        }

    def get_desktop_profile(session_id: str, pet_id: str) -> dict:
        species = pet_id.removeprefix("preset-")
        if pet_id.startswith("preset-") and species in DESKTOP_PRESETS:
            return {"id": pet_id, "name": DESKTOP_PRESETS[species], "species": species}
        pet = db.get_pet(session_id, pet_id)
        if pet and pet["active_version_id"]:
            return pet
        if pet_id == DEFAULT_WALLPAPER_PET_ID:
            wallpaper = _build_default_wallpaper(config.assets_dir, _load_assets_manifest(config.assets_dir))
            if wallpaper:
                return wallpaper["pet"]
        raise HTTPException(404, "请先为这只宠物生成车机壁纸")

    def serialize_desktop_pet(pet: dict, session_id: str, version: str) -> dict:
        suffix = _session_suffix(session_id)
        base = f"/api/media/desktop-pets/{pet['id']}/{version}"
        return {
            "id": pet["id"],
            "name": pet["name"],
            "species": pet["species"],
            "image_url": f"{base}/still{suffix}",
            "drag_pose_url": f"{base}/drag-pose{suffix}",
            "videos": {slot: f"{base}/{slot}{suffix}" for slot in DESKTOP_VIDEOS},
        }

    def serialize_desktop_job(job: dict) -> dict:
        return {
            **{key: job[key] for key in ("id", "pet_id", "status", "completed_steps", "error_message")},
            "total_steps": len(DESKTOP_STEPS),
        }

    async def desktop_source(pet: dict, photo: UploadFile | None) -> bytes:
        if photo is not None:
            raw = await photo.read(config.max_upload_bytes + 1)
            if len(raw) > config.max_upload_bytes:
                raise HTTPException(413, f"上传照片不能超过 {config.max_upload_bytes // (1024 * 1024)} MB")
        else:
            stored = pet.get("original_photo_path")
            if stored:
                path = worker.resolve_data_path(stored)
            elif pet["id"] == DEFAULT_WALLPAPER_PET_ID:
                path = config.assets_dir / "default-wallpaper" / "idle.jpg"
            else:
                raise HTTPException(422, "当前档案没有原照片，请上传一张宠物照片")
            if not path.is_file():
                raise HTTPException(422, "档案原照片缺失，请重新上传")
            raw = await asyncio.to_thread(path.read_bytes)
        try:
            return await asyncio.to_thread(normalize_photo, raw)
        except PhotoValidationError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/assets/desktop-pets/{species}")
    def get_desktop_preset(species: Literal["cat", "dog", "bird"]):
        """读取调试台所用的内置参考图。species 为参考图物种，返回 WebP。"""
        if species == "bird":
            path = config.assets_dir / "desktop-pets" / "bird.webp"
        else:
            path = config.assets_dir / "decoration" / f"mock-{species}.webp"
        if not path.is_file():
            raise HTTPException(404, "桌宠素材不存在")
        return FileResponse(path, media_type="image/webp")

    @app.get("/api/desktop-pets")
    def list_desktop_pets(request: Request):
        """返回当前会话的模型生成任务和已发布桌宠，名称取自预设或壁纸档案。"""
        session_id = resolve_session_id(request)
        jobs, pets = [], []
        for job in db.list_desktop_jobs(session_id):
            try:
                pet = get_desktop_profile(session_id, job["pet_id"])
            except HTTPException:
                continue
            jobs.append(serialize_desktop_job(job))
            version = job["published_id"]
            if version:
                pets.append(serialize_desktop_pet(pet, session_id, version))
        return {"pets": pets, "jobs": jobs}

    @app.post("/api/desktop-pets/{pet_id}/recognize")
    async def recognize_desktop_pet(request: Request, pet_id: str, photo: UploadFile | None = File(None)):
        """对上传照片或档案原照运行物种识别，返回识别到的物种及是否匹配档案。"""
        pet = get_desktop_profile(resolve_session_id(request), pet_id)
        if pet_id.startswith("preset-"):
            raise HTTPException(422, "内置桌宠已有模型参考图")
        source = await desktop_source(pet, photo)
        try:
            match = await asyncio.to_thread(desktop_recognizer.recognize, source)
        except DesktopPetPhotoError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"species": match.species, "matches_profile": match.species == pet["species"]}

    @app.post("/api/desktop-pets/{pet_id}", status_code=202)
    async def generate_desktop_pet(
        request: Request, pet_id: str, photo: UploadFile | None = File(None),
        request_key: Annotated[str | None, Form(max_length=100)] = None,
    ):
        """接受指定档案或预设的生成任务，返回任务状态供前端查询。"""
        session_id = resolve_session_id(request)
        pet = get_desktop_profile(session_id, pet_id)
        existing = next((job for job in db.list_desktop_jobs(session_id) if job["pet_id"] == pet_id), None)
        if existing and (existing["status"] in {"queued", "running"} or existing["request_key"] == request_key):
            return {"job": serialize_desktop_job(existing)}
        if pet_id.startswith("preset-"):
            if photo is not None:
                raise HTTPException(422, "上传照片请选择自定义桌宠")
            try:
                source = await asyncio.to_thread(desktop_generator.preset_source, pet["species"])
            except OSError as exc:
                raise HTTPException(503, "缺少预设桌宠参考图") from exc
        else:
            source = await desktop_source(pet, photo)
            try:
                match = await asyncio.to_thread(desktop_recognizer.recognize, source)
            except DesktopPetPhotoError as exc:
                raise HTTPException(422, str(exc)) from exc
            if match.species != pet["species"]:
                raise HTTPException(422, "照片中的宠物类型与所选档案不一致，请换一张照片")

        # 验图期间档案可能被另一个请求删除，提交前重新检查。
        pet = get_desktop_profile(session_id, pet_id)
        provider = production_providers()["desktop"]
        if provider == "kling" and not config.kling_api_key:
            raise HTTPException(503, "请先在后端配置可灵生成服务")
        job = desktop_generator.submit(session_id, pet, source, request_key or uuid.uuid4().hex, provider=provider)
        return {"job": serialize_desktop_job(job)}

    @app.get("/api/media/desktop-pets/{pet_id}/{version}/{slot}")
    def get_desktop_pet_media(
        request: Request, pet_id: str, version: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")],
        slot: Literal["still", "drag-pose", "idle", "music", "click", "drag"],
    ):
        """按会话、档案和完整版本返回透明 PNG 或支持范围读取的 WebM。"""
        session_id = resolve_session_id(request)
        get_desktop_profile(session_id, pet_id)
        is_image = slot in DESKTOP_IMAGES
        folder = desktop_generator.bundle_dir(session_id, pet_id, version)
        path = folder / "media" / f"{slot}{'.png' if is_image else '.webm'}"
        if not path.is_file():
            raise HTTPException(404, "桌宠素材不存在")
        return FileResponse(path, media_type="image/png" if is_image else "video/webm")

    @app.get("/api/media/pets/{pet_id}/original")
    def get_pet_original_photo(request: Request, pet_id: str):
        session_id = resolve_session_id(request)
        pet = db.get_pet(session_id, pet_id)
        if not pet or not pet.get("original_photo_path"):
            raise HTTPException(404, "宠物照片不存在")
        path = worker.resolve_data_path(pet["original_photo_path"])
        if not path.is_file():
            raise HTTPException(404, "宠物照片文件缺失")
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/api/media/versions/{version_id}/{slot}")
    def get_version_media(
        request: Request,
        version_id: str,
        slot: Literal["idle", "idle-video", "left", "center", "right"],
    ):
        session_id = resolve_session_id(request)
        version = db.get_version_for_session(session_id, version_id)
        if not version:
            raise HTTPException(404, "素材版本不存在")
        if slot == "idle":
            rel_path = version["idle_image_path"]
            media_type = version["idle_meta"].get("mime", "image/jpeg")
        else:
            video = version["actions"].get(slot)
            if video is None:
                raise HTTPException(404, "动作视频不存在")
            rel_path = video["file_path"]
            media_type = "video/mp4"
        path = worker.resolve_data_path(rel_path)
        if not path.is_file():
            raise HTTPException(404, "媒体文件缺失")
        return FileResponse(path, media_type=media_type)

    # 同源前端静态文件托管
    dist_dir = config.frontend_dist
    index_html = dist_dir / "index.html"
    if (dist_dir / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist_dir / "assets"), name="frontend-assets")

    @app.get("/", include_in_schema=False)
    def serve_root():
        if index_html.is_file():
            return FileResponse(index_html)
        return Response(
            "网页前端尚未构建，请运行 npm run build 或通过 Vite 开发服务器访问。",
            media_type="text/plain; charset=utf-8",
            status_code=200,
        )

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        if full_path.startswith("api/") or full_path == "api":
            raise HTTPException(404, "接口不存在")
        if dist_dir.is_dir():
            dist_root = dist_dir.resolve()
            candidate = (dist_root / full_path).resolve()
            if dist_root in candidate.parents and candidate.is_file():
                return FileResponse(candidate)
        if index_html.is_file():
            return FileResponse(index_html)
        raise HTTPException(404, "页面不存在")

    return app


app = create_app()
