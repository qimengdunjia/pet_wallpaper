"""文件用途：定义背景和装扮选项、合成正面照预览并构造待机图提示词。"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from PIL import Image, ImageOps
from pydantic import BaseModel

from .media import AssetValidationError
from .prompt_templates import load_prompt_templates

Background = Literal["cream", "pink", "blue", "lavender"]
Accessory = Literal["none", "bow-tie", "bandana", "glasses", "santa-hat"]

# 色值取自装扮页原稿，预览与生成在服务端共用同一套配色。
BACKGROUNDS = {
    "cream": "#FCF6ED",
    "pink": "#FADEE4",
    "blue": "#A3CEF7",
    "lavender": "#C8C2F5",
}
BACKGROUND_NAMES = {
    "cream": "米白色",
    "pink": "浅粉色",
    "blue": "浅蓝色",
    "lavender": "浅紫色",
}
ACCESSORY_NAMES = {
    "none": "无配饰",
    "bow-tie": "蝴蝶结",
    "bandana": "三角巾",
    "glasses": "墨镜",
    "santa-hat": "圣诞帽",
}
THUMBNAILS = {"background-pet", *(key for key in ACCESSORY_NAMES if key != "none")}
# 装扮页左侧预览框接近 1:1（554u×574u），正面照直接按 1:1 生成，免去二次放大和裁切。
PORTRAIT_IMAGE_SIZE = (1024, 1024)


class Decoration(BaseModel):
    """接收背景和配饰标识，默认与设计图所选的浅蓝背景、无配饰一致。"""

    background: Background = "blue"
    accessory: Accessory = "none"


def portrait_prompt(
    base_prompt: str = "", species: str | None = None, *, image_ref: str = "<Picture 1>",
    templates: dict[str, dict[str, str]] | None = None,
) -> str:
    """以原照 image_ref 和模板生成 1:1 正面照提示词，未指定 species 时根据 base_prompt 推断。"""
    if templates is None:
        templates = load_prompt_templates()
    if not species:
        species = "dog" if "狗狗" in base_prompt else "cat" if "猫咪" in base_prompt else "generic"
    portrait = templates["portrait"]
    background = f"{BACKGROUNDS['blue']}（{BACKGROUND_NAMES['blue']}）"
    return portrait.get(species, portrait["generic"]).format(image_ref=image_ref, background=background)


def styled_idle_prompt(
    base_prompt: str, decoration: dict, species: str | None = None, *,
    image_refs: tuple[str, str] = ("<Picture 1>", "<Picture 2>"),
    templates: dict[str, dict[str, str]] | None = None,
) -> str:
    """用模板和 decoration 生成待机图提示词，image_refs 对应原照和配饰，缺省物种由 base_prompt 推断。"""
    if templates is None:
        templates = load_prompt_templates()
    if species not in ("dog", "multi"):
        species = "dog" if not species and "狗狗" in base_prompt else "cat"
    pet_ref, accessory_ref = image_refs
    bg = decoration["background"]
    background = f"{BACKGROUNDS[bg]}（{BACKGROUND_NAMES[bg]}）"
    idle = templates[f"idle.{species}"]
    accessory = decoration["accessory"]
    if accessory == "none":
        return idle["plain"].format(background=background, pet_ref=pet_ref)

    details = templates.get(f"accessory.{accessory}", templates["accessory.generic"])
    position = details["position"]
    if species == "multi":
        position = position.replace("动物", "最左侧的第一只宠物的", 1)
    return idle["accessory"].format(
        background=background, pet_ref=pet_ref, accessory_ref=accessory_ref,
        accessory_name=details["name"], accessory_position=position, accessory_detail=details.get("detail", ""),
    )


def styled_video_prompt(
    base_prompt: str,
    *,
    templates: dict[str, dict[str, str]] | None = None,
    full_body: bool = False,
) -> str:
    """用模板为 base_prompt 补充待机图外观一致性要求，返回完整视频提示词。"""
    if templates is None:
        templates = load_prompt_templates()
    decoration = templates["decoration"]
    suffix_key = "video_suffix_full_body" if full_body and "video_suffix_full_body" in decoration else "video_suffix"
    constraint = "\n" + decoration[suffix_key]
    return base_prompt if constraint in base_prompt else base_prompt + constraint


def render_saved_idle_prompt(
    prompt: str, background: str, accessory: str = "none", *,
    image_refs: tuple[str, str] = ("<Picture 1>", "<Picture 2>"),
    apply_decoration: bool = False,
    templates: dict[str, dict[str, str]] | None = None,
) -> str:
    """填入本次背景，按 apply_decoration 决定是否补充装扮约束，返回实际使用的自定义待机图提示词。"""
    color = f"{BACKGROUNDS[background]}（{BACKGROUND_NAMES[background]}）"
    prompt = prompt.replace("{{BACKGROUND}}", color).replace("{background}", color)
    if not apply_decoration:
        return prompt
    if templates is None:
        templates = load_prompt_templates()
    rules = templates["decoration"]
    rule = rules["background_rule"].format(background=color)
    if accessory == "none":
        rule += rules["no_accessory_rule"]
    else:
        details = templates[f"accessory.{accessory}"]
        name = details["name"]
        # 兼容曾由无配饰模板改写并保存的提示词，以本次配饰选择为准。
        prompt = (
            prompt.replace(rules["legacy_disable_accessory"], "")
            .replace(rules["legacy_disable_multi_accessory"], "")
            .replace(rules["legacy_disable_clothing"], rules["allow_accessory"].format(accessory_name=name))
            .replace(rules["legacy_disable_multi_clothing"], rules["allow_multi_accessory"].format(accessory_name=name))
        )
        rule += rules["accessory_rule"].format(
            accessory_ref=image_refs[1], accessory_name=name,
            accessory_detail=details.get("detail", ""), accessory_position=details["position"],
        )
    return f"{prompt}\n\n{rule}"


def prepare_portrait(source: Path, target: Path) -> None:
    """将正面照原图规范为 RGBA PNG 并原子写入 target，不做绿幕抠图。"""
    with Image.open(source) as image:
        portrait = image.convert("RGBA")
    alpha = portrait.getchannel("A")
    bounds = alpha.point(lambda value: 255 if value >= 128 else 0).getbbox()
    if not bounds:
        raise AssetValidationError("正面照未识别到宠物，请重试生成正面照")
    temporary = target.with_suffix(".part")
    try:
        portrait.save(temporary, format="PNG")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def compose_decoration(portrait: Image.Image, assets_dir: Path, decoration: Decoration) -> Image.Image:
    """将 RGBA 宠物图层与指定款式合成，返回全尺寸 RGB 预览图。"""
    result = Image.new("RGBA", portrait.size, BACKGROUNDS[decoration.background])
    result.alpha_composite(portrait)
    if decoration.accessory != "none":
        # 相对于前景高度定位，帽子、眼镜与颈部饰品使用各自的中心线和宽度。
        placements = {
            "bow-tie": (0.46, 0.30),
            "bandana": (0.53, 0.36),
            "glasses": (0.26, 0.46),
            "santa-hat": (0.06, 0.46),
        }
        center_y, width_ratio = placements[decoration.accessory]
        alpha = portrait.getchannel("A").point(lambda value: 255 if value >= 128 else 0)
        left, top, right, bottom = alpha.getbbox()
        height = bottom - top
        with Image.open(assets_dir / "decoration" / f"{decoration.accessory}.webp") as source:
            width = max(1, round(height * width_ratio))
            accessory = ImageOps.contain(source.convert("RGBA"), (width, height), Image.Resampling.LANCZOS)
        x = (left + right - accessory.width) // 2
        y = max(0, round(top + height * center_y - accessory.height / 2))
        result.alpha_composite(accessory, (x, y))
    return result.convert("RGB")
