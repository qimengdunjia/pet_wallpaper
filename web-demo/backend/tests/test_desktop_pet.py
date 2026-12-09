"""文件用途：回归桌宠的模型生成、断点恢复、透明素材发布与失败保护。"""

from __future__ import annotations

import io
import shutil
import subprocess
import time
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.comfyui_workflows import OUTPUT_NODE
from app.config import Settings
from app.prompt_templates import PROMPTS_PATH
from app.debug_runner import DebugRunner
from app.main import create_app


def test_desktop_pet_resumes_generation_and_publishes_only_complete_model_bundle(tmp_path: Path, monkeypatch):
    """模拟 ComfyUI 返回色幕成品，验证一套六项任务、透明通道、会话隔离和失败重试。"""
    still = tmp_path / "model.png"
    clip = tmp_path / "model.mp4"
    image = Image.new("RGB", (192, 192), "#00ff00")
    ImageDraw.Draw(image).ellipse((52, 28, 140, 155), fill="#b07558")
    image.save(still)
    subprocess.run([
        "ffmpeg", "-v", "error", "-loop", "1", "-framerate", "8", "-i", str(still),
        "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-threads", "1", str(clip),
    ], check=True, timeout=15)

    graphs = {}  # 按远端任务 ID 记录每次提交的真实工作流
    uploaded = {}
    blocked = True
    fail_next = False

    async def upload(_self, _endpoint, path, name, **_kwargs):
        uploaded[name] = path
        return name

    async def comfy_json(_self, method, endpoint, **kwargs):
        if method == "POST":
            body = kwargs["json"]
            assert body["prompt_id"] not in graphs, "重启后不应重新提交已提交的模型任务"
            graphs[body["prompt_id"]] = body["prompt"]
            return {"prompt_id": body["prompt_id"]}
        task_id = endpoint.rsplit("/", 1)[-1]
        if blocked:
            return {}
        graph = graphs[task_id]
        if fail_next:
            return {task_id: {"status": {"status_str": "error"}}}
        is_image = graph[OUTPUT_NODE]["class_type"] == "SaveImage"
        return {task_id: {"outputs": {OUTPUT_NODE: {
            "images" if is_image else "videos": [
                {"filename": "model.png" if is_image else "model.mp4", "type": "output"},
            ],
        }}}}

    async def download(_self, _endpoint, item, target, **_kwargs):
        shutil.copyfile(still if item["filename"].endswith(".png") else clip, target)

    monkeypatch.setattr(DebugRunner, "_comfy_upload", upload)
    monkeypatch.setattr(DebugRunner, "_comfy_json", comfy_json)
    monkeypatch.setattr(DebugRunner, "_comfy_download", download)
    assets_dir = Path(__file__).resolve().parents[2] / "assets"
    prompts_path = tmp_path / "prompts.json"
    shutil.copy2(PROMPTS_PATH, prompts_path)
    settings = Settings(data_dir=tmp_path / "data", prompts_path=prompts_path, assets_dir=assets_dir,
                        comfyui_poll_seconds=0.02, settings_password="desktop-test")
    headers = {"X-Demo-Session": "desk-model"}
    route = "/api/desktop-pets/preset-dog"

    def wait_until(client, condition):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            response = client.get("/api/desktop-pets", headers=headers).json()
            if condition(response):
                return response
            time.sleep(0.05)
        raise AssertionError(response)

    with TestClient(create_app(settings)) as client:
        token = client.post("/api/settings/unlock", json={"password": "desktop-test"}).json()["token"]
        save_headers = {"Authorization": f"Bearer {token}"}
        preset = {"species": "dog", "provider": "comfyui", "media_type": "video", "preset": "desktop-music"}
        save_route = "/api/debug/generation-options"
        def save(target: dict, **values) -> dict:
            response = client.put(save_route, headers=save_headers, json={**target, **values})
            assert response.status_code == 200, response.json()
            return response.json()

        assert save(preset, prompt="已保存的音乐动作")["params"]["fps"] == 24
        assert save(preset, params={"fps": 18})["prompt"] == "已保存的音乐动作"
        save(preset, name="试用", prompt="桌宠调试用提示词")
        music_options = save(preset, name="试用", params={"fps": 30})
        assert music_options["named"]["params"]["试用"]["fps"] == 30
        assert music_options["prompt"] == "已保存的音乐动作" and music_options["params"]["fps"] == 18
        assert client.put(save_route, headers=save_headers, json={
            **preset, "preset": "desktop-drag", "params": {"use_same_last_frame": False},
        }).status_code == 422
        wallpaper = client.post(save_route, headers=save_headers, json={**preset, "preset": "idle-video"}).json()
        assert wallpaper["params"]["fps"] == 24
        assert "已保存的音乐动作" not in wallpaper["prompt"]
        first = client.post(route, headers=headers, data={"request_key": "first"})
        assert first.status_code == 202
        job = first.json()["job"]
        assert job["status"] == "queued"
        partial = wait_until(client, lambda data: bool(graphs) and data["jobs"][0]["status"] == "running")
        assert partial["pets"] == []
        early_url = f"/api/media/desktop-pets/preset-dog/{job['id']}/still"
        assert client.get(early_url, headers=headers).status_code == 404
        duplicate = client.post(route, headers=headers, data={"request_key": "duplicate"}).json()["job"]
        assert duplicate["id"] == job["id"]
        save(preset, prompt="更新后的音乐动作")
        save(preset, params={"fps": 30})
        idle_target = {**preset, "preset": "desktop-idle", "media_type": "image"}
        save(idle_target, prompt="更新后用绿幕生成桌宠待机图")
        save(idle_target, params={"steps": 12})

    blocked = False
    with TestClient(create_app(settings)) as client:
        complete = wait_until(client, lambda data: data["jobs"][0]["status"] in {"ready", "failed"})
        assert complete["jobs"][0]["status"] == "ready", complete
        assert complete["jobs"][0]["completed_steps"] == 6
        pet = complete["pets"][0]
        assert pet["id"] == "preset-dog"
        assert list(pet["videos"]) == ["idle", "music", "click", "drag"]
        assert [graph[OUTPUT_NODE]["class_type"] for graph in graphs.values()] == ["SaveImage"] * 2 + ["SaveVideo"] * 4
        music_graph = list(graphs.values())[3]
        assert "已保存的音乐动作" in music_graph["conditioning"]["inputs"]["prompt"]
        assert music_graph["video"]["inputs"]["fps"] == 18
        drag_graph = list(graphs.values())[5]
        assert drag_graph["resample"]["inputs"]["num_frames"] == 72
        assert drag_graph["conditioning"]["inputs"]["length"] == 73
        click_graph = list(graphs.values())[4]
        assert click_graph["resample"]["inputs"]["num_frames"] == 96
        for graph in graphs.values():
            if graph[OUTPUT_NODE]["class_type"] == "SaveVideo":
                assert (graph["conditioning"]["inputs"]["width"], graph["conditioning"]["inputs"]["height"]) == (384, 384)
                assert (graph["scale_frames"]["inputs"]["width"], graph["scale_frames"]["inputs"]["height"]) == (384, 384)
        references = list(uploaded.values())
        assert [path.name for path in references] == ["source.jpg"] + ["output-0.png"] * 5
        assert references[1:5] == [references[1]] * 4
        assert references[5] != references[1]
        for url in (pet["image_url"], pet["drag_pose_url"]):
            with Image.open(io.BytesIO(client.get(url).content)) as published:
                assert published.mode == "RGBA"
                assert published.getpixel((0, 0))[3] == 0
                assert published.getpixel((256, 256))[3] == 255
        for slot, url in pet["videos"].items():
            response = client.get(url, headers={"Range": "bytes=0-7"})
            assert response.status_code == 206
            assert response.headers["content-type"] == "video/webm"
            assert response.content.startswith(b"\x1a\x45\xdf\xa3")
            video_file = tmp_path / f"published-{slot}.webm"
            video_file.write_bytes(client.get(url).content)
            probe = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-select_streams", "v:0",
                    "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(video_file),
                ],
                capture_output=True, text=True, check=True, timeout=15,
            )
            assert probe.stdout.strip() == "384x384"
        assert client.get("/api/desktop-pets", headers={"X-Demo-Session": "other"}).json()["pets"] == []
        assert client.get(pet["image_url"], headers={"X-Demo-Session": "other"}).status_code == 404

        fail_next = True
        again = client.post(route, headers=headers, data={"request_key": "second"})
        assert again.json()["job"]["id"] != job["id"]
        failed = wait_until(client, lambda data: data["jobs"][0]["status"] == "failed")
        assert failed["pets"] == [pet]
        assert len(graphs) == 7
        new_still_graph = list(graphs.values())[-1]
        assert "更新后用绿幕生成桌宠待机图" in new_still_graph["conditioning"]["inputs"]["prompt"]
        assert new_still_graph["sample"]["inputs"]["steps"] == 12
