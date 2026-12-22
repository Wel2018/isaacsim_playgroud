"""USD Prim 树只读解析。

优先使用当前解释器里的 ``pxr``；没有时调用 Isaac Sim 自带的 Python
（Linux 为 ``python.sh``，Windows 为 ``kit/python/python.exe`` + ``extscache`` 动态库路径），
最后对 ``.usda`` 文本文件提供轻量正则解析兜底。解析结果只读，不修改 USD 文件。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from ..config import is_windows, isaac_root

MAX_PRIMS = 4000
_MARKER = "__USD_TREE_JSON__"
_CACHE_LIMIT = 32
_CACHE: dict[tuple[str, float, int], dict[str, Any]] = {}

_PXR_SCRIPT = r'''
import json
import sys
from pxr import Usd

MAX = int(sys.argv[2]) if len(sys.argv) > 2 else 4000
stage = Usd.Stage.Open(sys.argv[1])
count = 0
truncated = False

def walk(prim):
    global count, truncated
    count += 1
    if count > MAX:
        truncated = True
        return None
    node = {
        "path": str(prim.GetPath()),
        "name": prim.GetName(),
        "type": prim.GetTypeName() or "",
        "children": [],
    }
    for child in prim.GetChildren():
        item = walk(child)
        if item is None:
            break
        node["children"].append(item)
    return node

root = {"path": "/", "name": "", "type": "", "children": []}
for child in stage.GetPseudoRoot().GetChildren():
    item = walk(child)
    if item is None:
        break
    root["children"].append(item)
print("__USD_TREE_JSON__" + json.dumps({
    "root": root,
    "prim_count": min(count, MAX),
    "truncated": truncated,
}))
'''


def _walk_pxr(prim: Any, state: dict[str, Any], max_nodes: int) -> dict[str, Any] | None:
    state["count"] += 1
    if state["count"] > max_nodes:
        state["truncated"] = True
        return None
    node: dict[str, Any] = {
        "path": str(prim.GetPath()),
        "name": prim.GetName(),
        "type": prim.GetTypeName() or "",
        "children": [],
    }
    for child in prim.GetChildren():
        item = _walk_pxr(child, state, max_nodes)
        if item is None:
            break
        node["children"].append(item)
    return node


def _tree_with_local_pxr(usd_path: Path, max_nodes: int) -> dict[str, Any]:
    from pxr import Usd  # type: ignore[import-not-found]

    stage = Usd.Stage.Open(str(usd_path))
    state = {"count": 0, "truncated": False}
    root: dict[str, Any] = {"path": "/", "name": "", "type": "", "children": []}
    for child in stage.GetPseudoRoot().GetChildren():
        item = _walk_pxr(child, state, max_nodes)
        if item is None:
            break
        root["children"].append(item)
    return {
        "root": root,
        "prim_count": min(state["count"], max_nodes),
        "truncated": bool(state["truncated"]),
    }


def _isaac_python_executable(isaac_root: Path) -> Path:
    """Isaac Sim 自带 Python：Windows 用 kit/python/python.exe，其余用 python.sh。"""
    if is_windows():
        return isaac_root / "kit" / "python" / "python.exe"
    return isaac_root / "python.sh"


def _isaac_python_env(isaac_root: Path) -> dict[str, str] | None:
    extscache = isaac_root / "extscache"
    if not extscache.is_dir():
        return None
    libs_dirs = sorted(extscache.glob("omni.usd.libs-*"))
    if not libs_dirs:
        return None
    libs = libs_dirs[0]
    if not (libs / "pxr").is_dir():
        return None
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{libs}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else str(libs)
    lib_bin = str(libs / "bin")
    if is_windows():
        # Windows 从 PATH 查找 pxr 依赖的 DLL；kit 目录提供其余运行库。
        extra_paths = [lib_bin, str(isaac_root / "kit"), str(isaac_root / "kit" / "python")]
        existing_path = env.get("PATH", "")
        env["PATH"] = os.pathsep.join([*extra_paths, existing_path] if existing_path else extra_paths)
    else:
        env["LD_LIBRARY_PATH"] = f"{lib_bin}{os.pathsep}{env['LD_LIBRARY_PATH']}" if env.get("LD_LIBRARY_PATH") else lib_bin
    return env


def _tree_via_isaac_python(usd_path: Path, max_nodes: int) -> dict[str, Any] | None:
    isaac_root_path = Path(isaac_root())
    python_exe = _isaac_python_executable(isaac_root_path)
    env = _isaac_python_env(isaac_root_path)
    if not python_exe.is_file() or env is None:
        return None
    result = subprocess.run(
        [str(python_exe), "-c", _PXR_SCRIPT, str(usd_path), str(max_nodes)],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        check=False,
    )
    for line in reversed((result.stdout or "").splitlines()):
        if line.startswith(_MARKER):
            return json.loads(line[len(_MARKER):])
    detail = (result.stderr or result.stdout or "").strip().splitlines()
    tail = detail[-1] if detail else f"exit={result.returncode}"
    raise RuntimeError(f"Isaac Sim python 解析 USD 失败: {tail}")


_PRIM_LINE = re.compile(
    r'^(?P<indent>\s*)(?:def|over|class)\s+(?:(?P<type>[A-Za-z_][A-Za-z0-9_]*)\s+)?"(?P<name>[^"]+)"'
)


def _tree_from_usda_text(usd_path: Path, max_nodes: int) -> dict[str, Any]:
    """极简 .usda 文本解析：只取 prim 层级，供无 pxr 环境兜底。"""
    root: dict[str, Any] = {"path": "/", "name": "", "type": "", "children": []}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    count = 0
    truncated = False
    for line in usd_path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = _PRIM_LINE.match(line)
        if not match:
            continue
        indent = len(match.group("indent"))
        name = match.group("name")
        while len(stack) > 1 and stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1]
        if count >= max_nodes:
            truncated = True
            break
        count += 1
        parent_path = "" if parent["path"] == "/" else parent["path"]
        node = {
            "path": f"{parent_path}/{name}",
            "name": name,
            "type": match.group("type") or "",
            "children": [],
        }
        parent["children"].append(node)
        stack.append((indent, node))
    return {"root": root, "prim_count": count, "truncated": truncated}


def parse_usd_tree(usd_path: Path, *, max_nodes: int = MAX_PRIMS) -> dict[str, Any]:
    """解析 USD 文件的 Prim 树（带 mtime 缓存）；只读，不修改文件。"""
    resolved = usd_path.resolve()
    stat = resolved.stat()
    key = (str(resolved), stat.st_mtime, stat.st_size)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached

    try:
        result = _tree_with_local_pxr(resolved, max_nodes)
    except ImportError:
        result = None
    if result is None:
        try:
            result = _tree_via_isaac_python(resolved, max_nodes)
        except (RuntimeError, OSError, subprocess.SubprocessError):
            if resolved.suffix.lower() != ".usda":
                raise
            result = _tree_from_usda_text(resolved, max_nodes)

    if len(_CACHE) >= _CACHE_LIMIT:
        _CACHE.clear()
    _CACHE[key] = result
    return result
