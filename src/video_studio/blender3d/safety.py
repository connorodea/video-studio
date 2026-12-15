"""Static AST safety validator for optional Director/LLM-authored Blender (`bpy`) snippets.

Refuses any code that attempts network access, OS/subprocess execution, dynamic code loading,
filesystem writes outside the harness-controlled job directory, or Blender operator calls that
read/write arbitrary paths (`bpy.ops.wm.*`, `bpy.ops.script.*`, `bpy.ops.preferences.*`).
"""

from __future__ import annotations

import ast
from typing import Final

ALLOWED_IMPORTS: Final[frozenset[str]] = frozenset(
    {
        "bpy",
        "bmesh",
        "mathutils",
        "math",
        "random",
        "colorsys",
        "itertools",
        "functools",
        "dataclasses",
        "typing",
    }
)

FORBIDDEN_IMPORTS: Final[frozenset[str]] = frozenset(
    {
        "os",
        "sys",
        "subprocess",
        "shutil",
        "socket",
        "http",
        "urllib",
        "requests",
        "httpx",
        "aiohttp",
        "ftplib",
        "smtplib",
        "ssl",
        "ctypes",
        "importlib",
        "builtins",
        "pathlib",
        "io",
        "tempfile",
        "glob",
        "multiprocessing",
        "threading",
        "asyncio",
        "signal",
        "pty",
        "fcntl",
        "resource",
        "pickle",
        "marshal",
        "shelve",
        "webbrowser",
        "pip",
        "venv",
        "ensurepip",
        "codecs",
        "inspect",
        "gc",
        "code",
        "runpy",
        "popen2",
        "commands",
    }
)

FORBIDDEN_CALL_NAMES: Final[frozenset[str]] = frozenset(
    {
        "open",
        "exec",
        "eval",
        "compile",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "breakpoint",
        "input",
        "memoryview",
    }
)

FORBIDDEN_ATTR_NAMES: Final[frozenset[str]] = frozenset(
    {
        "__subclasses__",
        "__bases__",
        "__mro__",
        "__builtins__",
        "__globals__",
        "__code__",
        "__import__",
        "__loader__",
        "__spec__",
        "__dict__",
        "__class__",
        "system",
        "popen",
        "spawn",
        "spawnl",
        "spawnv",
        "execv",
        "execve",
        "execvp",
        "fork",
        "remove",
        "unlink",
        "rmdir",
        "rename",
        "replace",
        "chmod",
        "chown",
        "symlink",
        "write_bytes",
        "write_text",
        "read_bytes",
        "read_text",
        "save_as_mainfile",
        "save_mainfile",
        "open_mainfile",
        "url_open",
        "append",
        "link",
        "load_factory_startup",
        "addon_enable",
        "addon_install",
    }
)

# Forbidden dotted prefixes under `bpy.ops` or `bpy.data` that touch filesystem/network/system.
FORBIDDEN_DOTTED_PREFIXES: Final[tuple[str, ...]] = (
    "bpy.ops.wm",
    "bpy.ops.script",
    "bpy.ops.preferences",
    "bpy.ops.import_scene",
    "bpy.ops.export_scene",
    "bpy.ops.import_mesh",
    "bpy.ops.export_mesh",
    "bpy.ops.render.render",
    "bpy.ops.render.opengl",
    "bpy.data.libraries.load",
    "bpy.data.libraries.write",
    "bpy.data.images.load",
    "bpy.path",
)


class UnsafeBpyCodeError(ValueError):
    """Raised when custom Blender Python code violates static sandbox rules."""

    def __init__(self, message: str, violations: list[str] | None = None) -> None:
        super().__init__(message)
        self.violations = list(violations or [message])


def _dotted_name(node: ast.AST) -> str | None:
    parts: list[str] = []
    cur: ast.AST = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def validate_bpy_code(code: str, *, max_bytes: int = 64 * 1024) -> None:
    """Validate optional custom bpy code via Python AST; raise `UnsafeBpyCodeError` on any violation."""
    if not isinstance(code, str) or not code.strip():
        raise UnsafeBpyCodeError("custom bpy code must be a non-empty Python snippet")
    encoded = code.encode("utf-8")
    if len(encoded) > max_bytes:
        raise UnsafeBpyCodeError(f"custom bpy code exceeds {max_bytes} byte limit")

    try:
        tree = ast.parse(code, filename="<custom_bpy_code>", mode="exec")
    except SyntaxError as exc:
        raise UnsafeBpyCodeError(f"invalid Python syntax at line {exc.lineno}: {exc.msg}") from exc

    violations: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in FORBIDDEN_IMPORTS or root not in ALLOWED_IMPORTS:
                    violations.append(f"disallowed import {alias.name!r} (line {node.lineno})")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root = mod.split(".", 1)[0]
            if node.level > 0 or root in FORBIDDEN_IMPORTS or root not in ALLOWED_IMPORTS:
                violations.append(f"disallowed from-import {mod!r} (line {node.lineno})")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id in FORBIDDEN_CALL_NAMES:
                    violations.append(f"disallowed builtin call {node.func.id!r} (line {node.lineno})")
                elif node.func.id == "type" and len(node.args) == 3:
                    violations.append(f"disallowed dynamic class creation via 3-arg type() (line {node.lineno})")
            dotted = _dotted_name(node.func)
            if dotted:
                for prefix in FORBIDDEN_DOTTED_PREFIXES:
                    if dotted == prefix or dotted.startswith(prefix + "."):
                        violations.append(f"disallowed Blender/IO call {dotted!r} (line {node.lineno})")
                        break
        elif isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_ATTR_NAMES:
                # Allow list.append() and bmesh/collection methods; block bpy.ops.wm.append / bpy.ops.wm.link.
                dotted = _dotted_name(node)
                if node.attr in {"append", "link"}:
                    if dotted and (dotted.startswith("bpy.ops.") or dotted.startswith("bpy.data.libraries")):
                        violations.append(f"disallowed attribute {dotted!r} (line {node.lineno})")
                else:
                    violations.append(f"disallowed attribute {node.attr!r} (line {node.lineno})")
            else:
                dotted = _dotted_name(node)
                if dotted:
                    for prefix in FORBIDDEN_DOTTED_PREFIXES:
                        if dotted == prefix or dotted.startswith(prefix + "."):
                            violations.append(f"disallowed reference {dotted!r} (line {node.lineno})")
                            break
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_IMPORTS:
            violations.append(f"disallowed module/name reference {node.id!r} (line {node.lineno})")

    if violations:
        summary = "; ".join(violations[:6])
        raise UnsafeBpyCodeError(f"unsafe custom bpy code rejected: {summary}", violations=violations)
