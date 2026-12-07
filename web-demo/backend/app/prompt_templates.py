"""文件用途：读取和原子保存网页 Demo 的生效与命名提示词。"""

from __future__ import annotations

import copy
import json
import os
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from fcntl import LOCK_EX, flock
from pathlib import Path
from tempfile import NamedTemporaryFile

# 随代码发布的初始化模板。已有实例统一从自己的数据目录读取。
DEFAULT_PROMPTS_PATH = Path(__file__).resolve().parents[1] / "prompts.default.json"
PROMPT_FIELDS = {"prompt", "background"}  # 背景是待机图提示词的替换值，跟随提示词保存。


def _load_default_catalog() -> dict:
    """读取随代码发布的默认提示词配置。"""
    return json.loads(DEFAULT_PROMPTS_PATH.read_text(encoding="utf-8"))


def _fill_missing_defaults(catalog: dict) -> bool:
    """为存量 prompts.json 补齐随代码新增的默认提示词条目，不覆盖已有自定义内容。"""
    defaults = _load_default_catalog()
    active = catalog.setdefault("active", {})
    changed = False
    for section, prompts in defaults.get("active", {}).items():
        target_section = active.setdefault(section, {})
        for key, entry in prompts.items():
            if key not in target_section:
                target_section[key] = copy.deepcopy(entry)
                changed = True
            elif isinstance(target_section[key], dict) and "prompt" not in target_section[key] and "prompt" in entry:
                target_section[key]["prompt"] = entry["prompt"]
                changed = True
    if "named" not in catalog:
        catalog["named"] = {}
        changed = True
    return changed


def prompt_scope(provider: str, species: str, preset: str) -> str:
    """返回 provider、species 和 preset 对应的配置键。"""
    return f"{provider}.{species}.{preset}"


def active_prompt_entry(catalog: dict, species: str, preset: str) -> dict:
    """按物种和用途返回生效条目，内含共用文本和按供应商保存的版本。"""
    entries = catalog["active"]
    if preset == "portrait":
        return entries["portrait"][species]
    if preset == "idle":
        return entries[f"idle.{species}"]["plain"]
    if preset.startswith("desktop-"):
        return entries[f"desktop.{species}"][preset]
    return entries[f"wallpaper.{species}"]["idle" if preset == "idle-video" else preset]


def shared_prompt_templates(catalog: dict) -> dict[str, dict[str, str]]:
    """从生效配置取出共用模板，返回按原有模板节和用途索引的文本。"""
    return {
        section: {key: entry["prompt"] for key, entry in prompts.items()}
        for section, prompts in catalog["active"].items()
    }


def load_prompt_templates(data_dir: Path | None = None) -> dict[str, dict[str, str]]:
    """返回 data_dir 中的共用模板，独立调用时读取发布模板。"""
    if data_dir is not None:
        return shared_prompt_templates(PromptStore(data_dir).read())
    return shared_prompt_templates(json.loads(DEFAULT_PROMPTS_PATH.read_text(encoding="utf-8")))


def _merge_legacy_active(catalog: dict, overrides: dict) -> None:
    """把旧按供应商索引的正文放回所属用途，保留文件已有的供应商版本。"""
    for scope, prompt in overrides.items():
        provider, species, preset = scope.split(".", 2)
        active_prompt_entry(catalog, species, preset).setdefault(provider, prompt)


def _upgrade_layout(catalog: dict) -> dict:
    """将旧三段结构转换为同一用途保存共用值及供应商版本。"""
    if "defaults" not in catalog:
        return catalog
    templates = catalog.pop("defaults")
    overrides = catalog["active"]
    catalog["active"] = {
        section: {key: {"prompt": value} for key, value in prompts.items()}
        for section, prompts in templates.items()
    }
    _merge_legacy_active(catalog, overrides)
    return catalog


class PromptStore:
    """在 data_dir 的一份 JSON 中管理全部可编辑提示词。"""

    def __init__(self, data_dir: Path):
        self.path = data_dir / "prompts.json"  # 调试台和正式任务的提示词来源。

    def read(self) -> dict:
        """读取当前配置，返回生效提示词 active 和命名提示词 named。"""
        catalog = _upgrade_layout(self._read_raw())
        _fill_missing_defaults(catalog)
        return catalog

    def _read_raw(self) -> dict:
        """读取原始布局，供启动时判断是否需要迁移。"""
        try:
            content = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            content = DEFAULT_PROMPTS_PATH.read_text(encoding="utf-8")
        return json.loads(content)

    def import_legacy(self, active: dict, named: dict) -> None:
        """持锁时初始化文件并导入旧库的 active 和 named，已有文件中的设置优先。"""
        catalog = self._read_raw()
        needs_upgrade = "defaults" in catalog
        catalog = _upgrade_layout(catalog)
        filled = _fill_missing_defaults(catalog)
        if not active and not named and not needs_upgrade and not filled and self.path.exists():
            return
        _merge_legacy_active(catalog, active)
        for scope, entries in named.items():
            saved = catalog["named"].setdefault(scope, {})
            for name, prompt in entries.items():
                saved.setdefault(name, prompt)
        self._write(catalog)

    @contextmanager
    def locked(self) -> Iterator[None]:
        """串行执行提示词配置与相关参数的修改，退出时释放文件锁。"""
        with self.path.with_name(".prompts.lock").open("a") as lock:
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
        """原子替换配置文件，成功返回后方可清理已迁移的旧库配置。"""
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


def merge_prompt_overrides(
    catalog: dict, provider: str, species: str, params_by_preset: dict, presets: Iterable[str],
) -> dict:
    """将指定用途的供应商版本与参数合并，返回建单快照中有覆盖的条目。"""
    merged = {}
    for preset in presets:
        prompt = active_prompt_entry(catalog, species, preset).get(provider, {})
        saved = {**params_by_preset.get(preset, {}), **prompt}
        if saved:
            merged[preset] = saved
    return merged
