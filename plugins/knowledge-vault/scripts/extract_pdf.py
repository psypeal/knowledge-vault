#!/usr/bin/env python3
"""Extract a bounded, whitespace-compacted PDF page range with Poppler's pdftotext."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path


DEFAULT_MAX_CHARS = 60000


def compact(text: str) -> str:
    """Collapse layout padding so extracted text costs fewer tokens without losing column breaks."""
    lines = [re.sub(r"[ \t]{3,}", "  ", line).rstrip() for line in text.replace("\f", "\n").splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() + "\n"


REFERENCES_RE = re.compile(r"(?im)^\s*(?:references|bibliography|reference list|literature cited|works cited)\s*$")


def drop_references(text: str) -> str:
    """Cut a trailing reference list, which costs tokens and adds no evidence to a condensed body."""
    matches = [match for match in REFERENCES_RE.finditer(text) if match.start() > len(text) * 0.5]
    if not matches:
        return text
    return text[: matches[-1].start()].rstrip() + "\n\n[Reference list omitted.]\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("pdf")
    parser.add_argument("--first", type=int, default=1)
    parser.add_argument("--last", type=int)
    parser.add_argument("--layout", action="store_true", help="Preserve table columns (costs more tokens)")
    parser.add_argument("--output")
    parser.add_argument("--skip-references", action="store_true", help="Omit a trailing reference list")
    parser.add_argument(
        "--max-chars",
        type=int,
        default=DEFAULT_MAX_CHARS,
        help=f"Truncate output after this many characters (default {DEFAULT_MAX_CHARS}; 0 disables)",
    )
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    pdf = Path(args.pdf)
    if not pdf.is_file():
        raise SystemExit(f"PDF not found: {pdf}")
    if args.first < 1 or (args.last is not None and args.last < args.first):
        raise SystemExit("Invalid PDF page range")
    executable = shutil.which("pdftotext")
    if not executable:
        raise SystemExit("pdftotext not found. Install Poppler (poppler-utils on Debian/Ubuntu).")
    command = [executable, "-enc", "UTF-8"]
    if args.layout:
        command.append("-layout")
    command.extend(["-f", str(args.first)])
    if args.last is not None:
        command.extend(["-l", str(args.last)])
    command.extend([str(pdf), "-"])
    result = subprocess.run(command, capture_output=True, check=False)
    if result.returncode:
        sys.stderr.write(result.stderr.decode("utf-8", "replace"))
        raise SystemExit(result.returncode)
    text = compact(result.stdout.decode("utf-8", "replace"))
    if args.skip_references:
        text = drop_references(text)
    if args.max_chars and len(text) > args.max_chars:
        text = text[: args.max_chars].rstrip() + (
            f"\n\n[Truncated at {args.max_chars} characters. Narrow --first/--last to read the rest.]\n"
        )
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
        print(f"Extracted {len(text)} characters to {output}")
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
