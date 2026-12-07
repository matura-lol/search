"""PostgreSQL schema and connection helpers.

Search uses a GIN-indexed ``tsvector`` over app-normalized text (the pipeline
folds diacritics and repairs legacy mojibake before storing) plus a trigram
index for typo tolerance. Facets are denormalized onto ``questions`` so result
filtering and counts never need a join.
"""

from __future__ import annotations

import atexit
import os
import secrets
import threading
from typing import Any

import psycopg
from psycopg import sql as psql
from psycopg_pool import ConnectionPool

from search_matugen import config

TABLES_SCHEMA = """
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS ltree;

CREATE TABLE IF NOT EXISTS papers (
    id            text PRIMARY KEY,
    dir_name      text NOT NULL,
    subject       text NOT NULL,
    subject_label text,
    category      text NOT NULL,
    year          integer NOT NULL DEFAULT 0,
    month         text,
    level         text,
    variant       text,
    seq           integer NOT NULL DEFAULT 0,
    exam_pdf      text,
    key_pdf       text,
    transcript_pdf text,
    source_sha256 bytea,
    page_count    integer,
    engine        text,
    question_count integer NOT NULL DEFAULT 0,
    duplicate_of  text
);

CREATE TABLE IF NOT EXISTS files (
    sha256   bytea PRIMARY KEY,
    rel_path text,
    size     bigint,
    kind     text,
    seen     integer NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS questions (
    id          text PRIMARY KEY,
    paper_id    text NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    number      text NOT NULL,
    parent      text,
    sort        real,
    points      integer,
    ptype       text,
    subject     text NOT NULL,
    category    text NOT NULL,
    year        integer NOT NULL DEFAULT 0,
    month       text,
    level       text,
    variant     text,
    text        text,
    text_norm   text,
    solution_norm text,
    meta_norm   text,
    answer      text,
    answer_text text,
    solution    text,
    solutions   text,
    answer_page integer,
    page_from   integer,
    page_to     integer,
    y_from      real,
    y_to        real,
    needs_image boolean NOT NULL DEFAULT false,
    image       text,
    solution_image text,
    topics      text,
    -- Precomputed text array of topics for instant GIN-indexed set-overlap queries
    topics_arr  text[],
    -- Hierarchical topic paths modeled with PostgreSQL ltree for subtree matching
    topic_paths ltree[],
    difficulty  smallint,
    solution_method text,
    answer_form text,
    jev_group   text,
    group_label text,
    meta_tags   text,
    answer_source   text,
    answer_text_source text,
    solution_source text,
    topics_source   text,
    text_source     text,
    duplicate_of    text,
    -- Where a task sits in its printed source (task collections).
    source_ref      text,
    -- The page the task was taken from, linked from the question page.
    source_url      text,
    source      text NOT NULL DEFAULT 'ocr',
    text_vec    tsvector GENERATED ALWAYS AS
                (to_tsvector('simple', coalesce(text_norm, ''))) STORED,
    meta_vec    tsvector GENERATED ALWAYS AS
                (to_tsvector('simple', coalesce(meta_norm, ''))) STORED,
    -- Worked solutions live in their own vector so a stray word in an
    -- explanation never drags a task into an unrelated query (a "średnia"
    -- solution mentioning "prawdopodobieństwo" must not match that query).
    solution_vec tsvector GENERATED ALWAYS AS
                (to_tsvector('simple', coalesce(solution_norm, ''))) STORED
);

-- source_url came after the table shipped: give a corpus loaded before it the
-- (empty) column, since the server selects it. Checked first so the common case
-- takes no ACCESS EXCLUSIVE lock on the live table.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = current_schema()
                     AND table_name = 'questions' AND column_name = 'source_url') THEN
        ALTER TABLE questions ADD COLUMN source_url text;
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS search_token (
    token text PRIMARY KEY,
    n     integer NOT NULL DEFAULT 0
);

-- Small key/value store; ``loaded_at`` is the corpus build time, used for a
-- truthful sitemap lastmod and schema dateModified (never a fake "today").
CREATE TABLE IF NOT EXISTS corpus_meta (
    key   text PRIMARY KEY,
    value text
);

-- Precomputed groups of related problems (Jev signature: topic · method ·
-- difficulty · capability bits). Rebuilt by the loader from the tag ledger.
CREATE TABLE IF NOT EXISTS question_group (
    id         text PRIMARY KEY,
    label      text,
    subject    text,
    topic      text,
    method     text,
    difficulty smallint,
    size       integer NOT NULL DEFAULT 0
);

-- Community "wrong category" votes. Deliberately kept out of the truncated
-- tables so the preferences survive a corpus reload; the loader re-applies
-- them to questions.topics, retaining the source topic but preferring the
-- community one.
CREATE TABLE IF NOT EXISTS question_topic_vote (
    question_id text NOT NULL,
    topic       text NOT NULL,
    voter       text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (question_id, topic, voter)
);
CREATE TABLE IF NOT EXISTS question_user_topic (
    question_id text PRIMARY KEY,
    topic       text NOT NULL,
    votes       integer NOT NULL DEFAULT 0,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Usage analytics: daily page-view counts per section plus per-day hashed
-- unique visitors. Outside the truncated corpus tables so the counters
-- survive a reload. ``analytics_unique`` holds salted, per-day IP hashes only
-- (no raw addresses, no cross-day linking).
CREATE TABLE IF NOT EXISTS analytics_daily (
    day       date NOT NULL,
    section   text NOT NULL,
    views     integer NOT NULL DEFAULT 0,
    searches  integer NOT NULL DEFAULT 0,
    bot_views integer NOT NULL DEFAULT 0,
    PRIMARY KEY (day, section)
);
CREATE TABLE IF NOT EXISTS analytics_unique (
    day       date NOT NULL,
    ip_hash   text NOT NULL,
    PRIMARY KEY (day, ip_hash)
);
"""

INDEXES_SCHEMA = """
CREATE INDEX IF NOT EXISTS questions_paper_idx ON questions (paper_id);
CREATE INDEX IF NOT EXISTS questions_facets_idx ON questions (subject, category, year, level);
CREATE INDEX IF NOT EXISTS papers_facets_idx ON papers (subject, category, year, level);
-- The solver queue scans for questions with no answer at all; a partial index
-- keeps that gap query off a full table scan.
CREATE INDEX IF NOT EXISTS questions_gap_idx ON questions (paper_id, sort)
    WHERE (answer_text IS NULL OR answer_text = '')
      AND (answer IS NULL OR answer = '')
      AND (solution_image IS NULL OR solution_image = '')
      AND (solution IS NULL OR solution = '');
CREATE INDEX IF NOT EXISTS questions_difficulty_idx ON questions (difficulty);
CREATE INDEX IF NOT EXISTS questions_method_idx ON questions (solution_method);
CREATE INDEX IF NOT EXISTS questions_group_idx ON questions (jev_group);
CREATE INDEX IF NOT EXISTS questions_duplicate_idx ON questions (duplicate_of);

-- GIN indexes built after bulk loading
CREATE INDEX IF NOT EXISTS questions_text_idx ON questions USING GIN (text_vec);
CREATE INDEX IF NOT EXISTS questions_meta_idx ON questions USING GIN (meta_vec);
CREATE INDEX IF NOT EXISTS questions_solution_idx ON questions USING GIN (solution_vec);
CREATE INDEX IF NOT EXISTS questions_trgm_idx ON questions USING GIN (text_norm gin_trgm_ops);
CREATE INDEX IF NOT EXISTS search_token_trgm_idx ON search_token USING GIN (token gin_trgm_ops);
-- Topics GIN index for instant array overlap queries (&&)
CREATE INDEX IF NOT EXISTS questions_topics_arr_idx ON questions USING GIN (topics_arr);
-- Hierarchical ltree GiST index for fast subtree and wildcard queries (<@ and ~)
CREATE INDEX IF NOT EXISTS questions_topic_paths_gist ON questions USING GIST (topic_paths);
"""

# Not created any more (never used by a query: ptype splits ~56/44 so the
# planner never picks it, nothing filters on source, and question_group is only
# written by the loader); DROP_INDEXES_SCHEMA still removes them from older DBs.

DROP_INDEXES_SCHEMA = """
DROP INDEX IF EXISTS questions_text_idx;
DROP INDEX IF EXISTS questions_meta_idx;
DROP INDEX IF EXISTS questions_solution_idx;
DROP INDEX IF EXISTS questions_trgm_idx;
DROP INDEX IF EXISTS search_token_trgm_idx;
DROP INDEX IF EXISTS questions_topics_arr_idx;
DROP INDEX IF EXISTS questions_topic_paths_gist;
DROP INDEX IF EXISTS questions_paper_idx;
DROP INDEX IF EXISTS questions_facets_idx;
DROP INDEX IF EXISTS questions_ptype_idx;
DROP INDEX IF EXISTS papers_facets_idx;
DROP INDEX IF EXISTS questions_source_idx;
DROP INDEX IF EXISTS questions_gap_idx;
DROP INDEX IF EXISTS questions_difficulty_idx;
DROP INDEX IF EXISTS questions_method_idx;
DROP INDEX IF EXISTS questions_group_idx;
DROP INDEX IF EXISTS questions_duplicate_idx;
DROP INDEX IF EXISTS question_group_subject_idx;
"""

SCHEMA = TABLES_SCHEMA + "\n" + INDEXES_SCHEMA


def connect(dsn: str | None = None) -> psycopg.Connection:
    return psycopg.connect(dsn or config.dsn(), autocommit=True)


#: Web requests borrow connections from a per-process pool instead of opening
#: one each time (~17 ms per connect vs ~0.2 ms per query on an open one).
_pool: ConnectionPool | None = None
_pool_pid: int | None = None
_pool_lock = threading.Lock()
POOL_MAX = 16


def _reset_session(conn: psycopg.Connection) -> None:
    # A request may change session settings (pg_trgm.word_similarity_threshold);
    # the next borrower must start from the defaults.
    conn.execute("RESET ALL")


def pooled():
    """Context manager yielding a pooled autocommit connection (for request code)."""
    global _pool, _pool_pid
    if _pool is None or _pool_pid != os.getpid():
        with _pool_lock:
            if _pool is None or _pool_pid != os.getpid():
                _pool = ConnectionPool(config.dsn(), min_size=1, max_size=POOL_MAX,
                                       kwargs={"autocommit": True}, reset=_reset_session,
                                       check=ConnectionPool.check_connection,
                                       name="search_matugen", open=True)
                _pool_pid = os.getpid()
    return _pool.connection()


@atexit.register
def _close_pool() -> None:
    if _pool is not None and _pool_pid == os.getpid():
        _pool.close()


def init_tables(conn: psycopg.Connection) -> None:
    with conn.cursor() as cur:
        cur.execute(TABLES_SCHEMA)


def create_indexes(conn: psycopg.Connection) -> None:
    with conn.cursor() as cur:
        cur.execute(INDEXES_SCHEMA)


def drop_indexes(conn: psycopg.Connection) -> None:
    with conn.cursor() as cur:
        cur.execute(DROP_INDEXES_SCHEMA)


def init_schema(conn: psycopg.Connection) -> None:
    with conn.cursor() as cur:
        cur.execute(SCHEMA)


#: The loader builds these in a run-scoped staging schema and swaps them into
#: ``public`` at the end.
CORPUS_TABLES = ("papers", "files", "questions", "question_group")

#: 64-bit key for the loader-wide advisory lock (``b"maturalo"``). Every loader
#: holds it from the start of the run through the swap and the post-swap
#: rebuilds, so two concurrent loads can never interleave their staging.
LOAD_LOCK_KEY = int.from_bytes(b"maturalo", "big")

#: Separate key for the ``question_similar`` rebuild (``b"similar!"``), which is
#: also run standalone via ``search-matugen similar``. Serializes builds so they
#: cannot clobber each other's staging table or hold the live table while a
#: competing COPY is still running.
SIMILAR_LOCK_KEY = int.from_bytes(b"similar!", "big")


def new_stage_schema() -> str:
    """A staging schema name unique to this loader run.

    A fixed name let one loader's ``create_stage`` drop a concurrent run's
    tables and publish them under the shared name; a run-scoped name (pid +
    random suffix) makes that impossible even if two runs overlap.
    """
    return f"load_stage_{os.getpid()}_{secrets.token_hex(4)}"


def acquire_lock(conn: psycopg.Connection, key: int) -> None:
    """Take a session-scoped advisory lock, blocking until it is free.

    Held until :func:`release_lock` or the connection closes.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_lock(%s)", (key,))


def release_lock(conn: psycopg.Connection, key: int) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_unlock(%s)", (key,))


def acquire_load_lock(conn: psycopg.Connection) -> None:
    """Take the loader-wide advisory lock, blocking until any other load ends.

    Serializes whole loader runs so their staging and their ``swap_stage`` can
    never overlap.
    """
    acquire_lock(conn, LOAD_LOCK_KEY)


def release_load_lock(conn: psycopg.Connection) -> None:
    release_lock(conn, LOAD_LOCK_KEY)


def drop_stale_stages(conn: psycopg.Connection) -> None:
    """Drop staging schemas left behind by a crashed loader.

    Only safe while holding the loader lock, so no other run's schema is
    mistaken for stale. Names come from the catalog, so they are quoted.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'load_stage%'")
        for (name,) in cur.fetchall():
            cur.execute(psql.SQL("DROP SCHEMA IF EXISTS {} CASCADE")
                        .format(psql.Identifier(name)))


def create_stage(conn: psycopg.Connection, schema: str) -> None:
    """Start a reload: fresh, index-less corpus tables in *schema*.

    *schema* must come from :func:`new_stage_schema` (unique per run), so a
    concurrent or stale loader can never drop or publish this run's tables.
    Sets the session ``search_path`` to the stage schema first, so the loader's
    unqualified COPY and ``create_indexes`` land there while the site keeps
    serving the live tables in ``public``. Call ``init_tables`` beforehand so
    the extensions and the side tables already exist in ``public``.
    """
    with conn.cursor() as cur:
        cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        cur.execute(f"CREATE SCHEMA {schema}")
        cur.execute(f"SET search_path = {schema}, public")
    init_tables(conn)


def swap_stage(conn: psycopg.Connection, schema: str, attempts: int = 30) -> None:
    """Replace the live corpus tables with this run's staged ones in one transaction.

    Reads *schema* — this run's own tables — so a concurrent loader's stage is
    never published. Readers see either the old corpus or the new one, never
    missing or empty tables. A short lock timeout keeps queued requests from
    stalling behind a long-running query; on timeout it simply retries.
    """
    live = ", ".join(f"public.{t}" for t in CORPUS_TABLES)
    for attempt in range(1, attempts + 1):
        try:
            with conn.transaction(), conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '3s'")
                cur.execute(f"DROP TABLE IF EXISTS {live} CASCADE")
                for table in CORPUS_TABLES:
                    cur.execute(f"ALTER TABLE {schema}.{table} SET SCHEMA public")
            break
        except psycopg.errors.LockNotAvailable:
            if attempt == attempts:
                raise
    with conn.cursor() as cur:
        cur.execute("SET search_path TO DEFAULT")
        cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def drop_stage(conn: psycopg.Connection, schema: str) -> None:
    """Drop a run's staging schema after a failed load (best effort).

    The live corpus in ``public`` is untouched: only ``swap_stage`` writes
    there, and it runs as one transaction.
    """
    with conn.cursor() as cur:
        cur.execute("SET search_path TO DEFAULT")
        cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def refresh_tokens(conn: psycopg.Connection) -> None:
    """Rebuild the distinct-token table used for typo correction."""
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SET LOCAL work_mem = '256MB'")
        cur.execute("DROP INDEX IF EXISTS search_token_trgm_idx")
        cur.execute("TRUNCATE search_token")
        cur.execute(
            "INSERT INTO search_token (token, n) "
            "SELECT tok, count(*) FROM questions, "
            "unnest(string_to_array(text_norm, ' ')) AS tok "
            "WHERE length(tok) >= 3 GROUP BY tok"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS search_token_trgm_idx "
            "ON search_token USING GIN (token gin_trgm_ops)"
        )


def corpus_loaded_at(conn: psycopg.Connection) -> str | None:
    """ISO date (YYYY-MM-DD) of the last corpus load, or None if unknown."""
    with conn.cursor() as cur:
        cur.execute("SELECT value FROM corpus_meta WHERE key = 'loaded_at'")
        row = cur.fetchone()
    return row[0][:10] if row and row[0] else None


def set_loaded_at(conn: psycopg.Connection) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO corpus_meta (key, value) VALUES ('loaded_at', now()::text) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
        )


def table_counts(conn: psycopg.Connection) -> dict[str, int]:
    counts: dict[str, int] = {}
    with conn.cursor() as cur:
        for table in ("papers", "questions", "files"):
            cur.execute(f"SELECT count(*) FROM {table}")
            counts[table] = int(cur.fetchone()[0])
    return counts


def fetch_facets(conn: psycopg.Connection) -> dict[str, Any]:
    """Distinct facet values with counts, for the UI filter panel."""
    facets: dict[str, Any] = {}
    # Duplicate papers are hidden from search, so their questions must not be
    # counted here either, or filter counts would disagree with results.
    here = "WHERE duplicate_of IS NULL"
    with conn.cursor() as cur:
        cur.execute(f"SELECT subject, count(*) FROM questions {here} GROUP BY 1 ORDER BY 2 DESC")
        facets["subjects"] = cur.fetchall()
        cur.execute(f"SELECT category, count(*) FROM questions {here} GROUP BY 1 ORDER BY 2 DESC")
        facets["categories"] = cur.fetchall()
        cur.execute(f"SELECT level, count(*) FROM questions {here} GROUP BY 1 ORDER BY 2 DESC")
        facets["levels"] = cur.fetchall()
        cur.execute(f"SELECT ptype, count(*) FROM questions {here} GROUP BY 1 ORDER BY 2 DESC")
        facets["ptypes"] = cur.fetchall()
        cur.execute(f"SELECT difficulty, count(*) FROM questions {here} "
                    "AND difficulty IS NOT NULL GROUP BY 1 ORDER BY 1")
        facets["difficulties"] = cur.fetchall()
        cur.execute(f"SELECT solution_method, count(*) FROM questions {here} "
                    "AND solution_method IS NOT NULL GROUP BY 1 ORDER BY 2 DESC")
        facets["methods"] = cur.fetchall()
        cur.execute("SELECT min(year), max(year) FROM questions "
                    "WHERE year > 0 AND duplicate_of IS NULL")
        low, high = cur.fetchone()
        facets["years"] = [low or 0, high or 0]
        # Merge spelling/case variants ("Statystyka" vs "statystyka") into one
        # facet; the `topic=` filter is already case-insensitive, so two rows
        # would otherwise double-count the same dział.
        # The cap is a payload guard: 1000 covers the full informator taxonomy
        # (ranks 200-1000 are official działy, not noise), staying well under
        # the old payload size that the 200 cap was protecting against.
        cur.execute(
            "SELECT mode() WITHIN GROUP (ORDER BY topic) AS label, count(*) "
            "FROM questions, unnest(string_to_array(topics, ', ')) AS topic "
            "WHERE duplicate_of IS NULL AND topics IS NOT NULL AND topics <> '' "
            "GROUP BY lower(topic) ORDER BY 2 DESC LIMIT 1000"
        )
        facets["topics"] = cur.fetchall()
        cur.execute(
            f"SELECT count(*), "
            f"count(*) FILTER (WHERE solution IS NOT NULL AND solution <> ''), "
            f"count(*) FILTER (WHERE (answer_text IS NOT NULL AND answer_text <> '') "
            f"OR (answer IS NOT NULL AND answer <> '')) FROM questions {here}"
        )
        facets["total"], facets["with_solution"], facets["with_answer"] = cur.fetchone()
    return facets
