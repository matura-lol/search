# ruff: noqa: RUF001 — the maths symbols in the tables below are intentional.
"""Tidy our AI solver's solutions for display.

The solver writes plain text: maths in ad-hoc notation (``log2[(√2)^14]``,
``x²``, ``a·b``), section labels as bare lines and, sometimes, its own working
notes about where it found the CKE key ("Official CKE answer key found in corpus
at arkusze/…"). ``tidy`` turns that into the Markdown the site renders: notes
reduced to a short Polish lead-in, labels in bold, and maths as ``$TeX$`` (which
``markdown.render`` converts to MathML). The raw ``solutions/*.json`` files are
never rewritten; this runs at render time.
"""

from __future__ import annotations

import re

#: Subjects whose solutions get the maths conversion.
MATH_SUBJECTS = frozenset({"matematyka", "fizyka"})

# --- working notes -----------------------------------------------------------

_NOTES = [
    # "Official CKE answer key found in corpus at arkusze/… (matura.lol's automatic
    # pairing missed it); transcript at …/….-transkrypcja."
    (re.compile(r"^Official CKE answer key found in corpus at \S+"
                r"(?:\s*\(matura\.lol's automatic pairing missed it\))?[.;:]?\s*"
                r"(?:transcript at \S+?[.;:]\s*)?", re.I), "Na podstawie klucza CKE: "),
    (re.compile(r"^Official key\s*(?:\([^)]*\))?\s*:\s*", re.I), "Na podstawie klucza CKE: "),
    # "Na podstawie oficjalnego klucza odpowiedzi CKE (plik '…' w korpusie …)."
    (re.compile(r"^((?:Odpowiedź )?[Nn]a podstawie oficjalnego (?:klucza|modelu)[^(\n]*?)"
                r"\s*\([^)\n]*(?:plik|korpus|corpus|arkusz)[^)\n]*\)"), r"\1"),
]
#: Words that only appear in the solver's notes about our own pipeline.
_INTERNAL_WORD = re.compile(r"arkusze/|korpus|corpus|matura\.lol|-odpowiedzi\b|plik '|"
                            r"sparował|pairing|sibling|\bOCR\b|segmentac", re.I)
#: A sentence (or bullet line) of prose.
_SENTENCE = re.compile(r"[^.!?\n]+(?:[.!?]+(?=\s|$)|$)")


def _drop_parentheticals(s: str) -> str:
    """Remove balanced ``( … )`` groups that mention our pipeline."""
    out, i = [], 0
    while i < len(s):
        if s[i] == "(":
            depth, j = 0, i
            while j < len(s):
                depth += {"(": 1, ")": -1}.get(s[j], 0)
                if depth == 0:
                    break
                j += 1
            group = s[i:j + 1]
            if depth == 0 and _INTERNAL_WORD.search(group):
                while out and out[-1] == " ":
                    out.pop()
                i = j + 1
                continue
        out.append(s[i])
        i += 1
    return "".join(out)


def _drop_note_sentences(line: str) -> str:
    """Remove whole sentences that are notes about the corpus or the pipeline."""
    if not _INTERNAL_WORD.search(line):
        return line
    kept = [m.group(0) for m in _SENTENCE.finditer(line) if not _INTERNAL_WORD.search(m.group(0))]
    return " ".join(part.strip() for part in kept).strip()

# --- section labels ------------------------------------------------------------

_LABEL = re.compile(
    r"^(Poprawna odpowiedź|Poprawne odpowiedzi|Przykładowa odpowiedź|Przykładowe odpowiedzi|"
    r"Przykładowe rozwiązanie|Schemat punktowania|Zasady oceniania|Uwagi?|Uwaga|"
    r"Rozstrzygnięcie|Uzasadnienie|Odpowiedź|Rozwiązanie)(:?)\s*(.*)$")

# --- maths -----------------------------------------------------------------------

_SUP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
_SUB = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
_SYMBOLS = [("·", r" \cdot "), ("×", r" \cdot "), ("≤", r" \le "), ("≥", r" \ge "),
            ("≠", r" \neq "), ("≈", r" \approx "), ("π", r"\pi "), ("∞", r"\infty "),
            ("−", "-"), ("–", "-"), ("Δ", r"\Delta "), ("α", r"\alpha "), ("β", r"\beta "),
            ("γ", r"\gamma "), ("δ", r"\delta "), ("ε", r"\varepsilon "), ("η", r"\eta "),
            ("θ", r"\theta "), ("λ", r"\lambda "), ("μ", r"\mu "), ("ρ", r"\rho "),
            ("σ", r"\sigma "), ("τ", r"\tau "), ("φ", r"\varphi "), ("ω", r"\omega "),
            ("Ω", r"\Omega "),
            ("°", r"^{\circ}"), ("%", r"\%"), ("∈", r" \in "), ("∪", r" \cup "),
            ("∩", r" \cap "), ("⇒", r" \Rightarrow "), ("⇔", r" \Leftrightarrow ")]
_FUNCS = {"log", "ln", "sin", "cos", "tg", "ctg", "tan", "cot", "lim", "max", "min", "sqrt"}
#: Characters that can belong to a maths span.
_MATH_RUN = re.compile(r"[0-9A-Za-z_√⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺₀₁₂₃₄₅₆₇₈₉()\[\]{}+\-−–=·×*/^<>≤≥≠≈"
                       r"πΔΩαβγδεηθλμρστφω|,.!%°∞∈∪∩⇒⇔ ]+")
#: A span is maths only with a real operator in it.
_OPERATOR = re.compile(r"[=<>≤≥≠≈^√⁰¹²³⁴⁵⁶⁷⁸⁹·×∈⇒⇔]|\d\s*[+\-−*/]\s*[\d(a-z]|\blog")
#: Polish one-letter words that end a maths span when standing alone.
_BREAK_WORDS = {"i", "w", "z", "o", "u", "oraz", "lub", "czyli", "więc", "gdzie", "dla"}
#: Two-letter Polish words; any other two-letter ASCII token (``ab``, ``xy``) is maths.
_POLISH2 = {"to", "na", "do", "od", "ze", "że", "co", "go", "je", "by", "ma", "są", "po", "we",
            "za", "ta", "te", "ten", "on", "ona", "my", "wy", "ja", "ty", "mu", "mi", "ci",
            "nie", "tak", "jak", "aż", "bo", "ku", "ok", "np", "tj", "itp", "cd", "pr", "pp"}


def _balanced(s: str, start: int) -> int:
    """Index just past the bracket group opening at ``start`` (or -1)."""
    pairs = {"(": ")", "[": "]", "{": "}"}
    close = pairs.get(s[start])
    if not close:
        return -1
    depth = 0
    for i in range(start, len(s)):
        if s[i] == s[start]:
            depth += 1
        elif s[i] == close:
            depth -= 1
            if depth == 0:
                return i + 1
    return -1


def _group(s: str, i: int) -> tuple[str, int]:
    """The operand at ``i``: a bracket group's inside, or a number/letter run."""
    if i < len(s) and s[i] in "([{":
        end = _balanced(s, i)
        if end > 0:
            return s[i + 1:end - 1], end
    m = re.match(r"-?[0-9]+(?:[.,][0-9]+)?|[A-Za-z]|\\[a-z]+", s[i:])
    if m:
        return m.group(0), i + m.end()
    return "", i


def to_tex(expr: str) -> str:
    """Convert one plain-text maths expression to TeX (without ``$``)."""
    s = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+", lambda m: "^{" + m.group(0).translate(_SUP) + "}", expr)
    s = re.sub(r"[₀₁₂₃₄₅₆₇₈₉]+", lambda m: "_{" + m.group(0).translate(_SUB) + "}", s)
    s = re.sub(r"\blog_?\{?(\d+|[a-z])\}?(?=\s*[(\[]|\s*\d|\s*[a-z])", r"\\log_{\1}", s)
    s = re.sub(r"\b(log|ln|sin|cos|lim|max|min)\b(?!_)", r"\\\1", s)
    s = re.sub(r"(?<!\\)\b(ctg|tg)\b", r"\\operatorname{\1}", s)
    s = re.sub(r"(?<![A-Za-z\\])([A-Za-z])_?([0-9]+|[a-z]{1,3})\b(?![{(])",
               lambda m: m.group(0) if m.group(0).lower() in _FUNCS | _UNITS
               or (not m.group(2).isdigit() and "_" not in m.group(0))
               else f"{m.group(1)}_{{{m.group(2)}}}", s)
    for old, new in _SYMBOLS:
        s = s.replace(old, new)
    s = re.sub(r"(?<=[\w)\]}])\s*\*\s*(?=[\w(\[\\])", r" \\cdot ", s)
    out, i = [], 0
    while i < len(s):
        ch = s[i]
        if ch == "√":
            inner, end = _group(s, i + 1)
            if inner:
                out.append(r"\sqrt{" + to_tex(inner) + "}")
                i = end
                continue
        if ch == "^" and i + 1 < len(s) and s[i + 1] != "{":
            inner, end = _group(s, i + 1)
            if inner:
                out.append("^{" + inner + "}")
                i = end
                continue
        out.append(ch)
        i += 1
    s = "".join(out)
    s = re.sub(r"(\\log_\{[^}]*\})\s*\[", r"\1\\left[", s)
    if r"\left[" in s:
        # Pair the bracket closing a \left[ group.
        depth, res = 0, []
        for j, ch in enumerate(s):
            if s.startswith(r"\left[", j):
                depth += 1
            if ch == "]" and depth and not s[:j].endswith(r"\right"):
                depth -= 1
                res.append(r"\right")
            res.append(ch)
        s = "".join(res)
    s = re.sub(r"(\d),(\d)", r"\1{,}\2", s)
    units = "|".join(sorted(_UNITS, key=len, reverse=True))
    s = re.sub(r"(?<=[\d}])\s*\b(" + units + r")\b", r"\\,\\mathrm{\1}", s)
    s = re.sub(r"(?<=\})\s*/\s*(" + units + r")\b", r"/\\mathrm{\1}", s)
    return re.sub(r"\s{2,}", " ", s).strip()


#: Units kept inside a maths span (typeset upright).
_UNITS = {"cm", "mm", "km", "dm", "m", "kg", "g", "mg", "s", "h", "min", "N", "J", "W", "V",
          "hPa", "kPa", "MPa", "K", "C", "MeV", "nm", "μm",
          "A", "Pa", "Hz", "ms", "kW", "kJ", "eV", "mol", "dm3", "cm3"}


def _breakers(line: str) -> list[tuple[int, int]]:
    """Ranges of prose words (any script) that cannot be part of maths."""
    ranges = []
    for word in re.finditer(r"[A-Za-zÀ-ž]+", line):
        token = word.group(0)
        if token.lower() in _FUNCS or token in _UNITS:
            continue
        if len(token) == 2 and token.isascii() and token.lower() not in _POLISH2:
            continue
        conjunction = (token == "a" and line[:word.start()].endswith(", ")
                       and line[word.end():word.end() + 1] == " ")
        if len(token) == 1 and token.lower() not in _BREAK_WORDS and not conjunction:
            continue
        ranges.append((word.start(), word.end()))
    return ranges


def _math_spans(line: str) -> list[tuple[int, int]]:
    """Character ranges of ``line`` that are maths, prose words excluded."""
    cuts = _breakers(line)
    cuts += [(m.start(), m.end()) for m in re.finditer(r"\.\s+(?=[A-ZĄĆĘŁŃÓŚŹŻ])", line)]
    cuts.sort()
    pieces = []
    for run in _MATH_RUN.finditer(line):
        start = run.start()
        for a, b in cuts:
            if a >= run.end() or b <= start:
                continue
            pieces.append((start, max(start, a)))
            start = max(start, b)
        pieces.append((start, run.end()))
    result = []
    for a, b in pieces:
        text = line[a:b]
        a += len(text) - len(text.lstrip(" ,.;:!"))
        b -= len(text) - len(text.rstrip(" ,.;:!"))
        chunk = line[a:b]
        if chunk.count("(") != chunk.count(")") or chunk.count("[") != chunk.count("]"):
            continue
        if b - a >= 3 and _OPERATOR.search(chunk) and re.search(r"[0-9]", chunk):
            result.append((a, b))
    return result


def _maths_line(line: str) -> str:
    if "$" in line or "\\" in line:
        return line
    spans = _math_spans(line)
    for a, b in reversed(spans):
        line = f"{line[:a]}${to_tex(line[a:b])}${line[b:]}"
    return line


def tidy(text: str | None, subject: str | None = None) -> str:
    """Markdown for one AI solution: notes cleaned, labels bold, maths as TeX."""
    if not text:
        return ""
    s = text.strip()
    for pattern, repl in _NOTES:
        s = pattern.sub(repl, s, count=1)
    s = _drop_parentheticals(s)
    s = re.sub(r"^Oficjalna odpowiedź CKE[ \t]*:?[ \t]*\n?", "**Oficjalna odpowiedź CKE**\n", s)
    s = "\n".join(_drop_note_sentences(line) for line in s.split("\n"))
    s = s.replace(" -> ", " → ").replace("->", "→")
    lines = []
    for line in s.split("\n"):
        m = _LABEL.match(line.strip())
        if m and (m.group(2) or not m.group(3)) and len(line) < 200:
            label, rest = m.group(1), m.group(3)
            line = f"**{label}**" + (f": {rest}" if rest else "")
        if subject in MATH_SUBJECTS:
            line = _maths_line(line)
        else:
            # A price like "$19" must not open a maths span.
            line = re.sub(r"(?<![\\$])\$(?=\d)", r"\\$", line)
        lines.append(line)
    return "\n".join(lines).strip()
