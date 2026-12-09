"""文件用途：读写和原子保存网页 Demo 唯一的 prompts.json（仅包含生效提示词 active 与命名提示词 named）。"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from fcntl import LOCK_EX, flock
from pathlib import Path
from tempfile import NamedTemporaryFile

# 网页 Demo 唯一的提示词存储文件，直接保存生效提示词与命名提示词。
PROMPTS_PATH = Path(__file__).resolve().parents[1] / "prompts.json"
PROMPT_FIELDS = {"prompt", "background"}  # 背景是待机图提示词的替换值，跟随提示词保存。


def prompt_scope(provider: str, species: str, preset: str) -> str:
    """返回 provider、species 和 preset 对应的命名提示词键。"""
    return f"{provider}.{species}.{preset}"


def active_prompt_entry(catalog: dict, species: str, preset: str) -> dict:
    """按物种和用途返回生效提示词条目。"""
    entries = catalog["active"]
    if preset == "portrait":
        return entries["portrait"][species]
    if preset == "idle":
        return entries[f"idle.{species}"]["plain"]
    if preset.startswith("desktop-"):
        return entries[f"desktop.{species}"][preset]
    return entries[f"wallpaper.{species}"]["idle" if preset == "idle-video" else preset]


def active_prompt_templates(catalog: dict) -> dict[str, dict[str, str]]:
    """从生效配置取出各用途提示词，返回按模板节和用途索引的文本。"""
    return {
        section: {key: entry["prompt"] for key, entry in prompts.items()}
        for section, prompts in catalog["active"].items()
    }


def load_prompt_templates(prompts_path: Path | None = None) -> dict[str, dict[str, str]]:
    """读取指定 prompts.json（默认唯一存储文件）中的全部生效提示词。"""
    return active_prompt_templates(PromptStore(prompts_path or PROMPTS_PATH).read())


def merge_prompt_overrides(
    catalog: dict, species: str, params_by_preset: dict, presets: Iterable[str],
) -> dict:
    """将各用途已保存的参数与调试台保存的待机图配置合并，返回建单快照中有覆盖的条目。"""
    merged = {}
    for preset in presets:
        entry = active_prompt_entry(catalog, species, preset)
        extra = (
            {"prompt": entry["prompt"], "background": entry["background"]}
            if preset == "idle" and "background" in entry
            else {}
        )
        saved = {**params_by_preset.get(preset, {}), **extra}
        if saved:
            merged[preset] = saved
    return merged


class PromptStore:
    """在单一 JSON 文件中管理全部生效提示词（active）与命名提示词（named）。"""

    def __init__(self, path: Path = PROMPTS_PATH):
        self.path = path

    def read(self) -> dict:
        """读取当前提示词配置，返回包含 active 与 named 的字典。"""
        catalog = json.loads(self.path.read_text(encoding="utf-8"))
        catalog.setdefault("active", {})
        catalog.setdefault("named", {})
        return catalog

    @contextmanager
    def locked(self) -> Iterator[None]:
        """串行执行提示词配置与相关参数的修改，退出时释放文件锁。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_name(f".{self.path.name}.lock").open("a") as lock:
            flock(lock, LOCK_EX)
            yield

    @contextmanager
    def edit(self) -> Iterator[dict]:
        """锁定配置并提供可编辑字典，调用成功后原子保存修改。"""
        with self.locked():
            catalog = self.read()
            yield catalog
            self._write(catalog)

    def _write(self, catalog: dict) -> None:
        """原子替换提示词文件，避免并发读写时出现半截内容。"""
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False) as output:
                temporary = Path(output.name)
                json.dump(catalog, output, ensure_ascii=False, indent=2)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(self.path)
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
