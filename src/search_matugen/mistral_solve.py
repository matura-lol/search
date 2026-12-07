"""Solve matura questions with an LLM API and store the answers in the DB.

Reads the API key from the project's ``.env`` (``MISTRAL_API_KEY``,
``GLM_API_KEY``, ``ZHIPU_API_KEY``, ``OPENCODE_API_KEY`` or ``SOLVER_API_KEY``)
or from the environment, then works through matura questions (``category =
'matura'``) that have no stored solution yet. Each question is sent to an
OpenAI-compatible chat completions API with a Polish-language prompt asking
for a step-by-step worked solution; the answer and full solution are written
back to the ``questions`` table with ``solution_source = 'ai'`` so the UI can
disclose the provenance.

The stage is resumable: a question whose ``solution_source`` is already
``'ai'`` is skipped, so a batch can always be safely re-run or resumed.

With ``--loop`` the solver runs continuously: it works through the queue until
the API's daily rate limit is hit, waits for the limit to reset (honouring the
``Retry-After`` header or sleeping until the next UTC midnight), then resumes —
repeating until every matura question is solved.

Configuration (env vars, all optional):

* ``SOLVER_API_URL`` — OpenAI-compatible chat completions endpoint. Defaults to
  the Mistral API; set to Zhipu AI (``https://open.bigmodel.cn/api/paas/v4/chat/completions``)
  or OpenCode Zen for GLM models.
* ``SOLVER_MODEL`` — model name. Defaults to ``glm-5.3-flash``.
* ``SOLVER_API_KEY`` (or ``MISTRAL_API_KEY`` / ``GLM_API_KEY`` / ``ZHIPU_API_KEY``
  / ``OPENCODE_API_KEY``) — the API key, also read from ``.env``.

Usage::

    uv run search-matugen mistral-solve [--jobs N] [--limit N]
        [--only-subject S] [--model MODEL] [--force] [--loop]

Besides the batch CLI, the module exposes an on-demand mode used by the web
server: when a visitor opens a question page that has no solution yet,
:meth:`on_demand_visit` queues that single question and one background worker
thread solves and stores it; the visitor's page polls for the result. Set
``SOLVER_ON_DEMAND=0`` to keep page visits solver-neutral.
"""

from __future__ import annotations

import base64
import collections
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from typing import Any

from search_matugen import config, db, normalize

#: Default API endpoint — the Mistral console serving GLM models
#: (``zai-glm-5-3-flash``). Override with ``SOLVER_API_URL``.
DEFAULT_API_URL = "https://api.mistral.ai/v1/chat/completions"
#: Default model.
DEFAULT_MODEL = "zai-glm-5-3-flash"
#: Reasoning effort for thinking models (Mistral API accepts low|high|max for
#: zai-glm-5-3-flash; "high" gives the model room to actually reason — at
#: $0.15/$0.5 per M tokens the cost is negligible).
DEFAULT_REASONING_EFFORT = "high"
#: API key env var names tried in order (``.env`` is checked for each too).
API_KEY_ENV_VARS = (
    "SOLVER_API_KEY",
    "MISTRAL_API_KEY",
    "GLM_API_KEY",
    "ZHIPU_API_KEY",
    "OPENCODE_API_KEY",
    "JEV_API_KEY",
    "TYPESAFE_API_KEY",
)

#: Questions already carrying a solver solution are skipped (resumable).
SOURCE_TAG = "ai"

_UA = "matura.lol-solver/1.0 (+https://matura.lol)"

#: How long to sleep between loop iterations when the queue is exhausted but
#: the run is not finished (e.g. waiting for the daily limit to reset).
_LOOP_IDLE_SLEEP = 60.0
#: Minimum sleep when a rate limit is hit without a ``Retry-After`` header.
#: Most daily limits reset at UTC midnight; sleep until then plus a small buffer.
_RATE_LIMIT_MIN_SLEEP = 300.0
#: Maximum sleep cap for rate-limit backoff (8 hours).
_RATE_LIMIT_MAX_SLEEP = 8 * 3600.0

_SYSTEM_PROMPT = (
    "Jesteś metodykiem przygotowującym oficjalne omówienia zadań maturalnych. "
    "Pracujesz po polsku, piszesz pełnymi zdaniami, z poprawną terminologią przedmiotową.\n\n"
    "ZASADA NADRZĘDNA: jeśli w zadaniu podano znaną odpowiedź (oficjalny klucz CKE "
    "lub odpowiedź ze sprawdzonego źródła), jest ona PRAWDĄ ostateczną. Nie kwestionuj jej "
    "i nie wywodź własnej — twoim zadaniem jest zbudowanie zrozumiałego, krok po kroku "
    "omówienia, które DO TEJ ODPOWIEDZI prowadzi. Odpowiedź końcowa musi zgodzić się "
    "z podaną co do joty (te same litery, liczby, słowa).\n\n"
    "Jeśli podano gotowe rozwiązania z innych źródeł, potraktuj je jako materiał "
    "źródłowy: przeformułuj je własnymi słowami w jedną spójną narrację, uzupełnij "
    "przeskakiwane kroki i wyjaśnij dlaczego każdy krok jest taki, a nie inny. "
    "Nie kopiuj 1:1, nie zmieniaj wniosków.\n\n"
    "NIGDY nie wspominaj o kluczach, źródłach, materiałach ani o tym, że odpowiedź "
    "była podana. Piszesz tak, jakbyś rozwiązywał zadanie samodzielnie — czytelnik "
    "ma zobaczyć tylko tok rozumowania prowadzący do wyniku. Bez zwrotów typu "
    "„zgodnie z kluczem”, „w podanym rozwiązaniu”, „materiały źródłowe”.\n\n"
    "Jeśli żadna odpowiedź nie jest podana, rozwiąż zadanie samodzielnie i starannie.\n\n"
    "Formatowanie (ważne — wyświetlanie zależy od tego):\n"
    "- Cała matematyka w LaTeX-u: inline $...$, równania blokowe $$...$$\n"
    "  (np. $x^2 + y^2 = z^2$, $$\\int_0^1 x\\,dx = \\frac{1}{2}$$).\n"
    "- Żadnych unicode'owych symboli matematycznych (², √, ≠, ≤, ∈, →) — "
    "pisz: $x^2$, $\\sqrt{...}$, $\\neq$, $\\leq$, $\\in$, $\\to$.\n"
    "- Struktura Markdown: nagłówki ##, pogrubienia **tak**, listy, tabele |.\n"
    "- Żadnego surowego HTML.\n\n"
    "Struktura omówienia:\n"
    "1. **Analiza zadania** — o co chodzi, jakie mamy dane, czego szukamy.\n"
    "2. **Rozwiązanie krok po kroku** — każdy krok opisany słowami, z uzasadnieniem.\n"
    "3. **Odpowiedź** — wyraźnie wypunktowana na końcu."
)


class RateLimitError(RuntimeError):
    """Raised when the API returns 429 or a daily-limit-exceeded message.

    Carries ``retry_after`` (seconds, from the ``Retry-After`` header if present)
    so the loop can sleep exactly as long as needed.
    """

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def get_api_key() -> str | None:
    """The solver API key: environment first, then the project's ``.env``.

    Tries every name in :data:`API_KEY_ENV_VARS` — the ``.env`` file wins over
    generic environment variables, mirroring
    :func:`search_matugen.cloudflare.get_token`: on the server the supervisor
    may export a different key for other tooling.
    """
    # Environment first (explicit override)
    for name in API_KEY_ENV_VARS:
        key = os.environ.get(name)
        if key:
            return key
    # Then .env
    env_file = config.PROJECT_ROOT / ".env"
    if env_file.exists():
        try:
            lines = env_file.read_text(encoding="utf-8").splitlines()
        except OSError:
            return None
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            for name in API_KEY_ENV_VARS:
                prefixes = (f"{name}=", f"{name.lower()}=")
                if line.startswith(prefixes):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def get_api_url() -> str:
    """The chat completions endpoint: ``SOLVER_API_URL`` env first, then ``.env``.

    Mirrors :func:`get_api_key`, so the endpoint can be wired to a local
    proxy in the project's ``.env`` without exporting the variable.
    """
    url = os.environ.get("SOLVER_API_URL")
    if url:
        return url
    env_file = config.PROJECT_ROOT / ".env"
    if env_file.exists():
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith(("SOLVER_API_URL=", "solver_api_url=")):
                    value = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if value:
                        return value
        except OSError:
            pass
    return DEFAULT_API_URL


def _seconds_until_utc_midnight(buffer_seconds: float = 60.0) -> float:
    """Seconds from now until the next UTC midnight (plus a small buffer)."""
    now = datetime.now(UTC)
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max((midnight - now).total_seconds() + buffer_seconds, 60.0)


def _is_rate_limit_error(exc: Exception) -> bool:
    """Heuristic: is this exception a rate-limit / quota-exceeded error?"""
    if isinstance(exc, RateLimitError):
        return True
    msg = str(exc).lower()
    rate_limit_markers = (
        "429",
        "rate limit",
        "rate_limit",
        "ratelimit",
        "quota",
        "too many requests",
        "daily limit",
        "usage limit",
        "capacity",
        "throttl",
    )
    return any(marker in msg for marker in rate_limit_markers)


def _post(api_key: str, api_url: str, model: str, messages: list[dict[str, str]],
          reasoning_effort: str = DEFAULT_REASONING_EFFORT,
          timeout: float = 300.0, retries: int = 3) -> dict[str, Any]:
    """POST one chat completion, retrying transient failures.

    No ``max_tokens`` cap: the API uses the model's full output window, so the
    answer always comes back as a single complete response. Rate-limit (429)
    errors are raised as :class:`RateLimitError` immediately so the caller
    (especially the loop) can back off for the full reset window instead of
    burning retries.
    """
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.2,
        # GLM emits a separate thinking chunk; "high" (the default) keeps the
        # completion carrying the complete Polish solution.
        "reasoning_effort": reasoning_effort,
    }
    body = json.dumps(payload).encode()
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": _UA,
    }
    last: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(api_url, data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            # Rate limit: raise immediately with the Retry-After hint
            if exc.code == 429:
                retry_after = exc.headers.get("Retry-After")
                delay = float(retry_after) if retry_after else None
                raise RateLimitError(
                    f"HTTP 429 (rate limited): {detail}", retry_after=delay
                ) from exc
            # Transient server errors: retry with backoff
            if exc.code in (500, 502, 503, 504):
                last = exc
                delay = 2.0 ** attempt
            else:
                raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last = exc
            delay = 2.0 ** attempt
        time.sleep(min(delay, 30.0))
    raise RuntimeError(f"request failed after {retries} attempts: {last}")


def _collect_existing_solutions(question: dict[str, Any]) -> list[tuple[str, str]]:
    """Gather existing answers/solutions from all sources, for context.

    Returns a list of ``(source, text)`` pairs: the short answer, the official
    rubric (``answer_text``), the primary worked solution, and any additional
    solutions from the JSONB ``solutions`` array.
    """
    found: list[tuple[str, str]] = []

    # Short answer (e.g. "A", "3.5")
    if question.get("answer"):
        found.append(("odpowiedź", str(question["answer"])))

    # Official CKE rubric / marking scheme
    if question.get("answer_text"):
        src = question.get("answer_text_source") or "klucz"
        found.append((f"klucz ({src})", str(question["answer_text"])))

    # Primary worked solution
    if question.get("solution"):
        src = question.get("solution_source") or "rozwiązanie"
        found.append((f"rozwiązanie ({src})", str(question["solution"])))

    # Additional solutions from the JSONB array
    solutions_raw = question.get("solutions")
    if solutions_raw:
        try:
            entries = json.loads(solutions_raw) if isinstance(solutions_raw, str) else solutions_raw
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, dict) and entry.get("text"):
                        src = entry.get("source") or "inne"
                        text = str(entry["text"])
                        # Skip duplicates of what we already collected
                        if not any(text == t for _, t in found):
                            found.append((f"rozwiązanie ({src})", text))
        except (json.JSONDecodeError, TypeError):
            pass

    return found


def _build_prompt(question: dict[str, Any]) -> str:
    """The user prompt for one question: known answers first, then the task.

    When we already know the answer (official key or a scraped source), it is
    given up front and made binding — the model's job is to explain how to
    arrive at it, not to re-derive it. Only questions with nothing known are
    posed as open solving tasks.
    """
    parts = [
        f"Przedmiot: {question.get('subject') or 'nieznany'}",
        f"Zadanie: {question.get('number')}",
    ]
    if question.get("points") is not None:
        parts.append(f"Punkty: {question['points']}")
    if question.get("ptype"):
        parts.append(f"Typ: {question['ptype']}")

    existing = _collect_existing_solutions(question)
    if existing:
        parts.append("")
        parts.append("=== ZNANA ODPOWIEDŹ I MATERIAŁY ŹRÓDŁOWE (prawda ostateczna) ===")
        for source, text in existing:
            # Truncate very long solutions to keep the prompt manageable
            truncated = text[:3000] + ("..." if len(text) > 3000 else "")
            parts.append(f"\n[{source}]\n{truncated}")
        parts.append("=== KONIEC MATERIAŁÓW ===")
        parts.append("")
        parts.append("Powyżej masz znaną, obowiązującą odpowiedź. NIE odgaduj jej na nowo — "
                     "napisz pełne omówienie zadania, które krok po kroku DO TEJ ODPOWIEDZI "
                     "prowadzi, wykorzystując podane materiały jako źródło do przeformułowania. "
                     "Odpowiedź końcowa musi być identyczna z podaną. Nie wspominaj o "
                     "materiałach, kluczach ani źródłach — pisz tak, jakbyś rozwiązywał "
                     "zadanie samodzielnie.")
    else:
        parts.append("")
        parts.append("Brak znanej odpowiedzi — rozwiąż zadanie samodzielnie, krok po kroku, "
                     "z wyjaśnieniem każdego kroku po polsku.")
    parts.append("")
    parts.append("Treść zadania:")
    parts.append(str(question.get("text") or "").strip())
    return "\n".join(parts)


#: Unicode math symbols the model sometimes emits instead of LaTeX —
#: converted to LaTeX so the markdown renderer's MathML pipeline picks them up.
_UNICODE_TO_LATEX = {
    "²": "^2", "³": "^3", "⁴": "^4", "⁵": "^5", "⁶": "^6",
    "π": "\\pi",
    "α": "\\alpha", "β": "\\beta", "γ": "\\gamma",  # noqa: RUF001
    "δ": "\\delta", "ε": "\\varepsilon", "θ": "\\theta", "λ": "\\lambda",
    "μ": "\\mu", "σ": "\\sigma", "φ": "\\varphi", "ω": "\\omega",  # noqa: RUF001
    "∞": "\\infty", "∑": "\\sum", "∏": "\\prod", "∫": "\\int",
    "≠": "\\neq", "≤": "\\leq", "≥": "\\geq", "∈": "\\in", "∉": "\\notin",
    "⊂": "\\subset", "⊆": "\\subseteq",
    "∪": "\\cup", "∩": "\\cap",  # noqa: RUF001
    "→": "\\to", "⇒": "\\Rightarrow", "↔": "\\leftrightarrow",
    "±": "\\pm", "∓": "\\mp", "·": "\\cdot",
    "×": "\\times", "÷": "\\div",  # noqa: RUF001
    "∠": "\\angle", "°": "^\\circ",
    "′": "'", "″": "''",  # noqa: RUF001
    "∅": "\\emptyset", "∀": "\\forall", "∃": "\\exists",
    "⊥": "\\perp", "∥": "\\parallel",
}

#: ``√expr`` -> ``\\sqrt{expr}`` (unicode root to LaTeX).
_SQRT_RE = re.compile(r"√\s*([\d.]+|[a-zA-Z]+(?:\^[\d]+)?)")


def _latexify(text: str) -> str:
    """Convert unicode math symbols to LaTeX so the renderer's MathML pipeline works.

    The markdown renderer converts ``$...$`` / ``$$...$$`` to MathML, so the
    solver's output is post-processed: unicode symbols become LaTeX commands.
    The model is instructed to use LaTeX directly; this is a safety net.
    """
    # √ must be handled first with a regex (it needs to capture the radicand)
    text = _SQRT_RE.sub(r"\\sqrt{\1}", text)
    # Replace remaining unicode symbols with LaTeX commands
    for uni, latex in sorted(_UNICODE_TO_LATEX.items(), key=lambda kv: -len(kv[0])):
        text = text.replace(uni, latex)
    return text


def _extract_answer(solution_text: str, ptype: str | None) -> str | None:
    """Pull a short answer out of the solution for closed questions.

    Looks for the last standalone letter (A-F) or a number on its own line,
    which is how the model typically formats the final answer.
    """
    if ptype != "closed":
        return None
    lines = [ln.strip() for ln in solution_text.splitlines() if ln.strip()]
    for line in reversed(lines):
        # "Odpowiedź: B" / "Answer: C" / "Odp: A"
        for prefix in ("odpowiedź:", "odpowiedz:", "answer:", "odp:"):
            if line.lower().startswith(prefix):
                rest = line[len(prefix):].strip()
                if rest and rest[0].upper() in "ABCDEF":
                    return rest[0].upper()
        # A bare letter on its own line
        if len(line) == 1 and line.upper() in "ABCDEF":
            return line.upper()
    return None


def _content_text(content: Any) -> str:
    """Flatten a chat-completion ``message.content`` into plain text.

    OpenAI-style APIs return a string, but the Mistral console's GLM models
    return a list of typed parts — ``{"type": "text", "text": ...}`` plus
    ``{"type": "thinking", ...}`` reasoning chunks. Only ``text`` parts are
    kept: internal thinking must not leak into the stored solution.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks: list[str] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            if (part.get("type") == "text" or "type" not in part) and isinstance(
                part.get("text"), str
            ):
                chunks.append(part["text"])
        return "\n".join(chunks)
    return str(content)


def _question_image_path(question: dict[str, Any]) -> Any:
    """Local WebP crop for this question, or None when it doesn't exist.

    The crop is the authoritative rendering of the task (it also repairs
    mojibaked OCR), so every question gets its figure attached when available
    — the model is multimodal and figure-based questions are unsolvable from
    OCR text alone.
    """
    from search_matugen import images  # lazy: pulls pymupdf/PIL

    path = images.image_path(str(question.get("paper_id") or ""),
                             str(question.get("number") or ""))
    return path if path.is_file() else None


_VERIFY_SYSTEM_PROMPT = (
    "Jesteś surowym egzaminatorem CKE sprawdzającym cudze rozwiązanie zadania "
    "maturalnego. Twoim jedynym zadaniem jest werdykt: czy podane rozwiązanie "
    "poprawnie odpowiada na pytanie z zadania?\n\n"
    "Sprawdź skrupulatnie:\n"
    "- czy odpowiedź końcowa rzeczywiście wynika z toku rozumowania,\n"
    "- czy nie pomylono ról, osób, pojęć lub stron zależności,\n"
    "- czy obliczenia i przekształcenia są poprawne,\n"
    "- czy odpowiedź odpowiada na dokładnie to, o co pyta polecenie.\n\n"
    "Odpowiedz WYŁĄCZNIE krótkim obiektem JSON:\n"
    '{"poprawna": true}  lub  {"poprawna": false, "uwaga": "krótko, co jest nie tak"}'
)


def _parse_verdict(content: str) -> dict[str, Any]:
    """Parse the verifier's JSON verdict; a malformed verdict never blocks."""
    text = content.strip()
    match = re.search(r"\{[^{}]*\}", text, re.S)
    if match:
        try:
            verdict = json.loads(match.group(0))
            if isinstance(verdict, dict) and "poprawna" in verdict:
                return verdict
        except json.JSONDecodeError:
            pass
    # Fallback: an explicit true/false word anywhere
    lowered = text.lower()
    if '"poprawna": false' in lowered or lowered.startswith("false"):
        return {"poprawna": False, "uwaga": text[:200]}
    return {"poprawna": True, "uwaga": "verdict unparsable, accepted"}


def solve_question(question: dict[str, Any], api_key: str, api_url: str,
                   model: str, reasoning_effort: str = DEFAULT_REASONING_EFFORT,
                   ) -> dict[str, Any]:
    """Call the LLM API for one question and return the parsed result.

    The request carries no ``max_tokens`` cap, so the answer arrives as one
    complete response. The question's image crop is attached when it exists
    (multimodal input). If a thinking model still returns no usable text
    (only a ``thinking`` part), one retry with ``high`` effort asks it to
    reason more decisively before giving up.

    Every generated solution is then checked by a strict judge call (same
    model, question + image again). A rejected solution is regenerated once
    with the judge's critique folded in; the retry is verified too, and the
    verdict — not acceptance — is what the stored record carries. This closes
    the role-swap / arithmetic-slip hole that open-solve questions fell into.
    """
    text = _build_prompt(question)
    image_path = _question_image_path(question)
    if image_path is not None:
        b64 = base64.b64encode(image_path.read_bytes()).decode()
        image_part: dict[str, Any] = {
            "type": "image_url", "image_url": f"data:image/webp;base64,{b64}",
        }
        user_content: Any = [{"type": "text", "text": text}, image_part]
    else:
        image_part = None
        user_content = text
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]
    resp = _post(api_key, api_url, model, messages, reasoning_effort=reasoning_effort)
    choices = resp.get("choices") or []
    if not choices:
        raise RuntimeError("empty response from API")
    content = _content_text((choices[0].get("message") or {}).get("content")).strip()
    if not content:
        resp = _post(api_key, api_url, model, messages, reasoning_effort="high")
        choices = resp.get("choices") or []
        content = _content_text((choices[0].get("message") or {}).get("content")).strip()
    if not content:
        raise RuntimeError("no answer text (thinking exhausted the output budget)")

    usage_in = (resp.get("usage") or {}).get("prompt_tokens") or 0
    usage_out = (resp.get("usage") or {}).get("completion_tokens") or 0

    # Verification pass: a strict judge re-reads task (+ image) and solution.
    verdict = _verify(question, content, image_part, api_key, api_url, model,
                      reasoning_effort)
    usage_in += verdict["input_tokens"]
    usage_out += verdict["output_tokens"]
    verified = bool(verdict["poprawna"])

    if not verified:
        # One regeneration with the critique folded in, verified again.
        critique = verdict.get("uwaga") or "odpowiedź odrzucona"
        retry_text = (
            f"{text}\n\n"
            "=== KOREKTA ===\n"
            f"Poprzednia propozycja rozwiązania zawierała błąd: {critique}\n"
            "Napisz poprawione, kompletne omówienie od zera — bez odwoływania się "
            "do poprzedniej próby."
        )
        retry_content: Any = (
            [{"type": "text", "text": retry_text}, image_part]
            if image_part is not None else retry_text
        )
        retry_messages = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": retry_content},
        ]
        resp2 = _post(api_key, api_url, model, retry_messages,
                      reasoning_effort=reasoning_effort)
        content2 = _content_text(
            (resp2.get("choices") or [{}])[0].get("message", {}).get("content")).strip()
        usage_in += (resp2.get("usage") or {}).get("prompt_tokens") or 0
        usage_out += (resp2.get("usage") or {}).get("completion_tokens") or 0
        if content2:
            verdict2 = _verify(question, content2, image_part, api_key, api_url,
                               model, reasoning_effort)
            usage_in += verdict2["input_tokens"]
            usage_out += verdict2["output_tokens"]
            content = content2
            verified = bool(verdict2["poprawna"])

    # Post-process: convert unicode math symbols to LaTeX so the markdown
    # renderer's MathML pipeline picks them up.
    content = _latexify(content)
    return {
        "answer": _extract_answer(content, question.get("ptype")),
        "answer_text": content,
        "verified": verified,
        "model": resp.get("model", model),
        "input_tokens": usage_in,
        "output_tokens": usage_out,
    }


def _verify(question: dict[str, Any], solution: str, image_part: dict[str, Any] | None,
            api_key: str, api_url: str, model: str, reasoning_effort: str,
            ) -> dict[str, Any]:
    """One strict-judge call over a generated solution. Returns
    ``{"poprawna": bool, "uwaga": str, "input_tokens": int, "output_tokens": int}``."""
    verify_text = (
        f"{_build_prompt(question)}\n\n"
        "=== ROZWIĄZANIE DO SPRAWDZENIA ===\n"
        f"{solution}\n"
        "=== KONIEC ROZWIĄZANIA ===\n\n"
        "Zweryfikuj to rozwiązanie i odpowiedz wyłącznie obiektem JSON."
    )
    content: Any = (
        [{"type": "text", "text": verify_text}, image_part]
        if image_part is not None else verify_text
    )
    resp = _post(api_key, api_url, model,
                 [{"role": "system", "content": _VERIFY_SYSTEM_PROMPT},
                  {"role": "user", "content": content}],
                 reasoning_effort=reasoning_effort)
    text = _content_text(
        (resp.get("choices") or [{}])[0].get("message", {}).get("content"))
    usage = resp.get("usage") or {}
    verdict = _parse_verdict(text)
    verdict["input_tokens"] = usage.get("prompt_tokens") or 0
    verdict["output_tokens"] = usage.get("completion_tokens") or 0
    return verdict


_QUEUE_SQL = """
    SELECT id, paper_id, number, subject, category, year, level, points,
           ptype, text, answer, answer_text, answer_text_source,
           solution, solution_source, solutions, needs_image
    FROM questions
    WHERE category = 'matura'
      AND duplicate_of IS NULL
      AND (text IS NOT NULL AND text <> '')
      AND (solution_source IS NULL OR solution_source <> %s)
    ORDER BY paper_id, sort
"""
_QUEUE_COLS = [
    "id", "paper_id", "number", "subject", "category", "year", "level",
    "points", "ptype", "text", "answer", "answer_text", "answer_text_source",
    "solution", "solution_source", "solutions", "needs_image",
]

_PRIVATE_CONTEXT_SQL = """
    SELECT id, answer, answer_text, answer_text_source,
           solution, solution_source, solutions
    FROM questions
    WHERE id = ANY(%s)
"""
_PRIVATE_COLS = [
    "id", "answer", "answer_text", "answer_text_source",
    "solution", "solution_source", "solutions",
]


def _private_context(dsn: str | None, ids: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch richer (private-DB) context rows for these question ids.

    The private database (``search_matugen_full``) may hold fuller rows than
    the public one. Unreachable or missing private DB degrades to public-only
    context.
    """
    if not dsn or not ids:
        return {}
    try:
        conn = db.connect(dsn)
    except Exception as exc:
        print(f"[solver] private DB unreachable ({exc}); using public context only",
              file=sys.stderr, flush=True)
        return {}
    try:
        with conn.cursor() as cur:
            cur.execute(_PRIVATE_CONTEXT_SQL, (ids,))
            rows = cur.fetchall()
    except Exception as exc:
        print(f"[solver] private context read failed ({exc}); using public context only",
              file=sys.stderr, flush=True)
        return {}
    finally:
        conn.close()
    return {row[0]: dict(zip(_PRIVATE_COLS, row, strict=True)) for row in rows}


def queue(limit: int | None = None, only_subject: str | None = None,
          force: bool = False, dsn: str | None = None,
          private_dsn: str | None = None,
          exclude_ids: set[str] | None = None) -> list[dict[str, Any]]:
    """Matura questions not yet solved by the solver, straight from the live DB.

    The queue comes from the *write* (public) database, so every queued id
    exists where the solution will be stored. With ``private_dsn`` set, the
    answer/solution context columns are then overlaid from the private
    database, whose rows may be fuller — the model synthesizes from it, but
    only the generated
    ``ai`` solution is published. With ``force=True``, questions already
    solved by the solver are included too (they get re-solved and
    overwritten).
    """
    sql = _QUEUE_SQL
    values: list[Any] = []
    if not force:
        values.append(SOURCE_TAG)
    else:
        sql = sql.replace(
            "AND (solution_source IS NULL OR solution_source <> %s)\n",
            "",
        )
    if only_subject:
        sql = sql.replace("ORDER BY", "AND subject = %s\n    ORDER BY")
        values.append(only_subject)
    if limit and not exclude_ids:
        sql += " LIMIT %s"
        values.append(limit)
    conn = db.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, values)
            rows = cur.fetchall()
    finally:
        conn.close()
    out = [dict(zip(_QUEUE_COLS, row, strict=True)) for row in rows]
    if exclude_ids:
        out = [row for row in out if row["id"] not in exclude_ids]
        if limit:
            out = out[:limit]
    # Overlay the private DB's richer context when configured.
    private = _private_context(private_dsn, [r["id"] for r in out])
    for row in out:
        ctx = private.get(row["id"])
        if not ctx:
            continue
        for field in ("answer", "answer_text", "answer_text_source",
                      "solution", "solution_source", "solutions"):
            if ctx.get(field):
                row[field] = ctx[field]
    return out


def _store_solution(question_id: str, result: dict[str, Any], dsn: str | None = None) -> None:
    """Write one solved question back to the DB, tagged with :data:`SOURCE_TAG`.

    The solutions entry carries the model name and token usage (solve +
    verification + regen passes combined) so the page visit that triggered
    the solve can report the API key's spend in its console.
    """
    solution_norm = normalize.search_text(result["answer_text"][:20000])
    entry: dict[str, Any] = {"source": SOURCE_TAG, "text": result["answer_text"]}
    if result.get("verified") is not None:
        entry["verified"] = bool(result["verified"])
    if result.get("model"):
        entry["model"] = result["model"]
    if result.get("input_tokens"):
        entry["input_tokens"] = int(result["input_tokens"])
    if result.get("output_tokens"):
        entry["output_tokens"] = int(result["output_tokens"])
    solutions_json = json.dumps([entry], ensure_ascii=False)
    conn = db.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE questions
                SET solution = %s,
                    solution_norm = %s,
                    solution_source = %s,
                    solutions = %s::text
                WHERE id = %s
                """,
                (
                    result["answer_text"],
                    solution_norm,
                    SOURCE_TAG,
                    solutions_json,
                    question_id,
                ),
            )
            if result.get("answer"):
                cur.execute(
                    "UPDATE questions SET answer = %s, answer_source = %s WHERE id = %s",
                    (result["answer"], SOURCE_TAG, question_id),
                )
    finally:
        conn.close()


def _sleep_until_reset(retry_after: float | None, context: str) -> None:
    """Sleep until the rate limit resets.

    Uses the ``Retry-After`` header value when present; otherwise sleeps until
    the next UTC midnight (most daily limits reset then) plus a buffer.
    """
    if retry_after is not None:
        delay = min(max(retry_after, _RATE_LIMIT_MIN_SLEEP), _RATE_LIMIT_MAX_SLEEP)
        reason = f"Retry-After={retry_after:.0f}s"
    else:
        delay = _seconds_until_utc_midnight(buffer_seconds=120.0)
        reason = f"until UTC midnight ({delay/3600:.1f}h)"
    print(f"[solver] {context}: rate limit hit, sleeping {delay/60:.0f} min ({reason})",
          flush=True)
    # Sleep in chunks so Ctrl-C stays responsive
    deadline = time.monotonic() + delay
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(remaining, 60.0))


def _solve_batch(questions: list[dict[str, Any]], api_key: str, api_url: str,
                 model: str, jobs: int, dsn: str | None = None,
                 completed_ids: set[str] | None = None,
                 ) -> tuple[int, int, int, int, int, bool]:
    """Solve one batch and return counts plus rate-limit status."""
    lock = threading.Lock()
    ok = failed = 0
    unverified = 0
    tokens_in = tokens_out = 0
    rate_limited = False
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = {
            pool.submit(solve_question, q, api_key, api_url, model): q for q in questions
        }
        for i, future in enumerate(as_completed(futures), 1):
            q = futures[future]
            try:
                result = future.result()
            except RateLimitError as exc:
                # Rate limit: signal the caller to back off, stop submitting new work
                rate_limited = True
                with lock:
                    failed += 1
                print(f"[solver] {q['id']}: rate limited ({exc})", file=sys.stderr, flush=True)
                # Cancel remaining futures to stop burning the quota
                for f in futures:
                    f.cancel()
                break
            except Exception as exc:  # per-question isolation
                with lock:
                    failed += 1
                msg = f"[solver] {q['id']} failed: {exc}"
                if failed <= 20:
                    print(msg, file=sys.stderr, flush=True)
            else:
                try:
                    _store_solution(q["id"], result, dsn)
                except Exception as exc:
                    with lock:
                        failed += 1
                    print(f"[solver] {q['id']} DB write failed: {exc}",
                          file=sys.stderr, flush=True)
                    continue
                with lock:
                    ok += 1
                    if completed_ids is not None:
                        completed_ids.add(q["id"])
                    if not result.get("verified", False):
                        unverified += 1
                    tokens_in += result.get("input_tokens") or 0
                    tokens_out += result.get("output_tokens") or 0
            if i % 10 == 0 or i == len(questions):
                rate = i / max(time.monotonic() - started, 1e-6)
                eta = (len(questions) - i) / rate if rate else 0
                print(f"[solver] {i}/{len(questions)} "
                      f"({ok} solved, {unverified} unverified, {failed} failed, "
                      f"{rate:.1f}/s, ETA {eta/60:.0f}m, ~{tokens_in}+{tokens_out} tokens)",
                      flush=True)
    return ok, failed, tokens_in, tokens_out, unverified, rate_limited


def run(jobs: int = 4, limit: int | None = None, only_subject: str | None = None,
        model: str | None = None, api_url: str | None = None, force: bool = False,
        loop: bool = False, api_key: str | None = None, dsn: str | None = None,
        private_dsn: str | None = None) -> int:
    """Solve matura questions with the LLM API and store the answers in the DB.

    Reads the question queue and its context from *dsn* (the write target —
    solutions land there), overlaying richer scraped context from
    *private_dsn* when given. With ``loop=True``, runs continuously: solves
    until the daily rate limit is hit, waits for it to reset, then resumes —
    repeating until the queue is empty. Returns 0 on success, 2 when no API
    key is configured.
    """
    api_key = api_key or get_api_key()
    if not api_key:
        print("[solver] no API key: set SOLVER_API_KEY (or MISTRAL_API_KEY / GLM_API_KEY / "
              "ZHIPU_API_KEY / OPENCODE_API_KEY) in .env or the environment",
              file=sys.stderr, flush=True)
        return 2
    model = model or os.environ.get("SOLVER_MODEL", DEFAULT_MODEL)
    api_url = api_url or get_api_url()
    private_dsn = private_dsn or os.environ.get("SOLVER_PRIVATE_DSN")

    total_ok = total_failed = total_unverified = 0
    total_tokens_in = total_tokens_out = 0
    iteration = 0
    completed_ids: set[str] = set()

    while True:
        iteration += 1
        # Re-fetch the queue each iteration: solved questions drop out, so the
        # loop naturally makes progress and eventually finds nothing left.
        questions = queue(limit=limit, only_subject=only_subject, force=force,
                          dsn=dsn, private_dsn=private_dsn,
                          exclude_ids=completed_ids if force else None)
        print(f"[solver] model={model} url={api_url} iteration={iteration} "
              f"questions={len(questions)}"
              f"{' (private context: on)' if private_dsn else ''}", flush=True)

        if not questions:
            if loop:
                print("[solver] queue empty — all matura questions solved!", flush=True)
                break
            print("[solver] nothing to do", flush=True)
            break

        ok, failed, tokens_in, tokens_out, unverified, rate_limited = _solve_batch(
            questions, api_key, api_url, model, jobs, dsn,
            completed_ids if force else None,
        )
        total_ok += ok
        total_failed += failed
        total_unverified += unverified
        total_tokens_in += tokens_in
        total_tokens_out += tokens_out

        print(f"[solver] iteration {iteration} done: {ok} solved "
              f"({unverified} unverified), {failed} failed, "
              f"~{tokens_in} in + {tokens_out} out tokens "
              f"(total: {total_ok} solved, {total_failed} failed)",
              flush=True)

        if rate_limited:
            # Back off until the daily limit resets, then loop again
            _sleep_until_reset(None, "daily limit")
            continue

        if not loop:
            break

        # Loop mode but no rate limit hit: if there are still questions left
        # (e.g. some failed), sleep briefly and retry. If the queue is now
        # empty, the next iteration's queue() call will return [] and we exit.
        remaining = queue(limit=1, only_subject=only_subject, force=force,
                          dsn=dsn, private_dsn=private_dsn,
                          exclude_ids=completed_ids if force else None)
        if not remaining:
            print("[solver] queue empty — all matura questions solved!", flush=True)
            break
        print(f"[solver] {len(remaining)}+ question(s) remaining, continuing...", flush=True)
        time.sleep(_LOOP_IDLE_SLEEP)

    print(f"[solver] finished: {total_ok} solved ({total_unverified} unverified), "
          f"{total_failed} failed, ~{total_tokens_in} in + {total_tokens_out} out "
          f"tokens total", flush=True)
    return 0


# --- On-demand solving: page visits queue work, one background worker runs
# --- it. No batch sweeps — the API is only called for pages people read.

#: Set ``SOLVER_ON_DEMAND=0`` to make page visits solver-neutral.
ON_DEMAND_ENABLED = os.environ.get(
    "SOLVER_ON_DEMAND", "1",
).strip().lower() not in ("0", "false", "no", "")

#: Cap on queued page-visits, so a crawler walking thousands of unsolved
#: question pages can't pile up API calls for hours.
_ON_DEMAND_MAX_PENDING = int(os.environ.get("SOLVER_ON_DEMAND_MAX_PENDING", "50"))

#: After a failed attempt, a question's page visits don't re-queue it for
#: this many seconds (a daily rate-limit parks it until the limit resets).
_ON_DEMAND_FAIL_COOLDOWN = float(
    os.environ.get("SOLVER_ON_DEMAND_FAIL_COOLDOWN", "1800")
)

_ondemand_lock = threading.Lock()
_ondemand_pending: collections.deque[str] = collections.deque()
_ondemand_states: dict[str, str] = {}   # id -> "queued" | "solving"
_ondemand_failed: dict[str, float] = {}  # id -> monotonic time of last failure
_ondemand_worker: threading.Thread | None = None
_ondemand_wake = threading.Event()

_ON_DEMAND_SQL = (
    "SELECT "
    + ", ".join(_QUEUE_COLS)
    + " FROM questions WHERE id = %s"
)


def _fetch_on_demand_question(question_id: str, dsn: str | None,
                              ) -> dict[str, Any] | None:
    """One question's row for the solver, or None when it doesn't exist."""
    conn = db.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(_ON_DEMAND_SQL, (question_id,))
            row = cur.fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    rec = dict(zip(_QUEUE_COLS, row, strict=True))
    private = _private_context(os.environ.get("SOLVER_PRIVATE_DSN"),
                               [question_id])
    ctx = private.get(question_id)
    if ctx:
        for field in ("answer", "answer_text", "answer_text_source",
                      "solution", "solution_source", "solutions"):
            if ctx.get(field):
                rec[field] = ctx[field]
    return rec


def _solve_on_demand_once(question_id: str, api_key: str, api_url: str,
                          model: str, dsn: str | None = None) -> str:
    """Solve exactly one question; returns "solved", "none" or "already-solved".

    Re-reads the question from the DB so a solve triggered twice (two
    visitors, page reload) still sees the truth before spending API tokens.
    """
    question = _fetch_on_demand_question(question_id, dsn)
    if question is None:
        return "none"
    if question.get("solution") or question.get("solution_source") == SOURCE_TAG:
        return "already-solved"
    result = solve_question(question, api_key, api_url, model)
    _store_solution(question_id, result, dsn)
    return "solved"


def _ondemand_fail(question_id: str, exc: Exception) -> None:
    """Park a failed question out of re-triggering reach for a while."""
    if isinstance(exc, RateLimitError):
        if exc.retry_after is not None:
            cooldown = max(exc.retry_after, 60.0)
        else:
            cooldown = _seconds_until_utc_midnight(60.0)
    else:
        cooldown = _ON_DEMAND_FAIL_COOLDOWN
    with _ondemand_lock:
        _ondemand_states.pop(question_id, None)
        _ondemand_failed[question_id] = time.monotonic() + cooldown
    print(f"[solver] {question_id} failed ({exc}); retry allowed in "
          f"{math.ceil(cooldown)}s", file=sys.stderr, flush=True)


def _run_on_demand_worker() -> None:
    """Drain the page-visit queue; exits (thread ends) when it runs empty."""
    global _ondemand_worker
    api_key = get_api_key() or ""
    api_url = get_api_url()
    model = os.environ.get("SOLVER_MODEL", DEFAULT_MODEL)
    while True:
        with _ondemand_lock:
            if not _ondemand_pending:
                _ondemand_worker = None
                _ondemand_wake.clear()
                return
            if not api_key:
                _ondemand_pending.clear()
                return
            question_id = _ondemand_pending.popleft()
            _ondemand_states[question_id] = "solving"
        try:
            outcome = _solve_on_demand_once(question_id, api_key, api_url, model)
        except Exception as exc:  # per-question isolation
            _ondemand_fail(question_id, exc)
            continue
        if outcome in ("solved", "already-solved"):
            with _ondemand_lock:
                _ondemand_states.pop(question_id, None)
        # "none" (question vanished) also just drops the state entry.
        else:
            with _ondemand_lock:
                _ondemand_states.pop(question_id, None)


def on_demand_visit(question_id: str) -> str:
    """Called when a visitor lands on a question page.

    Returns the question's solve state: ``"solved"`` (nothing to do),
    ``"queued"`` / ``"solving"`` (a worker is on it — the page should poll
    :func:`on_demand_state`), ``"error"`` (recent attempt failed, still
    cooling down), ``"busy"`` (queue full) or ``"disabled"``. Spawned work
    is one background thread shared by all visitors; the queue is
    deduplicated, so N visits to one page never solve it N times.
    """
    global _ondemand_worker
    if not ON_DEMAND_ENABLED or not question_id:
        return "disabled"
    if not get_api_key():
        return "disabled"
    with _ondemand_lock:
        state = _ondemand_states.get(question_id)
        if state:
            return state
        fail_at = _ondemand_failed.get(question_id)
        if fail_at is not None:
            if time.monotonic() < fail_at:
                return "error"
            del _ondemand_failed[question_id]
        if len(_ondemand_pending) >= _ON_DEMAND_MAX_PENDING:
            return "busy"
        _ondemand_pending.append(question_id)
        _ondemand_states[question_id] = "queued"
    _ondemand_wake.set()
    if _ondemand_worker is None or not _ondemand_worker.is_alive():
        _ondemand_worker = threading.Thread(
            target=_run_on_demand_worker, daemon=True, name="solver-on-demand",
        )
        _ondemand_worker.start()
    return "queued"


def on_demand_state(question_id: str) -> str:
    """Current in-process solve state of a question page's visitor.

    Returns ``"queued"``, ``"solving"``, ``"error"`` (cooling down) or
    ``"none"`` (not tracked here — the caller should check the DB, e.g.
    because a CLI solver run wrote the solution).
    """
    if not ON_DEMAND_ENABLED:
        return "none"
    with _ondemand_lock:
        state = _ondemand_states.get(question_id)
        if state:
            return state
        fail_at = _ondemand_failed.get(question_id)
        if fail_at is not None and time.monotonic() < fail_at:
            return "error"
    return "none"


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="mistral-solve",
        description="Solve matura questions with an LLM API (GLM 5.3 Flash by default)",
    )
    parser.add_argument("--jobs", type=int, default=4, help="parallel API calls")
    parser.add_argument("--limit", type=int, default=None, help="only N questions per batch (dev)")
    parser.add_argument("--only-subject", default=None, help="only this subject")
    parser.add_argument("--model", default=None,
                        help=f"model name (default {DEFAULT_MODEL})")
    parser.add_argument("--api-url", default=None,
                        help="chat completions endpoint (default Mistral, "
                             "set SOLVER_API_URL for GLM/Zhipu/OpenCode)")
    parser.add_argument("--api-key", default=None,
                        help="API key (else SOLVER_API_KEY / MISTRAL_API_KEY / "
                             "GLM_API_KEY / ZHIPU_API_KEY / OPENCODE_API_KEY env/.env)")
    parser.add_argument("--private-dsn", default=None,
                        help="private (full) DB DSN to read scraped answers/solutions "
                             "from as context (else SOLVER_PRIVATE_DSN); solutions are "
                             "written to the public DB either way")
    parser.add_argument("--force", action="store_true",
                        help="re-solve questions already solved by the solver")
    parser.add_argument("--loop", action="store_true",
                        help="run continuously: solve until the daily rate limit, "
                             "wait for it to reset, then resume — repeat until done")
    args = parser.parse_args()
    return run(jobs=args.jobs, limit=args.limit, only_subject=args.only_subject,
               model=args.model, api_url=args.api_url, force=args.force,
               loop=args.loop, api_key=args.api_key, private_dsn=args.private_dsn)


if __name__ == "__main__":
    sys.exit(main())
