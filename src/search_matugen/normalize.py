"""Text normalization: legacy mojibake repair, display cleanup, search folding.

Legacy Polish CKE PDFs (roughly pre-2015) encode cp1250 bytes but their text
layer is extracted as Latin-1, so ``zdający`` arrives as ``zdaj¹cy``,
``należy`` as ``nale¿y`` and ``wyraźnie`` as ``wyranie``. Modern files are
clean, so repair is applied conservatively: only when the round-trip actually
produces more Polish letters than the input.
"""

from __future__ import annotations

import re
import unicodedata

POLISH_LETTERS = set("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")

_WS_RE = re.compile(r"[ \t\u00a0]+")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_NON_WORD_RE = re.compile(r"[^0-9a-ząćęłńóśźż]+")
_NL_SPACES_RE = re.compile(r" *\n *")
_MULTI_NL_RE = re.compile(r"\n{3,}")
# OCR of ruled answer space, fill-in blanks and tables yields lines made only
# of dots/underscores/ellipses; they add nothing to a question but clutter it.
_ARTIFACT_LINE_RE = re.compile(r"^[\s._\u2022\u00b7\u2026\u22ef\-=+*~^'\"`|/\\]+$")
_ARTIFACT_RUN_RE = re.compile(r"[._\u2022\u00b7\u2026\u22ef]{2,}")
_SPACED_DOTS_RE = re.compile(r"(?:[.\u2026]\s*){4,}")
# Some scanned papers stamp a watermark and page footer on every page; they are
# never part of a question and otherwise repeat inside every section.
_NOISE_LINE_RE = re.compile(
    r"^\s*(?:[Ww]i[ęe]cej arkuszy.*|[Ss]trona\s+\d+\s+z\s+\d+\.?|"
    r"[Mm]iejsce dla egzaminatora|WYPRACOWANIE|na temat nr|"
    r"[Ee]gzamin maturalny(?: z .*)?|[Bb]rudnopis)\s*$"
)

#: Untrusted request values are clamped and stripped of NUL/control bytes before
#: parsing. All SQL is parameterized (psycopg ``%s``); this is defence in depth.
_MAX_INPUT = 200
_SAFE_TOKEN_RE = re.compile(r"^[0-9a-ząćęłńóśźż-]{1,40}$")


def sanitize_text(value: object, limit: int = _MAX_INPUT) -> str:
    """Coerce *value* to a control-free string of at most *limit* characters."""
    if value is None:
        return ""
    text = _CONTROL_RE.sub(" ", str(value))
    text = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return text[:limit].strip()


def safe_token(value: object, allowed: set[str] | None = None,
               limit: int = 40) -> str | None:
    """Return *value* only when it is a plain id/token, else ``None``.

    Rejects control characters, quotes, whitespace and SQL punctuation, so a
    payload like ``'; DROP TABLE--`` can never reach a query even if a future
    refactor were to interpolate it by mistake.
    """
    # Ids are stored lower-case; accept "Matematyka" as "matematyka" so a filter
    # value is never silently dropped (which would return unfiltered results).
    text = sanitize_text(value, limit).lower()
    if allowed is not None:
        return text if text in allowed else None
    return text if _SAFE_TOKEN_RE.fullmatch(text) else None


# Characters that never appear in clean Polish text but are ubiquitous in
# latin-1-decoded cp1250 (legacy CKE PDFs). ``¹``/``³`` are deliberately NOT
# here: they are also legitimate superscripts (cm³, m²), so they only count as
# weak evidence when no real Polish letters are present.
_STRONG_HINTS = set(
    "\u00bf\u00ea\u00ca\u00af\u00a5\u00e6\u00c6\u00f1\u00d1"
    "\u009c\u009f\u0084\u0094\u008c\u008f\u0153\u0152"
)
_WEAK_HINTS = set("\u00b9\u00b3")
_DIGIT_3 = (re.compile(r"(?<![0-9])3(?=[A-Za-z])"), re.compile(r"(?<=[A-Za-z])3(?![0-9])"))
_DIGIT_1 = (re.compile(r"(?<![0-9])1(?=[A-Za-z])"), re.compile(r"(?<=[A-Za-z])1(?![0-9])"))


_COMBINING_TABLE = {i: None for i in range(0x110000) if unicodedata.combining(chr(i))}


_native_looks_legacy = None


def _get_native_looks_legacy():
    """Mojo ``looks_legacy`` (src/mojo/fast_normalize.mojo) when built, else None."""
    global _native_looks_legacy
    if _native_looks_legacy is None:
        from search_matugen import native

        module = native.load("fast_normalize")
        _native_looks_legacy = module.looks_legacy if module is not None else False
    return _native_looks_legacy if _native_looks_legacy is not False else None


def _looks_legacy(text: str) -> bool:
    fast = _get_native_looks_legacy()
    if fast is not None:
        try:
            return bool(fast(text))
        except Exception:
            pass
    weak = 0
    real = 0
    for c in text:
        if c in _STRONG_HINTS:
            return True
        if c in _WEAK_HINTS:
            weak += 1
        elif c in POLISH_LETTERS:
            real += 1
            if real > 1 and weak < 2:
                return False
    return weak >= 2 and real <= 1


def fix_mojibake(text: str) -> str:
    """Repair latin-1-decoded cp1250 text when it clearly looks mojibaked.

    Legacy PDFs also render ``ł`` as an ASCII ``3`` and ``ą`` as ``1`` (a font
    quirk), which the cp1250 round-trip cannot recover, so those digits are
    mapped only when other mojibake markers are present (never in clean text).
    """
    if not text or not _looks_legacy(text):
        return text
    repaired: list[str] = []
    for ch in text:
        code = ord(ch)
        if code < 256:
            try:
                repaired.append(bytes([code]).decode("cp1250"))
            except UnicodeDecodeError:
                repaired.append(ch)
        else:
            repaired.append(ch)
    fixed = "".join(repaired)
    for pattern in _DIGIT_3:
        fixed = pattern.sub("ł", fixed)
    for pattern in _DIGIT_1:
        fixed = pattern.sub("ą", fixed)
    return fixed


def _fold_char(ch: str) -> str:
    text = unicodedata.normalize("NFKD", ch)
    text = text.translate(_COMBINING_TABLE)
    return text.replace("ł", "l").replace("Ł", "l").replace("ø", "o").replace("đ", "d")


class _FoldMap(dict):
    """codepoint -> folded text, filled on first sight of each character.

    Folding is per character (NFKD only decomposes, and the combining marks it
    could reorder are dropped), so one ``str.translate`` through this map equals
    NFKD + mark removal + replaces over the whole string, at ~1.7x the speed.
    """

    def __missing__(self, code: int) -> str:
        out = self[code] = _fold_char(chr(code))
        return out


_FOLD_MAP = _FoldMap()


def _fold_chars(text: str) -> str:
    return text.translate(_FOLD_MAP)


def fold_display(text: str) -> str:
    """Diacritic-fold display text while preserving character positions."""
    return "".join((_fold_chars(c) or c)[:1] for c in text)


def _strip_artifacts(text: str) -> str:
    """Drop ruled-line / fill-in OCR noise from display text."""
    kept: list[str] = []
    for line in text.split("\n"):
        if _ARTIFACT_LINE_RE.match(line) or _NOISE_LINE_RE.match(line):
            continue
        line = _SPACED_DOTS_RE.sub(" ", line)
        line = _ARTIFACT_RUN_RE.sub(" ", line)
        if _ARTIFACT_LINE_RE.match(line):
            continue
        kept.append(line)
    return "\n".join(kept)


def tidy_whitespace(text: str) -> str:
    """Collapse horizontal runs and excess blank lines for display.

    OCR often yields huge blank regions (e.g. a scratch-paper page), so runs of
    three or more newlines are reduced to a single blank line.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _WS_RE.sub(" ", text)
    text = _NL_SPACES_RE.sub("\n", text)
    return _MULTI_NL_RE.sub("\n\n", text).strip()


def clean_display(text: str) -> str:
    """Human-readable cleanup: repair mojibake, fold NFC, collapse whitespace.

    NFC (not NFKC) is used so superscripts such as ``cm³`` survive for display.
    """
    text = fix_mojibake(text)
    text = unicodedata.normalize("NFC", text)
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    text = _CONTROL_RE.sub(" ", text)
    text = _strip_artifacts(text)
    return tidy_whitespace(text)


def _strip_markdown_images(text: str) -> str:
    """Remove markdown image tags ``![alt](url)`` / ``![]`` in one pass.

    A regex (``!\\[[^\\]]*\\](?:\\([^)]*\\))?``) rescans to the end for every
    unmatched ``![``, which is quadratic on a body of stray delimiters; scanning
    once and jumping past each ``]`` is linear.
    """
    if "![" not in text:
        return text
    out: list[str] = []
    i, n = 0, len(text)
    while True:
        start = text.find("![", i)
        if start == -1:
            out.append(text[i:])
            return "".join(out)
        close = text.find("]", start + 2)
        if close == -1:
            out.append(text[i:])
            return "".join(out)
        out.append(text[i:start])
        out.append(" ")
        end = close + 1
        if end < n and text[end] == "(":
            paren = text.find(")", end + 1)
            if paren != -1:
                end = paren + 1
        i = end


def strip_markdown_images(text: str | None) -> str:
    """Remove markdown image tags like ![alt](url) or ![] so they do not show
    in snippets or search."""
    if not text:
        return ""
    return _strip_markdown_images(text)


def search_text(text: str) -> str:
    """Index text: mojibake-repaired, diacritic-folded, punctuation-stripped."""
    if not text:
        return ""
    repaired = fix_mojibake(text)
    repaired = _strip_markdown_images(repaired)
    if _native_fold is not None:
        fast = _native_fold(repaired)
        if fast is not None:
            return fast
    folded = _fold_chars(repaired).lower()
    return _NON_WORD_RE.sub(" ", folded).strip()


#: Set by ``textfold.enable()`` (the loader) to the Mojo implementation.
_native_fold = None


def search_tokens(text: str) -> list[str]:
    return [t for t in search_text(text).split() if t]
