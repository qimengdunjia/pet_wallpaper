"""文件用途：离线验证生成调试台的鉴权、预设、ComfyUI 与可灵图片/视频全参数调试链路。"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.comfyui_workflows import OUTPUT_NODE, ComfyUIImageParams, ComfyUIVideoParams
from app.config import Settings
from app.debug_runner import (
    DebugRunner, KlingImageParams, KlingVideoParams, PresetPromptRequest,
    build_debug_kling_image_request, build_debug_meta, build_preset_prompt,
    validate_debug_prompt,
)
from app.generation_settings import default_generation_settings
from app.main import create_app
from app.prompt_templates import load_prompt_templates

ASSETS_DIR = Path(__file__).resolve().parents[2] / "assets"
SAMPLE_MP4 = ASSETS_DIR / "samples" / "cat" / "left.mp4"


def _make_png_bytes(width: int = 360, height: int = 360, color=(120, 180, 240, 255)) -> bytes:
    buf = BytesIO()
    Image.new("RGBA", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def _unlock(client: TestClient, password: str = "debug-secret") -> str:
    resp = client.post("/api/settings/unlock", json={"password": password})
    assert resp.status_code == 200
    return resp.json()["token"]


def _wait_run_done(client: TestClient, token: str, run_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    headers = {"Authorization": f"Bearer {token}"}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/debug/runs/{run_id}", headers=headers)
        assert resp.status_code == 200
        run = resp.json()["run"]
        if run["status"] in {"ready", "failed", "cancelled"}:
            return run
        time.sleep(0.05)
    raise AssertionError(f"调试任务 {run_id} 在 {timeout}s 内未结束")


def _build_test_settings(tmp_path: Path) -> Settings:
    return Settings(
        provider="mock",
        data_dir=tmp_path / "data",
        assets_dir=ASSETS_DIR,
        settings_password="debug-secret",
        comfyui_base_url="http://comfy.local:8188",
        comfyui_secondary_base_url="http://comfy2.local:8189",
        comfyui_poll_seconds=0.02,
        kling_api_key="test-secret-kling-key",
        kling_base_url="https://kling.test",
        kling_poll_seconds=0.02,
        disable_worker_lock=True,
    )


def test_debug_endpoints_require_settings_token_and_return_generation_options(tmp_path: Path):
    """验证调试台需要密码，元数据不泄露密钥，壁纸与桌宠设置按用途返回。"""
    app = create_app(replace(_build_test_settings(tmp_path), kling_image_model="kling-4.0", kling_video_model="kling-4.0"))
    with TestClient(app) as client:
        assert client.get("/api/debug/meta").status_code == 401
        assert client.get("/api/debug/runs").status_code == 401

        token = _unlock(client)
        headers = {"Authorization": f"Bearer {token}"}

        meta_resp = client.get("/api/debug/meta", headers=headers)
        assert meta_resp.status_code == 200
        meta = meta_resp.json()
        assert "test-secret-kling-key" not in json.dumps(meta)
        assert meta["kling"]["api_key_configured"] is True
        assert "kling-4.0" in meta["kling"]["suggested_models"]["image_models"]
        assert "8k" in meta["kling"]["suggested_models"]["image_resolutions"]
        assert meta["comfyui"]["endpoints"] == ["http://comfy.local:8188", "http://comfy2.local:8189"]
        assert meta["comfyui"]["image_defaults"]["steps"] == 6
        assert meta["comfyui"]["video_defaults"]["lora_name"].endswith(".safetensors")

        idle = {"provider": "comfyui", "media_type": "image", "preset": "idle", "species": "dog"}
        route = "/api/debug/generation-options"
        assert client.post(route, json=idle).status_code == 401
        assert client.put("/api/debug/generation-preset", headers=headers, json=idle).status_code in (404, 405)
        assert client.post("/api/debug/preset-prompt", headers=headers, json=idle).status_code in (404, 405)
        idle_data = client.post(route, headers=headers, json=idle).json()
        assert "轻露一小截小舌尖" in idle_data["prompt"] and "<Picture 1>" in idle_data["prompt"]
        assert "#A3CEF7" in idle_data["prompt"]
        assert idle_data["params"]["width"] == 2560
        assert idle_data["params"]["height"] == 1440
        assert idle_data["named"] == {"prompt": {}, "params": {}}
        saved_prompt = client.put(route, headers=headers, json={**idle, "prompt": "预先保存 ComfyUI 壁纸提示词"})
        assert saved_prompt.status_code == 200
        assert saved_prompt.json()["prompt"] == "预先保存 ComfyUI 壁纸提示词"
        saved_params = client.put(route, headers=headers, json={**idle, "params": {"steps": 11}})
        assert saved_params.status_code == 200
        assert saved_params.json()["params"]["steps"] == 11
        assert client.get("/api/config").json()["provider"] == "mock"

        portrait = {**idle, "provider": "kling", "preset": "portrait", "species": "cat"}
        p_data = client.post(route, headers=headers, json=portrait).json()
        assert "@image_1" in p_data["prompt"]
        assert p_data["params"]["aspect_ratio"] == "1:1"
        assert p_data["params"]["model_name"] == "kling-4.0"

        video = {**portrait, "media_type": "video", "preset": "left"}
        v_data = client.post(route, headers=headers, json=video).json()
        assert "全程沿用首尾帧的背景颜色" in v_data["prompt"]
        assert "@start" in v_data["prompt"] and "@end" in v_data["prompt"]

        # 拖动图和拖动视频沿用正面悬空动态姿势与 3 秒连续循环，Kling 保留首尾帧引用。
        for provider in ("comfyui", "kling"):
            drag_pose = client.post("/api/debug/generation-options", headers=headers, json={
                "provider": provider, "media_type": "image", "preset": "desktop-drag-pose", "species": "dog",
                "model_name": "kling-4.0",
            })
            assert drag_pose.status_code == 200
            assert "身体悬空" in drag_pose.json()["prompt"]
            assert "正面朝向镜头" in drag_pose.json()["prompt"]
            assert "不侧身不歪头" in drag_pose.json()["prompt"]
            drag_motion = client.post("/api/debug/generation-options", headers=headers, json={
                "provider": provider, "media_type": "video", "preset": "desktop-drag", "species": "dog",
                "model_name": "kling-4.0",
            })
            assert drag_motion.status_code == 200
            assert "同一张拖动姿势图" in drag_motion.json()["prompt"]
            assert "总时长 3 秒" in drag_motion.json()["prompt"]
            assert "正面朝向镜头" in drag_motion.json()["prompt"]
            assert "正面悬空姿势与动作相位" in drag_motion.json()["prompt"]
            if provider == "comfyui":
                assert drag_motion.json()["params"]["duration_seconds"] == 3.0
            else:
                assert drag_motion.json()["params"]["duration"] == 3
            params = {"prompt": drag_motion.json()["prompt"], "use_same_last_frame": False, "last_frame_mode": "none"}
            rejected = client.post("/api/debug/runs", headers=headers, data={
                "provider": provider, "media_type": "video", "scene": "desktop", "preset": "desktop-drag",
                "params_json": json.dumps(params), "primary_source": "sample:dog",
            })
            assert rejected.status_code == 422
            assert "复用同一张拖动姿势图" in rejected.json()["detail"]


@pytest.mark.parametrize("provider", ["comfyui", "kling"])
def test_multi_wallpaper_debug_options_and_history(tmp_path: Path, monkeypatch, provider: str):
    """验证多宠预设、独立保存及历史主体字段，并拒绝桌宠使用多宠。"""
    app = create_app(replace(_build_test_settings(tmp_path), kling_image_model="kling-4.0", kling_video_model="kling-4.0"))
    queued = []
    monkeypatch.setattr(DebugRunner, "enqueue", lambda self, run_id: queued.append(run_id))

    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {_unlock(client)}"}
        route = "/api/debug/generation-options"
        group = {"provider": provider, "media_type": "image", "preset": "idle", "species": "multi"}
        for preset in ("portrait", "idle"):
            response = client.post(route, headers=headers, json={**group, "preset": preset})
            assert response.status_code == 200
            options = response.json()
            assert "多宠" in options["label"]
            assert ("<Picture 1>" if provider == "comfyui" else "@image_1") in options["prompt"]
            if provider == "comfyui":
                assert options["params"]["width"] == (1024 if preset == "portrait" else 2560)
                params = ComfyUIImageParams(**options["params"], prompt=options["prompt"])
                workflow = params.build_workflow("group.png", "test")
                assert options["prompt"] in workflow["conditioning"]["inputs"]["prompt"]
            else:
                assert options["params"]["aspect_ratio"] == ("1:1" if preset == "portrait" else "16:9")
                for model in ("kling-v3-omni", "kling-4.0"):
                    params = KlingImageParams(**{**options["params"], "model_name": model, "prompt": options["source_prompt"]})
                    _, payload = build_debug_kling_image_request(params, "test-image", None, "test")
                    submitted_prompt = payload["contents"][0]["text"] if model == "kling-4.0" else payload["prompt"]
                    assert ("@image_1" if model == "kling-4.0" else "<<<image_1>>>") in submitted_prompt

        actions = {
            "idle-video": ("错落歪头与灵动神态", "绝不发生跨物种变形"),
            "left": ("最左侧宠物向左前方明显探头轻嗅", "位于其右侧的所有其余同伴宠物"),
            "center": ("全员沿各自通道同步平视探头凑近", "近景透视自然略微放大"),
            "right": ("最右侧宠物向右前方明显探头轻嗅", "位于其左侧的所有其余同伴宠物"),
        }
        for preset, (action_phrase, guard_phrase) in actions.items():
            response = client.post(route, headers=headers, json={**group, "media_type": "video", "preset": preset})
            assert response.status_code == 200
            options = response.json()
            prompt = options["prompt"]
            start, end = ("<Picture 1>", "<Picture 2>") if provider == "comfyui" else ("@start", "@end")
            assert action_phrase in prompt and guard_phrase in prompt
            assert start in prompt and end in prompt
            # 多宠视频提示词保持物种无关，不引入诱发跨物种变形的特定物种词。
            assert "猫咪" not in options["source_prompt"] and "狗狗" not in options["source_prompt"]
            if provider == "comfyui":
                params = ComfyUIVideoParams(**{**options["params"], "prompt": prompt, "seed": 49})
                workflow = params.build_workflow("group.png", "test")
                assert prompt in workflow["conditioning"]["inputs"]["prompt"]
            else:
                for model in ("kling-3.0", "kling-4.0"):
                    for end_mode in ("same", "custom", "none"):
                        params = KlingVideoParams(**{
                            **options["params"], "model": model, "last_frame_mode": end_mode,
                            "prompt": options["source_prompt"],
                        })
                        submitted_prompt = params.final_prompt()
                        assert action_phrase in submitted_prompt and guard_phrase in submitted_prompt
                        if end_mode == "none":
                            assert "@end" not in submitted_prompt and "尾帧参考图" not in submitted_prompt

        assert client.post(route, headers=headers, json={**group, "preset": "desktop-idle"}).status_code == 422
        video = {**group, "media_type": "video", "preset": "idle-video"}
        params = {"seed": None} if provider == "comfyui" else {"last_frame_mode": "none"}
        saved_video = client.put(route, headers=headers, json={**video, "params": params})
        assert saved_video.status_code == 200
        assert all(saved_video.json()["params"][key] == value for key, value in params.items())
        if provider == "kling":
            assert "@end" not in saved_video.json()["prompt"]

        prompt = "<Picture 1> 中所有宠物正对镜头。"
        saved = client.put(route, headers=headers, json={**group, "prompt": prompt})
        assert saved.status_code == 200
        options = client.post(route, headers=headers, json=group).json()
        assert options["source_prompt"] == prompt
        assert client.post(route, headers=headers, json={**group, "species": "cat"}).json()["source_prompt"] != prompt

        response = client.post("/api/debug/runs", headers=headers, data={
            **group, "params_json": json.dumps({**options["params"], "prompt": options["prompt"]}),
        }, files={"primary_file": ("group.png", _make_png_bytes(), "image/png")})
        assert response.status_code == 202
        run = response.json()["run"]
        assert queued == [run["id"]]
        history = client.get(f"/api/debug/runs/{run['id']}", headers=headers).json()["run"]
        assert history["species"] == "multi" and history["preset"] == "idle"
        assert "_debug_species" not in history["params"]


def test_kling_debug_meta_presets_and_submission_normalize_picture_refs(tmp_path: Path):
    """验证默认模板含 ComfyUI <Picture 1> 时，可灵调试台初始化、套用预设及提交均自动转换引用格式。"""
    recorded_video_prompts: list[tuple[str, str]] = []
    mp4_bytes = SAMPLE_MP4.read_bytes()

    async def kling_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "cdn.kling.test":
            return httpx.Response(200, content=mp4_bytes)
        if request.method == "POST" and request.url.path.startswith("/image-to-video/"):
            body = json.loads(request.content)
            recorded_video_prompts.append((request.url.path, body["contents"][0]["text"]))
            return httpx.Response(200, json={"code": 0, "data": {"id": f"vid-{len(recorded_video_prompts)}"}})
        if request.method == "GET" and request.url.path == "/tasks":
            tid = request.url.params["task_ids"]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": [{"id": tid, "status": "succeeded", "outputs": [{"type": "video", "url": "https://cdn.kling.test/v.mp4"}]}],
                },
            )
        raise AssertionError(f"未预期的请求: {request.method} {request.url}")

    test_settings = _build_test_settings(tmp_path)
    custom_generation = default_generation_settings("comfyui")
    comfy_video_prompt = (
        "完全以 <Picture 1> 作为唯一视觉锚点（视频首帧 Picture 1 与尾帧 Picture 2 均为同一张 <Picture 1>），"
        "保持 <Picture 1> 外观并回到 <Picture 1>（首帧 Picture 1 与尾帧 Picture 2）。无背景音乐。"
    )
    custom_generation["prompts"]["cat"]["image"] = "保持与 <Picture 1> 一致风格。"
    custom_generation["prompts"]["cat"]["idle"] = comfy_video_prompt
    custom_generation["prompts"]["dog"]["idle"] = comfy_video_prompt

    # 1. 可灵默认值不应残留 <Picture 1>，ComfyUI 仍保留原文
    meta = build_debug_meta(test_settings, custom_generation)
    assert "<Picture 1>" in meta["comfyui"]["image_defaults"]["prompt"]
    assert "<Picture 1>" in meta["comfyui"]["video_defaults"]["prompt"]
    assert "<<<image_1>>>" in meta["kling"]["image_defaults"]["prompt"]
    assert "<Picture 1>" not in meta["kling"]["image_defaults"]["prompt"]
    assert "<Picture 1>" not in meta["kling"]["video_defaults"]["prompt"]
    assert "Picture 2" not in meta["kling"]["video_defaults"]["prompt"]
    assert "首帧参考图" in meta["kling"]["video_defaults"]["prompt"]

    # 2. 套用预设：ComfyUI 保留 <Picture 1>；可灵 3.0 转为自然语言；可灵 4.0 转为 @start/@end
    comfy_preset = build_preset_prompt(
        PresetPromptRequest(provider="comfyui", media_type="video", preset="idle-video", species="dog"),
        custom_generation,
    )
    assert "<Picture 1>" in comfy_preset["prompt"]

    kling3_preset = build_preset_prompt(
        PresetPromptRequest(
            provider="kling",
            media_type="video",
            preset="idle-video",
            species="dog",
            model_name="kling-3.0",
        ),
        custom_generation,
    )
    assert "<Picture" not in kling3_preset["prompt"]
    assert "@start" not in kling3_preset["prompt"]
    assert "首帧参考图" in kling3_preset["prompt"]

    kling4_preset = build_preset_prompt(
        PresetPromptRequest(
            provider="kling",
            media_type="video",
            preset="idle-video",
            species="dog",
            model_name="kling-4.0",
            last_frame_mode="same",
        ),
        custom_generation,
    )
    assert "<Picture" not in kling4_preset["prompt"]
    assert "@start" in kling4_preset["prompt"]
    assert "@end" in kling4_preset["prompt"]

    kling4_first_only = build_preset_prompt(
        PresetPromptRequest(
            provider="kling",
            media_type="video",
            preset="idle-video",
            species="dog",
            model_name="kling-4.0",
            last_frame_mode="none",
        ),
        custom_generation,
    )
    assert "@start" in kling4_first_only["prompt"]
    assert "@end" not in kling4_first_only["prompt"]
    assert "均为同一张" not in kling4_first_only["prompt"]
    assert comfy_video_prompt in kling4_first_only["source_prompt"]

    app = create_app(test_settings)
    app.state.debug_runner._kling_client = httpx.AsyncClient(transport=httpx.MockTransport(kling_handler))
    app.state.debug_runner._owns_kling_client = True

    with TestClient(app) as client:
        token = _unlock(client)
        headers = {"Authorization": f"Bearer {token}"}

        # 3. 直接带 <Picture 1> 提交给可灵 4.0 / 3.0 视频时，实际发送的请求体会转换掉 <>
        for model_name in ("kling-4.0", "kling-3.0"):
            submit_resp = client.post(
                "/api/debug/runs",
                headers=headers,
                data={
                    "provider": "kling",
                    "media_type": "video",
                    "params_json": json.dumps({
                        "prompt": comfy_video_prompt,
                        "auto_format_prompt": True,
                        "model": model_name,
                        "resolution": "1080p",
                        "duration": 4,
                        "last_frame_mode": "same",
                    }),
                    "primary_source": "sample:dog",
                },
            )
            assert submit_resp.status_code == 202
            run = _wait_run_done(client, token, submit_resp.json()["run"]["id"])
            assert run["status"] == "ready"

        assert recorded_video_prompts[0][0] == "/image-to-video/kling-4.0"
        assert "<Picture" not in recorded_video_prompts[0][1]
        assert "@start" in recorded_video_prompts[0][1] and "@end" in recorded_video_prompts[0][1]
        assert recorded_video_prompts[1][0] == "/image-to-video/kling-3.0"
        assert "<Picture" not in recorded_video_prompts[1][1]
        assert "首帧参考图" in recorded_video_prompts[1][1]


def test_comfyui_probe_and_image_to_video_custom_params_flow(tmp_path: Path):
    """验证 ComfyUI 节点探测、全参数自定义图片生成、复用产出作为自定义尾帧视频生成及删除清理。"""
    captured_graphs: list[dict] = []
    uploaded_files: list[str] = []
    png_bytes = _make_png_bytes(512, 512)
    mp4_bytes = SAMPLE_MP4.read_bytes()

    async def comfy_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/system_stats":
            return httpx.Response(200, json={"devices": [{"name": "RTX 5090", "type": "cuda", "vram_total": 34359738368, "vram_free": 30000000000}]})
        if path == "/object_info/UNETLoader":
            return httpx.Response(200, json={"UNETLoader": {"input": {"required": {"unet_name": [["custom_unet_v2.safetensors"]], "weight_dtype": [["default", "fp8_e4m3fn"]]}}}})
        if path == "/object_info/CLIPLoader":
            return httpx.Response(200, json={"CLIPLoader": {"input": {"required": {"clip_name": [["custom_clip.safetensors"]]}}}})
        if path == "/object_info/VAELoader":
            return httpx.Response(200, json={"VAELoader": {"input": {"required": {"vae_name": [["custom_vae.safetensors"]]}}}})
        if path == "/object_info/LoraLoaderModelOnly":
            return httpx.Response(200, json={"LoraLoaderModelOnly": {"input": {"required": {"lora_name": [["custom_lora.safetensors"]]}}}})
        if path == "/object_info/KSampler":
            return httpx.Response(200, json={"KSampler": {"input": {"required": {"sampler_name": [["euler", "dpmpp_2m"]], "scheduler": [["simple", "karras"]]}}}})
        if path == "/upload/image":
            uploaded_files.append(f"pet_wallpaper_debug/up-{len(uploaded_files)}.png")
            return httpx.Response(200, json={"name": f"up-{len(uploaded_files) - 1}.png", "subfolder": "pet_wallpaper_debug"})
        if path == "/prompt":
            payload = json.loads(request.content)
            captured_graphs.append(payload["prompt"])
            return httpx.Response(200, json={"prompt_id": payload["prompt_id"]})
        if path.startswith("/history/"):
            pid = path.rsplit("/", 1)[-1]
            last_graph = captured_graphs[-1]
            is_video = last_graph[OUTPUT_NODE]["class_type"] == "SaveVideo"
            out_name = "out.mp4" if is_video else "out.png"
            return httpx.Response(
                200,
                json={pid: {"status": {"completed": True}, "outputs": {OUTPUT_NODE: {"images": [{"type": "output", "filename": out_name}]}}}},
            )
        if path == "/view":
            fname = request.url.params.get("filename", "")
            return httpx.Response(200, content=mp4_bytes if fname.endswith(".mp4") else png_bytes)
        raise AssertionError(f"未预期的 ComfyUI 请求: {request.method} {request.url}")

    app = create_app(_build_test_settings(tmp_path))
    app.state.debug_runner._comfyui_client = httpx.AsyncClient(transport=httpx.MockTransport(comfy_handler))
    app.state.debug_runner._owns_comfyui_client = True

    with TestClient(app) as client:
        token = _unlock(client)
        headers = {"Authorization": f"Bearer {token}"}

        # 1. 探测 ComfyUI 模型
        info = client.get("/api/debug/comfyui/info?base_url=http://comfy.local:8188", headers=headers)
        assert info.status_code == 200
        info_data = info.json()
        assert info_data["online"] is True
        assert info_data["devices"][0]["name"] == "RTX 5090"
        assert "custom_unet_v2.safetensors" in info_data["models"]["unets"]
        assert "custom_lora.safetensors" in info_data["models"]["loras"]

        # 2. 提交 ComfyUI 图片生成（修改模型、尺寸、步数、CFG、采样器、Seed、配饰参考图）
        img_params = {
            "base_url": "http://comfy.local:8188",
            "prompt": "自定义生图测试提示词",
            "auto_prefix_prompt": True,
            "width": 1024,
            "height": 1024,
            "seed": 12345,
            "steps": 12,
            "cfg": 2.5,
            "sampler_name": "dpmpp_2m",
            "scheduler": "karras",
            "denoise": 0.85,
            "unet_name": "custom_unet_v2.safetensors",
            "weight_dtype": "fp8_e4m3fn",
            "clip_name": "custom_clip.safetensors",
            "clip_type": "minimax",
            "clip_device": "cpu",
            "vae_name": "custom_vae.safetensors",
            "flatten_secondary_rgba": True,
        }
        submit_img = client.post(
            "/api/debug/runs",
            headers=headers,
            data={
                "provider": "comfyui",
                "media_type": "image",
                "scene": "desktop",
                "preset_label": "自定义生图",
                "params_json": json.dumps(img_params),
                "primary_source": "sample:cat",
                "secondary_source": "accessory:glasses",
            },
        )
        assert submit_img.status_code == 202
        img_run = _wait_run_done(client, token, submit_img.json()["run"]["id"])
        assert img_run["status"] == "ready"
        assert img_run["scene"] == "desktop"
        assert "_debug_scene" not in img_run["params"]
        assert len(img_run["outputs"]) == 1
        assert img_run["outputs"][0]["width"] == 512

        # 校验提交给 ComfyUI 的图完全反映自定义参数
        img_graph = captured_graphs[0]
        assert img_graph["model"]["inputs"] == {"unet_name": "custom_unet_v2.safetensors", "weight_dtype": "fp8_e4m3fn"}
        assert img_graph["clip"]["inputs"] == {"clip_name": "custom_clip.safetensors", "type": "minimax", "device": "cpu"}
        assert img_graph["vae"]["inputs"] == {"vae_name": "custom_vae.safetensors"}
        assert img_graph["sample"]["inputs"]["steps"] == 12
        assert img_graph["sample"]["inputs"]["cfg"] == 2.5
        assert img_graph["sample"]["inputs"]["sampler_name"] == "dpmpp_2m"
        assert img_graph["sample"]["inputs"]["scheduler"] == "karras"
        assert img_graph["sample"]["inputs"]["denoise"] == 0.85
        assert img_graph["sample"]["inputs"]["seed"] == 12345
        assert img_graph["conditioning"]["inputs"]["width"] == 1024
        assert img_graph["conditioning"]["inputs"]["images.image_2"] == ["accessory_reference", 0]

        # 校验媒体接口令牌保护（支持 query token 供 <img> 加载）
        out_url = img_run["outputs"][0]["url"]
        assert client.get(out_url).status_code == 401
        assert client.get(f"{out_url}?token={token}").status_code == 200

        # 3. 复用刚生成的调试图作为 ComfyUI 视频首帧，使用不同尾帧且禁用 LoRA
        output_ref = img_run["outputs"][0]["source_ref"]
        vid_params = {
            "base_url": "http://comfy2.local:8189",
            "prompt": "原地轻轻眨眼摇尾巴",
            "wrap_timeline": False,
            "use_same_last_frame": False,
            "sample_width": 1024,
            "sample_height": 576,
            "output_width": 1280,
            "output_height": 720,
            "fps": 24,
            "duration_seconds": 3.0,
            "model_frames": 73,
            "seed": 777,
            "sampler_name": "euler",
            "sigmas": "1.0, 0.5, 0.0",
            "upscale_method": "lanczos",
            "crop": "disabled",
            "resample_strategy": "uniform",
            "unet_name": "custom_video_unet.safetensors",
            "lora_name": "",
            "lora_strength": 0.5,
            "clip_name": "custom_clip.safetensors",
            "vae_name": "custom_vid_vae.safetensors",
        }
        submit_vid = client.post(
            "/api/debug/runs",
            headers=headers,
            data={
                "provider": "comfyui",
                "media_type": "video",
                "params_json": json.dumps(vid_params),
                "primary_source": output_ref,
                "secondary_source": "sample:dog",
            },
        )
        assert submit_vid.status_code == 202
        vid_run = _wait_run_done(client, token, submit_vid.json()["run"]["id"])
        assert vid_run["status"] == "ready"
        assert vid_run["outputs"][0]["kind"] == "video"
        assert vid_run["outputs"][0]["fps"] > 0

        vid_graph = captured_graphs[1]
        assert "lora" not in vid_graph
        assert vid_graph["guider"]["inputs"]["model"] == ["model", 0]
        assert vid_graph["conditioning"]["inputs"]["prompt"] == "原地轻轻眨眼摇尾巴"
        assert vid_graph["conditioning"]["inputs"]["length"] == 73
        assert vid_graph["conditioning"]["inputs"]["first_frame"] == ["scale_reference", 0]
        assert vid_graph["conditioning"]["inputs"]["last_frame"] == ["scale_last_reference", 0]
        assert vid_graph["scale_frames"]["inputs"]["width"] == 1280
        assert vid_graph["scale_frames"]["inputs"]["upscale_method"] == "lanczos"
        assert vid_graph["sigmas"]["inputs"]["sigmas"] == "1.0, 0.5, 0.0"

        # 4. 删除历史记录会清理磁盘目录
        run_dir = tmp_path / "data" / "debug_runs" / img_run["id"]
        assert run_dir.is_dir()
        del_resp = client.delete(f"/api/debug/runs/{img_run['id']}", headers=headers)
        assert del_resp.status_code == 200
        assert not run_dir.exists()


def test_comfyui_custom_workflow_replaces_placeholders(tmp_path: Path):
    """验证自定义工作流替换参考图占位符，并从自定义输出节点读取成品。"""
    captured: list[dict] = []
    png_bytes = _make_png_bytes(320, 320)

    async def comfy_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/upload/image":
            return httpx.Response(200, json={"name": "uploaded_custom.png", "subfolder": "pet_wallpaper_debug"})
        if request.url.path == "/prompt":
            payload = json.loads(request.content)
            captured.append(payload["prompt"])
            return httpx.Response(200, json={"prompt_id": payload["prompt_id"]})
        if request.url.path.startswith("/history/"):
            pid = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json={pid: {"status": {"completed": True}, "outputs": {
                    OUTPUT_NODE: {"videos": [{"type": "output", "filename": "other.mp4"}]},
                    "custom_save": {"images": [{"type": "output", "filename": "c.png"}]},
                }}},
            )
        if request.url.path == "/view":
            assert request.url.params["filename"] == "c.png"
            return httpx.Response(200, content=png_bytes)
        raise AssertionError(request.url)

    app = create_app(_build_test_settings(tmp_path))
    app.state.debug_runner._comfyui_client = httpx.AsyncClient(transport=httpx.MockTransport(comfy_handler))
    app.state.debug_runner._owns_comfyui_client = True

    with TestClient(app) as client:
        token = _unlock(client)
        headers = {"Authorization": f"Bearer {token}"}
        params = {
            "prompt": "占位",
            "custom_workflow": {
                "load": {"class_type": "LoadImage", "inputs": {"image": "{{PRIMARY_IMAGE}}"}},
                OUTPUT_NODE: {"class_type": "SaveVideo", "inputs": {}},
                "custom_save": {"class_type": "SaveImage", "inputs": {"images": ["load", 0]}},
            },
        }
        resp = client.post(
            "/api/debug/runs",
            headers=headers,
            data={"provider": "comfyui", "media_type": "image", "params_json": json.dumps(params), "primary_source": "sample:cat"},
        )
        assert resp.status_code == 202
        run = _wait_run_done(client, token, resp.json()["run"]["id"])
        assert run["status"] == "ready"
        assert captured[0]["load"]["inputs"]["image"] == "pet_wallpaper_debug/uploaded_custom.png"


@pytest.mark.parametrize("provider", ["comfyui", "kling"])
def test_debug_restart_keeps_remote_task_and_rejects_unconfirmed_cancel(tmp_path: Path, provider: str):
    """校验两个供应商在取消未确认时仍轮询，重启后继续查询原 ID，成品可取回且未重新发单。"""
    settings = _build_test_settings(tmp_path)
    requests: list[tuple[str, str]] = []
    ready = False
    task_id = "remote-debug-task"

    async def handle(request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        requests.append((method, path))
        if path == "/upload/image":
            return httpx.Response(200, json={"name": "reference.jpg"})
        if path == "/prompt":
            return httpx.Response(200, json={"prompt_id": task_id})
        if path == "/history/" + task_id:
            if not ready:
                return httpx.Response(200, json={})
            return httpx.Response(200, json={task_id: {
                "status": {"completed": True, "status_str": "success"},
                "outputs": {OUTPUT_NODE: {"images": [{"type": "output", "filename": "out.png"}]}},
            }})
        if path == "/queue":
            if method == "GET":
                return httpx.Response(200, json={"queue_running": [], "queue_pending": [[0, task_id]]})
            return httpx.Response(503)
        if path == "/image-generation/kling-4.0":
            return httpx.Response(200, json={"code": 0, "data": {"id": task_id}})
        if path == "/tasks":
            assert request.url.params["task_ids"] == task_id
            task = {"id": task_id, "status": "processing"}
            if ready:
                task.update(status="succeeded", outputs=[{"type": "image", "url": "https://cdn.kling.test/out.png"}])
            return httpx.Response(200, json={"code": 0, "data": [task]})
        if path in {"/view", "/out.png"}:
            return httpx.Response(200, content=_make_png_bytes(320, 320))
        raise AssertionError((method, path))

    def make_app():
        app = create_app(settings)
        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        if provider == "kling":
            app.state.debug_runner._kling_client = client
        else:
            app.state.debug_runner._comfyui_client = client
        return app

    with TestClient(make_app()) as client:
        headers = {"Authorization": f"Bearer {_unlock(client)}"}
        submitted = client.post("/api/debug/runs", headers=headers, data={
            "provider": provider, "media_type": "image", "primary_source": "sample:cat",
            "params_json": json.dumps({"prompt": "展现正面姿态", "model_name": "kling-4.0"}),
        })
        assert submitted.status_code == 202
        run_id = submitted.json()["run"]["id"]
        run_url = f"/api/debug/runs/{run_id}"
        for _ in range(100):
            if client.get(run_url, headers=headers).json()["run"]["remote_task_id"] == task_id:
                break
            time.sleep(0.02)
        else:
            pytest.fail("模拟任务未取得远端 ID")
        assert client.post(f"{run_url}/cancel", headers=headers).status_code == 409
        if provider == "kling":
            assert client.delete(run_url, headers=headers).status_code == 409
        assert client.get(run_url, headers=headers).json()["run"]["status"] == "running"

    ready = True
    requests.clear()
    restarted_app = make_app()
    if provider == "kling":
        db = restarted_app.state.db
        db.create_debug_run(
            run_id="unknown", session_id="default", provider="kling", media_type="image",
            preset_label="", endpoint=settings.kling_base_url, params={}, input_files={},
        )
        db.update_debug_run("unknown", status="running", stage="submitting")
    with TestClient(restarted_app) as client:
        token = _unlock(client)
        resumed = _wait_run_done(client, token, run_id)
        assert resumed["remote_task_id"] == task_id
        assert resumed["status"] == "ready" and len(resumed["outputs"]) == 1
        if provider == "kling":
            unknown = _wait_run_done(client, token, "unknown")
            assert unknown["status"] == "failed" and "核对可灵控制台" in unknown["error_message"]
    assert requests and all(method == "GET" for method, _ in requests)


def test_debug_rejects_missing_references_and_overlong_final_prompt_before_enqueue(tmp_path: Path):
    """确认去掉配饰后两个分支都在入队前拒绝悬空引用，可灵按最终发送文本校验长度。"""
    app = create_app(_build_test_settings(tmp_path))
    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {_unlock(client)}"}
        for provider, model, ref in (
            ("comfyui", "", "<Picture 2>"),
            ("kling", "kling-v3-omni", "<<<image_2>>>"),
            ("kling", "kling-4.0", "@image_2"),
        ):
            response = client.post("/api/debug/runs", headers=headers, data={
                "provider": provider, "media_type": "image", "primary_source": "sample:cat",
                "params_json": json.dumps({"prompt": f"戴上{ref}中的配饰", "model_name": model}),
            })
            assert response.status_code == 422 and "第二张参考图" in response.json()["detail"]

        for auto_format in (False, True):
            response = client.post("/api/debug/runs", headers=headers, data={
                "provider": "kling", "media_type": "video", "primary_source": "sample:cat",
                "params_json": json.dumps({
                    "prompt": "猫" * (3072 if auto_format else 3073),
                    "model": "kling-3.0", "auto_format_prompt": auto_format,
                }),
            })
            assert response.status_code == 422 and "3072" in response.json()["detail"]
        for params, expected_message in (
            ({"prompt": "回到 @end 的姿态", "auto_format_prompt": False}, "尾帧参考图"),
            ({"prompt": "猫" * 11_000}, "提示词过长"),
        ):
            response = client.post("/api/debug/runs", headers=headers, data={
                "provider": "kling", "media_type": "video", "primary_source": "sample:cat",
                "params_json": json.dumps({"model": "kling-4.0", "last_frame_mode": "none", **params}),
            })
            assert response.status_code == 422 and expected_message in response.json()["detail"]
        override_response = client.post("/api/debug/runs", headers=headers, data={
            "provider": "kling", "media_type": "image", "primary_source": "sample:cat",
            "params_json": json.dumps({"prompt": "宠物照片", "extra_payload": {"prompt": "猫" * 2501}}),
        })
        assert override_response.status_code == 422 and "2500" in override_response.json()["detail"]
        assert client.get("/api/debug/runs", headers=headers).json() == {"runs": []}


def test_kling_image_multi_output_and_video_modes(tmp_path: Path):
    """验证可灵图片生成多图下载与脱敏请求，以及可灵 4.0/3.0 首尾帧与单首帧视频调试。"""
    recorded_requests: list[tuple[str, dict]] = []
    png_bytes = _make_png_bytes(400, 400)
    mp4_bytes = SAMPLE_MP4.read_bytes()

    async def kling_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "cdn.kling.test":
            return httpx.Response(200, content=mp4_bytes if request.url.path.endswith(".mp4") else png_bytes)
        assert request.headers["Authorization"] == "Bearer test-secret-kling-key"
        if request.method == "POST" and request.url.path == "/v1/images/omni-image":
            body = json.loads(request.content)
            recorded_requests.append((request.url.path, body))
            return httpx.Response(200, json={"code": 0, "data": {"task_id": "kling-img-1"}})
        if request.method == "GET" and request.url.path == "/v1/images/omni-image/kling-img-1":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "task_status": "succeed",
                        "task_result": {
                            "images": [
                                {"url": "https://cdn.kling.test/out-0.png"},
                                {"url": "https://cdn.kling.test/out-1.png"},
                            ]
                        },
                    },
                },
            )
        if request.method == "POST" and request.url.path.startswith("/image-to-video/"):
            body = json.loads(request.content)
            recorded_requests.append((request.url.path, body))
            return httpx.Response(200, json={"code": 0, "data": {"id": f"kling-vid-{len(recorded_requests)}"}})
        if request.method == "GET" and request.url.path == "/tasks":
            tid = request.url.params["task_ids"]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": [{"id": tid, "status": "succeeded", "outputs": [{"type": "video", "url": "https://cdn.kling.test/v.mp4"}]}],
                },
            )
        raise AssertionError(f"未预期的可灵请求: {request.method} {request.url}")

    app = create_app(_build_test_settings(tmp_path))
    app.state.debug_runner._kling_client = httpx.AsyncClient(transport=httpx.MockTransport(kling_handler))
    app.state.debug_runner._owns_kling_client = True

    with TestClient(app) as client:
        token = _unlock(client)
        headers = {"Authorization": f"Bearer {token}"}

        # 1. 可灵图片调试（n=2 + extra_payload + 自定义模型与比例）
        img_resp = client.post(
            "/api/debug/runs",
            headers=headers,
            data={
                "provider": "kling",
                "media_type": "image",
                "params_json": json.dumps({
                    "prompt": "宠物居中微笑",
                    "auto_format_prompt": True,
                    "model_name": "kling-image-o1",
                    "resolution": "4k",
                    "aspect_ratio": "1:1",
                    "n": 2,
                    "result_type": "single",
                    "extra_payload": {"custom_flag": True},
                }),
                "primary_source": "sample:dog",
            },
        )
        assert img_resp.status_code == 202
        img_run = _wait_run_done(client, token, img_resp.json()["run"]["id"])
        assert img_run["status"] == "ready"
        assert len(img_run["outputs"]) == 2
        assert recorded_requests[0][1]["model_name"] == "kling-image-o1"
        assert recorded_requests[0][1]["resolution"] == "4k"
        assert recorded_requests[0][1]["n"] == 2
        assert recorded_requests[0][1]["custom_flag"] is True
        # 验证存储的 request_payload 已对 base64 脱敏
        stored_img_item = img_run["request_payload"]["body"]["image_list"][0]["image"]
        assert stored_img_item.startswith("<base64 ")

        # 2. 可灵 4.0 视频调试（首尾同图 + extra_settings）
        vid4_resp = client.post(
            "/api/debug/runs",
            headers=headers,
            data={
                "provider": "kling",
                "media_type": "video",
                "params_json": json.dumps({
                    "prompt": "歪头卖萌",
                    "auto_format_prompt": True,
                    "model": "kling-4.0",
                    "resolution": "720p",
                    "duration": 6,
                    "last_frame_mode": "same",
                    "extra_settings": {"cfg_scale": 0.6},
                }),
                "primary_source": img_run["outputs"][0]["source_ref"],
            },
        )
        assert vid4_resp.status_code == 202
        vid4_run = _wait_run_done(client, token, vid4_resp.json()["run"]["id"])
        assert vid4_run["status"] == "ready"
        path4, body4 = recorded_requests[1]
        assert path4 == "/image-to-video/kling-4.0"
        assert "@start为首帧，@end为尾帧" in body4["contents"][0]["text"]
        assert body4["contents"][1]["id"] == "start"
        assert body4["contents"][2]["id"] == "end"
        assert body4["settings"] == {"duration": 6, "resolution": "720p", "cfg_scale": 0.6}

        # 3. 可灵 3.0 单首帧模式（last_frame_mode="none" + multi_shot=True）
        vid3_resp = client.post(
            "/api/debug/runs",
            headers=headers,
            data={
                "provider": "kling",
                "media_type": "video",
                "params_json": json.dumps({
                    "prompt": "向前迈步",
                    "auto_format_prompt": False,
                    "model": "kling-3.0",
                    "resolution": "1080p",
                    "duration": 5,
                    "last_frame_mode": "none",
                    "multi_shot": True,
                }),
                "primary_source": "sample:cat",
            },
        )
        assert vid3_resp.status_code == 202
        vid3_run = _wait_run_done(client, token, vid3_resp.json()["run"]["id"])
        assert vid3_run["status"] == "ready"
        path3, body3 = recorded_requests[2]
        assert path3 == "/image-to-video/kling-3.0"
        assert body3["contents"][0]["text"] == "向前迈步"
        assert len(body3["contents"]) == 2  # 仅 prompt + first_frame
        assert body3["settings"] == {"duration": 5, "resolution": "1080p", "multi_shot": True}


def test_kling_image_4_0_single_and_series_debug(tmp_path: Path):
    """验证调试台选择 kling-4.0 生图时调用 /image-generation/kling-4.0 与 /tasks，并支持 single/series 与配饰参考。"""
    recorded_requests: list[tuple[str, dict]] = []
    png_bytes = _make_png_bytes(400, 400)

    async def kling_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "cdn.kling.test":
            return httpx.Response(200, content=png_bytes)
        assert request.headers["Authorization"] == "Bearer test-secret-kling-key"
        if request.method == "POST" and request.url.path == "/image-generation/kling-4.0":
            body = json.loads(request.content)
            recorded_requests.append((request.url.path, body))
            return httpx.Response(200, json={"code": 0, "data": {"id": f"kling-img4-{len(recorded_requests)}"}})
        if request.method == "GET" and request.url.path == "/tasks":
            tid = request.url.params["task_ids"]
            outputs = [{"type": "image", "url": "https://cdn.kling.test/v4-0.png"}]
            if tid == "kling-img4-2":
                outputs.append({"type": "image", "url": "https://cdn.kling.test/v4-1.png"})
            return httpx.Response(
                200,
                json={"code": 0, "data": [{"id": tid, "status": "succeeded", "outputs": outputs}]},
            )
        raise AssertionError(f"未预期的可灵请求: {request.method} {request.url}")

    app = create_app(_build_test_settings(tmp_path))
    app.state.debug_runner._kling_client = httpx.AsyncClient(transport=httpx.MockTransport(kling_handler))
    app.state.debug_runner._owns_kling_client = True

    with TestClient(app) as client:
        token = _unlock(client)
        headers = {"Authorization": f"Bearer {token}"}

        # 1. single 模式 + 配饰参考图 + 自动将 <<<image_1>>> 转为 @image_1
        single_resp = client.post(
            "/api/debug/runs",
            headers=headers,
            data={
                "provider": "kling",
                "media_type": "image",
                "params_json": json.dumps({
                    "prompt": "让 <<<image_1>>> 佩戴 <<<image_2>>> 居中坐好",
                    "auto_format_prompt": True,
                    "model_name": "kling-4.0",
                    "resolution": "4k",
                    "aspect_ratio": "16:9",
                    "n": 1,
                    "result_type": "single",
                }),
                "primary_source": "sample:cat",
                "secondary_source": "accessory:bow-tie",
            },
        )
        assert single_resp.status_code == 202
        single_run = _wait_run_done(client, token, single_resp.json()["run"]["id"])
        assert single_run["status"] == "ready"
        assert len(single_run["outputs"]) == 1
        path1, body1 = recorded_requests[0]
        assert path1 == "/image-generation/kling-4.0"
        assert body1["contents"][0] == {"type": "prompt", "text": "让 @image_1 佩戴 @image_2 居中坐好"}
        assert body1["contents"][1]["type"] == "refer_image"
        assert body1["contents"][1]["id"] == "image_1"
        assert body1["contents"][2]["type"] == "refer_image"
        assert body1["contents"][2]["id"] == "image_2"
        assert body1["settings"] == {"result_type": "single", "resolution": "4k", "aspect_ratio": "16:9", "n": 1}
        assert single_run["request_payload"]["body"]["contents"][1]["url"].startswith("<base64 ")

        # 2. series 模式（使用 series_amount，支持 extra_payload.settings 合并）
        series_resp = client.post(
            "/api/debug/runs",
            headers=headers,
            data={
                "provider": "kling",
                "media_type": "image",
                "params_json": json.dumps({
                    "prompt": "生成一组宠物表情",
                    "auto_format_prompt": True,
                    "model_name": "kling-4.0",
                    "resolution": "8k",
                    "aspect_ratio": "1:1",
                    "n": 4,
                    "result_type": "series",
                    "extra_payload": {"settings": {"aspect_ratio": "4:3"}},
                }),
                "primary_source": "sample:dog",
            },
        )
        assert series_resp.status_code == 202
        series_run = _wait_run_done(client, token, series_resp.json()["run"]["id"])
        assert series_run["status"] == "ready"
        assert len(series_run["outputs"]) == 2
        path2, body2 = recorded_requests[1]
        assert path2 == "/image-generation/kling-4.0"
        assert body2["contents"][0]["text"].startswith("@image_1 为宠物参考图。")
        assert body2["settings"] == {
            "result_type": "series",
            "resolution": "8k",
            "aspect_ratio": "4:3",
            "series_amount": 4,
        }


@pytest.mark.parametrize("species", ["cat", "dog", "bird"])
@pytest.mark.parametrize("preset", ["desktop-idle-video", "desktop-music", "desktop-click", "desktop-drag"])
def test_desktop_video_presets_use_384_and_reuse_comfyui_prompt_for_kling(species: str, preset: str):
    """验证桌宠全部动作预设统一使用 384x384 分辨率、拖动预设为 3 秒，且可灵直接复用 ComfyUI 提示词并完成格式转换。"""
    expected_duration = 3 if preset == "desktop-drag" else 4
    comfy = build_preset_prompt(
        PresetPromptRequest(provider="comfyui", media_type="video", preset=preset, species=species),
        {},
    )
    assert comfy["recommended_params"] == {
        "sample_width": 384, "sample_height": 384, "output_width": 384, "output_height": 384,
        "duration_seconds": float(expected_duration),
    }
    assert "<Picture 1>" in comfy["prompt"]
    assert "<Picture 2>" in comfy["prompt"]
    if preset in {"desktop-music", "desktop-click"}:
        assert "【动作过程：总时长 4 秒】" in comfy["prompt"]
    if preset == "desktop-drag":
        assert "【动作过程：总时长 3 秒，全程正面连续循环】" in comfy["prompt"]
        assert "始终正面朝向镜头" in comfy["prompt"]
    if species == "cat" and preset == "desktop-click":
        assert "逗猫棒" not in comfy["prompt"]

    modes = ("same",) if preset == "desktop-drag" else ("same", "custom", "none")
    for model in ("kling-3.0", "kling-4.0"):
        for mode in modes:
            kling = build_preset_prompt(
                PresetPromptRequest(
                    provider="kling", media_type="video", preset=preset, species=species,
                    model_name=model, last_frame_mode=mode,
                ),
                {},
            )
            assert kling["recommended_params"] == {"duration": expected_duration}
            assert kling["source_prompt"] == comfy["source_prompt"]
            rendered = kling["prompt"]
            assert "<Picture" not in rendered and "Picture 1" not in rendered and "Picture 2" not in rendered
            if model == "kling-4.0":
                assert "@start" in rendered
                assert ("@end" in rendered) is (mode != "none")
            else:
                assert "@start" not in rendered and "@end" not in rendered
                if mode == "none":
                    assert "尾帧参考图" not in rendered
            # 提交阶段经 KlingVideoParams.final_prompt 再次校验长度与尾帧格式
            final_text = KlingVideoParams(
                prompt=kling["source_prompt"], model=model, last_frame_mode=mode, auto_format_prompt=True,
            ).final_prompt()
            assert final_text == rendered


@pytest.mark.parametrize("species", ["cat", "dog", "bird"])
@pytest.mark.parametrize("preset", ["desktop-idle", "desktop-drag-pose"])
def test_desktop_image_presets_enforce_identity_fidelity_and_chroma_key(species: str, preset: str):
    """验证桌宠待机图与拖动姿势图均具备参考壁纸级高保真约束、色幕规范与各模型参考图占位符。"""
    expected_chroma = "#0000FF" if species == "bird" else "#00FF00"
    for provider, model, expected_ref in (
        ("comfyui", None, "<Picture 1>"),
        ("kling", "kling-v3-omni", "<<<image_1>>>"),
        ("kling", "kling-4.0", "@image_1"),
    ):
        res = build_preset_prompt(
            PresetPromptRequest(provider=provider, media_type="image", preset=preset, species=species, model_name=model),
            {},
        )
        prompt = res["prompt"]
        assert prompt.startswith(f"{expected_ref} 为宠物参考图。")
        assert "主体严格还原" in prompt
        assert "视觉风格、图像媒介、表面质感" in prompt
        assert expected_chroma in prompt
        assert "去除" in prompt and "项圈" in prompt and "胸背带" in prompt
        if preset == "desktop-idle":
            assert "绝不沿用原图的局部裁切" in prompt
        else:
            assert "严格正面平视" in prompt
            if species == "bird":
                assert "正面悬停" in prompt and "不侧身不斜飞" in prompt
            else:
                assert "身体悬空" in prompt and "正面朝向镜头" in prompt and "不侧身不歪头" in prompt
        if provider == "comfyui":
            assert res["recommended_params"] == {"width": 1024, "height": 1024}
        else:
            assert res["recommended_params"] == {"aspect_ratio": "1:1"}
            assert "<Picture 1>" not in prompt
            validate_debug_prompt(
                KlingImageParams(prompt=prompt, model_name=model, aspect_ratio="1:1"),
                has_secondary=False,
                run_id="desktop-img-check",
            )


def test_generation_options_diff_storage_reset_and_accessory_sync(tmp_path: Path):
    """验证提示词和参数独立保存与恢复默认，且待机图查询支持配饰同步。"""
    settings = _build_test_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {_unlock(client)}"}
        route = "/api/debug/generation-options"
        target = {"provider": "comfyui", "media_type": "image", "preset": "idle", "species": "multi"}

        initial = client.post(route, headers=headers, json=target).json()
        assert initial["custom_prompt"] is False
        assert initial["custom_params"] is False

        # 直接保存默认值时不锁定覆盖，后续仍可采用更新后的默认。
        unchanged_prompt = client.put(route, headers=headers, json={**target, "prompt": initial["prompt"]}).json()
        unchanged_params = client.put(route, headers=headers, json={**target, "params": initial["params"]}).json()
        assert unchanged_prompt["custom_prompt"] is False
        assert unchanged_params["custom_params"] is False

        # 带配饰查询多宠待机图时，返回对应配饰提示词和标签。
        with_acc = client.post(route, headers=headers, json={**target, "accessory": "bow-tie"}).json()
        assert with_acc["label"].endswith("蝴蝶结")
        assert "<Picture 2>" in with_acc["prompt"] and "蝴蝶结" in with_acc["prompt"]

        # 分别保存自定义提示词和自定义参数后，仅修改项计入自定义状态，并可独立重置。
        saved_p = client.put(route, headers=headers, json={**target, "prompt": "<Picture 1> 自定义多宠待机提示词"}).json()
        assert saved_p["custom_prompt"] is True and saved_p["custom_params"] is False
        saved_both = client.put(route, headers=headers, json={**target, "params": {"steps": 12}}).json()
        assert saved_both["custom_prompt"] is True and saved_both["custom_params"] is True
        assert saved_both["params"]["steps"] == 12
        catalog = json.loads((settings.data_dir / "prompts.json").read_text(encoding="utf-8"))
        assert "defaults" not in catalog
        entry = catalog["active"]["idle.multi"]["plain"]
        assert entry["prompt"] == load_prompt_templates()["idle.multi"]["plain"]
        assert entry["comfyui"] == {
            "prompt": "<Picture 1> 自定义多宠待机提示词",
            "background": "blue",
        }
        assert app.state.db.get_generation_presets("comfyui", "multi")["idle"] == {"steps": 12}

        reset_p = client.post(f"{route}/reset", headers=headers, json={**target, "kind": "prompt", "accessory": "glasses"}).json()
        assert reset_p["custom_prompt"] is False and reset_p["custom_params"] is True
        assert reset_p["params"]["steps"] == 12
        assert "墨镜" in reset_p["prompt"]

        reset_all = client.post(f"{route}/reset", headers=headers, json={**target, "kind": "params"}).json()
        assert reset_all["custom_prompt"] is False and reset_all["custom_params"] is False
        assert reset_all["params"]["steps"] == initial["params"]["steps"]
        assert "idle" not in app.state.db.get_generation_presets("comfyui", "multi")


def test_named_prompt_sync_and_format_conversion_across_providers(tmp_path: Path):
    """验证在 ComfyUI 或可灵任意分支新建/更新命名提示词时，另一分支自动同步并完成格式转换。"""
    settings = _build_test_settings(tmp_path)
    app = create_app(settings)
    config = settings.data_dir / "prompts.json"
    shared = load_prompt_templates()
    shared["portrait"]["cat"] = "旧文件已编辑的共用文本。" + shared["portrait"]["cat"]
    config.write_text(json.dumps({
        "defaults": shared,
        "active": {"kling.cat.portrait": {"prompt": "<<<image_1>>> 旧文件中的可灵版本。"}},
        "named": {"comfyui.dog.portrait": {"旧文件命名": "<Picture 1> 旧文件中的命名提示词。"}},
    }), encoding="utf-8")
    with sqlite3.connect(settings.data_dir / "demo.sqlite3") as legacy:
        legacy.execute(
            "INSERT INTO named_generation_options VALUES ('comfyui', 'dog', 'portrait', 'prompt', ?, ?)",
            ("旧存量", json.dumps("<Picture 1> 狗狗旧存量。")),
        )
        legacy.execute(
            "INSERT INTO generation_presets VALUES ('comfyui', 'dog', 'portrait', ?)",
            (json.dumps({"prompt": "<Picture 1> 旧生效正面照。", "steps": 12}),),
        )
    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {_unlock(client)}"}
        route = "/api/debug/generation-options"
        comfy_idle = {"provider": "comfyui", "media_type": "image", "preset": "idle", "species": "cat"}
        kling_idle = {**comfy_idle, "provider": "kling"}
        comfy_video = {"provider": "comfyui", "media_type": "video", "preset": "idle-video", "species": "cat"}
        kling_video = {**comfy_video, "provider": "kling"}

        # 1. ComfyUI 新建图片命名提示词 -> 可灵自动同步并按默认 kling-v3-omni 转为 <<<image_1>>>/<<<image_2>>>
        res = client.put(
            route,
            headers=headers,
            json={**comfy_idle, "name": "侧卧", "prompt": "<Picture 1> 猫咪侧卧，<Picture 2> 佩戴蝴蝶结。"},
        )
        assert res.status_code == 200
        assert res.json()["named"]["prompt"]["侧卧"] == "<Picture 1> 猫咪侧卧，<Picture 2> 佩戴蝴蝶结。"

        kling_opts = client.post(route, headers=headers, json=kling_idle).json()
        assert kling_opts["named"]["prompt"]["侧卧"] == "<<<image_1>>> 猫咪侧卧，<<<image_2>>> 佩戴蝴蝶结。"
        assert kling_opts["named"]["params"] == {}

        # 切换可灵默认生图模型为 kling-4.0 后，查询返回自动适配 @image_1/@image_2
        assert client.put(
            route, headers=headers, json={**kling_idle, "params": {"model_name": "kling-4.0"}},
        ).status_code == 200
        kling_v4_img = client.post(route, headers=headers, json=kling_idle).json()
        assert kling_v4_img["named"]["prompt"]["侧卧"] == "@image_1 猫咪侧卧，@image_2 佩戴蝴蝶结。"

        # 2. 可灵新建图片命名提示词（<<<image_1>>> 与 @image_1）-> ComfyUI 自动同步并转为 <Picture 1>/<Picture 2>
        assert client.put(
            route,
            headers=headers,
            json={**kling_idle, "name": "可灵俯卧", "prompt": "<<<image_1>>> 俯卧特写，<<<image_2>>> 墨镜。"},
        ).status_code == 200
        assert client.put(
            route,
            headers=headers,
            json={**kling_idle, "name": "可灵仰躺", "prompt": "@image_1 仰躺卖萌，@image_2 圣诞帽。"},
        ).status_code == 200
        comfy_opts = client.post(route, headers=headers, json=comfy_idle).json()
        assert comfy_opts["named"]["prompt"]["可灵俯卧"] == "<Picture 1> 俯卧特写，<Picture 2> 墨镜。"
        assert comfy_opts["named"]["prompt"]["可灵仰躺"] == "<Picture 1> 仰躺卖萌，<Picture 2> 圣诞帽。"

        # 命名参数仍按分支独立，不跨供应商串味
        assert client.put(
            route, headers=headers, json={**comfy_idle, "name": "高步数", "params": {"steps": 10}},
        ).status_code == 200
        assert "高步数" in client.post(route, headers=headers, json=comfy_idle).json()["named"]["params"]
        assert client.post(route, headers=headers, json=kling_idle).json()["named"]["params"] == {}

        # 3. ComfyUI 新建视频命名提示词 -> 可灵自动同步为 首帧参考图/尾帧参考图（默认 kling-3.0）与 @start/@end（kling-4.0）
        video_prompt = "以 <Picture 1> 为首帧，回到 <Picture 1>（首帧 <Picture 1> 与尾帧 <Picture 2>）。"
        assert client.put(
            route, headers=headers, json={**comfy_video, "name": "慢眨眼", "prompt": video_prompt},
        ).status_code == 200
        kling_v3 = client.post(route, headers=headers, json=kling_video).json()
        assert kling_v3["named"]["prompt"]["慢眨眼"] == "以 首帧参考图 为首帧，回到 首帧参考图（首帧与尾帧）。"

        assert client.put(
            route, headers=headers, json={**kling_video, "params": {"model": "kling-4.0"}},
        ).status_code == 200
        kling_v4 = client.post(route, headers=headers, json=kling_video).json()
        assert kling_v4["named"]["prompt"]["慢眨眼"] == "以 @start 为首帧，回到 @start（首帧 @start 与尾帧 @end）。"

        # 4. 可灵新建视频命名提示词（@start/@end 与 首帧参考图/尾帧参考图）-> ComfyUI 自动转为 <Picture 1>/<Picture 2>
        assert client.put(
            route,
            headers=headers,
            json={**kling_video, "name": "可灵摇尾", "prompt": "从 @start 起动，最终衔接 @end。"},
        ).status_code == 200
        assert client.put(
            route,
            headers=headers,
            json={**kling_video, "name": "可灵3动作", "prompt": "从 首帧参考图 起动，最终回到 尾帧参考图。"},
        ).status_code == 200
        comfy_vid_opts = client.post(route, headers=headers, json=comfy_video).json()
        assert comfy_vid_opts["named"]["prompt"]["可灵摇尾"] == "从 <Picture 1> 起动，最终衔接 <Picture 2>。"
        assert comfy_vid_opts["named"]["prompt"]["可灵3动作"] == "从 <Picture 1> 起动，最终回到 <Picture 2>。"

        # kling-3.0 格式文本经 /api/debug/prompt-format 切回 kling-4.0 时自动转回 @start/@end
        reformatted = client.post(
            "/api/debug/prompt-format",
            headers=headers,
            json={
                "prompt": "从 首帧参考图 起动，最终回到 尾帧参考图。",
                "media_type": "video",
                "model_name": "kling-4.0",
                "last_frame_mode": "same",
            },
        ).json()
        assert reformatted["prompt"] == "从 @start 起动，最终回到 @end。"

        # 5. 历史单边存量数据兼容 + 同名在另一分支更新时双边同步
        dog_kling = {"provider": "kling", "media_type": "image", "preset": "portrait", "species": "dog"}
        dog_comfy = {**dog_kling, "provider": "comfyui"}
        assert client.post(route, headers=headers, json=dog_kling).json()["named"]["prompt"]["旧存量"] == "<<<image_1>>> 狗狗旧存量。"
        migrated = client.post(route, headers=headers, json=dog_comfy).json()
        assert migrated["source_prompt"] == "<Picture 1> 旧生效正面照。"
        assert migrated["params"]["steps"] == 12
        assert app.state.db.get_generation_presets("comfyui", "dog")["portrait"] == {"steps": 12}
        catalog = json.loads(config.read_text(encoding="utf-8"))
        assert "defaults" not in catalog
        cat = catalog["active"]["portrait"]["cat"]
        assert cat["prompt"] == shared["portrait"]["cat"]
        assert cat["kling"]["prompt"] == "<<<image_1>>> 旧文件中的可灵版本。"
        assert migrated["named"]["prompt"]["旧文件命名"] == "<Picture 1> 旧文件中的命名提示词。"

        assert client.put(
            route, headers=headers, json={**dog_kling, "name": "旧存量", "prompt": "@image_1 狗狗新版。"},
        ).status_code == 200
        assert client.post(route, headers=headers, json=dog_comfy).json()["named"]["prompt"]["旧存量"] == "<Picture 1> 狗狗新版。"
        assert client.post(f"{route}/reset", headers=headers, json={**dog_comfy, "kind": "prompt"}).status_code == 200

    with TestClient(create_app(settings)) as client:
        headers = {"Authorization": f"Bearer {_unlock(client)}"}
        reopened = client.post(route, headers=headers, json=dog_comfy).json()
        assert reopened["custom_prompt"] is False
        assert reopened["params"]["steps"] == 12
        assert reopened["named"]["prompt"]["旧存量"] == "<Picture 1> 狗狗新版。"
        with sqlite3.connect(settings.data_dir / "demo.sqlite3") as db:
            assert db.execute("SELECT count(*) FROM named_generation_options WHERE kind = 'prompt'").fetchone() == (0,)


def test_cat_wallpaper_idle_video_defaults_to_3_seconds(tmp_path):
    """猫咪壁纸待机动画默认时长为 3 秒，狗狗待机与其他交互动作保持 4 秒。"""
    settings = _build_test_settings(tmp_path)
    defaults = default_generation_settings("comfyui")

    comfy_cat_idle = build_preset_prompt(
        PresetPromptRequest(provider="comfyui", media_type="video", preset="idle-video", species="cat"),
        defaults,
    )
    kling_cat_idle = build_preset_prompt(
        PresetPromptRequest(provider="kling", media_type="video", preset="idle-video", species="cat"),
        defaults,
    )
    comfy_dog_idle = build_preset_prompt(
        PresetPromptRequest(provider="comfyui", media_type="video", preset="idle-video", species="dog"),
        defaults,
    )
    comfy_cat_left = build_preset_prompt(
        PresetPromptRequest(provider="comfyui", media_type="video", preset="left", species="cat"),
        defaults,
    )
    assert comfy_cat_idle["recommended_params"]["duration_seconds"] == 3.0
    assert kling_cat_idle["recommended_params"] == {"duration": 3}
    assert comfy_dog_idle["recommended_params"]["duration_seconds"] == 4.0
    assert comfy_cat_left["recommended_params"]["duration_seconds"] == 4.0

    meta = build_debug_meta(settings, defaults)
    assert meta["comfyui"]["video_defaults"]["duration_seconds"] == 3.0
    assert meta["kling"]["video_defaults"]["duration"] == 3


@pytest.mark.parametrize(
    ("preset", "expected_duration", "expect_soundscape"),
    [
        ("poke", 4, True),
        ("belly-rub", 6, False),
        ("lick-left-paw", 4, True),
        ("lick-right-paw", 4, True),
        ("yarn-ball", 8, True),
        ("cat-teaser", 5, False),
    ],
)
def test_cat_nfc_wallpaper_presets_match_spec_duration_soundscape_and_models(
    preset: str, expected_duration: int, expect_soundscape: bool,
):
    """验证猫咪 NFC 互动壁纸 6 个槽位的默认时长、ComfyUI 声场提示与可灵格式转换符合需求规范。"""
    defaults = default_generation_settings("comfyui")
    comfy = build_preset_prompt(
        PresetPromptRequest(provider="comfyui", media_type="video", preset=preset, species="cat"),
        defaults,
    )
    assert comfy["recommended_params"]["duration_seconds"] == float(expected_duration)
    assert ("soundscape" in comfy["recommended_params"]) is expect_soundscape
    assert f"总时长 {expected_duration} 秒" in comfy["prompt"]

    if preset == "poke":
        assert "手指" not in comfy["source_prompt"] and "轻点" not in comfy["source_prompt"]
    elif preset == "belly-rub":
        assert "先向一侧侧转" in comfy["source_prompt"]
        assert "露出" in comfy["source_prompt"] and "四仰八叉" in comfy["source_prompt"]
    elif preset == "lick-left-paw":
        assert "自身左前爪" in comfy["source_prompt"] and "2 至 3 次" in comfy["source_prompt"]
    elif preset == "lick-right-paw":
        assert "自身右前爪" in comfy["source_prompt"] and "2 至 3 次" in comfy["source_prompt"]
    elif preset == "yarn-ball":
        assert "前景" in comfy["source_prompt"] and "抛物线" in comfy["source_prompt"]
        assert "扑球动作" in comfy["source_prompt"]
    elif preset == "cat-teaser":
        assert "目光" in comfy["source_prompt"] and "先跟随" in comfy["source_prompt"]
        assert "交替" in comfy["source_prompt"] and "完全退出" in comfy["source_prompt"]

    for model in ("kling-3.0", "kling-4.0"):
        kling = build_preset_prompt(
            PresetPromptRequest(
                provider="kling", media_type="video", preset=preset, species="cat",
                model_name=model, last_frame_mode="same",
            ),
            defaults,
        )
        assert kling["recommended_params"] == {"duration": expected_duration}
        final_text = KlingVideoParams(
            prompt=kling["source_prompt"], model=model, last_frame_mode="same", auto_format_prompt=True,
        ).final_prompt()
        assert final_text

