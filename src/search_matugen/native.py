"""Prebuilt Mojo extension modules (``src/mojo/<name>.mojo``) with a Python fallback.

A module is compiled into ``build/mojo/<name>_<source hash>.so`` and imported
from that file directly, so it needs no ``mojo.importer`` in this virtualenv
and an edited source can never load a stale build. Request code only calls
:func:`load` (never compiles); ``serve`` and ``load`` call :func:`build` up
front. Without a Mojo toolchain, :func:`load` returns None and callers keep
their Python implementation.
"""

from __future__ import annotations

import hashlib
import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

from search_matugen import config, front

SOURCE_DIR = config.PROJECT_ROOT / "src" / "mojo"


def _log(msg: str) -> None:
    print(f"[native] {msg}", file=sys.stderr, flush=True)


def library_path(name: str) -> Path:
    digest = hashlib.sha256((SOURCE_DIR / f"{name}.mojo").read_bytes()).hexdigest()[:16]
    return front.BUILD_DIR / f"{name}_{digest}.so"


def build(name: str) -> Path | None:
    """Compile the module if its current source has no library yet."""
    try:
        library = library_path(name)
    except OSError:
        return None
    if library.exists():
        return library
    compiler = front._mojo_compiler()
    if compiler is None:
        return None
    library.parent.mkdir(parents=True, exist_ok=True)
    tmp = library.with_name(library.stem + ".tmp.so")
    proc = subprocess.run([compiler, "build", "-O3", str(SOURCE_DIR / f"{name}.mojo"),
                           "--emit", "shared-lib", "-o", str(tmp)],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        _log(f"{name}: build failed\n" + proc.stderr[-2000:])
        tmp.unlink(missing_ok=True)
        return None
    tmp.replace(library)
    _log(f"{name}: built {library.name}")
    return library


def load(name: str) -> ModuleType | None:
    """Import an already built module, or None (missing build, load error)."""
    try:
        library = library_path(name)
        if not library.exists():
            return None
        spec = importlib.util.spec_from_file_location(name, library)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception as exc:  # pragma: no cover - toolchain/runtime problems
        _log(f"{name}: not loaded ({exc})")
        return None
