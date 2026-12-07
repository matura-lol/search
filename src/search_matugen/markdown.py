"""Minimal Markdown -> HTML for solution bodies.

Only the subset produced by the enrichment formats is supported:
headings, bold/italic, inline code, fenced code blocks, links, local images,
blockquotes, ordered/unordered lists, tables and horizontal rules. The text is HTML-escaped
*before* inline markup is applied and URLs are validated, so content from a
source can never inject markup. Fenced code (```` ```lang ````) is extracted
first, so LaTeX/markup inside a code sample is never interpreted.

LaTeX math is accepted in all four delimiters the enrichment formats use —
``$...$`` and ``$$...$$`` and ``\\(...\\)`` / ``\\[...\\]`` — and converted to
MathML server-side. Browsers render
MathML natively, so no KaTeX, web font or CDN is needed, and the equations stay
visible to crawlers and in the JSON API.
"""

from __future__ import annotations

import html
import re

from latex2mathml import converter as _latex2mathml

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_UL = re.compile(r"^\s*[-*+]\s+(.*)$")
_OL = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_HR = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
#: ``![alt](src)``. Only the app's own images render (the CSP allows
#: same-origin images only, e.g. formula images saved under /img/);
#: any other image becomes its alt text. Images and links are matched by
#: :func:`_replace_images` / :func:`_replace_links`, not by a regex: a regex
#: rescans to the end of the text for every unmatched ``[`` (quadratic on a body
#: full of stray delimiters), which is a cheap DoS on long solution text.
_LOCAL_IMAGE = re.compile(r"^/img/[A-Za-z0-9._/-]+$")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_BOLD2 = re.compile(r"__(.+?)__")
_ITALIC = re.compile(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)")
_ITALIC2 = re.compile(r"(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)")
_CODE = re.compile(r"`([^`]+)`")
_SAFE_URL = re.compile(r"^(?:https?://|mailto:|/|#)")
#: A URL/link target must not contain ``)`` or whitespace (mirrors the old
#: ``[^)\s]+`` class).
_URL_STOP = re.compile(r"[)\s]")

#: A display-math placeholder alone on its line becomes its own block.
_DISPLAY_TOKEN = re.compile(r"^\x00B\d+\x00$")
#: ```` ```lang ```` fence; the language is optional.
_FENCE = re.compile(r"^```([A-Za-z0-9_+#.-]*)\s*$")
#: A fenced-code placeholder (kept on its own line like display math).
_CODE_TOKEN = re.compile(r"^\x01C\d+\x01$")


def _mathml(tex: str, display: bool) -> str:
    """TeX -> MathML, falling back to visible raw source on a malformed tail."""
    tex = tex.strip()
    try:
        return _latex2mathml.convert(tex, display="block" if display else "inline")
    except Exception:  # conversion errors vary per construct; never 500 a page
        return f'<code class="math-raw">{html.escape(tex)}</code>'


def _protect_code(text: str) -> tuple[str, dict[str, str]]:
    """Swap fenced code blocks for opaque tokens, pre-rendering escaped HTML.

    Runs before math/markup so a code sample's ``$``, ``*`` or backticks are
    shown verbatim.
    """
    lines = text.split("\n")
    out: list[str] = []
    blocks: dict[str, str] = {}
    i = 0
    while i < len(lines):
        fence = _FENCE.match(lines[i].strip())
        if fence is None:
            out.append(lines[i])
            i += 1
            continue
        language = fence.group(1)
        body: list[str] = []
        i += 1
        while i < len(lines) and not _FENCE.match(lines[i].strip()):
            body.append(lines[i])
            i += 1
        i += 1  # skip the closing fence
        code = html.escape(html.unescape("\n".join(body)))
        css = f' class="language-{html.escape(language)}"' if language else ""
        token = f"\x01C{len(blocks)}\x01"
        blocks[token] = f"<pre><code{css}>{code}</code></pre>"
        out.append(token)
    return "\n".join(out), blocks


def _protect_math(text: str) -> tuple[str, dict[str, str]]:
    """Swap every math span for an opaque token, pre-rendering its MathML.

    One left-to-right pass instead of a regex: ``re`` rescans to the end of the
    text for every unmatched delimiter, which is quadratic on a body of stray
    ``$`` / ``\\(`` (delimiters appear in third-party solution text), whereas
    this stops looking for a closer once none remains. The four delimiters keep
    the old precedence: ``$$`` then ``\\[`` then ``\\(`` then inline ``$``.
    """
    replacements: dict[str, str] = {}
    out: list[str] = []
    i, n = 0, len(text)
    # Once a closer is absent from the rest of the text, no later opener can
    # match either, so that delimiter is skipped for good.
    no_closer: set[str] = set()

    def emit(tex: str, display: bool) -> None:
        token = f"\x00{'B' if display else 'I'}{len(replacements)}\x00"
        replacements[token] = _mathml(tex, display)
        out.append(token)

    while i < n:
        ch = text[i]
        if ch == "$" and "$$" not in no_closer and text.startswith("$$", i):
            j = text.find("$$", i + 3)  # body must be non-empty
            if j != -1:
                emit(text[i + 2:j], True)
                i = j + 2
                continue
            no_closer.add("$$")
        elif ch == "\\" and i + 1 < n and text[i + 1] in "([":
            closer = "\\]" if text[i + 1] == "[" else "\\)"
            if closer not in no_closer:
                j = text.find(closer, i + 3)
                if j != -1:
                    emit(text[i + 2:j], text[i + 1] == "[")
                    i = j + 2
                    continue
                no_closer.add(closer)
        elif (ch == "$" and (i == 0 or text[i - 1] != "\\")
              and not text.startswith("$$", i)):
            # Inline ``$...$``: the body has no unescaped ``$`` or newline.
            j = i + 1
            while j < n:
                c = text[j]
                if c == "\\" and j + 1 < n and text[j + 1] != "\n":
                    j += 2
                    continue
                if c in "$\\\n":
                    break
                j += 1
            if j < n and text[j] == "$" and j > i + 1:
                emit(text[i + 1:j], False)
                i = j + 1
                continue
        out.append(ch)
        i += 1
    return "".join(out), replacements


def _replace_images(text: str) -> str:
    """``![alt](src)`` -> image tag (or alt text), in one left-to-right pass."""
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
        # Not an image: the first ']' isn't ']('. Every '![' before it shares
        # that same ']' and fails too, so skip past it in one step.
        if close + 1 >= n or text[close + 1] != "(":
            out.append(text[i:close + 1])
            i = close + 1
            continue
        end = text.find(")", close + 2)
        src = text[close + 2:end] if end != -1 else ""
        if not src or _URL_STOP.search(src):
            out.append(text[i:close + 1])
            i = close + 1
            continue
        out.append(text[i:start])
        out.append(_image(text[start + 2:close], src))
        i = end + 1


def _replace_links(text: str) -> str:
    """``[text](url)`` -> anchor (or plain text), in one left-to-right pass."""
    out: list[str] = []
    i, n = 0, len(text)
    while True:
        start = text.find("[", i)
        if start == -1:
            out.append(text[i:])
            return "".join(out)
        close = text.find("]", start + 1)
        if close == -1:
            out.append(text[i:])
            return "".join(out)
        if close + 1 >= n or text[close + 1] != "(":
            out.append(text[i:close + 1])
            i = close + 1
            continue
        end = text.find(")", close + 2)
        url = text[close + 2:end] if end != -1 else ""
        label = text[start + 1:close]
        if not label or not url or _URL_STOP.search(url):
            out.append(text[i:close + 1])
            i = close + 1
            continue
        out.append(text[i:start])
        out.append(_link(label, url))
        i = end + 1


def _link(text: str, url: str) -> str:
    if not _SAFE_URL.match(url):
        return text
    return (f'<a href="{html.escape(url, quote=True)}" rel="noopener" '
            f'target="_blank">{text}</a>')


def _image(alt: str, src: str) -> str:
    if not _LOCAL_IMAGE.match(src) or ".." in src:
        return alt
    return f'<img src="{src}" alt="{alt}" loading="lazy" decoding="async">'


def _inline(text: str) -> str:
    text = html.escape(text)
    text = _replace_images(text)
    text = _replace_links(text)
    text = _CODE.sub(r"<code>\1</code>", text)
    text = _BOLD.sub(r"<strong>\1</strong>", text)
    text = _BOLD2.sub(r"<strong>\1</strong>", text)
    text = _ITALIC.sub(r"<em>\1</em>", text)
    return _ITALIC2.sub(r"<em>\1</em>", text)


def _is_table_sep(line: str) -> bool:
    return "-" in line and bool(_TABLE_SEP.match(line))


def _table(lines: list[str], start: int) -> tuple[str, int]:
    rows = []
    i = start
    while i < len(lines) and "|" in lines[i] and lines[i].strip():
        rows.append(lines[i].strip())
        i += 1
    header = [c.strip() for c in rows[0].strip("|").split("|")]
    body = [[c.strip() for c in row.strip("|").split("|")] for row in rows[2:]]
    head_html = "".join(f"<th>{_inline(c)}</th>" for c in header)
    body_html = "".join(
        "<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in row) + "</tr>"
        for row in body
    )
    return (f"<table><thead><tr>{head_html}</tr></thead>"
            f"<tbody>{body_html}</tbody></table>"), i


def _is_block_start(line: str) -> bool:
    return bool(_DISPLAY_TOKEN.match(line.strip()) or _CODE_TOKEN.match(line.strip())
                or _HEADING.match(line) or _UL.match(line) or _OL.match(line)
                or _HR.match(line) or line.lstrip().startswith(">"))


def _special_block(line: str) -> str | None:
    """A rule, a code block or a display equation alone on its own line."""
    if _HR.match(line):
        return "<hr>"
    stripped = line.strip()
    if _CODE_TOKEN.match(stripped):
        return stripped
    if _DISPLAY_TOKEN.match(stripped):
        return f'<div class="math-block">{stripped}</div>'
    return None


def render(text: str | None) -> str:
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text, code_blocks = _protect_code(text)
    text, replacements = _protect_math(text)
    # ``\$`` is a literal dollar (prices), never a math delimiter.
    text = text.replace("\\$", "$")
    lines = text.split("\n")
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        special = _special_block(line)
        if special is not None:
            out.append(special)
            i += 1
            continue
        if "|" in line and i + 1 < n and _is_table_sep(lines[i + 1]):
            table, i = _table(lines, i)
            out.append(table)
            continue
        heading = _HEADING.match(line)
        if heading:
            level = min(len(heading.group(1)) + 2, 6)
            out.append(f"<h{level}>{_inline(heading.group(2).strip())}</h{level}>")
            i += 1
            continue
        if line.lstrip().startswith(">"):
            quote = []
            while i < n and lines[i].lstrip().startswith(">"):
                quote.append(lines[i].lstrip()[1:].strip())
                i += 1
            out.append("<blockquote>" + "<br>".join(_inline(q) for q in quote)
                       + "</blockquote>")
            continue
        if _UL.match(line):
            items = []
            while i < n and _UL.match(lines[i]):
                items.append(_UL.match(lines[i]).group(1))
                i += 1
            out.append("<ul>" + "".join(f"<li>{_inline(x)}</li>" for x in items)
                       + "</ul>")
            continue
        if _OL.match(line):
            items = []
            while i < n and _OL.match(lines[i]):
                items.append(_OL.match(lines[i]).group(1))
                i += 1
            out.append("<ol>" + "".join(f"<li>{_inline(x)}</li>" for x in items)
                       + "</ol>")
            continue
        para = []
        while i < n and lines[i].strip() and not _is_block_start(lines[i]):
            para.append(lines[i].strip())
            i += 1
        out.append("<p>" + "<br>".join(_inline(p) for p in para) + "</p>")
    result = "\n".join(out)
    for token, snippet in {**replacements, **code_blocks}.items():
        result = result.replace(token, snippet)
    return result
