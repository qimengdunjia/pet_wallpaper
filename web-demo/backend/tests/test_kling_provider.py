"""文件用途：离线验证可灵提示词、参考图处理、请求协议、装扮流程和并发恢复。"""

from __future__ import annotations

import asyncio
import base64
import json
import random
import time
import shutil
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from httpx import AsyncClient
from PIL import Image

from app.comfyui_workflows import image_workflow, video_workflow
from app.config import Settings
from app.prompt_templates import PROMPTS_PATH
from app.decoration import (
    ACCESSORY_NAMES,
    BACKGROUNDS,
    PORTRAIT_IMAGE_SIZE,
    portrait_prompt,
    styled_idle_prompt,
    styled_video_prompt,
)
from app.generation_settings import default_generation_settings
from app.main import create_app
from app.providers import (
    KlingGenerationProvider,
    ProviderError,
    _encode_kling_image,
    format_kling_image_prompt,
    format_kling_video_prompt,
    normalize_kling_video_prompt,
    validate_kling_prompt_length,
)

KEYS = ("idle", "left", "center", "right")
STAGES = ("idle-video", "left", "center", "right")
IMAGE_REFS = ("<<<image_1>>>", "<<<image_2>>>")
SILENT = "\n无字幕、无背景音乐、无对话。"


def _comfy_image_prompt(prompt: str, *, portrait: bool = False, accessory: bool = False) -> str:
    graph = image_workflow(
        "photo.jpg", prompt, PORTRAIT_IMAGE_SIZE if portrait else (2560, 1440), 0, "test/image",
        accessory_reference="accessory.webp" if accessory else None,
    )
    return graph["conditioning"]["inputs"]["prompt"]


def _restore_image_refs(prompt: str) -> str:
    return prompt.replace(IMAGE_REFS[0], "<Picture 1>").replace(IMAGE_REFS[1], "<Picture 2>")


@pytest.mark.parametrize("species", ["cat", "dog"])
def test_portrait_prompt_matches_comfyui(species: str):
    """验证 species 的可灵正面照原文和 ComfyUI 一致，原照占位符仅声明一次。"""
    base = default_generation_settings("comfyui")["prompts"][species]["image"]
    comfy = _comfy_image_prompt(portrait_prompt(base, species), portrait=True)
    actual = format_kling_image_prompt(portrait_prompt(base, species, image_ref=IMAGE_REFS[0]))
    assert _restore_image_refs(actual) == comfy
    assert actual.count("<<<image_1>>> 为宠物参考图") == 1
    assert IMAGE_REFS[1] not in actual
    assert "<Picture" not in actual


@pytest.mark.parametrize("species", ["cat", "dog"])
@pytest.mark.parametrize("background", BACKGROUNDS)
@pytest.mark.parametrize("accessory", ACCESSORY_NAMES)
def test_styled_idle_prompt_matches_comfyui(species: str, background: str, accessory: str):
    """验证按物种、背景和配饰组合生成的待机图提示词与 ComfyUI 完全一致。"""
    decoration = {"background": background, "accessory": accessory}
    has_accessory = accessory != "none"
    base = default_generation_settings("comfyui")["prompts"][species]["image"]
    comfy = _comfy_image_prompt(styled_idle_prompt(base, decoration, species), accessory=has_accessory)
    actual = format_kling_image_prompt(
        styled_idle_prompt(base, decoration, species, image_refs=IMAGE_REFS), has_accessory=has_accessory,
    )
    assert _restore_image_refs(actual) == comfy
    assert (IMAGE_REFS[1] in actual) is has_accessory
    assert actual.count("<<<image_1>>> 为宠物参考图") == 1
    assert "<Picture" not in actual


@pytest.mark.parametrize("species", ["cat", "dog"])
@pytest.mark.parametrize("styled", [False, True])
@pytest.mark.parametrize("model", ["kling-3.0", "kling-4.0"])
def test_video_prompts_match_comfyui(species: str, styled: bool, model: str):
    """对比两个模型在有无装扮时的四段动作原文，并验证可灵的首尾帧与静音要求。"""
    comfy_prompts = default_generation_settings("comfyui")["prompts"][species]
    kling_prompts = default_generation_settings("kling")["prompts"][species]
    for key in KEYS:
        assert kling_prompts[key] == comfy_prompts[key]
        core = styled_video_prompt(comfy_prompts[key]) if styled else comfy_prompts[key]
        workflow = video_workflow("idle.png", core, (1920, 1080), 0, "test/video")
        wrapped = workflow["conditioning"]["inputs"]["prompt"]
        assert f"integrated_multimodal_description: [Shot 1] {core}\n\n" in wrapped
        actual = format_kling_video_prompt(core, model=model)
        assert actual == normalize_kling_video_prompt(core, model=model)
        assert ("@start" in actual and "@end" in actual) if model == "kling-4.0" else ("首帧参考图" in actual)
        assert all(marker not in actual for marker in (
            "How the reference pictures align", "integrated_multimodal_description", "<Picture 1>", "<Picture 2>",
        ))


def test_prompt_formatting_normalizes_references_and_enforces_final_length():
    """验证旧占位符转换、缺省前缀、已有约束的保留及加前后缀后的字数限制。"""
    assert format_kling_image_prompt("  对比 <Picture 1> 和 <Picture 2>。  ", has_accessory=True) == (
        "对比 <<<image_1>>> 和 <<<image_2>>>。"
    )
    assert format_kling_image_prompt("  保持居中。 ") == "<<<image_1>>> 为宠物参考图。保持居中。"
    assert format_kling_image_prompt("保持居中。", has_accessory=True) == (
        "<<<image_1>>> 为宠物参考图，<<<image_2>>> 为装饰物参考图。保持居中。"
    )
    for constraint in ("保持静音。", "无对话。", "无背景音乐。"):
        text = f"以 @start 为起点。{constraint}"
        assert format_kling_video_prompt(text, model="kling-4.0") == text
    exact_image = IMAGE_REFS[0] + "猫" * (2500 - len(IMAGE_REFS[0]))
    assert format_kling_image_prompt(exact_image) == exact_image
    with pytest.raises(ProviderError, match="图片提示词.*2500"):
        format_kling_image_prompt("猫" * 2500)
    assert len(format_kling_video_prompt("猫" * (3072 - len(SILENT)), model="kling-3.0")) == 3072
    with pytest.raises(ProviderError, match="视频提示词.*3072"):
        format_kling_video_prompt("猫" * 3072, model="kling-3.0")
    assert len(format_kling_video_prompt("猫" * 3072, model="kling-4.0")) > 3072
    mixed_limit = "a" * 13_000 + "猫" * 5_500
    validate_kling_prompt_length(mixed_limit, model="kling-4.0", media_type="video")
    with pytest.raises(ProviderError, match="视频提示词过长"):
        validate_kling_prompt_length(mixed_limit + "猫", model="kling-4.0", media_type="video")
    with pytest.raises(ProviderError, match="视频提示词过长"):
        format_kling_video_prompt("猫" * 11_000, model="kling-4.0")

    assert format_kling_image_prompt(
        "  对比 <Picture 1> 和 <<<image_2>>>。  ", has_accessory=True, model_name="kling-4.0",
    ) == "对比 @image_1 和 @image_2。"
    assert format_kling_image_prompt(
        "  对比 @image_1 和 @image_2。  ", has_accessory=True, model_name="kling-v3-omni",
    ) == "对比 <<<image_1>>> 和 <<<image_2>>>。"
    assert format_kling_image_prompt("@image_1为宠物参考图。", model_name="kling-v3-omni") == (
        "<<<image_1>>>为宠物参考图。"
    )
    assert format_kling_image_prompt("保持居中。", has_accessory=True, model_name="kling-4.0") == (
        "@image_1 为宠物参考图，@image_2 为装饰物参考图。保持居中。"
    )
    assert len(format_kling_image_prompt("猫" * 3000, model_name="kling-4.0")) > 3000

    # 视频提示词占位符按模型与尾帧模式转换
    comfy_video_text = (
        "完全以 <Picture 1> 作为唯一视觉锚点（视频首帧 Picture 1 与尾帧 Picture 2 均为同一张 <Picture 1>），"
        "回到 <Picture 1>（首帧 Picture 1 与尾帧 Picture 2）的姿态。无背景音乐。"
    )
    assert format_kling_video_prompt(comfy_video_text, model="kling-4.0", last_frame_mode="same") == (
        "完全以 @start 作为唯一视觉锚点（视频首帧 @start 与尾帧 @end 均为同一张 @start），"
        "回到 @start（首帧 @start 与尾帧 @end）的姿态。无背景音乐。"
    )
    assert format_kling_video_prompt(comfy_video_text, model="kling-3.0", last_frame_mode="same") == (
        "完全以 首帧参考图 作为唯一视觉锚点（视频首帧与尾帧均为同一张 首帧参考图），"
        "回到 首帧参考图（首帧与尾帧）的姿态。无背景音乐。"
    )
    assert format_kling_video_prompt(
        "从 <Picture 1> 过渡到 <Picture 2>。", model="kling-4.0", last_frame_mode="none",
    ) == "从 @start 过渡到 末尾画面。\n无字幕、无背景音乐、无对话。"
    assert format_kling_video_prompt("歪头卖萌", model="kling-4.0", last_frame_mode="custom") == (
        "@start为首帧，@end为尾帧。\n歪头卖萌\n无字幕、无背景音乐、无对话。"
    )
    assert format_kling_video_prompt("歪头卖萌", model="kling-4.0", last_frame_mode="none") == (
        "@start为首帧。\n歪头卖萌\n无字幕、无背景音乐、无对话。"
    )
    assert format_kling_video_prompt(
        "@start为首帧，@end为尾帧。从 @start 到 @end。保持静音。", model="kling-3.0", last_frame_mode="same",
    ) == "首帧参考图为首帧，尾帧参考图为尾帧。从 首帧参考图 到 尾帧参考图。保持静音。"

    shared = "首帧 <Picture 1> 和尾帧 <Picture 2> 必须是同一张参考图。向右探头后按 <Picture 2> 恢复姿态。"
    custom = format_kling_video_prompt(shared, model="kling-4.0", last_frame_mode="custom")
    assert "分别使用各自的参考图" in custom and "按 @end 恢复姿态" in custom
    assert "同一张参考图" not in custom
    first_only = format_kling_video_prompt(shared, model="kling-4.0", last_frame_mode="none")
    assert "仅约束首帧 @start" in first_only and "向右探头" in first_only
    assert "@end" not in first_only and "同一张参考图" not in first_only


@pytest.mark.parametrize("asset, size", [
    ("bandana", (420, 320)), ("bow-tie", (420, 320)), ("glasses", (500, 320)), ("santa-hat", (360, 320)),
])
def test_repository_accessories_are_compliant(asset: str, size: tuple[int, int]):
    """验证仓库 asset 转为合规的 RGB 白底图，保留配饰内容并达到预期尺寸 size。"""
    original = Settings().assets_dir / "decoration" / f"{asset}.webp"
    encoded = _encode_kling_image(original, flatten_rgba=True)
    decoded = base64.b64decode(encoded, validate=True)
    assert len(decoded) <= 10 * 1024 * 1024
    with Image.open(BytesIO(decoded)) as image:
        assert image.format == "PNG"
        assert image.mode == "RGB" and "transparency" not in image.info
        assert image.size == size
        assert min(image.size) >= 300 and 0.4 <= image.width / image.height <= 2.5
        corners = [(0, 0), (image.width - 1, 0), (0, image.height - 1), (image.width - 1, image.height - 1)]
        assert all(image.getpixel(point) == (255, 255, 255) for point in corners)
        assert image.getextrema() != ((255, 255), (255, 255), (255, 255))


def test_image_encoding_preserves_valid_files_and_pads_transparent_png(tmp_path: Path):
    """验证合规 JPEG 和 PNG 逐字节透传，并为超宽、有色键透明的参考图扩展白底。"""
    for extension in ("jpg", "png"):
        source = tmp_path / f"opaque.{extension}"
        Image.new("RGB", (720, 300)).save(source)
        assert base64.b64decode(_encode_kling_image(source), validate=True) == source.read_bytes()

    source = tmp_path / "wide.png"
    transparent_color = (255, 0, 255)
    original = Image.new("RGB", (1000, 320), transparent_color)
    original.paste((20, 40, 60), (400, 60, 600, 260))
    original.save(source, transparency=transparent_color)
    with Image.open(BytesIO(base64.b64decode(_encode_kling_image(source), validate=True))) as image:
        assert image.mode == "RGB" and "transparency" not in image.info
        assert image.size == (1000, 400)
        assert image.getpixel((0, 200)) == (255, 255, 255)
        assert image.getpixel((500, 100)) == (20, 40, 60)
        assert image.getpixel((500, 300)) == (255, 255, 255)


def test_image_encoding_respects_byte_limit(tmp_path: Path):
    """验证大图从 PNG 回退到 JPEG，遇到紧限额等比缩小，并对无法满足的限额报错。"""
    source = tmp_path / "noise.png"
    size = (600, 480)
    rgb = random.Random(12).randbytes(size[0] * size[1] * 3)
    Image.frombytes("RGB", size, rgb).save(source)
    limit = 50_000
    decoded = base64.b64decode(_encode_kling_image(source, max_bytes=limit), validate=True)
    assert len(decoded) <= limit
    with Image.open(BytesIO(decoded)) as image:
        assert image.format == "JPEG"
        assert 300 <= image.height < size[1]
        assert abs(image.width / image.height - size[0] / size[1]) < 0.01
    with pytest.raises(ProviderError, match="无法压缩"):
        _encode_kling_image(source, max_bytes=100)


@pytest.mark.parametrize(("name", "value"), [
    ("KLING_IMAGE_MODEL", "kling-image-unknown"),
    ("KLING_VIDEO_MODEL", "kling-4.0-flash"),
    ("KLING_VIDEO_RESOLUTION", "4k"),
    ("KLING_VIDEO_DURATION", "3.5"),
    ("KLING_VIDEO_DURATION", "2"),
    ("KLING_VIDEO_DURATION", "16"),
    ("KLING_VIDEO_CONCURRENCY", "0"),
    ("KLING_VIDEO_CONCURRENCY", "5"),
])
def test_invalid_kling_video_environment(monkeypatch: pytest.MonkeyPatch, name: str, value: str):
    """验证错误的可灵环境变量被拒绝，报错指出 name。"""
    monkeypatch.setattr("app.config.load_dotenv", lambda *_args, **_kwargs: None)
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        Settings.from_env()


def test_kling_video_environment_defaults_and_overrides(monkeypatch: pytest.MonkeyPatch):
    """验证缺省配置以及 4.0、720p、15 秒和单并发环境变量。"""
    monkeypatch.setattr("app.config.load_dotenv", lambda *_args, **_kwargs: None)
    monkeypatch.delenv("KLING_IMAGE_MODEL", raising=False)
    for suffix in ("MODEL", "RESOLUTION", "DURATION", "CONCURRENCY"):
        monkeypatch.delenv(f"KLING_VIDEO_{suffix}", raising=False)
    base = Settings.from_env()
    assert base.kling_image_model == "kling-v3-omni"
    assert (base.kling_video_model, base.kling_video_resolution, base.kling_video_duration, base.kling_video_concurrency) == (
        "kling-3.0", "1080p", 4, 4,
    )
    monkeypatch.setenv("KLING_IMAGE_MODEL", "kling-4.0")
    for suffix, value in {"MODEL": "kling-4.0", "RESOLUTION": "720p", "DURATION": "15", "CONCURRENCY": "1"}.items():
        monkeypatch.setenv(f"KLING_VIDEO_{suffix}", value)
    custom = Settings.from_env()
    assert custom.kling_image_model == "kling-4.0"
    assert (custom.kling_video_model, custom.kling_video_resolution, custom.kling_video_duration, custom.kling_video_concurrency) == (
        "kling-4.0", "720p", 15, 1,
    )


class _KlingStub:
    """用内存 HTTP 端点记录可灵请求，api 和 download 分别模拟 API 与成品下载域。"""

    def __init__(self, settings: Settings):
        sample = settings.assets_dir / "samples" / "cat"
        self.idle = (sample / "idle.jpg").read_bytes()
        self.video = (sample / "left.mp4").read_bytes()
        with BytesIO() as buffer:
            Image.new("RGB", PORTRAIT_IMAGE_SIZE, (11, 22, 33)).save(buffer, format="PNG")
            self.portrait = buffer.getvalue()
        self.requests: list[httpx.Request] = []
        self.posts: list[tuple[str, dict]] = []
        self.downloads: list[httpx.Request] = []
        self.key = settings.kling_api_key

    @staticmethod
    def success(data: dict | list) -> httpx.Response:
        """将 data 封装为成功的可灵 HTTP JSON 响应。"""
        return httpx.Response(200, json={"code": 0, "data": data})

    def api(self, request: httpx.Request) -> httpx.Response:
        """处理 request 并返回模拟的任务 ID 或查询结果。"""
        self.requests.append(request)
        assert request.headers["Authorization"] == f"Bearer {self.key}"
        path = request.url.path
        if request.method == "POST":
            payload = json.loads(request.content)
            self.posts.append((path, payload))
            if path == "/v1/images/omni-image":
                return self.success({"task_id": "portrait" if payload["aspect_ratio"] == "1:1" else "idle"})
            if path == "/image-generation/kling-4.0":
                return self.success({"id": "img4-portrait" if payload["settings"]["aspect_ratio"] == "1:1" else "img4-idle"})
            assert path in {"/image-to-video/kling-3.0", "/image-to-video/kling-4.0"}
            return self.success({"id": str(len(self.posts))})
        assert request.method == "GET"
        if path == "/tasks":
            task = request.url.params["task_ids"]
            if task in {"img4-portrait", "img4-idle"}:
                name = "portrait.png" if task == "img4-portrait" else "idle.jpg"
                return self.success([{
                    "id": task, "status": "succeeded",
                    "outputs": [{"type": "image", "url": f"https://media.example.com/{name}"}],
                }])
            return self.success([{
                "id": task, "status": "succeeded",
                "outputs": [{"type": "video", "url": f"https://media.example.com/{task}.mp4"}],
            }])
        assert path.startswith("/v1/images/omni-image/")
        name = "portrait.png" if path.endswith("/portrait") else "idle.jpg"
        return self.success({
            "task_status": "succeed", "task_result": {"images": [{"url": f"https://media.example.com/{name}"}]},
        })

    def download(self, request: httpx.Request) -> httpx.Response:
        """记录成品 request 并返回本地样例的图片或视频字节。"""
        self.downloads.append(request)
        assert request.method == "GET" and request.url.host == "media.example.com"
        assert "Authorization" not in request.headers
        blobs = {"/portrait.png": self.portrait, "/idle.jpg": self.idle}
        return httpx.Response(200, content=blobs.get(request.url.path, self.video))


@pytest.fixture
def kling_stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Settings, _KlingStub]:
    """创建临时 Settings 和传输桩，所有下载均走 MockTransport。"""
    prompts_path = tmp_path / "prompts.json"
    shutil.copy2(PROMPTS_PATH, prompts_path)
    settings = Settings(provider="kling", data_dir=tmp_path / "data", prompts_path=prompts_path, kling_api_key="offline-key")
    stub = _KlingStub(settings)
    monkeypatch.setattr(
        "app.providers.httpx.AsyncClient",
        lambda **kwargs: AsyncClient(transport=httpx.MockTransport(stub.download), **kwargs),
    )
    return settings, stub


def _wait_status(client: TestClient, job_id: str, expected: str) -> dict:
    for _ in range(400):
        response = client.get(f"/api/generations/{job_id}")
        assert response.status_code == 200
        job = response.json()["job"]
        if job["status"] in {expected, "failed"}:
            assert job["status"] == expected, job
            return job
        time.sleep(0.02)
    pytest.fail(f"任务未进入 {expected}")


@pytest.mark.parametrize("accessory", ["none", "santa-hat"])
@pytest.mark.parametrize("model", ["kling-3.0", "kling-4.0"])
def test_staged_generation_uses_frozen_protocol(kling_stub: tuple[Settings, _KlingStub], accessory: str, model: str):
    """通过真实 API 路由确认装扮，验证两阶段请求、model 协议及重启后的参数快照。"""
    settings, stub = kling_stub
    initial = replace(settings, kling_video_model=model, kling_video_resolution="720p", kling_video_duration=7)
    photo = BytesIO()
    Image.new("RGB", (640, 480), (80, 90, 100)).save(photo, format="JPEG")
    app = create_app(initial, KlingGenerationProvider(initial, AsyncClient(transport=httpx.MockTransport(stub.api))))
    species = "cat" if accessory == "none" else "dog"
    with TestClient(app) as client:
        pet_id = client.post("/api/pets", json={"species": species}).json()["pet"]["id"]
        response = client.post(
            "/api/generations",
            data={"pet_id": pet_id, "idempotency_key": "kling-staged", "require_decoration": "true"},
            files={"photo": ("photo.jpg", photo.getvalue(), "image/jpeg")},
        )
        assert response.status_code == 202
        job_id = response.json()["job"]["id"]
        _wait_status(client, job_id, "awaiting_decoration")
        stored = app.state.db.get_job_any(job_id)
        snapshot = stored["generation_config"]
        expected_options = {"kling_video_model": model, "kling_video_resolution": "720p", "kling_video_duration": 7}
        assert {key: snapshot[key] for key in expected_options} == expected_options
        assert "comfyui_base_url" not in snapshot
        assert set(stored["remote_tasks"]) == {"portrait"}
        assert len(stub.posts) == 1
        original = base64.b64encode((initial.data_dir / stored["photo_path"]).read_bytes()).decode("ascii")
        base_prompt = snapshot["prompts"]["image"]
        assert stub.posts[0] == ("/v1/images/omni-image", {
            "model_name": "kling-v3-omni", "prompt": portrait_prompt(base_prompt, species, image_ref=IMAGE_REFS[0]),
            "resolution": "2k", "aspect_ratio": "1:1", "n": 1,
            "external_task_id": f"{job_id}-portrait", "image_list": [{"image": original}], "result_type": "single",
        })

    # 重启时更换所有视频默认值，确认仍使用任务创建时的快照。
    updated = replace(settings, kling_video_model="kling-4.0" if model == "kling-3.0" else "kling-3.0")
    app = create_app(updated, KlingGenerationProvider(updated, AsyncClient(transport=httpx.MockTransport(stub.api))))
    decoration = {"background": "pink", "accessory": accessory}
    with TestClient(app) as client:
        confirm = client.post("/api/generations/confirm", json={"choices": [{"job_id": job_id, **decoration}]})
        assert confirm.status_code == 200
        job = _wait_status(client, job_id, "ready")
        assert job["assets"]["idle_video"]
        assert set(job["assets"]["actions"]) == {"left", "center", "right"}
        stored = app.state.db.get_job_any(job_id)
        assert stored["generation_config"] == snapshot
        assert set(stored["remote_tasks"]) == {"portrait", "idle", *STAGES}
        assert all(record["state"] == "complete" for record in stored["remote_tasks"].values())

    image_path, idle = stub.posts[1]
    assert image_path == "/v1/images/omni-image"
    expected_images = [{"image": original}]
    if accessory != "none":
        accessory_path = settings.assets_dir / "decoration" / f"{accessory}.webp"
        expected_images.append({"image": _encode_kling_image(accessory_path, flatten_rgba=True)})
    assert idle == {
        "model_name": "kling-v3-omni", "prompt": styled_idle_prompt(base_prompt, decoration, species, image_refs=IMAGE_REFS),
        "resolution": "2k", "aspect_ratio": "16:9", "n": 1,
        "external_task_id": f"{job_id}-idle", "image_list": expected_images, "result_type": "single",
    }

    encoded = base64.b64encode(stub.idle).decode("ascii")
    first_frame = {"type": "first_frame", "url": encoded}
    last_frame = {"type": "last_frame", "url": encoded}
    video_settings = {"duration": 7, "resolution": "720p"}
    if model == "kling-3.0":
        video_settings["multi_shot"] = False
    else:
        first_frame["id"], last_frame["id"] = "start", "end"
    expected_prompts = {
        format_kling_video_prompt(styled_video_prompt(snapshot["prompts"][key]), model=model)
        for key in KEYS
    }
    assert len(stub.posts[2:]) == len(expected_prompts) == 4
    for path, payload in stub.posts[2:]:
        assert path == f"/image-to-video/{model}"
        prompt = payload["contents"][0]["text"]
        expected_prompts.remove(prompt)
        assert payload == {
            "contents": [{"type": "prompt", "text": prompt}, first_frame, last_frame], "settings": video_settings,
        }
    get_requests = [req for req in stub.requests if req.method == "GET"]
    assert {req.url.params["task_ids"] for req in get_requests if req.url.path == "/tasks"} == {"3", "4", "5", "6"}
    assert len(stub.downloads) == 6


def _resume_job(tmp_path: Path, stub: _KlingStub) -> dict:
    (tmp_path / "idle.jpg").write_bytes(stub.idle)
    return {
        "id": "resume",
        "progress": 60,
        "remote_tasks": {"idle": {"state": "complete", "file": "idle.jpg"}},
    }


def test_saved_presets_reach_new_kling_wallpaper_and_survive_restart(kling_stub):
    """从保存接口到正式供应商请求，验证用途、装扮和任务快照。"""
    settings, stub = kling_stub
    settings = replace(settings, settings_password="preset-test")
    route = "/api/debug/generation-options"
    left = {"provider": "kling", "media_type": "video", "preset": "left", "species": "cat"}
    idle = {"provider": "kling", "media_type": "image", "preset": "idle", "species": "cat"}
    photo = (settings.assets_dir / "samples" / "cat" / "sample-upload.jpg").read_bytes()

    def unlock(client):
        token = client.post("/api/settings/unlock", json={"password": "preset-test"}).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    def app():
        return create_app(settings, KlingGenerationProvider(
            settings, AsyncClient(transport=httpx.MockTransport(stub.api)),
        ))

    with TestClient(app()) as client:
        assert client.put(route, json={**left, "prompt": "保存的左侧动作"}).status_code == 401
        auth = unlock(client)
        invalid = {**left, "params": {"last_frame_mode": "custom"}}
        assert client.put(route, headers=auth, json=invalid).status_code == 422
        assert client.put(route, headers=auth, json={**left, "prompt": "保存的左侧动作", "params": {}}).status_code == 422
        prompt_saved = client.put(route, headers=auth, json={**left, "prompt": "保存的左侧动作"})
        assert prompt_saved.status_code == 200
        assert prompt_saved.json()["params"]["duration"] == settings.kling_video_duration
        params_saved = client.put(route, headers=auth, json={**left, "params": {
            "model": "kling-4.0", "duration": 7, "resolution": "720p", "prompt": "参数里的文字应忽略",
        }})
        assert params_saved.status_code == 200
        assert params_saved.json()["prompt"] == "保存的左侧动作"
        for named in ({"prompt": "另存的左侧动作"}, {"params": {"duration": 11}}):
            assert client.put(route, headers=auth, json={**left, "name": "测试备用", **named}).status_code == 200
        assert client.put(route, headers=auth, json={**idle, "prompt": "保存的待机图 #A3CEF7（浅蓝色）"}).status_code == 200
        assert client.put(route, headers=auth, json={**idle, "params": {
            "model_name": "kling-4.0", "resolution": "4k",
        }}).status_code == 200
        assert client.put(route, headers=auth, json={
            **idle, "preset": "portrait", "prompt": "保存的正面照",
        }).status_code == 200
        pet_id = client.post("/api/pets", json={"species": "cat"}).json()["pet"]["id"]
        response = client.post(
            "/api/generations", data={"pet_id": pet_id, "idempotency_key": "saved-preset", "require_decoration": "true"},
            files={"photo": ("photo.jpg", photo, "image/jpeg")},
        )
        job_id = response.json()["job"]["id"]
        _wait_status(client, job_id, "awaiting_decoration")
        assert "保存的正面照" in stub.posts[0][1]["prompt"]

    with TestClient(app()) as client:
        auth = unlock(client)
        loaded = client.post(route, headers=auth, json=left).json()
        assert loaded["prompt"] == "保存的左侧动作"
        assert loaded["params"]["duration"] == 7
        assert loaded["named"]["prompt"]["测试备用"] == "另存的左侧动作"
        assert loaded["named"]["params"]["测试备用"]["duration"] == 11
        other = client.post(route, headers=auth, json={**left, "species": "dog"}).json()
        assert "狗狗" in other["prompt"] and other["named"] == {"prompt": {}, "params": {}}
        idle_loaded = client.post(route, headers=auth, json=idle).json()
        assert "#A3CEF7" in idle_loaded["prompt"]
        assert client.put(route, headers=auth, json={**left, "prompt": "后来更新的动作"}).status_code == 200
        assert client.put(route, headers=auth, json={**left, "params": {"duration": 5}}).status_code == 200
        response = client.post("/api/generations/confirm", json={"choices": [
            {"job_id": job_id, "background": "pink", "accessory": "glasses"},
        ]})
        assert response.status_code == 200
        _wait_status(client, job_id, "ready")

    image_path, image = stub.posts[1]
    assert image_path == "/image-generation/kling-4.0" and image["settings"]["resolution"] == "4k"
    text = image["contents"][0]["text"]
    assert "保存的待机图 #FADEE4（浅粉色）" in text and "@image_2 为墨镜参考图" in text
    assert image["contents"][2]["id"] == "image_2"
    changed = [(path, body) for path, body in stub.posts[2:] if path.endswith("kling-4.0")]
    assert len(changed) == 1
    assert changed[0][1]["settings"] == {"duration": 7, "resolution": "720p"}
    assert "保存的左侧动作" in changed[0][1]["contents"][0]["text"]
    assert len(stub.posts) == 6


@pytest.mark.parametrize("limit", [1, 2, 4])
def test_video_concurrency_serializes_state(
    tmp_path: Path, kling_stub: tuple[Settings, _KlingStub], monkeypatch: pytest.MonkeyPatch, limit: int,
):
    """验证 limit 限制视频全链路并发，并保证进度单调及状态回调串行。"""
    settings, stub = kling_stub

    async def run() -> None:
        job = _resume_job(tmp_path, stub)
        custom = {"left": "自定义猫咪左侧动作"}
        job["generation_config"] = {"prompts": {"cat": custom, "dog": {"left": "狗狗左侧动作"}}}
        defaults = default_generation_settings("comfyui")["prompts"]["cat"]
        stage_for_prompt = {
            format_kling_video_prompt(custom.get(key) or defaults[key]): stage for key, stage in zip(KEYS, STAGES)
        }
        state = job["remote_tasks"]
        active_tasks: set[str] = set()
        reached_limit = asyncio.Event()
        callback_active = False
        progress_updates = []

        async def handle(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                prompt = json.loads(request.content)["contents"][0]["text"]
                stage = stage_for_prompt[prompt]
                assert state[stage]["state"] == "submitting"
                active_tasks.add(stage)
                assert len(active_tasks) <= limit
                if len(active_tasks) == limit:
                    reached_limit.set()
                return stub.success({"id": stage})
            assert request.url.path == "/tasks"
            stage = request.url.params["task_ids"]
            assert state[stage]["provider_id"] == stage
            await reached_limit.wait()
            return stub.api(request)

        async def persist_remote(remote: dict) -> None:
            nonlocal state, callback_active
            assert not callback_active
            callback_active = True
            snapshot = json.loads(json.dumps(remote))
            await asyncio.sleep(0)
            assert remote == snapshot
            state = snapshot
            callback_active = False

        async def update_progress(stage: str, progress: int) -> None:
            nonlocal callback_active
            assert not callback_active
            callback_active = True
            await asyncio.sleep(0)
            progress_updates.append((stage, progress))
            callback_active = False

        async with AsyncClient(transport=httpx.MockTransport(handle)) as client:
            provider = KlingGenerationProvider(replace(settings, kling_video_concurrency=limit), client)
            download = provider._download_file

            async def track_download(kind: str, url: str, target: Path) -> Path:
                await asyncio.sleep(0.01)
                path = await download(kind, url, target)
                active_tasks.remove(target.name)
                return path

            monkeypatch.setattr(provider, "_download_file", track_download)
            _, videos = await asyncio.wait_for(
                provider.generate(job, {"species": "cat"}, tmp_path, persist_remote, update_progress), timeout=5,
            )

        assert reached_limit.is_set()
        assert not active_tasks
        assert list(videos) == list(STAGES)
        assert set(state) == {"idle", *STAGES}
        assert all(state[stage]["state"] == "complete" for stage in STAGES)
        assert progress_updates == [("center", 70), ("right", 85)]

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["portrait", "idle", *STAGES])
def test_unknown_submission_blocks_retry(
    tmp_path: Path, kling_stub: tuple[Settings, _KlingStub], stage: str,
):
    """验证 stage 缺少远端任务 ID 时，恢复操作会在发出请求前提示核对控制台。"""
    settings, stub = kling_stub

    async def run() -> None:
        job = _resume_job(tmp_path, stub)
        job["portrait_only"] = stage == "portrait"
        job["remote_tasks"][stage] = {"state": "submitting"}

        async def unexpected_persist(_remote: dict) -> None:
            pytest.fail("待核对的任务不应改变远端状态")

        async def update_progress(_stage: str, _progress: int) -> None:
            return None

        async with AsyncClient(transport=httpx.MockTransport(stub.api)) as client:
            provider = KlingGenerationProvider(settings, client)
            with pytest.raises(ProviderError, match="控制台"):
                await provider.generate(job, {"species": "dog"}, tmp_path, unexpected_persist, update_progress)
        assert not stub.requests

    asyncio.run(run())


def test_video_failure_cancels_siblings_and_keeps_provider_ids(
    tmp_path: Path, kling_stub: tuple[Settings, _KlingStub],
):
    """验证单段失败后等待其余协程退出，落盘的四个 ID 可用于后续恢复查询。"""
    settings, stub = kling_stub

    async def run() -> None:
        job = _resume_job(tmp_path, stub)
        state = job["remote_tasks"]
        querying: set[str] = set()
        cancelled: set[str] = set()
        all_queries_started = asyncio.Event()
        blocked = asyncio.Event()

        async def handle(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return stub.api(request)
            stage = request.url.params["task_ids"]
            querying.add(stage)
            if len(querying) == 4:
                all_queries_started.set()
            await all_queries_started.wait()
            if stage == "1":
                return stub.success([{"id": stage, "status": "failed", "message": "测试动作失败"}])
            try:
                await blocked.wait()
            finally:
                cancelled.add(stage)
            pytest.fail("兄弟查询应由失败阶段触发取消")

        async def persist_remote(remote: dict) -> None:
            nonlocal state
            state = json.loads(json.dumps(remote))

        async def update_progress(_stage: str, _progress: int) -> None:
            return None

        async with AsyncClient(transport=httpx.MockTransport(handle)) as client:
            provider = KlingGenerationProvider(settings, client)
            with pytest.raises(ProviderError, match="测试动作失败"):
                await asyncio.wait_for(
                    provider.generate(job, {"species": "cat"}, tmp_path, persist_remote, update_progress), timeout=5,
                )
        assert querying == {"1", "2", "3", "4"}
        assert cancelled == {"2", "3", "4"}
        assert {state[stage]["provider_id"] for stage in STAGES} == querying
        assert all(state[stage]["state"] == "running" for stage in STAGES)

        async with AsyncClient(transport=httpx.MockTransport(stub.api)) as client:
            provider = KlingGenerationProvider(settings, client)
            _, videos = await provider.generate(
                {**job, "remote_tasks": state}, {"species": "cat"}, tmp_path, persist_remote, update_progress,
            )
        assert list(videos) == list(STAGES)
        assert len(stub.posts) == 4
        assert all(state[stage]["state"] == "complete" for stage in STAGES)

    asyncio.run(run())


def test_staged_generation_with_kling_image_4_0(kling_stub: tuple[Settings, _KlingStub]):
    """验证配置 kling-4.0 生图模型时，正面照和装扮待机图均走 /image-generation/kling-4.0 与 /tasks。"""
    settings, stub = kling_stub
    initial = replace(settings, kling_image_model="kling-4.0", kling_video_model="kling-4.0")
    photo = BytesIO()
    Image.new("RGB", (640, 480), (80, 90, 100)).save(photo, format="JPEG")
    app = create_app(initial, KlingGenerationProvider(initial, AsyncClient(transport=httpx.MockTransport(stub.api))))
    with TestClient(app) as client:
        pet_id = client.post("/api/pets", json={"species": "dog"}).json()["pet"]["id"]
        resp = client.post(
            "/api/generations",
            data={"pet_id": pet_id, "idempotency_key": "kling-img4", "require_decoration": "true"},
            files={"photo": ("photo.jpg", photo.getvalue(), "image/jpeg")},
        )
        assert resp.status_code == 202
        job_id = resp.json()["job"]["id"]
        _wait_status(client, job_id, "awaiting_decoration")
        stored = app.state.db.get_job_any(job_id)
        assert stored["generation_config"]["kling_image_model"] == "kling-4.0"
        original = base64.b64encode((initial.data_dir / stored["photo_path"]).read_bytes()).decode("ascii")
        base_prompt = stored["generation_config"]["prompts"]["image"]
        assert stub.posts[0] == (
            "/image-generation/kling-4.0",
            {
                "contents": [
                    {"type": "prompt", "text": portrait_prompt(base_prompt, "dog", image_ref="@image_1")},
                    {"type": "refer_image", "id": "image_1", "url": original},
                ],
                "settings": {"result_type": "single", "resolution": "2k", "aspect_ratio": "1:1", "n": 1},
            },
        )

        decoration = {"background": "blue", "accessory": "glasses"}
        confirm = client.post("/api/generations/confirm", json={"choices": [{"job_id": job_id, **decoration}]})
        assert confirm.status_code == 200
        _wait_status(client, job_id, "ready")

    accessory_path = settings.assets_dir / "decoration" / "glasses.webp"
    acc_b64 = _encode_kling_image(accessory_path, flatten_rgba=True)
    assert stub.posts[1] == (
        "/image-generation/kling-4.0",
        {
            "contents": [
                {
                    "type": "prompt",
                    "text": styled_idle_prompt(base_prompt, decoration, "dog", image_refs=("@image_1", "@image_2")),
                },
                {"type": "refer_image", "id": "image_1", "url": original},
                {"type": "refer_image", "id": "image_2", "url": acc_b64},
            ],
            "settings": {"result_type": "single", "resolution": "2k", "aspect_ratio": "16:9", "n": 1},
        },
    )


def test_legacy_kling_portrait_resumes_with_omni_protocol(
    kling_stub: tuple[Settings, _KlingStub], tmp_path: Path,
):
    """旧任务缺少生图模型字段时，即使服务默认值改为 4.0，也使用原 Omni 任务 ID 恢复。"""
    settings, stub = kling_stub
    settings = replace(settings, kling_image_model="kling-4.0")

    async def no_op(*args):
        pass

    async def resume():
        async with AsyncClient(transport=httpx.MockTransport(stub.api)) as client:
            provider = KlingGenerationProvider(settings, client)
            portrait, _ = await provider.generate(
                {
                    "id": "old-job", "portrait_only": True, "generation_config": {"prompts": {}},
                    "remote_tasks": {"portrait": {"provider_id": "portrait", "state": "running"}},
                },
                {"species": "cat"}, tmp_path / "resumed", no_op, no_op,
            )
            assert portrait.read_bytes() == stub.portrait

    asyncio.run(resume())
    assert [(req.method, req.url.path) for req in stub.requests] == [
        ("GET", "/v1/images/omni-image/portrait"),
    ]
