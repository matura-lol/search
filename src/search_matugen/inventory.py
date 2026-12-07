"""Inventory of the ``arkusze`` corpus.

Walks every exam directory, classifies its PDFs (exam / answer key /
transcript), pairs them into papers, parses subject/year/level/category from
the directory name, and hashes each file. Output is a resumable JSON snapshot
(``data/inventory.json``) so later stages never re-read the 14 GB corpus.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from search_matugen import config

ANSWER_SUFFIX = "-odpowiedzi"
TRANSCRIPT_SUFFIX = "-transkrypcja"
# Vocational practical exams publish their key as ``…-zasady-oceniania``
# (scoring rules) instead of ``-odpowiedzi``.
RUBRIC_SUFFIX = "-zasady-oceniania"

MONTHS = {
    "styczen": "styczen",
    "luty": "luty",
    "marzec": "marzec",
    "kwiecien": "kwiecien",
    "maj": "maj",
    "czerwiec": "czerwiec",
    "lipiec": "lipiec",
    "sierpien": "sierpien",
    "wrzesien": "wrzesien",
    "pazdziernik": "pazdziernik",
    "listopad": "listopad",
    "grudzien": "grudzien",
}

LEVELS = ("podstawowa", "rozszerzona")

# Longest subjects first so `jezyk-polski-i-matematyka` wins over `jezyk-polski`.
SUBJECTS = [
    "jezyk-polski-i-matematyka",
    "matematyczno-przyrodniczy",
    "historia-i-wos",
    "jezyk-angielski",
    "jezyk-niemiecki",
    "jezyk-hiszpanski",
    "jezyk-wloski",
    "jezyk-polski",
    "historia-sztuki",
    "informatyka",
    "matematyka",
    "geografia",
    "biologia",
    "filozofia",
    "historia",
    "chemia",
    "fizyka",
    "wos",
    "przyrodniczy",
    "humanistyczny",
    "wiedza-o-spoleczenstwie",
]

CATEGORY_KEYWORDS = [
    ("informator-egzamin-zawodowy", "informator-zawodowy"),
    ("informator-maturalny", "informator-maturalny"),
    ("egzamin-osmoklasisty", "egzamin-osmoklasisty"),
    ("egzamin-gimnazjalny", "egzamin-gimnazjalny"),
    ("sprawdzian-szostoklasisty", "sprawdzian-szostoklasisty"),
    ("egzaminy-zawodowe", "egzamin-zawodowy"),
    ("egzamin-zawodowy", "egzamin-zawodowy"),
    ("probna", "probna"),
    ("pruobna", "probna"),
    ("przykladowy", "przykladowy"),
    ("matura", "matura"),
    ("tablice", "tablice"),
    ("wzory", "tablice"),
]

_YEAR_RE = re.compile(r"(?:19|20)\d{2}")


@dataclass
class PdfRecord:
    dir_name: str
    filename: str
    rel_path: str
    kind: str  # exam | answer | transcript
    sha256: str
    size: int
    seq: int


@dataclass
class Paper:
    id: str
    dir_name: str
    subject: str
    subject_label: str
    category: str
    year: int
    month: str | None
    level: str | None
    variant: str | None
    seq: int
    exam_pdf: str | None = None
    key_pdf: str | None = None
    transcript_pdf: str | None = None
    source_sha256: str | None = None
    files: list[PdfRecord] = field(default_factory=list)


def _strip_kind(name: str) -> tuple[str, str, int]:
    """Return (base_id, kind, seq) for a directory name.

    The duplicate suffix (``-2`` / ``-3``) is stripped first so
    ``…-odpowiedzi-2`` is recognised as an answer key.
    """
    base = name
    seq = 0
    m = re.search(r"-([23])$", base)
    if m:
        seq = int(m.group(1))
        base = base[: -len(m.group(0))]
    kind = "exam"
    if base.endswith(TRANSCRIPT_SUFFIX):
        base = base[: -len(TRANSCRIPT_SUFFIX)]
        kind = "transcript"
    elif base.endswith(ANSWER_SUFFIX):
        base = base[: -len(ANSWER_SUFFIX)]
        kind = "answer"
    elif base.endswith(RUBRIC_SUFFIX):
        base = base[: -len(RUBRIC_SUFFIX)]
        kind = "answer"
    return base, kind, seq


def _parse_category(*parts: str) -> str:
    text = "-".join(parts)
    for needle, cat in CATEGORY_KEYWORDS:
        if needle in text:
            return cat
    return "inne"


def parse_paper_id(paper_id: str) -> dict[str, Any]:
    """Best-effort metadata from a paper directory id."""
    parts = paper_id.split("-")
    year = 0
    year_idx = -1
    for i, part in enumerate(parts):
        if _YEAR_RE.fullmatch(part):
            year = int(part)
            year_idx = i
            break

    month = None
    level = None
    variant = None
    for part in parts:
        if part in MONTHS:
            month = MONTHS[part]
        if part in LEVELS:
            level = part
    if "stara" in parts:
        variant = "stara"

    prefix = "-".join(parts[:year_idx]) if year_idx > 0 else paper_id
    category = _parse_category(paper_id)
    subject = None
    subject_label = prefix
    for subj in SUBJECTS:
        if prefix.startswith(subj):
            subject = subj
            break
    if subject is None:
        # Informatory start with "informator", not a subject; give them a real
        # facet instead of a bogus `subject='informator'`.
        if category == "informator-zawodowy":
            subject = "egzamin-zawodowy"
        elif category == "informator-maturalny":
            subject = next((s for s in SUBJECTS if s in parts), "egzamin-maturalny")
        else:
            subject = parts[0] if parts else "inne"

    return {
        "subject": subject,
        "subject_label": subject_label,
        "category": category,
        "year": year,
        "month": month,
        "level": level,
        "variant": variant,
    }


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def scan(root: Path | None = None, progress: bool = True) -> dict[str, Any]:
    """Walk every directory under ``root`` and build the paper inventory."""
    root = root or config.ARKUSZE_ROOT
    if not root.is_dir():
        raise FileNotFoundError(f"arkusze root not found: {root}")

    papers: dict[str, Paper] = {}
    hash_cache: dict[str, tuple[str, int]] = {}
    dirs = sorted(p for p in root.iterdir() if p.is_dir())
    for i, directory in enumerate(dirs, 1):
        pdfs = sorted(directory.glob("*.pdf"))
        if not pdfs:
            continue
        name = directory.name
        base, kind, seq = _strip_kind(name)
        paper_id = f"{base}-{seq}" if seq else base
        paper = papers.get(paper_id)
        if paper is None:
            meta = parse_paper_id(paper_id)
            paper = Paper(id=paper_id, dir_name=name, seq=seq, **meta)
            papers[paper_id] = paper
        for pdf in pdfs:
            rel = pdf.relative_to(root).as_posix()
            if rel not in hash_cache:
                hash_cache[rel] = (sha256_file(pdf), pdf.stat().st_size)
            digest, size = hash_cache[rel]
            record = PdfRecord(
                dir_name=name,
                filename=pdf.name,
                rel_path=rel,
                kind=kind,
                sha256=digest,
                size=size,
                seq=seq,
            )
            paper.files.append(record)
            if kind == "exam" and paper.exam_pdf is None:
                paper.exam_pdf = rel
                paper.source_sha256 = digest
            elif kind == "answer" and paper.key_pdf is None:
                paper.key_pdf = rel
            elif kind == "transcript" and paper.transcript_pdf is None:
                paper.transcript_pdf = rel
            if kind == "exam":
                paper.seq = seq
        if progress and i % 500 == 0:
            print(f"  [inventory] {i}/{len(dirs)} dirs", flush=True)

    return {
        "root": str(root),
        "total_papers": len(papers),
        "total_files": sum(len(p.files) for p in papers.values()),
        "papers": [asdict(p) for p in papers.values()],
    }


def write_snapshot(data: dict[str, Any], path: Path | None = None) -> Path:
    path = path or config.DATA_ROOT / "inventory.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return path


def load_snapshot(path: Path | None = None) -> dict[str, Any]:
    path = path or config.DATA_ROOT / "inventory.json"
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    print(f"[inventory] scanning {config.ARKUSZE_ROOT} ...")
    data = scan()
    path = write_snapshot(data)
    print(f"[inventory] {data['total_papers']} papers, {data['total_files']} files -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
