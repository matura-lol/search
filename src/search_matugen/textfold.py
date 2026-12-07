"""Optional Mojo fast path for ``normalize.search_text`` (``src/mojo/textfold.mojo``).

The loader calls :func:`enable` once; afterwards ``normalize.search_text`` hands
each mojibake-repaired text to the native ``fold``. Its per-codepoint table is
computed here from the same Python functions ``search_text`` uses and compiled
into the library, which is named after the table's hash: if ``unicodedata`` or
the fold rules change, a fresh library is built instead of reusing a stale one.
Texts the table cannot express come back as ``None`` and take the Python path.
Without a Mojo toolchain nothing changes.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import subprocess
import sys
from typing import Any

from search_matugen import config, front, normalize

SOURCE = config.PROJECT_ROOT / "src" / "mojo" / "textfold.mojo"
BMP = 0x10000
SLOT = 4

_native: Any = None


def _log(msg: str) -> None:
    print(f"[textfold] {msg}", file=sys.stderr, flush=True)


def build_table() -> str:
    """SLOT chars per BMP codepoint: output padded with '~', or '!!!!' if it doesn't fit."""
    slots = []
    for cp in range(BMP):
        out = re.sub(" +", " ", normalize._NON_WORD_RE.sub(
            " ", normalize._fold_chars(chr(cp)).lower()))
        if not out.isascii() or len(out) > SLOT or "~" in out or "!" in out:
            slots.append("!" * SLOT)
        else:
            slots.append(out.ljust(SLOT, "~"))
    return "".join(slots)


def _library_for(table: str):
    digest = hashlib.sha256((SOURCE.read_text() + table).encode()).hexdigest()[:16]
    library = front.BUILD_DIR / f"textfold_native_{digest}.so"
    if library.exists():
        return library
    compiler = front._mojo_compiler()
    if compiler is None:
        return None
    library.parent.mkdir(parents=True, exist_ok=True)
    generated = library.with_suffix(".mojo")
    generated.write_text(SOURCE.read_text().replace("@TABLE@", table, 1))
    tmp = library.with_name(library.stem + ".tmp.so")
    proc = subprocess.run([compiler, "build", "-O3", str(generated), "--emit", "shared-lib",
                           "-o", str(tmp)], capture_output=True, text=True)
    generated.unlink(missing_ok=True)
    if proc.returncode != 0:
        _log("build failed:\n" + proc.stderr[-2000:])
        return None
    tmp.replace(library)
    return library


def enable() -> bool:
    """Load the native fold (building it if needed); False keeps the Python path."""
    global _native
    if _native is not None:
        return True
    try:
        library = _library_for(build_table())
        if library is None:
            return False
        spec = importlib.util.spec_from_file_location("textfold_native", library)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _native = module
        normalize._native_fold = fold
    except Exception as exc:  # pragma: no cover - toolchain/runtime problems
        _log(f"disabled: {exc}")
        _native = None
        return False
    return True


def fold(text: str) -> str | None:
    """Native search_text of an already mojibake-repaired text, or None."""
    try:
        return _native.fold(text)
    except Exception:  # lone surrogates cannot cross as UTF-8
        return None
