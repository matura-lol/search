"""Command line entry point for the matura.lol pipeline.

Stages map 1:1 to subcommands and each reads what the previous one produced:

    inventory -> ocr -> segment -> math-import -> site-import -> informator-import
    -> jev-tag -> jev-check -> jev-reassign -> images -> load -> serve
"""

from __future__ import annotations

import argparse
import os
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="search-matugen", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_inv = sub.add_parser("inventory", help="scan arkusze/ and snapshot metadata")
    p_inv.set_defaults(func=_inventory)

    p_ocr = sub.add_parser("ocr", help="extract text/geometry from every PDF")
    p_ocr.add_argument("--limit", type=int, default=None, help="only N papers (dev)")
    p_ocr.add_argument("--jobs", type=int, default=0, help="worker processes (0=auto)")
    p_ocr.add_argument("--recompute", action="store_true")
    p_ocr.add_argument("--only-subject", default=None)
    p_ocr.add_argument("--with-tesseract", action="store_true",
                       help="OCR scanned pages inline (slow) instead of the second pass")
    p_ocr.set_defaults(func=_ocr)

    p_tess = sub.add_parser("ocr-tesseract", help="second pass: OCR scanned pages only")
    p_tess.add_argument("--limit", type=int, default=None)
    p_tess.add_argument("--jobs", type=int, default=2)
    p_tess.add_argument("--only-subject", default=None)
    p_tess.set_defaults(func=_ocr_tesseract)

    p_seg = sub.add_parser("segment", help="split papers into questions and answers")
    p_seg.add_argument("--limit", type=int, default=None)
    p_seg.add_argument("--only-subject", default=None)
    p_seg.add_argument("--category", action="append", default=None)
    p_seg.add_argument("--recompute", action="store_true")
    p_seg.set_defaults(func=_segment)

    p_math = sub.add_parser("math-import", help="import curated math rows")
    p_math.set_defaults(func=_math_import)

    p_site = sub.add_parser("site-import", help="import site/SVG problems")
    p_site.set_defaults(func=_site_import)

    p_inf = sub.add_parser("informator-import",
                           help="extract matura dział taxonomies from the informatory")
    p_inf.set_defaults(func=_informator_import)

    p_jev = sub.add_parser("jev-tag",
                           help="tag questions with TypeSafe Jev (network, resumable)")
    p_jev.add_argument("--jobs", type=int, default=16, help="parallel API calls")
    p_jev.add_argument("--only-subject", action="append", default=None,
                       help="only this subject (repeatable)")
    p_jev.add_argument("--category", action="append", default=None,
                       help="only this category, e.g. matura (repeatable)")
    p_jev.add_argument("--max-questions", type=int, default=None,
                       help="cap questions this run (dev)")
    p_jev.add_argument("--force", action="store_true", help="re-tag known ids")
    p_jev.add_argument("--model", default=None, help="Jev model (default jev-1.13)")
    p_jev.add_argument("--api-key", default=None, help="API key (else JEV_API_KEY env)")
    p_jev.set_defaults(func=_jev_tag)

    p_chk = sub.add_parser("jev-check",
                           help="verify stored answers/solutions with Jev (network)")
    p_chk.add_argument("--jobs", type=int, default=12, help="parallel API calls")
    p_chk.add_argument("--only-subject", action="append", default=None,
                       help="only this subject (repeatable)")
    p_chk.add_argument("--category", action="append", default=None,
                       help="only this category (repeatable)")
    p_chk.add_argument("--max-questions", type=int, default=None)
    p_chk.add_argument("--force", action="store_true")
    p_chk.add_argument("--model", default=None)
    p_chk.add_argument("--api-key", default=None)
    p_chk.set_defaults(func=_jev_check)

    p_rea = sub.add_parser("jev-reassign",
                           help="match mismatched answers to the right questions (Jev)")
    p_rea.add_argument("--jobs", type=int, default=12, help="parallel API calls")
    p_rea.add_argument("--only-subject", action="append", default=None)
    p_rea.add_argument("--category", action="append", default=None)
    p_rea.add_argument("--max-questions", type=int, default=None)
    p_rea.add_argument("--force", action="store_true")
    p_rea.add_argument("--model", default=None)
    p_rea.add_argument("--api-key", default=None)
    p_rea.set_defaults(func=_jev_reassign)

    p_img = sub.add_parser("images", help="precompute question crop images")
    p_img.add_argument("--limit", type=int, default=None)
    p_img.add_argument("--jobs", type=int, default=0)
    p_img.add_argument("--category", action="append", default=None)
    p_img.add_argument("--recompute", action="store_true")
    p_img.add_argument("--optimize", action="store_true",
                       help="re-encode existing WebP smaller instead of generating")
    p_img.set_defaults(func=_images)

    p_load = sub.add_parser("load", help="load the SQLite/JSON index into PostgreSQL")
    p_load.add_argument("--limit", type=int, default=None)
    p_load.set_defaults(func=_load)

    p_sim = sub.add_parser("similar", help="recompute text-similar questions (Podobne zadania)")
    p_sim.set_defaults(func=_similar)

    p_map = sub.add_parser("sitemap", help="generate static sitemap files")
    p_map.add_argument("--out", default=None, help="output dir (default data/sitemap)")
    p_map.set_defaults(func=_sitemap)

    p_serve = sub.add_parser("serve", help="run the search web app")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8090)
    p_serve.add_argument("--reload", action="store_true")
    p_serve.add_argument("--no-mojo", action="store_true",
                         help="serve the Python app alone, without the Mojo front proxy "
                              "(also MATURA_SERVE_MOJO=0)")
    p_serve.add_argument("--upstream-port", type=int, default=None,
                         help="internal port of the app behind the proxy (default: port + 3)")
    p_serve.set_defaults(func=_serve)

    p_usage = sub.add_parser("usage",
                             help="print site usage analytics (page views per section)")
    p_usage.add_argument("--days", type=int, default=30,
                         help="how many days back to aggregate (0 = all time)")
    p_usage.set_defaults(func=_usage)

    p_mcp = sub.add_parser("mcp", help="run the MCP server over stdio (for agents)")
    p_mcp.set_defaults(func=_mcp)

    p_ms = sub.add_parser("mistral-solve",
                          help="solve matura questions with an LLM (GLM 5.3 Flash, network)")
    p_ms.add_argument("--jobs", type=int, default=4, help="parallel API calls")
    p_ms.add_argument("--limit", type=int, default=None, help="only N questions per batch (dev)")
    p_ms.add_argument("--only-subject", default=None, help="only this subject")
    p_ms.add_argument("--model", default=None,
                      help="model name (default glm-5.3-flash)")
    p_ms.add_argument("--api-url", default=None,
                      help="chat completions endpoint (default Mistral; "
                           "set SOLVER_API_URL for GLM/Zhipu/OpenCode)")
    p_ms.add_argument("--api-key", default=None,
                      help="API key (else SOLVER_API_KEY / MISTRAL_API_KEY / "
                           "GLM_API_KEY / ZHIPU_API_KEY / OPENCODE_API_KEY env/.env)")
    p_ms.add_argument("--private-dsn", default=None,
                      help="private (full) DB DSN to read fuller answer context "
                           "from (else SOLVER_PRIVATE_DSN); writes go to the "
                           "public DB either way")
    p_ms.add_argument("--force", action="store_true",
                      help="re-solve questions already solved")
    p_ms.add_argument("--loop", action="store_true",
                      help="run continuously: solve until the daily rate limit, "
                           "wait for it to reset, then resume — repeat until done")
    p_ms.set_defaults(func=_mistral_solve)

    p_mocr = sub.add_parser("mistral-ocr",
                            help="re-OCR PDFs with Mistral OCR 4.1 into a parallel cache (network)")
    p_mocr.add_argument("--category", action="append", default=None,
                        help="only this paper category, e.g. matura (repeatable, default matura)")
    p_mocr.add_argument("--exam-only", action="store_true",
                        help="only OCR exam PDFs, excluding answer keys and transcripts")
    p_mocr.add_argument("--limit", type=int, default=None, help="only N PDFs (dev)")
    p_mocr.add_argument("--jobs", type=int, default=2, help="parallel uploads/OCR calls")
    p_mocr.add_argument("--recompute", action="store_true", help="re-OCR even when cached")
    p_mocr.add_argument("--keep-files", action="store_true",
                        help="do not delete the uploaded files from the Mistral API")
    p_mocr.add_argument("--model", default=None, help="OCR model (default mistral-ocr-4-1)")
    p_mocr.add_argument("--api-key", default=None,
                        help="API key (else MISTRAL_API_KEY env/.env)")
    p_mocr.set_defaults(func=_mistral_ocr)

    args = parser.parse_args(argv)
    return args.func(args)


def _inventory(_args: argparse.Namespace) -> int:
    from search_matugen import inventory

    print(f"[inventory] scanning {inventory.config.ARKUSZE_ROOT} ...")
    data = inventory.scan()
    path = inventory.write_snapshot(data)
    print(f"[inventory] {data['total_papers']} papers, {data['total_files']} files -> {path}")
    return 0


def _ocr(args: argparse.Namespace) -> int:
    from search_matugen import ocr

    return ocr.run(limit=args.limit, jobs=args.jobs, recompute=args.recompute,
                   only_subject=args.only_subject, do_ocr=args.with_tesseract)


def _ocr_tesseract(args: argparse.Namespace) -> int:
    from search_matugen import ocr

    return ocr.run_tesseract(limit=args.limit, jobs=args.jobs,
                             only_subject=args.only_subject)


def _segment(args: argparse.Namespace) -> int:
    from search_matugen import segment

    return segment.run(limit=args.limit, only_subject=args.only_subject,
                       categories=args.category, recompute=args.recompute)


def _math_import(_args: argparse.Namespace) -> int:
    from search_matugen import math_import

    return math_import.run()


def _site_import(_args: argparse.Namespace) -> int:
    from search_matugen import site_import

    return site_import.run()


def _jev_tag(args: argparse.Namespace) -> int:
    from search_matugen import jev

    return jev.run(jobs=args.jobs, subjects=args.only_subject,
                   categories=args.category,
                   force=args.force, model=args.model, api_key=args.api_key,
                   max_questions=args.max_questions)


def _jev_check(args: argparse.Namespace) -> int:
    from search_matugen import jev

    return jev.run_check(jobs=args.jobs, subjects=args.only_subject,
                         categories=args.category, force=args.force,
                         model=args.model, api_key=args.api_key,
                         max_questions=args.max_questions)


def _jev_reassign(args: argparse.Namespace) -> int:
    from search_matugen import jev

    return jev.run_reassign(jobs=args.jobs, subjects=args.only_subject,
                            categories=args.category, force=args.force,
                            model=args.model, api_key=args.api_key,
                            max_questions=args.max_questions)


def _informator_import(_args: argparse.Namespace) -> int:
    from search_matugen import informator_topics

    topics = informator_topics.build()
    for subject, labels in sorted(topics.items()):
        print(f"[informator] {subject}: {len(labels)} działy")
    print(f"[informator] -> {informator_topics.OUT}")
    return 0


def _images(args: argparse.Namespace) -> int:
    from search_matugen import images

    if args.optimize:
        return images.optimize(jobs=args.jobs or 2)
    return images.run(limit=args.limit, jobs=args.jobs, recompute=args.recompute,
                      categories=args.category)


def _load(args: argparse.Namespace) -> int:
    from search_matugen import load

    return load.run(limit=args.limit)


def _similar(_args: argparse.Namespace) -> int:
    from search_matugen import similar

    return similar.run()


def _sitemap(args: argparse.Namespace) -> int:
    from pathlib import Path

    from search_matugen import sitemap

    pages, out = sitemap.write(Path(args.out) if args.out else None)
    print(f"[sitemap] {pages} question page(s) -> {out}")
    return 0


def _serve(args: argparse.Namespace) -> int:
    from search_matugen import native

    native.build("fast_normalize")  # loaded lazily by normalize; never built per request
    # Default: the Mojo front proxy on --port with the app behind it. It needs a
    # loopback host (the proxy binds 127.0.0.1) and no --reload; otherwise, or
    # when the proxy can't be built, the app is served alone as before.
    use_mojo = (not args.no_mojo and not args.reload
                and os.environ.get("MATURA_SERVE_MOJO", "1") != "0"
                and args.host in ("127.0.0.1", "localhost"))
    if use_mojo:
        from search_matugen import front

        if front.serve(args.port, args.upstream_port or args.port + 3):
            return 0
    import uvicorn

    uvicorn.run("search_matugen.server:app", host=args.host, port=args.port,
                reload=args.reload, log_level="info")
    return 0


def _usage(args: argparse.Namespace) -> int:
    from search_matugen import analytics

    return analytics.run_report(days=args.days)


def _mcp(_args: argparse.Namespace) -> int:
    from search_matugen import mcp_server

    mcp_server.run_stdio()
    return 0


def _mistral_solve(args: argparse.Namespace) -> int:
    from search_matugen import mistral_solve

    return mistral_solve.run(jobs=args.jobs, limit=args.limit,
                             only_subject=args.only_subject,
                             model=args.model, api_url=args.api_url,
                             force=args.force, loop=args.loop,
                             api_key=args.api_key, private_dsn=args.private_dsn)


def _mistral_ocr(args: argparse.Namespace) -> int:
    from search_matugen import mistral_ocr

    return mistral_ocr.run(categories=args.category, limit=args.limit,
                           jobs=args.jobs, recompute=args.recompute,
                           keep_files=args.keep_files, model=args.model,
                           api_key=args.api_key, exam_only=args.exam_only)


if __name__ == "__main__":
    sys.exit(main())
