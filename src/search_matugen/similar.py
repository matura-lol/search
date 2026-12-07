"""Text similarity between questions, for the "Podobne zadania" panel.

Run at the end of ``load`` (and as ``search-matugen similar``). For every
question it stores the most similar *other* tasks of the same subject in
``question_similar``: TF-IDF over the normalised text (words and word pairs,
sublinear tf, softened idf so shared task structure — "W trzech plikach
tekstowych … pierwszy wiersz jest nagłówkowy" — still counts), cosine
similarity computed in sparse chunks per subject.

The list is cleaned so it shows *other* tasks: not the question's own paper or
its other-formula / pseudo-paper copies, nothing that is the same task again
(near-identical text), and no two near-identical picks.
"""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import sys
import time
from itertools import pairwise

import numpy as np
import psycopg
from scipy import sparse

from search_matugen import db

TOKEN = re.compile(r"[a-z0-9]{3,}")
#: Similar tasks kept per question (the panel shows RELATED_LIMIT of them).
KEEP = 8
#: Candidates considered per question before cleaning.
CANDIDATES = 40
#: Cosine at or above this is the same task again (another copy/formula), not a similar one.
SAME_TASK = 0.85
#: Two picks this close to each other are the same task twice: keep the first.
DIVERSITY = 0.8
#: Below this nothing meaningful is shared.
MIN_SCORE = 0.05
#: Upper bound for one dense chunk of the similarity matrix (floats).
CHUNK_CELLS = 30_000_000

TABLE_SQL = """
CREATE TABLE IF NOT EXISTS question_similar (
    question_id TEXT PRIMARY KEY,
    similar_ids TEXT[] NOT NULL,
    scores      REAL[] NOT NULL
)
"""


def _log(msg: str) -> None:
    print(f"[similar] {msg}", file=sys.stderr, flush=True)


def _paper_key(paper_id: str) -> str:
    """Papers that hold the same exam: '-stara' formula copies, '-2' re-issues."""
    key = re.sub(r"-\d+$", "", paper_id)
    return key.replace("-matura-stara-", "-matura-")


def _vectors(texts: list[str]) -> sparse.csr_matrix:
    vocab: dict[str, int] = {}
    indptr, indices, counts = [0], [], []
    for text in texts:
        words = TOKEN.findall(text)
        tf: dict[int, int] = {}
        for tok in (*words, *(f"{a}_{b}" for a, b in pairwise(words))):
            j = vocab.setdefault(tok, len(vocab))
            tf[j] = tf.get(j, 0) + 1
        indices.extend(tf)
        counts.extend(tf.values())
        indptr.append(len(indices))
    n = len(texts)
    x = sparse.csr_matrix((np.asarray(counts, dtype=np.float32), np.asarray(indices),
                           np.asarray(indptr)), shape=(n, len(vocab)))
    df = np.bincount(x.indices, minlength=x.shape[1])
    idf = np.sqrt(np.log((1 + n) / (1 + df)) + 1)
    weight = np.where((df >= 2) & (df <= 0.9 * n), idf, 0).astype(np.float32)
    x.data = np.log1p(x.data)
    x = (x @ sparse.diags(weight)).tocsr()
    norms = np.sqrt(np.asarray(x.multiply(x).sum(axis=1)).ravel())
    norms[norms == 0] = 1
    return (sparse.diags((1 / norms).astype(np.float32)) @ x).tocsr()


def similar_for_subject(rows: list[tuple[str, str, str]]) -> dict[str, list[tuple[str, float]]]:
    """rows: (question id, paper id, normalised text) of one subject."""
    n = len(rows)
    if n < 2:
        return {}
    ids = [r[0] for r in rows]
    keys = [_paper_key(r[1]) for r in rows]
    x = _vectors([r[2] for r in rows])
    xt = x.T.tocsr()
    k = min(CANDIDATES, n - 1)
    chunk = max(1, min(2000, CHUNK_CELLS // n))
    out: dict[str, list[tuple[str, float]]] = {}
    for start in range(0, n, chunk):
        scores = (x[start:start + chunk] @ xt).toarray()
        for i in range(scores.shape[0]):
            row = scores[i]
            me = start + i
            cand = np.argpartition(-row, k)[:k + 1]
            cand = cand[np.argsort(-row[cand])]
            cand = [int(j) for j in cand
                    if MIN_SCORE <= row[j] < SAME_TASK and j != me and keys[j] != keys[me]]
            if not cand:
                continue
            # candidate-vs-candidate similarity in one small product, then a greedy pick
            # that skips anything near-identical to a task already picked
            near = (x[cand] @ x[cand].T).toarray() if len(cand) > 1 else None
            picked: list[int] = []
            for a in range(len(cand)):
                if near is not None and any(near[a, b] >= DIVERSITY for b in picked):
                    continue
                picked.append(a)
                if len(picked) == KEEP:
                    break
            out[ids[me]] = [(ids[cand[a]], round(float(row[cand[a]]), 4)) for a in picked]
    return out


def _staging_name() -> str:
    """A staging table name unique to this build (never shared between runs)."""
    return f"question_similar_new_{os.getpid()}_{secrets.token_hex(4)}"


def _swap_similar(conn: psycopg.Connection, staging: str, attempts: int = 30) -> None:
    """Atomically replace ``question_similar`` with the staged table.

    The live table is locked only for the short DROP+RENAME; a lock timeout
    (with retry) keeps a long-running lookup from stalling the swap, and the
    rename never waits on a competing build's COPY because *staging* is unique
    to this run.
    """
    for attempt in range(1, attempts + 1):
        try:
            with conn.transaction(), conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '3s'")
                cur.execute("DROP TABLE IF EXISTS question_similar")
                cur.execute(f"ALTER TABLE {staging} RENAME TO question_similar")
                cur.execute(f"ALTER INDEX IF EXISTS {staging}_pkey "
                            "RENAME TO question_similar_pkey")
            return
        except psycopg.errors.LockNotAvailable:
            if attempt == attempts:
                raise


def build(conn: psycopg.Connection) -> int:
    """Recompute question_similar from the loaded questions; returns rows written.

    Serialized by an advisory lock and staged in a run-scoped table, so two
    concurrent builds cannot clobber each other's staging or hold the live
    table while a competing COPY is still running.
    """
    t0 = time.perf_counter()
    db.acquire_lock(conn, db.SIMILAR_LOCK_KEY)
    try:
        by_subject: dict[str, list[tuple[str, str, str]]] = {}
        # a server-side cursor streams the rows; it needs a transaction (connections are autocommit)
        with conn.transaction(), conn.cursor(name="similar_src") as cur:
            cur.itersize = 20_000
            cur.execute("SELECT id, paper_id, subject, text_norm FROM questions "
                        "WHERE duplicate_of IS NULL AND text_norm IS NOT NULL "
                        "AND length(text_norm) > 40")
            for qid, paper_id, subject, text in cur:
                by_subject.setdefault(subject or "", []).append((qid, paper_id, text))
        result: dict[str, list[tuple[str, float]]] = {}
        for subject, rows in sorted(by_subject.items(), key=lambda kv: -len(kv[1])):
            t1 = time.perf_counter()
            result.update(similar_for_subject(rows))
            if len(rows) >= 5000:
                _log(f"{subject}: {len(rows):,} questions, {time.perf_counter() - t1:.0f}s")
        staging = _staging_name()
        try:
            with conn.cursor() as cur:
                cur.execute(f"DROP TABLE IF EXISTS {staging}")
                cur.execute(TABLE_SQL.replace("question_similar", staging, 1))
                copy_sql = (f"COPY {staging} (question_id, similar_ids, scores) "
                            "FROM STDIN")
                with cur.copy(copy_sql) as copy:
                    for qid, picks in result.items():
                        copy.write_row((qid, [p[0] for p in picks],
                                        [p[1] for p in picks]))
            # swap atomically so the site never sees a half-built table
            _swap_similar(conn, staging)
        except BaseException:
            # Never leave a half-built staging table behind.
            with contextlib.suppress(Exception), conn.cursor() as cur:
                cur.execute(f"DROP TABLE IF EXISTS {staging}")
            raise
        _log(f"{len(result):,} questions in {len(by_subject)} subjects, "
             f"{time.perf_counter() - t0:.0f}s")
        return len(result)
    finally:
        with contextlib.suppress(Exception):
            db.release_lock(conn, db.SIMILAR_LOCK_KEY)


#: Text matches weaker than this are worse than a shared-topic match; not shown.
SHOW_MIN = 0.15


def lookup(cur: psycopg.Cursor, question_id: str) -> list[str]:
    """Similar question ids worth showing (empty if none or no table yet)."""
    try:
        cur.execute("SELECT array(SELECT i FROM unnest(similar_ids, scores) AS t(i, s) "
                    "WHERE s >= %s) FROM question_similar WHERE question_id = %s",
                    (SHOW_MIN, question_id))
    except psycopg.errors.UndefinedTable:  # not built yet (before the first load with it)
        return []
    row = cur.fetchone()
    return list(row[0]) if row else []


def run() -> int:
    with db.connect() as conn:
        build(conn)
    return 0
