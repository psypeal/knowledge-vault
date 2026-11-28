#!/usr/bin/env python3
"""Build and validate a PageIndex tree for a preserved PDF."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


REVISION = "f413c66fee0bfbb7291c389333f9cc1adac68d57"
DATA_ROOT = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "knowledge-vault"
PAGEINDEX_DIR = Path(
    os.environ.get("KNOWLEDGE_VAULT_PAGEINDEX_DIR", DATA_ROOT / f"pageindex-{REVISION[:8]}")
)


class NotReady(RuntimeError):
    pass


def readiness() -> tuple[str, str]:
    """Return (python, model) for PageIndex or raise NotReady with the reason."""
    runner = PAGEINDEX_DIR / "run_pageindex.py"
    if not runner.is_file():
        raise NotReady("PageIndex is not installed; run the setup-sources PageIndex step")
    venv = DATA_ROOT / f"pageindex-venv-{REVISION[:8]}"
    default_python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    candidates = [
        os.environ.get("KNOWLEDGE_VAULT_PYTHON"),
        str(default_python),
        shutil.which("python3"),
        shutil.which("python"),
        sys.executable,
    ]
    python = next((item for item in candidates if item and Path(item).is_file()), None)
    if not python:
        raise NotReady("No Python interpreter is available for PageIndex")
    probe = subprocess.run(
        [python, "-c", "import litellm, pymupdf, PyPDF2, dotenv, yaml"],
        capture_output=True,
        check=False,
    )
    if probe.returncode:
        raise NotReady("PageIndex dependencies are unavailable; rerun the setup-sources PageIndex step")
    model = os.environ.get("KNOWLEDGE_VAULT_PAGEINDEX_MODEL", "")
    if not model:
        if os.environ.get("OPENAI_API_KEY"):
            model = "openai/gpt-5.4-mini"
        elif os.environ.get("ANTHROPIC_API_KEY"):
            model = "anthropic/claude-sonnet-4-6"
        else:
            raise NotReady("PageIndex needs OPENAI_API_KEY, ANTHROPIC_API_KEY, or KNOWLEDGE_VAULT_PAGEINDEX_MODEL")
    if model.startswith("openai/") and not os.environ.get("OPENAI_API_KEY"):
        raise NotReady(f"OPENAI_API_KEY is required for {model}")
    if model.startswith("anthropic/") and not os.environ.get("ANTHROPIC_API_KEY"):
        raise NotReady(f"ANTHROPIC_API_KEY is required for {model}")
    return python, model


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("pdf", nargs="?")
    parser.add_argument("slug", nargs="?")
    parser.add_argument("vault", nargs="?", default=".vault")
    parser.add_argument("--check", action="store_true", help="Report whether PageIndex can run, then exit")
    parser.add_argument("--attach", action="store_true", help="Add the tree outline to raw/<slug>.md on success")
    args = parser.parse_args()
    if args.check:
        try:
            _, model = readiness()
        except NotReady as error:
            print(json.dumps({"ready": False, "reason": str(error)}))
        else:
            print(json.dumps({"ready": True, "model": model}))
        return
    if not args.pdf or not args.slug:
        parser.error("pdf and slug are required unless --check is used")
    pdf = Path(args.pdf).resolve()
    if not pdf.is_file():
        raise SystemExit(f"PDF not found: {pdf}")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.slug):
        raise SystemExit(f"Invalid slug: {args.slug}")
    try:
        python, model = readiness()
    except NotReady as error:
        raise SystemExit(str(error)) from error
    runner = PAGEINDEX_DIR / "run_pageindex.py"
    target = Path(args.vault) / "raw" / f"{args.slug}.tree.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="knowledge-vault-pageindex-") as temporary:
        work = Path(temporary)
        command = [python, str(runner), "--pdf_path", str(pdf), "--model", model]
        # PageIndex logs progress verbosely; keep it out of the host's context unless it fails.
        result = subprocess.run(command, cwd=work, capture_output=True, text=True, check=False)
        if result.returncode:
            tail = "\n".join((result.stderr or result.stdout).strip().splitlines()[-10:])
            raise SystemExit(f"PageIndex failed for {pdf}:\n{tail}")
        generated = work / "results" / f"{pdf.stem}_structure.json"
        if not generated.is_file():
            raise SystemExit(f"Expected PageIndex output not found: {generated}")
        try:
            json.loads(generated.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise SystemExit(f"PageIndex generated invalid JSON: {error}") from error
        # The temporary directory may be on another filesystem; stage beside the target, then swap.
        staged = target.with_name(f".{target.name}.tmp")
        shutil.copyfile(generated, staged)
        os.replace(staged, target)
    if not args.attach:
        print(f"Tree saved to {target}")
        return
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from kv import VaultError, attach_tree  # noqa: PLC0415

    try:
        result = attach_tree(Path(args.vault), args.slug)
    except VaultError as error:
        raise SystemExit(f"Tree saved to {target}, but attaching it failed: {error}") from error
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
