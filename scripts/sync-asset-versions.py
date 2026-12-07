#!/usr/bin/env python3
"""Keep the `?v=` cache-buster consistent for every shared asset.

`server.py` serves any `/style.css?v=N` etc. as immutable for a year, so if two
pages reference different versions of the same asset one of them pins a stale
file, and editing an asset without bumping `?v=` leaves returning users on the
old file for a year. This tool:

  * rewrites every page's `?v=` to the highest version found (`--set` to force),
  * records a sha256 of each asset in web/.asset-hashes.json,
  * `--check` fails when versions drift across pages OR an asset's content
    changed while its version stayed the same (i.e. "bump ?v=" is required).

Run it after editing web/style.css, web/learn.css, web/app.js, web/learn.js,
web/theme.js or web/learn-flag.js.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re

WEB = pathlib.Path(__file__).resolve().parents[1] / "web"
SRC_PAGES = pathlib.Path(__file__).resolve().parents[1] / "src" / "search_matugen" / "pages.py"
MANIFEST = WEB / ".asset-hashes.json"
ASSETS = ("style.css", "learn.css", "app.js", "learn.js", "theme.js",
          "learn-flag.js", "browse.js", "topbar.js", "apptab.js",
          "statystyka.css", "statystyka.js")


def pages() -> list[pathlib.Path]:
    p = sorted(WEB.glob("*.html"))
    if SRC_PAGES.is_file():
        p.append(SRC_PAGES)
    return p


def sha(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def scan() -> dict[str, dict[str, list[str]]]:
    refs: dict[str, dict[str, list[str]]] = {}
    for path in pages():
        text = path.read_text(encoding="utf-8")
        for asset in ASSETS:
            for match in re.finditer(re.escape(asset) + r"\?v=(\d+)", text):
                refs.setdefault(asset, {}).setdefault(match.group(1), []).append(path.name)
    return refs


def current_versions(refs: dict[str, dict[str, list[str]]]) -> dict[str, int]:
    return {asset: int(max(v, key=int)) for asset, v in refs.items()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", type=int, default=None, help="force one version")
    parser.add_argument("--bump", nargs="*", default=None,
                        help="bump version(s): specify asset name(s), 'all', or omit for stale assets")
    parser.add_argument("--check", action="store_true", help="fail on drift/staleness")
    args = parser.parse_args()

    refs = scan()
    versions = current_versions(refs)
    manifest = {}
    if MANIFEST.is_file():
        try:
            manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        except ValueError:
            manifest = {}

    if args.bump is not None:
        to_bump = set()
        if not args.bump:
            # Auto-detect stale assets
            for asset, ver in versions.items():
                path = WEB / asset
                if not path.is_file():
                    continue
                recorded = manifest.get(asset)
                if recorded and (recorded.get("v") != ver or recorded.get("sha") != sha(path)):
                    to_bump.add(asset)
        elif "all" in args.bump:
            to_bump = set(ASSETS)
        else:
            to_bump = set(args.bump)
        for asset in to_bump:
            if asset in versions:
                versions[asset] += 1
            else:
                prev = (manifest.get(asset) or {}).get("v", 1)
                versions[asset] = prev + 1

    if args.check:
        drift = {a: sorted(v) for a, v in refs.items() if len(v) > 1}
        stale = []
        for asset, ver in versions.items():
            path = WEB / asset
            if not path.is_file():
                continue
            recorded = manifest.get(asset)
            if recorded and recorded.get("v") == ver and recorded.get("sha") != sha(path):
                stale.append(asset)
        for asset, ver in sorted(versions.items()):
            print(f"{asset}: v={ver} sha={sha(WEB / asset)[:12] if (WEB / asset).is_file() else '-'}")
        if drift:
            print("DRIFT (same asset, different ?v= across pages):", drift)
        if stale:
            print("STALE (content changed without bumping ?v=):", stale)
        return 1 if (drift or stale) else 0

    for asset, ver in versions.items():
        target = args.set if args.set is not None else ver
        changed = 0
        for path in pages():
            text = path.read_text(encoding="utf-8")
            new = re.sub(re.escape(asset) + r"\?v=\d+", f"{asset}?v={target}", text)
            if new != text:
                path.write_text(new, encoding="utf-8")
                changed += 1
        if changed:
            print(f"{asset}: -> v={target} [{changed} page(s) updated]")

    new_manifest = {}
    for asset in ASSETS:
        path = WEB / asset
        if path.is_file():
            # Assets referenced only from Python (e.g. browse.js) are not in
            # `versions`; keep their recorded version, defaulting a new one to 1.
            prev = (manifest.get(asset) or {}).get("v")
            discovered = versions.get(asset)
            if discovered is None:
                discovered = prev if prev is not None else 1
            new_manifest[asset] = {
                "v": (args.set if args.set is not None else discovered),
                "sha": sha(path),
            }
    manifest = new_manifest
    MANIFEST.write_text(json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8")
    print(f"wrote {MANIFEST.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
