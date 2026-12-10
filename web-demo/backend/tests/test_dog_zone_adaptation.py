"""文件用途：验证首帧宠物头部横向区域检测与狗狗左/中/右交互提示词动态方向适配。"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from app.decoration import adapt_dog_zone_prompt, detect_pet_head_zone, styled_video_prompt
from app.prompt_templates import load_prompt_templates


def _make_dog_frame(path: Path, head_center_ratio: float, *, body_side: str = "right") -> Path:
    """绘制带纯色背景与底部纯黑条的 16:9 模拟卧姿狗狗图。"""
    width, height = 640, 360
    img = Image.new("RGB", (width, height), (175, 168, 162))
    draw = ImageDraw.Draw(img)
    # 底部纯黑条
    draw.rectangle([0, 300, width, height], fill=(0, 0, 0))
    # 躯干（高度低于头部，模拟卧姿）
    hx = int(width * head_center_ratio)
    if body_side == "right":
        draw.ellipse([hx - 40, 150, min(width - 20, hx + 260), 295], fill=(210, 145, 72))
    elif body_side == "left":
        draw.ellipse([max(20, hx - 260), 150, hx + 40, 295], fill=(210, 145, 72))
    else:
        draw.ellipse([hx - 110, 160, hx + 110, 295], fill=(210, 145, 72))
    # 头部（位于前景最高处）
    draw.ellipse([hx - 55, 25, hx + 55, 160], fill=(225, 155, 78))
    img.save(path, format="JPEG")
    return path


def test_detect_pet_head_zone_handles_positions_and_invalid_inputs(tmp_path):
    left_img = _make_dog_frame(tmp_path / "left.jpg", 0.28, body_side="right")
    center_img = _make_dog_frame(tmp_path / "center.jpg", 0.50, body_side="center")
    right_img = _make_dog_frame(tmp_path / "right.jpg", 0.72, body_side="left")
    bad_img = tmp_path / "dummy.png"
    bad_img.write_bytes(b"media")

    assert detect_pet_head_zone(left_img) == "left"
    assert detect_pet_head_zone(center_img) == "center"
    assert detect_pet_head_zone(right_img) == "right"
    assert detect_pet_head_zone(bad_img) == "center"
    assert detect_pet_head_zone(tmp_path / "missing.jpg") == "center"
    assert detect_pet_head_zone(None) == "center"


def test_adapt_dog_zone_prompt_maps_off_center_heads_and_preserves_custom_prompts(tmp_path):
    templates = load_prompt_templates()
    dog = templates["wallpaper.dog"]
    left_img = _make_dog_frame(tmp_path / "left.jpg", 0.28, body_side="right")
    center_img = _make_dog_frame(tmp_path / "center.jpg", 0.50, body_side="center")
    right_img = _make_dog_frame(tmp_path / "right.jpg", 0.72, body_side="left")

    # 头部居中时保持默认提示词不变
    for slot in ("left", "center", "right"):
        assert adapt_dog_zone_prompt(dog[slot], slot, center_img, species="dog", templates=templates) == dog[slot]

    # 头部偏左时：left 维持左前，center 转为略右前（探向屏幕正中），right 转为大幅右前
    assert "镜头左前方约 15°" in adapt_dog_zone_prompt(dog["left"], "left", left_img, species="dog", templates=templates)
    center_from_left = adapt_dog_zone_prompt(dog["center"], "center", left_img, species="dog", templates=templates)
    assert "狗狗中央交互壁纸循环动画" in center_from_left
    assert "镜头右前方约 15°" in center_from_left
    right_from_left = adapt_dog_zone_prompt(dog["right"], "right", left_img, species="dog", templates=templates)
    assert "狗狗右侧交互壁纸循环动画" in right_from_left
    assert "屏幕右侧前方约 25°–30°" in right_from_left

    # 头部偏右时对称映射：left 转为大幅左前，center 转为略左前，right 维持右前
    left_from_right = adapt_dog_zone_prompt(dog["left"], "left", right_img, species="dog", templates=templates)
    assert "屏幕左侧前方约 25°–30°" in left_from_right
    center_from_right = adapt_dog_zone_prompt(dog["center"], "center", right_img, species="dog", templates=templates)
    assert "镜头左前方约 15°" in center_from_right
    right_from_right = adapt_dog_zone_prompt(dog["right"], "right", right_img, species="dog", templates=templates)
    assert "镜头右前方约 15°" in right_from_right

    # 保留已拼接的装饰约束后缀
    styled_center = styled_video_prompt(dog["center"], templates=templates)
    adapted_styled = adapt_dog_zone_prompt(styled_center, "center", left_img, species="dog", templates=templates)
    assert "镜头右前方约 15°" in adapted_styled
    assert adapted_styled.endswith(templates["decoration"]["video_suffix"])

    # 非默认自定义提示词与非狗狗物种均不改写
    custom = "用户手写的自定义测试提示词"
    assert adapt_dog_zone_prompt(custom, "center", left_img, species="dog", templates=templates) == custom
    assert adapt_dog_zone_prompt(dog["center"], "center", left_img, species="cat", templates=templates) == dog["center"]
