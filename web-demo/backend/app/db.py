"""文件用途：使用 SQLite 持久化宠物档案、壁纸和桌宠生成任务及已发布素材。"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from .prompt_templates import PROMPT_FIELDS, prompt_scope


def now_iso() -> str:
    """生成带 UTC 时区的 ISO 8601 时间戳。"""
    return datetime.now(timezone.utc).isoformat()


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS pets (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    species TEXT NOT NULL CHECK (species IN ('cat', 'dog')),
    name TEXT NOT NULL,
    gender TEXT NOT NULL DEFAULT '未设置',
    breed TEXT NOT NULL DEFAULT '',
    original_photo_path TEXT,
    active_version_id TEXT,
    latest_job_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pets_session ON pets(session_id, created_at);

CREATE TABLE IF NOT EXISTS generation_jobs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    pet_id TEXT NOT NULL REFERENCES pets(id) ON DELETE CASCADE,
    idempotency_key TEXT NOT NULL,
    provider TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'generating', 'ready', 'failed')),
    stage TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    photo_path TEXT NOT NULL,
    remote_tasks_json TEXT NOT NULL DEFAULT '{}',
    mock_options_json TEXT NOT NULL DEFAULT '{}',
    generation_config_json TEXT NOT NULL DEFAULT '{}',
    staged INTEGER NOT NULL DEFAULT 0,
    portrait_path TEXT,
    decoration_json TEXT,
    version_id TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(session_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_jobs_session ON generation_jobs(session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON generation_jobs(status);

CREATE TABLE IF NOT EXISTS asset_versions (
    id TEXT PRIMARY KEY,
    pet_id TEXT NOT NULL REFERENCES pets(id) ON DELETE CASCADE,
    job_id TEXT NOT NULL REFERENCES generation_jobs(id) ON DELETE CASCADE,
    version_number INTEGER NOT NULL,
    idle_image_path TEXT NOT NULL,
    idle_meta_json TEXT NOT NULL,
    actions_json TEXT NOT NULL,
    validated INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_versions_pet ON asset_versions(pet_id, version_number DESC);

CREATE TABLE IF NOT EXISTS current_wallpapers (
    session_id TEXT PRIMARY KEY,
    pet_id TEXT NOT NULL REFERENCES pets(id) ON DELETE CASCADE,
    version_id TEXT NOT NULL REFERENCES asset_versions(id) ON DELETE CASCADE,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS debug_runs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    provider TEXT NOT NULL CHECK (provider IN ('comfyui', 'kling')),
    media_type TEXT NOT NULL CHECK (media_type IN ('image', 'video')),
    preset_label TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'ready', 'failed', 'cancelled')),
    stage TEXT NOT NULL DEFAULT 'queued',
    progress INTEGER NOT NULL DEFAULT 0,
    endpoint TEXT NOT NULL DEFAULT '',
    remote_task_id TEXT,
    params_json TEXT NOT NULL DEFAULT '{}',
    request_payload_json TEXT NOT NULL DEFAULT '{}',
    input_files_json TEXT NOT NULL DEFAULT '{}',
    output_files_json TEXT NOT NULL DEFAULT '[]',
    error_message TEXT,
    elapsed_ms INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_debug_runs_session ON debug_runs(session_id, created_at DESC);

CREATE TABLE IF NOT EXISTS generation_presets (
    provider TEXT NOT NULL,
    species TEXT NOT NULL,
    preset TEXT NOT NULL,
    params_json TEXT NOT NULL,
    PRIMARY KEY (provider, species, preset)
);

CREATE TABLE IF NOT EXISTS named_generation_options (
    provider TEXT NOT NULL,
    species TEXT NOT NULL,
    preset TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    value_json TEXT NOT NULL,
    PRIMARY KEY (provider, species, preset, kind, name)
);

CREATE TABLE IF NOT EXISTS production_providers (
    scene TEXT NOT NULL PRIMARY KEY CHECK (scene IN ('wallpaper', 'desktop')),
    provider TEXT NOT NULL CHECK (provider IN ('comfyui', 'kling'))
);

CREATE TABLE IF NOT EXISTS desktop_jobs (
    session_id TEXT NOT NULL,
    pet_id TEXT NOT NULL,
    id TEXT NOT NULL UNIQUE,
    request_key TEXT NOT NULL,
    species TEXT NOT NULL,
    provider TEXT NOT NULL CHECK (provider IN ('comfyui', 'kling')),
    generation_presets_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'ready', 'failed')),
    completed_steps INTEGER NOT NULL DEFAULT 0,
    published_id TEXT,
    error_message TEXT,
    PRIMARY KEY (session_id, pet_id)
);
"""


def _row_to_pet(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "species": row["species"],
        "name": row["name"],
        "gender": row["gender"],
        "breed": row["breed"],
        "original_photo_path": row["original_photo_path"],
        "active_version_id": row["active_version_id"],
        "latest_job_id": row["latest_job_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_job(row: sqlite3.Row) -> dict:
    # 等待装扮时仍占用同一个任务 ID，独立阶段避免改写旧 SQLite 的状态约束。
    public_status = {"decoration": "awaiting_decoration", "cancelled": "cancelled"}.get(
        row["stage"], row["status"]
    )
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "pet_id": row["pet_id"],
        "idempotency_key": row["idempotency_key"],
        "provider": row["provider"],
        "status": public_status,
        "stage": row["stage"],
        "progress": row["progress"],
        "photo_path": row["photo_path"],
        "remote_tasks": json.loads(row["remote_tasks_json"]),
        "mock_options": json.loads(row["mock_options_json"]),
        "generation_config": json.loads(row["generation_config_json"]),  # 提交时冻结的生成参数。
        "staged": bool(row["staged"]),  # 旧任务仍走原有的一次生成流程。
        "portrait_path": row["portrait_path"],
        "decoration": json.loads(row["decoration_json"]) if row["decoration_json"] else None,
        "version_id": row["version_id"],
        "error_message": row["error_message"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_version(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "pet_id": row["pet_id"],
        "job_id": row["job_id"],
        "version_number": row["version_number"],
        "idle_image_path": row["idle_image_path"],
        "idle_meta": json.loads(row["idle_meta_json"]),
        "actions": json.loads(row["actions_json"]),
        "validated": bool(row["validated"]),
        "created_at": row["created_at"],
    }


def _row_to_debug_run(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "provider": row["provider"],
        "media_type": row["media_type"],
        "preset_label": row["preset_label"],
        "status": row["status"],
        "stage": row["stage"],
        "progress": row["progress"],
        "endpoint": row["endpoint"],
        "remote_task_id": row["remote_task_id"],
        "params": json.loads(row["params_json"]),
        "request_payload": json.loads(row["request_payload_json"]),
        "input_files": json.loads(row["input_files_json"]),
        "output_files": json.loads(row["output_files_json"]),
        "error_message": row["error_message"],
        "elapsed_ms": row["elapsed_ms"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class GenerationKeyConflict(Exception):
    """表示幂等键已存在，job 保存当前会话中占用该键的任务。"""

    def __init__(self, job: dict):
        super().__init__("生成任务幂等键已存在")
        self.job = job


class DemoDatabase:
    """线程安全的 SQLite 状态仓库。"""

    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)
            job_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(generation_jobs)")}
            for name, definition in (
                ("generation_config_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("staged", "INTEGER NOT NULL DEFAULT 0"),
                ("portrait_path", "TEXT"),
                ("decoration_json", "TEXT"),
            ):
                if name not in job_columns:
                    self._conn.execute(f"ALTER TABLE generation_jobs ADD COLUMN {name} {definition}")
            desktop_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(desktop_jobs)")}
            if "generation_presets_json" not in desktop_columns:
                self._conn.execute("ALTER TABLE desktop_jobs ADD COLUMN generation_presets_json TEXT NOT NULL DEFAULT '{}'")

    def get_production_providers(self) -> dict[str, str]:
        """读取已从调试台设置的实际供应商，返回以场景为键的映射。"""
        with self._lock:
            return {
                row["scene"]: row["provider"]
                for row in self._conn.execute("SELECT scene, provider FROM production_providers")
            }

    def save_production_provider(self, scene: str, provider: str) -> None:
        """将指定场景 scene 的实际供应商设为 provider，无返回值。"""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO production_providers (scene, provider) VALUES (?, ?) "
                "ON CONFLICT(scene) DO UPDATE SET provider = excluded.provider",
                (scene, provider),
            )

    def get_generation_presets(self, provider: str, species: str) -> dict:
        """一次读取指定供应商和物种的所有已保存参数，返回按用途索引的快照。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT preset, params_json FROM generation_presets WHERE provider = ? AND species = ?",
                (provider, species),
            ).fetchall()
        return {row["preset"]: json.loads(row["params_json"]) for row in rows}

    def update_generation_params(
        self, provider: str, species: str, preset: str, update: Callable[[dict], dict],
    ) -> None:
        """对指定供应商、物种和用途的参数应用 update，空结果清理记录，校验失败时回滚。"""
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT params_json FROM generation_presets WHERE provider = ? AND species = ? AND preset = ?",
                (provider, species, preset),
            ).fetchone()
            params = update(json.loads(row["params_json"]) if row else {})
            if not params:
                self._conn.execute(
                    "DELETE FROM generation_presets WHERE provider = ? AND species = ? AND preset = ?",
                    (provider, species, preset),
                )
            else:
                self._conn.execute(
                    "INSERT INTO generation_presets VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(provider, species, preset) DO UPDATE SET params_json = excluded.params_json",
                    (provider, species, preset, json.dumps(params, ensure_ascii=False)),
                )

    def get_named_generation_params(self, provider: str, species: str, preset: str) -> dict:
        """返回指定供应商、物种和用途下按名称索引的参数。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, value_json FROM named_generation_options "
                "WHERE provider = ? AND species = ? AND preset = ? AND kind = 'params' ORDER BY name",
                (provider, species, preset),
            ).fetchall()
        return {row["name"]: json.loads(row["value_json"]) for row in rows}

    def save_named_generation_params(
        self, provider: str, species: str, preset: str, name: str, value: dict,
    ) -> None:
        """保存指定范围内的命名参数 value，同名时更新内容。"""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO named_generation_options VALUES (?, ?, ?, 'params', ?, ?) "
                "ON CONFLICT(provider, species, preset, kind, name) DO UPDATE SET value_json = excluded.value_json",
                (provider, species, preset, name, json.dumps(value, ensure_ascii=False)),
            )

    def migrate_prompt_settings(self, save: Callable[[dict, dict], None]) -> None:
        """将旧生效和命名提示词交给 save 持久化，成功后移除已转移的配置字段。"""
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            active = {}
            for row in self._conn.execute(
                "SELECT provider, species, preset, params_json FROM generation_presets "
                "WHERE json_type(params_json, '$.prompt') = 'text'"
            ):
                scope = prompt_scope(row["provider"], row["species"], row["preset"])
                active[scope] = {key: value for key, value in json.loads(row["params_json"]).items() if key in PROMPT_FIELDS}
            named = {}
            for row in self._conn.execute(
                "SELECT provider, species, preset, name, value_json FROM named_generation_options WHERE kind = 'prompt'"
            ):
                scope = prompt_scope(row["provider"], row["species"], row["preset"])
                named.setdefault(scope, {})[row["name"]] = json.loads(row["value_json"])
            save(active, named)
            if active:
                self._conn.execute(
                    "UPDATE generation_presets SET params_json = json_remove(params_json, '$.prompt', '$.background') "
                    "WHERE json_type(params_json, '$.prompt') = 'text'"
                )
                self._conn.execute("DELETE FROM generation_presets WHERE params_json = '{}'")
            if named:
                self._conn.execute("DELETE FROM named_generation_options WHERE kind = 'prompt'")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def create_pet(
        self,
        session_id: str,
        species: str,
        name: str,
        gender: str = "未设置",
        breed: str = "",
    ) -> dict:
        pet_id = uuid.uuid4().hex
        ts = now_iso()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO pets (id, session_id, species, name, gender, breed, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pet_id, session_id, species, name, gender, breed, ts, ts),
            )
            row = self._conn.execute("SELECT * FROM pets WHERE id = ?", (pet_id,)).fetchone()
        assert row is not None
        return _row_to_pet(row)

    def get_pet(self, session_id: str, pet_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM pets WHERE id = ? AND session_id = ?", (pet_id, session_id)
            ).fetchone()
        return _row_to_pet(row) if row else None

    def get_pet_any(self, pet_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM pets WHERE id = ?", (pet_id,)).fetchone()
        return _row_to_pet(row) if row else None

    def list_pets(self, session_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM pets WHERE session_id = ? ORDER BY created_at ASC", (session_id,)
            ).fetchall()
        return [_row_to_pet(r) for r in rows]

    def update_pet(
        self,
        session_id: str,
        pet_id: str,
        *,
        name: str | None = None,
        gender: str | None = None,
        breed: str | None = None,
    ) -> dict | None:
        with self._lock, self._conn:
            current = self._conn.execute(
                "SELECT * FROM pets WHERE id = ? AND session_id = ?", (pet_id, session_id)
            ).fetchone()
            if not current:
                return None
            new_name = name if name is not None else current["name"]
            new_gender = gender if gender is not None else current["gender"]
            new_breed = breed if breed is not None else current["breed"]
            ts = now_iso()
            self._conn.execute(
                "UPDATE pets SET name = ?, gender = ?, breed = ?, updated_at = ? WHERE id = ?",
                (new_name, new_gender, new_breed, ts, pet_id),
            )
            row = self._conn.execute("SELECT * FROM pets WHERE id = ?", (pet_id,)).fetchone()
        return _row_to_pet(row) if row else None

    def delete_pet(self, session_id: str, pet_id: str) -> dict | None:
        """删除宠物档案并级联清理其任务、版本和当前壁纸记录，返回待清理的任务与文件路径。"""
        with self._lock, self._conn:
            pet_row = self._conn.execute(
                "SELECT id, original_photo_path FROM pets WHERE id = ? AND session_id = ?",
                (pet_id, session_id),
            ).fetchone()
            if not pet_row:
                return None
            job_rows = self._conn.execute(
                "SELECT * FROM generation_jobs WHERE pet_id = ?",
                (pet_id,),
            ).fetchall()
            current_row = self._conn.execute(
                "SELECT pet_id FROM current_wallpapers WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            self._conn.execute(
                "DELETE FROM pets WHERE id = ? AND session_id = ?",
                (pet_id, session_id),
            )
        photo_paths = list({
            path for path in (pet_row["original_photo_path"], *(row["photo_path"] for row in job_rows)) if path
        })
        return {
            "pet_id": pet_id,
            "job_ids": [row["id"] for row in job_rows],
            "jobs": [_row_to_job(row) for row in job_rows],
            "photo_paths": photo_paths,
            "was_current": bool(current_row and current_row["pet_id"] == pet_id),
        }

    def set_pet_original_photo(self, pet_id: str, photo_path: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE pets SET original_photo_path = ?, updated_at = ? WHERE id = ?",
                (photo_path, now_iso(), pet_id),
            )

    def get_job_by_idempotency(self, session_id: str, idempotency_key: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM generation_jobs WHERE session_id = ? AND idempotency_key = ?",
                (session_id, idempotency_key),
            ).fetchone()
        return _row_to_job(row) if row else None

    def create_generation_job(
        self,
        session_id: str,
        pet_id: str,
        idempotency_key: str,
        provider: str,
        photo_path: str,
        mock_options: dict | None = None,
        generation_config: dict | None = None,
        *,
        staged: bool = False,
        portrait_path: str | None = None,
        decoration: dict | None = None,
    ) -> dict:
        """保存会话、宠物、照片和生成参数，返回排队任务；重试可传入已有正面照与装扮。

        幂等键已存在时抛出 GenerationKeyConflict，保留原任务及宠物档案。
        """
        job_id = uuid.uuid4().hex
        ts = now_iso()
        with self._lock, self._conn:
            inserted = self._conn.execute(
                """
                INSERT INTO generation_jobs (
                    id, session_id, pet_id, idempotency_key, provider, status, stage, progress,
                    photo_path, remote_tasks_json, mock_options_json, generation_config_json,
                    staged, portrait_path, decoration_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'queued', 'queued', 0, ?, '{}', ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, idempotency_key) DO NOTHING
                """,
                (
                    job_id,
                    session_id,
                    pet_id,
                    idempotency_key,
                    provider,
                    photo_path,
                    json.dumps(mock_options or {}, ensure_ascii=False),
                    json.dumps(generation_config or {}, ensure_ascii=False),
                    int(staged),
                    portrait_path,
                    json.dumps(decoration) if decoration is not None else None,
                    ts,
                    ts,
                ),
            )
            if inserted.rowcount == 0:
                existing = self.get_job_by_idempotency(session_id, idempotency_key)
                assert existing is not None
                raise GenerationKeyConflict(existing)
            self._conn.execute(
                "UPDATE pets SET latest_job_id = ?, original_photo_path = ?, updated_at = ? WHERE id = ?",
                (job_id, photo_path, ts, pet_id),
            )
            row = self._conn.execute("SELECT * FROM generation_jobs WHERE id = ?", (job_id,)).fetchone()
        assert row is not None
        return _row_to_job(row)

    def get_job(self, session_id: str, job_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM generation_jobs WHERE id = ? AND session_id = ?", (job_id, session_id)
            ).fetchone()
        return _row_to_job(row) if row else None

    def get_job_any(self, job_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM generation_jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_job(row) if row else None

    def list_jobs(self, session_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM generation_jobs WHERE session_id = ? ORDER BY created_at DESC LIMIT 50",
                (session_id,),
            ).fetchall()
        return [_row_to_job(r) for r in rows]

    def list_incomplete_jobs(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM generation_jobs WHERE status IN ('queued', 'generating') "
                "AND stage != 'decoration' ORDER BY created_at ASC"
            ).fetchall()
        return [_row_to_job(r) for r in rows]

    def finish_portrait(self, job_id: str, portrait_path: str) -> None:
        """为 job_id 保存已验收的正面照路径，并暂停至用户确认装扮。"""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE generation_jobs SET portrait_path = ?, stage = 'decoration', progress = 100, updated_at = ? "
                "WHERE id = ? AND status = 'generating'",
                (portrait_path, now_iso(), job_id),
            )

    def confirm_decorations(self, session_id: str, choices: dict[str, dict]) -> list[dict]:
        """原子确认一个会话内的整批装扮，返回确认后的任务；相同选择可重复提交。"""
        with self._lock, self._conn:
            for job_id, decoration in choices.items():
                job = self.get_job(session_id, job_id)
                if not job:
                    raise LookupError("生成任务不存在")
                if job["decoration"] == decoration:
                    continue
                if job["status"] != "awaiting_decoration":
                    raise ValueError("任务未等待确认，或已确认其他装扮")
                self._conn.execute(
                    "UPDATE generation_jobs SET decoration_json = ?, status = 'queued', stage = 'queued', "
                    "progress = 0, updated_at = ? WHERE id = ?",
                    (json.dumps(decoration), now_iso(), job_id),
                )
            return [self.get_job(session_id, job_id) for job_id in choices]

    def cancel_decoration_jobs(self, session_id: str, job_ids: list[str]) -> tuple[list[dict], list[dict]]:
        """取消尚未确认的正面照任务，返回新状态及取消前仍需通知供应商的任务。"""
        active = []
        with self._lock, self._conn:
            for job_id in job_ids:
                job = self.get_job(session_id, job_id)
                if not job:
                    raise LookupError("生成任务不存在")
                if not job["staged"] or job["decoration"] is not None:
                    raise ValueError("已提交动画生成的任务不能在装扮页取消")
                if job["status"] == "cancelled":
                    continue
                if job["status"] in {"queued", "generating"}:
                    active.append(job)
                self._conn.execute(
                    "UPDATE generation_jobs SET status = 'failed', stage = 'cancelled', "
                    "error_message = NULL, updated_at = ? WHERE id = ?", (now_iso(), job_id)
                )
            return [self.get_job(session_id, job_id) for job_id in job_ids], active

    def update_job_progress(
        self,
        job_id: str,
        *,
        status: str | None = None,
        stage: str | None = None,
        progress: int | None = None,
        remote_tasks: dict | None = None,
    ) -> dict | None:
        with self._lock, self._conn:
            current = self._conn.execute("SELECT * FROM generation_jobs WHERE id = ?", (job_id,)).fetchone()
            if not current:
                return None
            new_status = status if status is not None else current["status"]
            new_stage = stage if stage is not None else current["stage"]
            new_progress = progress if progress is not None else current["progress"]
            new_remote = (
                json.dumps(remote_tasks, ensure_ascii=False)
                if remote_tasks is not None
                else current["remote_tasks_json"]
            )
            self._conn.execute(
                """
                UPDATE generation_jobs
                SET status = ?, stage = ?, progress = ?, remote_tasks_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_status, new_stage, new_progress, new_remote, now_iso(), job_id),
            )
            row = self._conn.execute("SELECT * FROM generation_jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_job(row) if row else None

    def fail_job(
        self,
        job_id: str,
        *,
        stage: str | None = None,
        error_message: str,
        remote_tasks: dict | None = None,
    ) -> dict | None:
        with self._lock, self._conn:
            current = self._conn.execute("SELECT * FROM generation_jobs WHERE id = ?", (job_id,)).fetchone()
            if not current:
                return None
            new_stage = stage if stage is not None else current["stage"]
            new_remote = (
                json.dumps(remote_tasks, ensure_ascii=False)
                if remote_tasks is not None
                else current["remote_tasks_json"]
            )
            self._conn.execute(
                """
                UPDATE generation_jobs
                SET status = 'failed', stage = ?, error_message = ?, remote_tasks_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_stage, error_message, new_remote, now_iso(), job_id),
            )
            row = self._conn.execute("SELECT * FROM generation_jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_job(row) if row else None

    def publish_version(
        self,
        job_id: str,
        pet_id: str,
        idle_image_path: str,
        idle_meta: dict,
        actions_meta: dict[str, dict],
        remote_tasks: dict | None = None,
    ) -> dict | None:
        version_id = uuid.uuid4().hex
        ts = now_iso()
        with self._lock, self._conn:
            if not self._conn.execute("SELECT 1 FROM pets WHERE id = ?", (pet_id,)).fetchone():
                return None
            max_row = self._conn.execute(
                "SELECT COALESCE(MAX(version_number), 0) AS max_ver FROM asset_versions WHERE pet_id = ?",
                (pet_id,),
            ).fetchone()
            version_number = int(max_row["max_ver"]) + 1
            self._conn.execute(
                """
                INSERT INTO asset_versions (
                    id, pet_id, job_id, version_number, idle_image_path, idle_meta_json, actions_json, validated, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    version_id,
                    pet_id,
                    job_id,
                    version_number,
                    idle_image_path,
                    json.dumps(idle_meta, ensure_ascii=False),
                    json.dumps(actions_meta, ensure_ascii=False),
                    ts,
                ),
            )
            self._conn.execute(
                "UPDATE pets SET active_version_id = ?, updated_at = ? WHERE id = ?",
                (version_id, ts, pet_id),
            )
            remote_sql = (
                ", remote_tasks_json = ?" if remote_tasks is not None else ""
            )
            params: list = ["ready", "ready", 100, version_id, None, ts]
            if remote_tasks is not None:
                params.append(json.dumps(remote_tasks, ensure_ascii=False))
            params.append(job_id)
            self._conn.execute(
                f"""
                UPDATE generation_jobs
                SET status = ?, stage = ?, progress = ?, version_id = ?, error_message = ?, updated_at = ?
                {remote_sql}
                WHERE id = ?
                """,
                params,
            )
            row = self._conn.execute("SELECT * FROM asset_versions WHERE id = ?", (version_id,)).fetchone()
        assert row is not None
        return _row_to_version(row)

    def get_version(self, version_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM asset_versions WHERE id = ?", (version_id,)).fetchone()
        return _row_to_version(row) if row else None

    def get_version_for_session(self, session_id: str, version_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT v.*
                FROM asset_versions v
                JOIN pets p ON p.id = v.pet_id
                WHERE v.id = ? AND p.session_id = ?
                """,
                (version_id, session_id),
            ).fetchone()
        return _row_to_version(row) if row else None

    def get_current_wallpaper(self, session_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM current_wallpapers WHERE session_id = ?", (session_id,)
            ).fetchone()
        if not row:
            return None
        return {
            "session_id": row["session_id"],
            "pet_id": row["pet_id"],
            "version_id": row["version_id"],
            "updated_at": row["updated_at"],
        }

    def set_current_wallpaper(self, session_id: str, pet_id: str, version_id: str) -> dict:
        ts = now_iso()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO current_wallpapers (session_id, pet_id, version_id, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    pet_id = excluded.pet_id,
                    version_id = excluded.version_id,
                    updated_at = excluded.updated_at
                """,
                (session_id, pet_id, version_id, ts),
            )
        return {
            "session_id": session_id,
            "pet_id": pet_id,
            "version_id": version_id,
            "updated_at": ts,
        }

    def clear_current_wallpaper(self, session_id: str) -> None:
        """清除当前会话保存的自定义壁纸记录，恢复回默认壁纸状态。"""
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM current_wallpapers WHERE session_id = ?", (session_id,))

    def submit_desktop_job(
        self, session_id: str, pet_id: str, job_id: str, request_key: str, species: str, provider: str,
        generation_presets: dict | None = None,
    ) -> dict:
        """为会话和宠物创建生成任务，重复提交返回原任务，保留上次发布的版本。"""
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO desktop_jobs (session_id, pet_id, id, request_key, species, provider, generation_presets_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (session_id, pet_id) DO UPDATE SET
                    id = excluded.id, request_key = excluded.request_key, species = excluded.species,
                    provider = excluded.provider, generation_presets_json = excluded.generation_presets_json,
                    status = 'queued', completed_steps = 0, error_message = NULL
                WHERE desktop_jobs.status IN ('ready', 'failed') AND desktop_jobs.request_key <> excluded.request_key
                """,
                (session_id, pet_id, job_id, request_key, species, provider,
                 json.dumps(generation_presets or {}, ensure_ascii=False)),
            )
            row = self._conn.execute(
                "SELECT * FROM desktop_jobs WHERE session_id = ? AND pet_id = ?", (session_id, pet_id),
            ).fetchone()
        return dict(row)

    def list_desktop_jobs(self, session_id: str | None = None) -> list[dict]:
        """返回指定会话桌宠任务。未指定会话时返回服务重启后要恢复的任务。"""
        with self._lock:
            if session_id is None:
                rows = self._conn.execute("SELECT * FROM desktop_jobs WHERE status IN ('queued', 'running')").fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM desktop_jobs WHERE session_id = ?", (session_id,)).fetchall()
        return [dict(row) for row in rows]

    def update_desktop_job(self, job_id: str, status: str, completed_steps: int, error: str | None = None) -> None:
        """按任务 ID 写入进度，状态 ready 时同时切换已发布版本。"""
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE desktop_jobs SET status = ?, completed_steps = ?, error_message = ?,
                    published_id = CASE WHEN ? = 'ready' THEN id ELSE published_id END
                WHERE id = ?
                """,
                (status, completed_steps, error, status, job_id),
            )

    def delete_desktop_job(self, session_id: str, pet_id: str) -> None:
        """清理会话中已删除宠物的桌宠任务。"""
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM desktop_jobs WHERE session_id = ? AND pet_id = ?", (session_id, pet_id))

    def create_debug_run(
        self,
        *,
        run_id: str,
        session_id: str,
        provider: str,
        media_type: str,
        preset_label: str,
        endpoint: str,
        params: dict,
        input_files: dict,
    ) -> dict:
        """创建一条新的调试生成任务记录。"""
        ts = now_iso()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO debug_runs (
                    id, session_id, provider, media_type, preset_label, status, stage, progress,
                    endpoint, params_json, request_payload_json, input_files_json, output_files_json,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'queued', 'queued', 0, ?, ?, '{}', ?, '[]', ?, ?)
                """,
                (
                    run_id,
                    session_id,
                    provider,
                    media_type,
                    preset_label,
                    endpoint,
                    json.dumps(params, ensure_ascii=False),
                    json.dumps(input_files, ensure_ascii=False),
                    ts,
                    ts,
                ),
            )
            row = self._conn.execute("SELECT * FROM debug_runs WHERE id = ?", (run_id,)).fetchone()
        assert row is not None
        return _row_to_debug_run(row)

    def get_debug_run(self, session_id: str, run_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM debug_runs WHERE id = ? AND session_id = ?", (run_id, session_id)
            ).fetchone()
        return _row_to_debug_run(row) if row else None

    def get_debug_run_any(self, run_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM debug_runs WHERE id = ?", (run_id,)).fetchone()
        return _row_to_debug_run(row) if row else None

    def list_debug_runs(self, session_id: str, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM debug_runs WHERE session_id = ? ORDER BY created_at DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return [_row_to_debug_run(r) for r in rows]

    def list_incomplete_debug_runs(self) -> list[dict]:
        """读取所有待恢复的调试任务，无需参数，按创建时间返回任务列表。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM debug_runs WHERE status IN ('queued', 'running') ORDER BY created_at, id"
            ).fetchall()
        return [_row_to_debug_run(row) for row in rows]

    def update_debug_run(
        self,
        run_id: str,
        *,
        status: str | None = None,
        stage: str | None = None,
        progress: int | None = None,
        endpoint: str | None = None,
        remote_task_id: str | None = None,
        request_payload: dict | None = None,
        output_files: list[dict] | None = None,
        error_message: str | None = ...,  # type: ignore[assignment]
        elapsed_ms: int | None = None,
    ) -> dict | None:
        with self._lock, self._conn:
            current = self._conn.execute("SELECT * FROM debug_runs WHERE id = ?", (run_id,)).fetchone()
            if not current:
                return None
            new_status = status if status is not None else current["status"]
            new_stage = stage if stage is not None else current["stage"]
            new_progress = progress if progress is not None else current["progress"]
            new_endpoint = endpoint if endpoint is not None else current["endpoint"]
            new_remote_id = remote_task_id if remote_task_id is not None else current["remote_task_id"]
            new_payload = (
                json.dumps(request_payload, ensure_ascii=False)
                if request_payload is not None
                else current["request_payload_json"]
            )
            new_outputs = (
                json.dumps(output_files, ensure_ascii=False)
                if output_files is not None
                else current["output_files_json"]
            )
            new_error = current["error_message"] if error_message is ... else error_message
            new_elapsed = elapsed_ms if elapsed_ms is not None else current["elapsed_ms"]
            self._conn.execute(
                """
                UPDATE debug_runs
                SET status = ?, stage = ?, progress = ?, endpoint = ?, remote_task_id = ?,
                    request_payload_json = ?, output_files_json = ?, error_message = ?,
                    elapsed_ms = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_status,
                    new_stage,
                    new_progress,
                    new_endpoint,
                    new_remote_id,
                    new_payload,
                    new_outputs,
                    new_error,
                    new_elapsed,
                    now_iso(),
                    run_id,
                ),
            )
            row = self._conn.execute("SELECT * FROM debug_runs WHERE id = ?", (run_id,)).fetchone()
        return _row_to_debug_run(row) if row else None

    def delete_debug_run(self, session_id: str, run_id: str) -> dict | None:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM debug_runs WHERE id = ? AND session_id = ?", (run_id, session_id)
            ).fetchone()
            if not row:
                return None
            self._conn.execute("DELETE FROM debug_runs WHERE id = ? AND session_id = ?", (run_id, session_id))
        return _row_to_debug_run(row)
