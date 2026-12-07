"""Shared configuration and path constants for matura.lol."""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = PROJECT_ROOT / "data"
WEB_ROOT = PROJECT_ROOT / "web"

# Source corpus, kept read-only. Overridable for tests / alternate checkouts.
ARKUSZE_ROOT = Path(os.environ.get("SEARCH_MATUGEN_ARKUSZE", PROJECT_ROOT.parent / "arkusze"))
MATUGEN_ROOT = Path(os.environ.get("SEARCH_MATUGEN_MATUGEN", PROJECT_ROOT.parent / "matugen"))

# Generated artefacts.
CACHE_ROOT = DATA_ROOT / "cache"
OCR_ROOT = CACHE_ROOT / "ocr"
IMAGES_ROOT = DATA_ROOT / "images"
PAGES_ROOT = DATA_ROOT / "pages"
SITEMAP_ROOT = DATA_ROOT / "sitemap"

# AI-solved answers for questions with no official CKE key. Unlike `data/`
# this is *not* regenerable from the source corpus (it's model output, one
# call per question), so it's tracked in git rather than gitignored.
SOLUTIONS_ROOT = PROJECT_ROOT / "solutions"

DEFAULT_DSN = "postgresql://matugen:matugen_dev_pw@127.0.0.1:5433/search_matugen"

# Public origin used for canonical URLs, Open Graph tags and sitemaps.
SITE_URL = os.environ.get("MATURA_LOL_SITE_URL", "https://matura.lol").rstrip("/")


def dsn() -> str:
    """Database DSN, from the environment when set."""
    return os.environ.get("SEARCH_MATUGEN_DSN", DEFAULT_DSN)


# Typo tolerance, Meilisearch-style (``minWordSizeForTypos``): a query word
# shorter than TYPO_ONE_MIN is never corrected; from TYPO_ONE_MIN up to
# TYPO_TWO_MIN - 1 it tolerates one edit; TYPO_TWO_MIN and longer tolerate two.
# The one-edit floor stays at 4 (the historical value) so short Polish words are
# not silently dropped; the two-edit tier is the new, graded behaviour.
TYPO_ONE_MIN = 4
TYPO_TWO_MIN = 9

# OCR tuning.
OCR_DPI = 200
OCR_LANGS = "pol+eng"
FORMULA_CONF = 0.6
MIN_EMBEDDED_WORDS = 40
TEXT_DOC_AVG_WORDS = 5
MAX_IMAGE_PAGE_FRACTION = 0.5
