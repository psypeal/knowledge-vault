#!/usr/bin/env python3
"""List reference-only raw sources that have a DOI, and optionally fetch open-access PDFs."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from download import DEFAULT_MAX_BYTES, USER_AGENT, DownloadError, fetch, is_http_url
from kv import normalize_doi, parse_frontmatter, visible_markdown


UNPAYWALL_API = os.environ.get("KNOWLEDGE_VAULT_UNPAYWALL_API", "https://api.unpaywall.org/v2")


def candidates(vault: Path) -> list[dict[str, str]]:
    raw = vault / "raw"
    if not raw.is_dir():
        raise SystemExit("No .vault/raw/ directory found. Initialize the vault first.")
    found = []
    for path in visible_markdown(raw):
        frontmatter, _ = parse_frontmatter(path)
        doi = normalize_doi(str(frontmatter.get("doi") or ""))
        if frontmatter.get("has_fulltext") is False and doi:
            found.append(
                {
                    "slug": path.stem,
                    "doi": doi,
                    "file": str(path),
                    "title": " ".join(str(frontmatter.get("title", "")).split()),
                    "year": str(frontmatter.get("year", "")),
                }
            )
    return found


def unpaywall_pdf_urls(doi: str, email: str) -> list[str]:
    url = f"{UNPAYWALL_API.rstrip('/')}/{urllib.parse.quote(doi, safe='/')}?email={urllib.parse.quote(email)}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.loads(response.read(2 * 1024 * 1024).decode("utf-8"))
    locations: list[Any] = []
    if isinstance(payload, dict):
        locations.append(payload.get("best_oa_location"))
        if isinstance(payload.get("oa_locations"), list):
            locations.extend(payload["oa_locations"])
    urls: list[str] = []
    for location in locations:
        if isinstance(location, dict) and is_http_url(location.get("url_for_pdf")) and location["url_for_pdf"] not in urls:
            urls.append(location["url_for_pdf"])
    return urls


def fetch_open_access(vault: Path, items: list[dict[str, str]], email: str, max_bytes: int) -> list[dict[str, Any]]:
    staging = vault / ".staging"
    results = []
    for item in items:
        result: dict[str, Any] = {"slug": item["slug"], "doi": item["doi"]}
        try:
            urls = unpaywall_pdf_urls(item["doi"], email)
        except (urllib.error.URLError, OSError, ValueError) as error:
            result.update(status="lookup-failed", error=str(error)[:200])
            results.append(result)
            continue
        output = staging / f"{item['slug']}.recovered.pdf"
        errors = []
        for url in urls[:4]:
            try:
                size = fetch(url, output, "pdf", max_bytes)
            except DownloadError as error:
                errors.append(str(error)[:120])
                continue
            result.update(status="downloaded", path=str(output), bytes=size, source_url=url)
            break
        else:
            result["status"] = "no-pdf-found"
            if errors:
                result["errors"] = errors
        results.append(result)
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("vault", nargs="?", default=".vault")
    parser.add_argument("--slug", action="append", help="Restrict to this slug (repeatable)")
    parser.add_argument("--fetch", action="store_true", help="Look up Unpaywall and download validated PDFs to staging")
    parser.add_argument("--limit", type=int, default=25, help="Maximum candidates to fetch in one run")
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    vault = Path(args.vault)
    items = candidates(vault)
    if args.slug:
        wanted = set(args.slug)
        items = [item for item in items if item["slug"] in wanted]
    if not args.fetch:
        print(json.dumps({"candidates": items, "count": len(items)}, indent=1, ensure_ascii=False))
        return
    email = os.environ.get("UNPAYWALL_EMAIL", "").strip()
    if not email:
        raise SystemExit("UNPAYWALL_EMAIL is not set; set it in your environment to use Unpaywall")
    batch = items[: max(1, args.limit)]
    results = fetch_open_access(vault, batch, email, args.max_bytes)
    summary: dict[str, int] = {}
    for result in results:
        summary[result["status"]] = summary.get(result["status"], 0) + 1
    print(
        json.dumps(
            {"summary": summary, "remaining": len(items) - len(batch), "results": results},
            indent=1,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
