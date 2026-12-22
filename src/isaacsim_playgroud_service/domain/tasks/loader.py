"""任务加载器：扫描 ``tasks/**/*.yaml``，按 mtime 缓存解析结果并汇总校验状态。

目录约定（见 ``tasks/README.md``）：
- 递归扫描 ``*.yaml|*.yml``；忽略 ``_`` 与 ``.`` 前缀路径段与 ``schema/``；
- ``tasks/macros/**/*.yaml`` 为跨任务共享宏（``macro_loader`` 解析）；
- 坏文件只影响自身：摘要中返回 ``valid=false`` 与 ``errors``。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from fastapi import HTTPException
from pydantic import ValidationError

from ...config import tasks_dir
from ..store import state
from .models import MacroSpec, TaskDefinition, TaskListResponse, TaskSummary
from .planner import build_plan, validate_task


def _pydantic_errors(exc: ValidationError) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    for item in exc.errors():
        location = ".".join(str(part) for part in item.get("loc", ())) or "$"
        errors.append(
            {
                "path": location,
                "code": str(item.get("type") or "validation_error"),
                "message": str(item.get("msg") or "参数校验失败"),
            }
        )
    return errors


def parse_task_yaml(text: str) -> tuple[TaskDefinition | None, list[dict[str, str]]]:
    """解析并 schema 校验任务 YAML；返回 (定义, 错误列表)。"""
    try:
        payload = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return None, [
            {"path": "$", "code": "yaml_error", "message": f"YAML 解析失败: {exc}"}
        ]
    if not isinstance(payload, dict):
        return None, [
            {"path": "$", "code": "invalid_task", "message": "任务文件顶层必须是对象"}
        ]
    try:
        return TaskDefinition.model_validate(payload), []
    except ValidationError as exc:
        return None, _pydantic_errors(exc)


def parse_macros_yaml(path: Path) -> tuple[dict[str, MacroSpec], list[dict[str, str]]]:
    """解析共享宏文件：支持 ``{macros: {name: MacroSpec}}`` 或直接 ``{name: MacroSpec}``。"""
    errors: list[dict[str, str]] = []
    macros: dict[str, MacroSpec] = {}
    rel = path.name
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return {}, [_err(f"macros/{rel}", "yaml_error", f"共享宏解析失败: {exc}")]
    if not isinstance(payload, dict):
        return {}, [_err(f"macros/{rel}", "invalid_macro", "共享宏文件顶层必须是对象")]
    raw = payload.get("macros") if isinstance(payload.get("macros"), dict) else payload
    for name, body in raw.items():
        key = str(name)
        if key in {"schema", "description", "name"} and not isinstance(body, dict):
            continue
        if not isinstance(body, dict):
            errors.append(_err(f"macros/{rel}.{key}", "invalid_macro", "宏定义必须是对象"))
            continue
        try:
            macros[key] = MacroSpec.model_validate(body)
        except ValidationError as exc:
            for item in _pydantic_errors(exc):
                errors.append(
                    _err(f"macros/{rel}.{key}.{item['path']}", item["code"], item["message"])
                )
    return macros, errors


def _err(path: str, code: str, message: str) -> dict[str, str]:
    return {"path": path, "code": code, "message": message}


def _skip_path(relative: Path) -> bool:
    for part in relative.parts:
        if part.startswith((".", "_")):
            return True
    return False


@dataclass
class LoadedTask:
    task_id: str
    file: str
    path: Path
    raw_text: str = ""
    definition: TaskDefinition | None = None
    schema_errors: list[dict[str, str]] = field(default_factory=list)


@dataclass
class _CacheEntry:
    mtime_ns: int
    size: int
    loaded: LoadedTask


class TaskLoader:
    """任务文件扫描 + 解析缓存（线程安全）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache: dict[Path, _CacheEntry] = {}
        self._macro_cache: dict[Path, tuple[int, int, dict[str, MacroSpec], list[dict[str, str]]]] = {}

    # ------------------------------------------------------------------
    # 目录与缓存
    # ------------------------------------------------------------------
    def directory(self) -> Path:
        return tasks_dir()

    def _relative(self, path: Path, base: Path) -> str:
        try:
            return path.relative_to(base).as_posix()
        except ValueError:
            return path.as_posix()

    def _iter_task_files(self, base: Path) -> list[Path]:
        if not base.is_dir():
            return []
        files: list[Path] = []
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in {".yaml", ".yml"}:
                continue
            relative = path.relative_to(base)
            if _skip_path(relative):
                continue
            if relative.parts and relative.parts[0] == "schema":
                continue
            if relative.parts and relative.parts[0] == "macros":
                continue
            files.append(path)
        return files

    def _read_entry(self, path: Path, base: Path) -> LoadedTask:
        stat = path.stat()
        with self._lock:
            cached = self._cache.get(path)
            if cached is not None and cached.mtime_ns == stat.st_mtime_ns and cached.size == stat.st_size:
                return cached.loaded
        relative = self._relative(path, base)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            loaded = LoadedTask(
                task_id="",
                file=relative,
                path=path,
                schema_errors=[_err("$", "read_error", f"读取失败: {exc}")],
            )
        else:
            defn, errors = parse_task_yaml(text)
            loaded = LoadedTask(
                task_id=defn.id if defn is not None else "",
                file=relative,
                path=path,
                raw_text=text,
                definition=defn,
                schema_errors=errors,
            )
        with self._lock:
            self._cache[path] = _CacheEntry(mtime_ns=stat.st_mtime_ns, size=stat.st_size, loaded=loaded)
        return loaded

    def shared_macros(self, base: Path | None = None) -> tuple[dict[str, MacroSpec], list[dict[str, str]]]:
        """读取 ``<tasks>/macros/**/*.yaml`` 共享宏；按 mtime 缓存。"""
        root = base or self.directory()
        macros_dir = root / "macros"
        macros: dict[str, MacroSpec] = {}
        errors: list[dict[str, str]] = []
        if not macros_dir.is_dir():
            return macros, errors
        for path in sorted(macros_dir.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in {".yaml", ".yml"}:
                continue
            relative = path.relative_to(macros_dir)
            if _skip_path(relative):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            with self._lock:
                cached = self._macro_cache.get(path)
                if cached is None or cached[0] != stat.st_mtime_ns or cached[1] != stat.st_size:
                    parsed = parse_macros_yaml(path)
                    cached = (stat.st_mtime_ns, stat.st_size, parsed[0], parsed[1])
                    self._macro_cache[path] = cached
            file_macros, file_errors = cached[2], cached[3]
            for name, spec in file_macros.items():
                if name in macros:
                    errors.append(
                        _err(f"macros/{relative.as_posix()}", "duplicate_macro", f"共享宏重名: {name}")
                    )
                    continue
                macros[name] = spec
            errors.extend(file_errors)
        return macros, errors

    # ------------------------------------------------------------------
    # 校验与查询
    # ------------------------------------------------------------------
    def _session_view(self, session_id: str) -> tuple[set[str] | None, bool | None]:
        cfg = None
        try:
            cfg = state.get(session_id)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            # 会话尚未创建（或不在当前 sessions 目录）：不因引用会话命令报错。
            return None, None
        assert cfg is not None
        return {item.id for item in cfg.commands}, True

    def _summarize(
        self,
        loaded: LoadedTask,
        *,
        shared: dict[str, MacroSpec],
        macro_errors: list[dict[str, str]],
        seen_ids: set[str],
    ) -> TaskSummary:
        defn = loaded.definition
        if defn is None:
            return TaskSummary(
                id=loaded.task_id,
                file=loaded.file,
                valid=False,
                errors=list(loaded.schema_errors),
            )
        session_commands, session_exists = self._session_view(defn.session.id)
        result = validate_task(
            defn,
            session_commands=session_commands,
            shared_macros=shared,
            session_exists=session_exists,
        )
        errors = list(result["errors"])
        warnings = list(result["warnings"])
        if macro_errors:
            errors.extend(macro_errors)
        return TaskSummary(
            id=defn.id,
            name=defn.name,
            description=defn.description,
            tags=list(defn.tags),
            version=defn.version,
            session=defn.session.id,
            inputs={name: spec.model_dump() for name, spec in defn.inputs.items()},
            file=loaded.file,
            valid=not errors,
            errors=errors,
            warnings=warnings,
        )

    def scan(self) -> list[tuple[LoadedTask, TaskSummary]]:
        base = self.directory()
        shared, macro_errors = self.shared_macros(base)
        seen: set[str] = set()
        results: list[tuple[LoadedTask, TaskSummary]] = []
        for path in self._iter_task_files(base):
            try:
                loaded = self._read_entry(path, base)
            except OSError:
                continue
            summary = self._summarize(
                loaded, shared=shared, macro_errors=macro_errors, seen_ids=seen
            )
            if loaded.definition is not None:
                # 只有首次出现的 id 才登记；后续重复项由 duplicate_task_id 报错。
                if summary.id not in seen:
                    seen.add(summary.id)
                else:
                    summary = summary.model_copy(
                        update={
                            "valid": False,
                            "errors": [
                                *summary.errors,
                                _err("id", "duplicate_task_id", f"任务 id 重复: {summary.id}"),
                            ],
                        }
                    )
            results.append((loaded, summary))
        results.sort(key=lambda item: (item[1].id or "~", item[1].file))
        return results

    def list_tasks(self) -> TaskListResponse:
        base = self.directory()
        items = [summary for _loaded, summary in self.scan()]
        return TaskListResponse(directory=str(base), tasks=items)

    def loaded_tasks(self) -> dict[str, LoadedTask]:
        mapping: dict[str, LoadedTask] = {}
        for loaded, summary in self.scan():
            if not summary.id or summary.id in mapping:
                continue
            mapping[summary.id] = loaded
        return mapping

    def find(self, task_id: str) -> tuple[LoadedTask, TaskSummary] | None:
        matches = [
            (loaded, summary)
            for loaded, summary in self.scan()
            if summary.id == task_id
        ]
        if not matches:
            return None
        return matches[0]

    def get(self, task_id: str) -> tuple[LoadedTask, TaskSummary]:
        found = self.find(task_id)
        if found is None:
            raise HTTPException(status_code=404, detail=f"未知任务: {task_id}")
        return found

    def evaluate(
        self,
        defn: TaskDefinition,
        *,
        inputs: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """对任意 TaskDefinition 做完整校验（含输入、会话与共享宏），带展开后计划。"""
        base = self.directory()
        shared, macro_errors = self.shared_macros(base)
        session = session_id or defn.session.id
        session_commands, session_exists = self._session_view(session)
        result = validate_task(
            defn,
            session_commands=session_commands,
            shared_macros=shared,
            session_exists=session_exists,
            inputs=inputs,
        )
        errors = list(result["errors"])
        if macro_errors:
            errors.extend(macro_errors)
        return {
            "valid": not errors,
            "errors": errors,
            "warnings": list(result["warnings"]),
            "inputs": result["inputs"],
            "plan": build_plan(defn, shared),
        }

    def validate_yaml(
        self,
        task_yaml: str,
        *,
        inputs: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        defn, schema_errors = parse_task_yaml(task_yaml)
        if defn is None:
            return {
                "valid": False,
                "errors": schema_errors,
                "warnings": [],
                "inputs": {},
                "plan": [],
            }
        return self.evaluate(defn, inputs=inputs, session_id=session_id)

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
            self._macro_cache.clear()


#: 进程内单例；目录来自 config.tasks_dir()（环境变量可覆盖，便于测试）。
task_loader = TaskLoader()


def now_ms() -> int:
    return int(time.time() * 1000)
