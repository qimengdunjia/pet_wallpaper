"""文件用途：定义背景和装扮选项、合成正面照预览并构造待机图提示词。"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image, ImageOps
from pydantic import BaseModel

from .media import AssetValidationError
from .prompt_templates import load_prompt_templates

Background = Literal["cream", "pink", "blue", "lavender"]
Accessory = Literal["none", "bow-tie", "bandana", "glasses", "santa-hat"]
HeadZone = Literal["left", "center", "right"]
DogRelativeAction = Literal["far_left", "slight_left", "straight", "slight_right", "far_right"]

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


_DOG_SLOT_TITLES = {
    "left": "狗狗左侧交互壁纸循环动画",
    "center": "狗狗中央交互壁纸循环动画",
    "right": "狗狗右侧交互壁纸循环动画",
}

_DOG_ZONE_ACTION_MAP: dict[tuple[HeadZone, str], DogRelativeAction] = {
    ("left", "left"): "slight_left",
    ("left", "center"): "slight_right",
    ("left", "right"): "far_right",
    ("center", "left"): "slight_left",
    ("center", "center"): "straight",
    ("center", "right"): "slight_right",
    ("right", "left"): "far_left",
    ("right", "center"): "slight_left",
    ("right", "right"): "slight_right",
}


def detect_pet_head_zone(image_path: Path | None) -> HeadZone:
    """根据纯色背景前景顶部区域质心判断首帧宠物头部横向位置，不可读时安全回退为 center。"""
    if image_path is None or not image_path.is_file():
        return "center"
    try:
        with Image.open(image_path) as opened:
            img = np.asarray(opened.convert("RGB"), dtype=np.float32)
    except Exception:
        return "center"
    if img.ndim != 3 or img.shape[0] < 32 or img.shape[1] < 32:
        return "center"
    height, width, _ = img.shape
    patch = min(16, height // 4, width // 4)
    corners = np.concatenate(
        [img[:patch, :patch].reshape(-1, 3), img[:patch, -patch:].reshape(-1, 3)],
        axis=0,
    )
    bg = np.median(corners, axis=0)
    # 排除底部纯黑色色块，避免底边黑条干扰主体高度估算。
    dark_row = (img.max(axis=2) < 20).mean(axis=1) > 0.85
    valid_h = int(np.argmax(dark_row)) if dark_row.any() else height
    if valid_h < height // 3:
        valid_h = height
    body = img[:valid_h]
    mask = np.linalg.norm(body - bg, axis=2) > 22.0
    ys, xs = np.where(mask)
    if len(ys) < 100:
        return "center"
    y_min, y_max = int(ys.min()), int(ys.max())
    # 前景最上方 25% 区域在卧姿与正坐构图中稳定对应宠物头部与双耳。
    head_cut = y_min + max(10, int((y_max - y_min) * 0.25))
    head_xs = xs[ys <= head_cut]
    if len(head_xs) == 0:
        return "center"
    head_x = float(np.median(head_xs)) / width
    if head_x < 0.40:
        return "left"
    if head_x > 0.60:
        return "right"
    return "center"


def dog_zone_video_prompt(slot: str, action: DogRelativeAction) -> str:
    """构造 5 档纯单向柔和前探提示词，统一自然趴卧、3/4 正面克制 3D 纵深与全程闭口静止。"""
    title = _DOG_SLOT_TITLES[slot]
    specs: dict[DogRelativeAction, dict[str, str]] = {
        "slight_left": {
            "anchor_paw": "双前爪搭在黑条上沿随重心柔和微调",
            "sec_title": "自然趴卧下的 3D 前偏左柔和探头",
            "t1_title": "起动注视镜头左前方",
            "t1_body": "目光与头部平视转向镜头左前方约 15°，双眼清晰面向镜头",
            "t2_title": "趴卧前倾、迎着镜头左前方柔和探头凑近",
            "t2_body": (
                "狗狗保持自然趴卧不起身，胸肩顺势向左前方柔和前倾、背部线条随重心微移自然联动，脖颈平直向左前方拉长伸展，"
                "带动狗头迎着镜头由远及近向左前方探出凑近（以朝镜头前探为主、略偏左约 15°–20°，保持面向镜头的 3/4 正面视角、"
                "双眼清晰可见，稳稳留在画面左侧区域内）。狗头与黑鼻头因清晰的近大远小 3D 前景透视明显前探放大至近景"
                "（完整趴卧身姿、双耳、胸肩与双前爪均留在画面内，头顶留有清晰余白），嘴巴始终自然闭合静止，仿佛好奇地把黑鼻头凑近镜头左前方的透明玻璃前。"
            ),
            "t3_title": "左前方前景安静轻嗅",
            "t3_pos": "镜头左前方较靠近镜头的前景位置（3/4 正面朝向镜头、头耳与双前爪清晰可见）",
            "t4_body": "狗狗流畅收回脖颈与头部，胸肩与前爪同步放松回正，狗头随远离镜头缩回原始大小与正面朝向。",
            "rule1": "全程保持自然趴卧不起身，保持 3/4 正面朝向镜头、迎着镜头前偏左柔和探出形成自然 3D 纵深感，不怼满镜头。",
        },
        "straight": {
            "anchor_paw": "双前爪搭在黑条上沿随重心柔和微调",
            "sec_title": "自然趴卧下的 3D 正前柔和探头",
            "t1_title": "起动注视镜头正前方",
            "t1_body": "目光与头部平视锁定镜头正前方，双眼清晰面向镜头",
            "t2_title": "趴卧前倾、迎着镜头正前方柔和探头凑近",
            "t2_body": (
                "狗狗保持自然趴卧不起身，胸肩顺势朝正前方柔和前倾、背部线条随重心微移自然联动，脖颈平直朝正前方拉长伸展，"
                "带动狗头迎着镜头由远及近朝正前方探出凑近（保持正面朝向镜头、双眼清晰可见，稳稳保持在画面正中）。"
                "狗头与黑鼻头因清晰的近大远小 3D 前景透视明显前探放大至近景"
                "（完整趴卧身姿、双耳、胸肩与双前爪均留在画面内，头顶留有清晰余白），嘴巴始终自然闭合静止，仿佛好奇地把黑鼻头凑近镜头正前方的透明玻璃前。"
            ),
            "t3_title": "正前方前景安静轻嗅",
            "t3_pos": "镜头正前方较靠近镜头的前景位置（正面朝向镜头、头耳与双前爪清晰可见）",
            "t4_body": "狗狗流畅收回脖颈与头部，胸肩与前爪同步放松回正，狗头随远离镜头缩回原始大小与正面朝向。",
            "rule1": "全程保持自然趴卧不起身，保持正面朝向镜头、迎着镜头正前方柔和探出形成自然 3D 纵深感，不怼满镜头。",
        },
        "slight_right": {
            "anchor_paw": "双前爪搭在黑条上沿随重心柔和微调",
            "sec_title": "自然趴卧下的 3D 前偏右柔和探头",
            "t1_title": "起动注视镜头右前方",
            "t1_body": "目光与头部平视转向镜头右前方约 15°，双眼清晰面向镜头",
            "t2_title": "趴卧前倾、迎着镜头右前方柔和探头凑近",
            "t2_body": (
                "狗狗保持自然趴卧不起身，胸肩顺势向右前方柔和前倾、背部线条随重心微移自然联动，脖颈平直向右前方拉长伸展，"
                "带动狗头迎着镜头由远及近向右前方探出凑近（以朝镜头前探为主、略偏右约 15°–20°，保持面向镜头的 3/4 正面视角、"
                "双眼清晰可见）。狗头与黑鼻头因清晰的近大远小 3D 前景透视明显前探放大至近景"
                "（完整趴卧身姿、双耳、胸肩与双前爪均留在画面内，头顶留有清晰余白），嘴巴始终自然闭合静止，仿佛好奇地把黑鼻头凑近镜头右前方的透明玻璃前。"
            ),
            "t3_title": "右前方前景安静轻嗅",
            "t3_pos": "镜头右前方较靠近镜头的前景位置（3/4 正面朝向镜头、头耳与双前爪清晰可见）",
            "t4_body": "狗狗流畅收回脖颈与头部，胸肩与前爪同步放松回正，狗头随远离镜头缩回原始大小与正面朝向。",
            "rule1": "全程保持自然趴卧不起身，保持 3/4 正面朝向镜头、迎着镜头前偏右柔和探出形成自然 3D 纵深感，不怼满镜头。",
        },
        "far_right": {
            "anchor_paw": "双前爪搭在黑条上沿随重心向右前方柔和微移",
            "sec_title": "自然趴卧下的 3D 屏幕右前柔和探头",
            "t1_title": "起动注视屏幕右侧前方",
            "t1_body": "目光与头部平视转向屏幕右侧前方约 25°–30°，双眼清晰面向镜头右前方",
            "t2_title": "趴卧向右微移、迎着镜头屏幕右前方柔和探头凑近",
            "t2_body": (
                "狗狗保持自然趴卧不起身，胸肩与双前爪顺势沿黑条上沿向右前方柔和微移小半步并前倾、背部线条随重心移动自然联动，"
                "脖颈平直向右前方充分拉长伸展，带动狗头迎着镜头由远及近探向屏幕右侧区域（越过画面中区偏向右侧，"
                "保持面向镜头的 3/4 正面视角、双眼清晰可见）。狗头与黑鼻头因清晰的近大远小 3D 前景透视明显前探放大至近景"
                "（完整趴卧身姿、双耳、胸肩与双前爪均留在画面内，头顶与右侧留有清晰余白），嘴巴始终自然闭合静止，仿佛好奇地把黑鼻头凑近屏幕右前方的透明玻璃前。"
            ),
            "t3_title": "屏幕右前方前景安静轻嗅",
            "t3_pos": "屏幕右前方较靠近镜头的前景位置（3/4 正面朝向镜头、头耳与双前爪清晰可见）",
            "t4_body": "狗狗流畅收回脖颈与头部，胸肩与前爪同步放松退回原位，狗头随远离镜头缩回原始大小与正面朝向。",
            "rule1": "全程保持自然趴卧不起身，胸肩向右前柔和微移联动、保持 3/4 正面朝向镜头迎着屏幕右前方柔和探出形成自然 3D 纵深感，不怼满镜头。",
        },
        "far_left": {
            "anchor_paw": "双前爪搭在黑条上沿随重心向左前方柔和微移",
            "sec_title": "自然趴卧下的 3D 屏幕左前柔和探头",
            "t1_title": "起动注视屏幕左侧前方",
            "t1_body": "目光与头部平视转向屏幕左侧前方约 25°–30°，双眼清晰面向镜头左前方",
            "t2_title": "趴卧向左微移、迎着镜头屏幕左前方柔和探头凑近",
            "t2_body": (
                "狗狗保持自然趴卧不起身，胸肩与双前爪顺势沿黑条上沿向左前方柔和微移小半步并前倾、背部线条随重心移动自然联动，"
                "脖颈平直向左前方充分拉长伸展，带动狗头迎着镜头由远及近探向屏幕左侧区域（越过画面中区偏向左侧，"
                "保持面向镜头的 3/4 正面视角、双眼清晰可见）。狗头与黑鼻头因清晰的近大远小 3D 前景透视明显前探放大至近景"
                "（完整趴卧身姿、双耳、胸肩与双前爪均留在画面内，头顶与左侧留有清晰余白），嘴巴始终自然闭合静止，仿佛好奇地把黑鼻头凑近屏幕左前方的透明玻璃前。"
            ),
            "t3_title": "屏幕左前方前景安静轻嗅",
            "t3_pos": "屏幕左前方较靠近镜头的前景位置（3/4 正面朝向镜头、头耳与双前爪清晰可见）",
            "t4_body": "狗狗流畅收回脖颈与头部，胸肩与前爪同步放松退回原位，狗头随远离镜头缩回原始大小与正面朝向。",
            "rule1": "全程保持自然趴卧不起身，胸肩向左前柔和微移联动、保持 3/4 正面朝向镜头迎着屏幕左前方柔和探出形成自然 3D 纵深感，不怼满镜头。",
        },
    }
    s = specs[action]
    return (
        f"以 <Picture 1> 为唯一视觉锚点（视频首帧 <Picture 1> 与尾帧 <Picture 2> 均为同一张 <Picture 1>），"
        f"生成一段 4 秒、真实实时速度的{title}。\n\n"
        f"【视觉风格与画面锚定】\n"
        f"严格保持 <Picture 1> 的视觉风格、毛色质感、明暗光线、纯色背景、宠物配饰（若有）与底部平直纯黑色色块（#000000），固定机位无推拉变焦。"
        f"动作期间狗狗全程保持自然趴卧姿态不起身，{s['anchor_paw']}，胸肩、脖颈与背部随探头方向自然前倾联动，结束后顺滑恢复原位；嘴巴全程保持自然闭合静止，唇线与下颌完全不动。\n\n"
        f"【动作过程：总时长 4 秒，{s['sec_title']}】\n"
        f"0.0–0.5秒：{s['t1_title']}\n"
        f"从 <Picture 1> 自然起动，狗狗抬起精神、{s['t1_body']}。\n\n"
        f"0.5–1.5秒：{s['t2_title']}\n"
        f"{s['t2_body']}\n\n"
        f"1.5–2.2秒：{s['t3_title']}\n"
        f"狗头平稳停留在{s['t3_pos']}，隔着无形透明玻璃安静停顿轻嗅；嘴巴与下颌全程保持完全闭合静止、唇线纹丝不动，仅头部极细微轻点表达好奇。\n\n"
        f"2.2–3.4秒：柔顺收回原位\n"
        f"{s['t4_body']}\n\n"
        f"3.4–4.0秒：回正稳停无缝衔接\n"
        f"狗狗全身与双前爪完全恢复 <Picture 1> 的原始姿态与位置，稳定停住实现无缝循环。\n\n"
        f"【重要约束】\n"
        f"1. {s['rule1']}\n"
        f"2. 嘴巴、双唇与下颌全程完全闭合静止不动；全程单次前探收回，背景纯净无杂物、特效、文字或水印。无对白、无旁白、无背景音乐。"
    )


def adapt_dog_zone_prompt(
    prompt: str,
    slot: str,
    image_path: Path | None,
    *,
    species: str,
    templates: dict[str, dict[str, str]] | None = None,
    prompts_path: Path | None = None,
) -> str:
    """当首帧狗狗头部偏左或偏右且提示词仍为默认模板时，自动映射为精确的单向相对方向提示词。"""
    if species != "dog" or slot not in _DOG_SLOT_TITLES or image_path is None:
        return prompt
    zone = detect_pet_head_zone(image_path)
    if zone == "center":
        return prompt
    loaded = templates if templates and "wallpaper.dog" in templates else load_prompt_templates(prompts_path)
    default_prompt = loaded.get("wallpaper.dog", {}).get(slot)
    if not default_prompt:
        return prompt
    decoration = (templates or loaded).get("decoration", {})
    suffix = ""
    core = prompt
    for key in ("video_suffix", "video_suffix_full_body"):
        candidate = decoration.get(key)
        if candidate and core.endswith("\n" + candidate):
            suffix = "\n" + candidate
            core = core[: -len(suffix)]
            break
    if core != default_prompt:
        return prompt
    action = _DOG_ZONE_ACTION_MAP[(zone, slot)]
    return dog_zone_video_prompt(slot, action) + suffix
