"""Connect to a running DaVinci Resolve Studio through its scripting module.

Resolve ships `DaVinciResolveScript.py` and `fusionscript.so`; the module only works when Resolve is
running and (Studio only) External scripting is set to Local under Preferences > System > General.
Every way this can fail gets its own exception so the CLI can say what to fix.
"""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

APP = "/Applications/DaVinci Resolve/DaVinci Resolve.app"
SUPPORT = "/Library/Application Support/Blackmagic Design/DaVinci Resolve"
SCRIPT_API = f"{SUPPORT}/Developer/Scripting"
SCRIPT_MODULES = f"{SCRIPT_API}/Modules"
SCRIPT_LIB = f"{APP}/Contents/Libraries/Fusion/fusionscript.so"
PROCESS = "DaVinci Resolve"


class ResolveError(RuntimeError):
    """Base: Resolve cannot be used right now. `fix` says what the user can do."""

    fix = ""

    def __str__(self) -> str:
        return f"{super().__str__()}{' ' + self.fix if self.fix else ''}"


class ResolveNotInstalled(ResolveError):
    fix = "Install DaVinci Resolve Studio from blackmagicdesign.com, then open it."


class ResolveNotRunning(ResolveError):
    fix = "Open DaVinci Resolve Studio and wait for the project manager to appear."


class ScriptingDisabled(ResolveError):
    fix = "In Resolve: Preferences > System > General > External scripting using = Local."


class ResolveNotStudio(ResolveError):
    fix = "External scripting needs the paid Studio edition (the free edition has no scripting API)."


@dataclass
class Session:
    resolve: object
    product: str
    version: str


def default_env(env: dict | None = None) -> dict:
    """The three variables Blackmagic documents; existing values win."""
    env = os.environ if env is None else env
    env.setdefault("RESOLVE_SCRIPT_API", SCRIPT_API)
    env.setdefault("RESOLVE_SCRIPT_LIB", SCRIPT_LIB)
    mods = env.get("PYTHONPATH", "")
    if SCRIPT_MODULES not in mods.split(os.pathsep):
        env["PYTHONPATH"] = os.pathsep.join(p for p in (mods, SCRIPT_MODULES) if p)
    return env


def modules_dir(env: dict | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("RESOLVE_SCRIPT_API", SCRIPT_API)) / "Modules"


def installed(env: dict | None = None) -> bool:
    env = os.environ if env is None else env
    return (modules_dir(env) / "DaVinciResolveScript.py").exists() or Path(APP).exists()


def running() -> bool:
    r = subprocess.run(["pgrep", "-x", PROCESS], capture_output=True, text=True)
    return r.returncode == 0 and bool(r.stdout.strip())


def load_module(env: dict | None = None, importer=importlib.import_module):
    """Import DaVinciResolveScript with the standard paths set. Raises ResolveNotInstalled."""
    env = default_env(env)
    mods = str(modules_dir(env))
    if mods not in sys.path:
        sys.path.append(mods)
    for var in ("RESOLVE_SCRIPT_API", "RESOLVE_SCRIPT_LIB"):  # the module reads these from os.environ
        os.environ.setdefault(var, env[var])
    try:
        return importer("DaVinciResolveScript")
    except ImportError as e:
        raise ResolveNotInstalled(f"cannot import DaVinciResolveScript from {mods} ({e}).") from e


def connect(env: dict | None = None, importer=importlib.import_module, is_running=running) -> Session:
    """Return a Session, or raise the ResolveError that says why not."""
    if not installed(env):
        raise ResolveNotInstalled(f"DaVinci Resolve not found at {APP}.")
    if not is_running():
        raise ResolveNotRunning("DaVinci Resolve is not running.")
    dvr = load_module(env, importer)
    try:
        resolve = dvr.scriptapp("Resolve")
    except Exception as e:  # fusionscript raises on a refused connection in some builds
        raise ScriptingDisabled(f"the scripting connection was refused ({e}).") from e
    if resolve is None:  # Resolve is up but not accepting scripts
        raise ScriptingDisabled("Resolve is running but did not answer the scripting connection.")
    product = str(resolve.GetProductName() or "")
    if "studio" not in product.lower():
        raise ResolveNotStudio(f"this is '{product or 'unknown'}'.")
    return Session(resolve, product, str(resolve.GetVersionString() or ""))


def status(env: dict | None = None, importer=importlib.import_module, is_running=running) -> tuple[bool, str]:
    """(ready, one-line explanation) for `au resolve status` and the live-check poll."""
    try:
        s = connect(env, importer, is_running)
    except ResolveError as e:
        return False, f"{type(e).__name__}: {e}"
    return True, f"{s.product} {s.version}"
