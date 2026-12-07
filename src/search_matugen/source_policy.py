"""Which sources' content the engine may publish.

Everything stays on disk and loads in full into a private database for the
operator's own use (``SEARCH_MATUGEN_SOURCE_POLICY=full``). The public site
(the default, ``public``) shows only official CKE/OKE material and our own work;
any other source is reduced to a link to its page. Search, the REST API, MCP
and sitemaps all read the public database, so nothing hidden here leaks
through them.

To publish a source again, add it to ``PUBLIC_SOURCES`` and reload.
"""

from __future__ import annotations

import os
import re

#: Sources whose content is shown publicly: official keys OCR'd from CKE/OKE
#: PDFs, the operator's own curated CKE maths set, our AI solutions and tags.
PUBLIC_SOURCES = frozenset({"ocr", "matugen", "ai", "jev", "user"})

#: Link-tab labels for non-public sources, shown instead of their content.
LINK_LABELS = {
    "site": "zbiór zadań",
}

#: Mirrored images under ``/img`` that the public server refuses:
#: the site-collection figures (``site/`` and per-exam ``sol-N.svg``).
HIDDEN_IMAGE = re.compile(r"^/img/site/|^/img/[^/]+/sol-[^/]+\.svg$")


def mode() -> str:
    """``public`` (default) or ``full`` (private database with everything)."""
    return "full" if os.environ.get("SEARCH_MATUGEN_SOURCE_POLICY") == "full" else "public"


def shows(source: str | None) -> bool:
    """May this source's content (text, answers, solutions, topics, images) be shown?"""
    return mode() == "full" or source in PUBLIC_SOURCES


def hidden_image(path: str) -> bool:
    """Is ``path`` a mirrored image the public site must not serve?"""
    return mode() != "full" and bool(HIDDEN_IMAGE.match(path))
