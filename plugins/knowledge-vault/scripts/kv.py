#!/usr/bin/env python3
"""Cross-platform state and integrity CLI for Knowledge Vault."""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote


VERSION = "2.7.0"
SOURCE_TYPES = {
    "article",
    "book",
    "clip",
    "dataset",
    "filing",
    "guideline",
    "manual",
    "meeting",
    "notes",
    "paper",
    "repo",
    "report",
    "thesis",
}
# Legacy manifests may carry types outside SOURCE_TYPES. They stay readable;
# lint reports them and new ingests must use SOURCE_TYPES.
TYPE_RE = re.compile(r"[a-z][a-z0-9_-]{0,39}\Z")
STATE_STAMPS = {"last_compiled", "last_lint", "last_cleanup"}
INBOX_SUFFIXES = {".md", ".markdown", ".txt", ".html", ".htm", ".pdf", ".epub"}
CONCEPT_MAX_LINES = 80
CONCEPT_MIN_WORDS = 100
EDITORIAL_WORDS = (
    "groundbreaking",
    "revolutionary",
    "profound",
    "interestingly",
    "importantly",
    "remarkably",
    "truly",
    "deeply",
    "game-changing",
    "paradigm-shifting",
)
STOPWORDS = frozenset(
    """a about above after again against all also an and any are as at be because been before being
    between both but by can could did do does doing during each few for from further had has have having
    how if in into is it its itself just may might more most no nor not of on once only or other our out
    over own same should so some such than that the their them then there these they this those through
    to too under until up very was we were what when where which while who whom why will with would
    you your vs versus""".split()
)
INGEST_FRONTMATTER_RESERVED = {
    "compiled",
    "ingested",
    "original_filename",
    "original_path",
    "source",
    "tags",
    "title",
    "type",
}
INGEST_MANIFEST_RESERVED = {"compiled", "file", "ingested", "slug", "tags", "title", "type"}
KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*\Z")
SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
VAULT_DIRECTORIES = (
    "Clippings",
    "inbox",
    "originals",
    "raw",
    "templates",
    "wiki/concepts",
    "wiki/summaries",
    "wiki/outputs",
)
PRIVATE_GITIGNORE = "*\n!.gitignore\n"


class VaultError(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise VaultError(f"Required file not found: {path}") from error
    except json.JSONDecodeError as error:
        raise VaultError(f"Invalid JSON in {path}: {error}") from error


def validate_manifest_data(payload: Any, path: Path) -> dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(payload.get("sources"), list):
        raise VaultError(f"Manifest has an invalid structure: {path}")
    seen: set[str] = set()
    for index, item in enumerate(payload["sources"]):
        if not isinstance(item, dict):
            raise VaultError(f"Manifest source {index} must be an object: {path}")
        slug = item.get("slug")
        if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
            raise VaultError(f"Manifest source {index} has an invalid slug {slug!r}: {path}")
        if slug in seen:
            raise VaultError(f"Manifest has duplicate slug {slug!r}: {path}")
        seen.add(slug)
        if item.get("file", f"{slug}.md") != f"{slug}.md":
            raise VaultError(f"Manifest source {slug} has an inconsistent file path: {path}")
        if "title" in item and not isinstance(item["title"], str):
            raise VaultError(f"Manifest source {slug} has an invalid title: {path}")
        if not isinstance(item.get("type"), str) or not TYPE_RE.fullmatch(item["type"]):
            raise VaultError(f"Manifest source {slug} has an invalid type {item.get('type')!r}: {path}")
        if not isinstance(item.get("compiled"), bool):
            raise VaultError(f"Manifest source {slug} has a non-boolean compiled state: {path}")
    return payload


def load_manifest(path: Path) -> dict[str, Any]:
    return validate_manifest_data(load_json(path), path)


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent, text=True)
    temp_path = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def atomic_write_json(path: Path, payload: Any) -> None:
    atomic_write_text(path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


@contextmanager
def vault_lock(vault: Path, timeout: float = 15.0) -> Iterator[None]:
    lock = vault / ".knowledge-vault.lock"
    deadline = time.monotonic() + timeout
    while True:
        try:
            descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(json.dumps({"pid": os.getpid(), "created": utc_now()}))
            break
        except FileExistsError:
            try:
                stale = time.time() - lock.stat().st_mtime > 300
            except FileNotFoundError:
                continue
            if stale:
                lock.unlink(missing_ok=True)
                continue
            if time.monotonic() >= deadline:
                raise VaultError(f"Timed out waiting for vault lock: {lock}")
            time.sleep(0.1)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def require_vault(value: str | Path = ".vault") -> Path:
    vault = Path(value)
    if not vault.is_dir():
        raise VaultError(f"No vault found at {vault}. Initialize it first.")
    return vault


@contextmanager
def path_lock(path: Path) -> Iterator[None]:
    resolved = path.resolve()
    vault = next((parent for parent in (resolved.parent, *resolved.parents) if parent.name == ".vault"), None)
    if vault and vault.is_dir():
        with vault_lock(vault):
            yield
    else:
        yield


def scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return json.dumps(str(value).replace("\r", " ").replace("\n", " "), ensure_ascii=False)


def parse_scalar(value: str) -> Any:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered == "null":
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def parse_updates(values: list[str]) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    for item in values:
        if "=" not in item:
            raise VaultError(f"Invalid update {item!r}; expected key=value")
        key, value = item.split("=", 1)
        if not KEY_RE.fullmatch(key):
            raise VaultError(f"Invalid field name: {key!r}")
        updates[key] = parse_scalar(value)
    if not updates:
        raise VaultError("At least one key=value update is required")
    return updates


def split_frontmatter(content: str) -> tuple[list[str], str]:
    lines = content.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise VaultError("Markdown file has no YAML frontmatter")
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            frontmatter = [line.rstrip("\r\n") for line in lines[1:index]]
            return frontmatter, "".join(lines[index + 1 :])
    raise VaultError("Markdown file has malformed YAML frontmatter")


def split_flow(text: str) -> list[str]:
    """Split a YAML flow sequence body on commas that are outside quotes."""
    parts: list[str] = []
    current: list[str] = []
    quote_char: str | None = None
    for char in text:
        if quote_char:
            current.append(char)
            if char == quote_char:
                quote_char = None
        elif char in "\"'":
            quote_char = char
            current.append(char)
        elif char == ",":
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return parts


def unquote(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        if text[0] == '"':
            try:
                decoded = json.loads(text)
                return decoded if isinstance(decoded, str) else text[1:-1]
            except json.JSONDecodeError:
                return text[1:-1]
        return text[1:-1].replace("''", "'")
    return text


def parse_yaml_value(value: str) -> Any:
    """Parse the YAML scalar and flow-sequence subset used in vault frontmatter."""
    text = value.strip()
    if not text:
        return ""
    lowered = text.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if lowered in {"null", "~"}:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    if text.startswith("[") and text.endswith("]"):
        return [item for item in (unquote(part) for part in split_flow(text[1:-1])) if item]
    return unquote(text)


def is_continuation(line: str) -> bool:
    return bool(line[:1].isspace() or line.startswith("- ") or line.strip() == "-")


def parse_frontmatter_lines(lines: list[str]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if not line.strip() or line.lstrip().startswith("#") or is_continuation(line) or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        if not KEY_RE.fullmatch(key):
            continue
        if value.strip():
            result[key] = parse_yaml_value(value)
            continue
        block: list[str] = []
        while index < len(lines) and (not lines[index].strip() or is_continuation(lines[index])):
            if lines[index].strip():
                block.append(lines[index].strip())
            index += 1
        if block and all(item.startswith("-") for item in block):
            result[key] = [parse_yaml_value(item[1:]) for item in block if item[1:].strip()]
        elif block and all(":" in item for item in block):
            nested: dict[str, Any] = {}
            for item in block:
                nested_key, nested_value = item.split(":", 1)
                nested[nested_key.strip()] = parse_yaml_value(nested_value)
            result[key] = nested
        else:
            result[key] = ""
    return result


def read_document(path: Path) -> tuple[dict[str, Any], str, bool]:
    """Return frontmatter, body, and whether frontmatter was well formed."""
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return {}, "", False
    try:
        lines, body = split_frontmatter(content)
    except VaultError:
        return {}, content, False
    return parse_frontmatter_lines(lines), body, True


def parse_frontmatter(path: Path) -> tuple[dict[str, Any], str]:
    frontmatter, body, valid = read_document(path)
    return (frontmatter, body) if valid else ({}, "")


def as_list(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [item for item in value if item not in (None, "")]
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("[") and text.endswith("]"):
            text = text[1:-1]
        return [item for item in (unquote(part) for part in split_flow(text)) if item]
    return [value]


def render_markdown(frontmatter: dict[str, Any], body: str) -> str:
    lines = ["---"]
    lines.extend(f"{key}: {scalar(value)}" for key, value in frontmatter.items())
    lines.extend(["---", ""])
    if body:
        lines.append(body.rstrip("\r\n"))
    return "\n".join(lines) + "\n"


def join_document(frontmatter_lines: list[str], body: str) -> str:
    text = "---\n" + "\n".join(frontmatter_lines) + "\n---\n"
    stripped = body.strip("\r\n")
    return text + ("\n" + stripped + "\n" if stripped else "")


def update_frontmatter_content(content: str, updates: dict[str, Any]) -> str:
    lines, body = split_frontmatter(content)
    output: list[str] = []
    consumed: set[str] = set()
    skipping = False
    for line in lines:
        if skipping:
            if is_continuation(line):
                continue
            skipping = False
        if ":" in line and not line[:1].isspace():
            key = line.split(":", 1)[0].strip()
            if key in updates:
                output.append(f"{key}: {scalar(updates[key])}")
                consumed.add(key)
                # Drop the old block-style value (indented or "- item" lines).
                skipping = True
                continue
        output.append(line)
    for key, value in updates.items():
        if key not in consumed:
            output.append(f"{key}: {scalar(value)}")
    return join_document(output, body)


GUIDANCE_START = "<!-- knowledge-vault:start -->"
GUIDANCE_END = "<!-- knowledge-vault:end -->"
GUIDANCE_RE = re.compile(re.escape(GUIDANCE_START) + r".*?" + re.escape(GUIDANCE_END) + r"\n?", re.S)
LEGACY_GUIDANCE_RE = re.compile(r"(?ms)^## Knowledge Vault[ \t]*\n.*?(?=^#{1,2} |\Z)")


def instruction_block() -> str:
    plugin = Path(__file__).resolve().parent.parent
    path = plugin / "assets" / "VAULT-INSTRUCTIONS.md"
    if not path.is_file():
        raise VaultError(f"Plugin instructions are missing: {path}")
    content = path.read_text(encoding="utf-8").strip()
    return f"{GUIDANCE_START}\n{content}\n{GUIDANCE_END}\n"


def ensure_instruction_file(path: Path, block: str) -> str:
    """Create, refresh, or migrate the plugin-owned guidance block. Returns the action taken."""
    if not path.exists():
        atomic_write_text(path, block)
        return "created"
    current = path.read_text(encoding="utf-8")
    if GUIDANCE_RE.search(current):
        updated = GUIDANCE_RE.sub(lambda _match: block, current, count=1)
        action = "refreshed"
    elif LEGACY_GUIDANCE_RE.search(current):
        # Earlier releases wrote an unmarked "## Knowledge Vault" section; replace it in place.
        updated = LEGACY_GUIDANCE_RE.sub(lambda _match: block + "\n", current, count=1)
        updated = updated.rstrip() + "\n"
        action = "migrated"
    else:
        updated = current.rstrip() + "\n\n" + block
        action = "appended"
    if updated == current:
        return "unchanged"
    atomic_write_text(path, updated)
    return action


def default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "last_compiled": None,
        "last_lint": None,
        "stats": {
            "source_count": 0,
            "compiled_count": 0,
            "pending_count": 0,
            "concept_count": 0,
            "summary_count": 0,
            "output_count": 0,
        },
    }


def is_git_tracked(vault: Path) -> bool:
    """True when Git already tracks the vault's manifest; false when unsure or Git is unavailable."""
    git = shutil.which("git")
    if not git:
        return False
    try:
        result = subprocess.run(
            [git, "-C", str(vault.parent), "ls-files", "--error-unmatch", "--", f"{vault.name}/raw/.manifest.json"],
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def configure_tracking(vault: Path, track: bool, existed: bool = False) -> str | None:
    ignore = vault / ".gitignore"
    if track:
        if ignore.is_file() and ignore.read_text(encoding="utf-8") == PRIVATE_GITIGNORE:
            ignore.unlink()
    elif not ignore.exists():
        if existed and is_git_tracked(vault):
            # An older vault that was committed on purpose must not start ignoring new files silently.
            return "Vault is tracked by Git; left without .vault/.gitignore"
        atomic_write_text(ignore, PRIVATE_GITIGNORE)
    return None


def ensure_vault_skeleton(vault: Path) -> None:
    for relative in VAULT_DIRECTORIES:
        (vault / relative).mkdir(parents=True, exist_ok=True)
    if not (vault / "raw/.manifest.json").exists():
        atomic_write_json(vault / "raw/.manifest.json", {"version": 1, "sources": []})
    if not (vault / "wiki/.state.json").exists():
        atomic_write_json(vault / "wiki/.state.json", default_state())
    if not (vault / "wiki/index.md").exists():
        atomic_write_text(vault / "wiki/index.md", render_index([], [], [], [], utc_now()))
    if not (vault / "wiki/_backlinks.json").exists():
        atomic_write_json(vault / "wiki/_backlinks.json", {})
    if not (vault / "sources.json").exists():
        atomic_write_json(vault / "sources.json", {"version": 1, "configured_sources": [], "last_configured": None})
    if not (vault / "agent.md").exists() and not (vault / "agent.json").exists():
        atomic_write_json(vault / "agent.json", default_agent())
        atomic_write_text(vault / "agent.md", render_agent(default_agent()))
    if not (vault / "preferences.md").exists():
        atomic_write_text(vault / "preferences.md", default_preferences())

    template_root = Path(__file__).resolve().parent.parent / "assets/templates"
    if template_root.is_dir():
        for source in template_root.glob("*.md"):
            target = vault / "templates" / source.name
            if not target.exists():
                shutil.copy2(source, target)


def command_init(args: argparse.Namespace) -> None:
    target = Path(args.target).resolve()
    vault = target / ".vault"
    target.mkdir(parents=True, exist_ok=True)
    block = instruction_block()

    if vault.exists() and not vault.is_dir():
        raise VaultError(f"Vault path exists but is not a directory: {vault}")
    existed = vault.exists()
    ensure_vault_skeleton(vault)
    tracking_note = configure_tracking(vault, args.track, existed)
    guidance = {name: ensure_instruction_file(target / name, block) for name in ("CLAUDE.md", "AGENTS.md")}
    print(f"Vault {'already exists' if existed else 'initialized'} at {vault}")
    changed = [f"{name} {action}" for name, action in guidance.items() if action != "unchanged"]
    if changed:
        print("Guidance: " + ", ".join(changed))
    if tracking_note:
        print(tracking_note)


def default_preferences() -> str:
    return render_markdown(
        {"title": "Vault Preferences", "updated": utc_now()},
        "## Domain\n\nGeneral research\n\n"
        "## Source Priority\n\nPrefer primary and peer-reviewed sources when available.\n\n"
        "## Concept Granularity\n\nbalanced\n\n"
        "## Compilation Focus\n\nPreserve methods, quantitative findings, and limitations.\n\n"
        "## Custom Rules\n\nNone.",
    )


AGENT_STATS = ("total_queries", "total_compiles", "cache_hits", "tier3_fallbacks")
AGENT_LIMITS = {"sources": 50, "patterns": 25}
AGENT_DECAY_EVERY = 20
AGENT_MARKER = "<!-- Generated by Knowledge Vault from agent.json; update it with kv.py agent-record. -->"


def default_agent() -> dict[str, Any]:
    return {"version": 2, "updated": None, "stats": {key: 0 for key in AGENT_STATS}, "sources": {}, "patterns": []}


def agent_template() -> str:
    return render_agent(default_agent())


def render_agent(agent: dict[str, Any]) -> str:
    stats = agent.get("stats", {})
    lines = [
        "---",
        "title: Vault Agent",
        "version: 2",
        f"updated: {scalar(agent.get('updated'))}",
        "vault_stats:",
        *(f"  {key}: {int(stats.get(key, 0))}" for key in AGENT_STATS),
        "---",
        "",
        AGENT_MARKER,
        "",
        "## Source Signals",
        "",
    ]
    sources = sorted(agent.get("sources", {}).items(), key=lambda item: (-item[1].get("cited", 0), item[0]))
    if sources:
        lines.extend(["| Source | Cited | Last |", "|---|---|---|"])
        lines.extend(f"| [[{slug}]] | {data.get('cited', 0)} | {str(data.get('last', ''))[:10]} |" for slug, data in sources)
    else:
        lines.append("_No source signals yet._")
    lines.extend(["", "## Query Patterns", ""])
    patterns = sorted(agent.get("patterns", []), key=lambda item: -item.get("hits", 0))
    if patterns:
        lines.extend(["| Terms | Sources | Hits | Last |", "|---|---|---|---|"])
        for pattern in patterns:
            terms = " ".join(pattern.get("terms", []))
            links = ", ".join(f"[[{slug}]]" for slug in pattern.get("slugs", []))
            lines.append(f"| {terms} | {links} | {pattern.get('hits', 0)} | {str(pattern.get('last', ''))[:10]} |")
    else:
        lines.append("_No patterns recorded yet._")
    return "\n".join(lines) + "\n"


def load_agent(vault: Path) -> dict[str, Any]:
    """Load scripted retrieval hints, migrating counters from a legacy agent.md when needed."""
    path = vault / "agent.json"
    agent: Any = None
    if path.is_file():
        try:
            agent = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            agent = None
    if not isinstance(agent, dict):
        agent = default_agent()
        legacy, _ = parse_frontmatter(vault / "agent.md")
        legacy_stats = legacy.get("vault_stats")
        if isinstance(legacy_stats, dict):
            for key in AGENT_STATS:
                if isinstance(legacy_stats.get(key), int) and not isinstance(legacy_stats.get(key), bool):
                    agent["stats"][key] = legacy_stats[key]
    base = default_agent()
    for key, value in base.items():
        if not isinstance(agent.get(key), type(value)) and value is not None:
            agent[key] = value
    for key in AGENT_STATS:
        if not isinstance(agent["stats"].get(key), int):
            agent["stats"][key] = 0
    agent["sources"] = {
        slug: data
        for slug, data in agent["sources"].items()
        if isinstance(slug, str) and SLUG_RE.fullmatch(slug) and isinstance(data, dict)
    }
    agent["patterns"] = [item for item in agent["patterns"] if isinstance(item, dict) and isinstance(item.get("terms"), list)]
    return agent


def save_agent(vault: Path, agent: dict[str, Any]) -> None:
    """Persist agent.json and its rendered agent.md. Caller must hold the vault lock."""
    markdown = vault / "agent.md"
    backup = vault / "agent.legacy.md"
    if not (vault / "agent.json").exists() and markdown.is_file() and not backup.exists():
        legacy = markdown.read_text(encoding="utf-8")
        _, legacy_body = parse_frontmatter(markdown)
        has_entries = any(line.lstrip().startswith(("|", "- ")) for line in legacy_body.splitlines())
        if AGENT_MARKER not in legacy and has_entries:
            atomic_write_text(backup, legacy)
    agent["updated"] = utc_now()
    atomic_write_json(vault / "agent.json", agent)
    atomic_write_text(markdown, render_agent(agent))


def validate_request(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise VaultError("Ingest request must be a JSON object")
    for key in ("slug", "title", "type"):
        if not isinstance(payload.get(key), str) or not payload[key].strip():
            raise VaultError(f"Ingest request requires a non-empty {key!r}")
    if not SLUG_RE.fullmatch(payload["slug"]):
        raise VaultError("Slug may contain only letters, numbers, dots, underscores, and hyphens")
    if payload["type"] not in SOURCE_TYPES:
        raise VaultError(f"Unsupported source type: {payload['type']}")
    tags = payload.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise VaultError("tags must be an array of strings")
    for section in ("frontmatter", "manifest"):
        value = payload.get(section, {})
        if not isinstance(value, dict):
            raise VaultError(f"{section} must be an object")
        if section == "frontmatter":
            invalid = [key for key in value if not KEY_RE.fullmatch(key)]
            if invalid:
                raise VaultError(f"Invalid frontmatter fields: {', '.join(invalid)}")
            reserved = sorted(INGEST_FRONTMATTER_RESERVED & value.keys())
            if reserved:
                raise VaultError(f"Reserved frontmatter fields: {', '.join(reserved)}")
        else:
            reserved = sorted(INGEST_MANIFEST_RESERVED & value.keys())
            if reserved:
                raise VaultError(f"Reserved manifest fields: {', '.join(reserved)}")
    if payload.get("on_conflict", "error") not in {"error", "suffix"}:
        raise VaultError("on_conflict must be error or suffix")
    if payload.get("on_duplicate", "skip") not in {"skip", "error", "allow"}:
        raise VaultError("on_duplicate must be skip, error, or allow")
    original = payload.get("original")
    if original is not None:
        if not isinstance(original, dict) or not isinstance(original.get("path"), str):
            raise VaultError("original must contain a path string")
        if original.get("mode", "copy") not in {"copy", "move"}:
            raise VaultError("original.mode must be copy or move")
    if "body_file" in payload and not isinstance(payload["body_file"], str):
        raise VaultError("body_file must be a string")
    validate_staging_files(payload)
    return payload


def validate_staging_files(payload: dict[str, Any]) -> None:
    files = payload.get("staging_files", [])
    if not isinstance(files, list) or not all(isinstance(item, str) for item in files):
        raise VaultError("staging_files must be an array of file names")


def normalize_doi(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value.strip(), flags=re.I).strip().lower()
    return text if re.match(r"10\.\d{4,9}/\S+", text) else ""


def find_duplicate(
    vault: Path, manifest: dict[str, Any], zotero_key: Any, doi: str
) -> tuple[str, str] | None:
    """Find an existing source with the same Zotero key or DOI."""
    for item in manifest["sources"]:
        if zotero_key and item.get("zotero_key") == zotero_key:
            return item["slug"], "zotero item already ingested"
    if not doi:
        return None
    for item in manifest["sources"]:
        known = item.get("doi")
        if known is None:
            # Older manifests kept the DOI only in raw frontmatter.
            frontmatter, _ = parse_frontmatter(vault / "raw" / f"{item['slug']}.md")
            known = frontmatter.get("doi")
        if normalize_doi(known) == doi:
            return item["slug"], "doi already ingested"
    return None


def cleanup_request_files(payload: dict[str, Any], request_path: Path) -> None:
    """Remove the request, its body file, and listed staging files; never anything outside the request folder."""
    names = [payload.get("body_file"), *as_list(payload.get("staging_files"))]
    for name in names:
        if not isinstance(name, str) or not name:
            continue
        path = Path(name)
        if not path.is_absolute():
            path = (request_path.parent / path).resolve()
        try:
            path.relative_to(request_path.parent)
        except ValueError:
            continue
        if path.is_file():
            path.unlink(missing_ok=True)
    request_path.unlink(missing_ok=True)


def is_pdf(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return b"%PDF-" in handle.read(1024)
    except OSError:
        return False


def request_body(payload: dict[str, Any], request_path: Path) -> str:
    has_body = "body" in payload
    has_file = "body_file" in payload
    if has_body and has_file:
        raise VaultError("Use either body or body_file, not both")
    if has_file:
        body_path = Path(payload["body_file"])
        if not body_path.is_absolute():
            body_path = (request_path.parent / body_path).resolve()
        try:
            return body_path.read_text(encoding="utf-8")
        except OSError as error:
            raise VaultError(f"Cannot read body_file {body_path}: {error}") from error
    body = payload.get("body", "")
    if not isinstance(body, str):
        raise VaultError("body must be a string")
    return body


def pending_index(content: str, slug: str, source_type: str) -> str:
    if not SLUG_RE.fullmatch(slug):
        raise VaultError(f"Invalid source slug: {slug!r}")
    if not TYPE_RE.fullmatch(source_type):
        raise VaultError(f"Unsupported source type: {source_type!r}")
    heading = re.search(r"(?m)^## Pending Compilation \(\d+\)\s*$", content)
    if not heading:
        raise VaultError("Vault index has no Pending Compilation section")
    next_heading = re.search(r"(?m)^## ", content[heading.end() :])
    section_end = heading.end() + (next_heading.start() if next_heading else len(content[heading.end() :]))
    section = content[heading.end() : section_end]
    entries: list[tuple[str, str]] = []
    for match in re.finditer(r"(?m)^- `([^`]+)` \(([^)]+)\)\s*$", section):
        if match.group(1) != slug:
            entries.append((match.group(1), match.group(2)))
    entries.append((slug, source_type))
    entries.sort(key=lambda item: item[0])
    replacement = f"## Pending Compilation ({len(entries)})\n\n"
    replacement += "\n".join(f"- `{item_slug}` ({item_type})" for item_slug, item_type in entries)
    replacement += "\n\n"
    return content[: heading.start()] + replacement + content[section_end:].lstrip("\r\n")


def command_ingest(args: argparse.Namespace) -> None:
    request_path = Path(args.request).resolve()
    payload = validate_request(load_json(request_path))
    vault = require_vault(args.vault).resolve()
    manifest_path = vault / "raw/.manifest.json"
    index_path = vault / "wiki/index.md"
    timestamp = payload.get("ingested") or utc_now()
    body = request_body(payload, request_path)

    with vault_lock(vault):
        manifest = load_manifest(manifest_path)
        request_manifest = payload.get("manifest", {})
        doi = normalize_doi(payload.get("frontmatter", {}).get("doi") or request_manifest.get("doi"))
        duplicate = find_duplicate(vault, manifest, request_manifest.get("zotero_key"), doi)
        if duplicate and payload.get("on_duplicate", "skip") != "allow":
            existing_slug, reason = duplicate
            if payload.get("on_duplicate", "skip") == "error":
                raise VaultError(f"Source already ingested as {existing_slug} ({reason})")
            if args.cleanup_request:
                cleanup_request_files(payload, request_path)
            print(json.dumps({"status": "skipped", "slug": existing_slug, "reason": reason}, ensure_ascii=False))
            return
        base_slug = payload["slug"]
        slug = base_slug
        number = 2
        existing_slugs = {item.get("slug") for item in manifest["sources"] if isinstance(item, dict)}
        while (vault / "raw" / f"{slug}.md").exists() or slug in existing_slugs or any((vault / "originals").glob(f"{slug}.*")):
            if payload.get("on_conflict", "error") != "suffix":
                raise VaultError(f"Slug already exists: {slug}")
            slug = f"{base_slug}-{number}"
            number += 1
        raw_path = vault / "raw" / f"{slug}.md"
        manifest_before = manifest_path.read_text(encoding="utf-8")
        # The index is derived. If it is missing or malformed, regenerate it after the commit.
        index_before: str | None = None
        index_after: str | None = None
        try:
            index_before = index_path.read_text(encoding="utf-8")
            index_after = pending_index(index_before, slug, payload["type"])
        except (OSError, VaultError):
            index_before = index_after = None

        frontmatter: dict[str, Any] = {
            "title": payload["title"],
            "source": payload.get("source", ""),
            "type": payload["type"],
            "ingested": timestamp,
            "tags": payload.get("tags", []),
            "compiled": False,
        }
        frontmatter.update(payload.get("frontmatter", {}))

        original_source: Path | None = None
        original_target: Path | None = None
        staged_original: Path | None = None
        original_mode = "copy"
        original = payload.get("original")
        if original:
            original_source = Path(original["path"])
            if not original_source.is_absolute():
                original_source = (request_path.parent / original_source).resolve()
            if not original_source.is_file():
                raise VaultError(f"Original file not found: {original_source}")
            suffix = original.get("extension") or original_source.suffix
            if not isinstance(suffix, str) or not re.fullmatch(r"\.[A-Za-z0-9]{1,12}", suffix):
                raise VaultError(f"Unsafe original extension: {suffix!r}")
            original_target = vault / "originals" / f"{slug}{suffix.lower()}"
            if original_target.exists() and original_target.resolve() != original_source.resolve():
                raise VaultError(f"Original target already exists: {original_target}")
            original_mode = original.get("mode", "copy")
            if original_target.resolve() != original_source.resolve():
                descriptor, temporary = tempfile.mkstemp(prefix=f".{slug}.", suffix=suffix, dir=original_target.parent)
                os.close(descriptor)
                staged_original = Path(temporary)
                try:
                    shutil.copy2(original_source, staged_original)
                except BaseException:
                    staged_original.unlink(missing_ok=True)
                    raise
            frontmatter["original_path"] = f"originals/{original_target.name}"
            frontmatter["original_filename"] = original.get("filename") or original_source.name

        raw_content = render_markdown(frontmatter, body)
        manifest_entry: dict[str, Any] = {
            "slug": slug,
            "title": payload["title"],
            "file": f"{slug}.md",
            "type": payload["type"],
            "ingested": timestamp,
            "compiled": False,
            "tags": payload.get("tags", []),
        }
        if doi:
            manifest_entry["doi"] = doi
        manifest_entry.update(request_manifest)
        manifest["sources"].append(manifest_entry)

        committed: list[Path] = []
        try:
            atomic_write_text(raw_path, raw_content)
            committed.append(raw_path)
            if staged_original and original_target:
                os.replace(staged_original, original_target)
                committed.append(original_target)
            atomic_write_json(manifest_path, manifest)
            if index_after is not None:
                atomic_write_text(index_path, index_after)
        except Exception:
            for path in reversed(committed):
                path.unlink(missing_ok=True)
            atomic_write_text(manifest_path, manifest_before)
            if index_before is not None:
                atomic_write_text(index_path, index_before)
            raise
        finally:
            if staged_original:
                staged_original.unlink(missing_ok=True)
        if index_after is None:
            rebuild_locked(vault)

        move_warning: str | None = None
        if original_mode == "move" and original_source and original_target:
            if original_source.resolve() != original_target.resolve():
                try:
                    original_source.unlink()
                except OSError as error:
                    move_warning = f"ingest committed but source cleanup failed: {error}"

    if args.cleanup_request:
        cleanup_request_files(payload, request_path)
    result = {"status": "ingested", "slug": slug, "raw_file": str(raw_path)}
    if move_warning:
        result["warning"] = move_warning
    print(json.dumps(result, ensure_ascii=False))


def validate_attach_request(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise VaultError("Attachment request must be a JSON object")
    slug = payload.get("slug")
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
        raise VaultError("Attachment request requires a safe slug")
    original = payload.get("original")
    if not isinstance(original, dict) or not isinstance(original.get("path"), str):
        raise VaultError("Attachment request requires original.path")
    if original.get("mode", "copy") not in {"copy", "move"}:
        raise VaultError("original.mode must be copy or move")
    if original.get("expected", "file") not in {"file", "pdf"}:
        raise VaultError("original.expected must be file or pdf")
    for section in ("frontmatter", "manifest"):
        value = payload.get(section, {})
        if not isinstance(value, dict):
            raise VaultError(f"{section} must be an object")
        invalid = [key for key in value if not KEY_RE.fullmatch(key)]
        if invalid:
            raise VaultError(f"Invalid {section} fields: {', '.join(invalid)}")
        reserved = {"ingested", "original_filename", "original_path", "source", "tags", "title", "type"}
        if section == "manifest":
            reserved |= {"file", "slug"}
        conflicts = sorted(reserved & value.keys())
        if conflicts:
            raise VaultError(f"Reserved {section} fields: {', '.join(conflicts)}")
    if "body_file" in payload and not isinstance(payload["body_file"], str):
        raise VaultError("body_file must be a string")
    if not isinstance(payload.get("mark_pending", False), bool):
        raise VaultError("mark_pending must be true or false")
    validate_staging_files(payload)
    return payload


def command_attach_original(args: argparse.Namespace) -> None:
    request_path = Path(args.request).resolve()
    payload = validate_attach_request(load_json(request_path))
    vault = require_vault(args.vault).resolve()
    slug = payload["slug"]
    raw_path = vault / "raw" / f"{slug}.md"
    manifest_path = vault / "raw/.manifest.json"
    index_path = vault / "wiki/index.md"
    original = payload["original"]
    source = Path(original["path"])
    if not source.is_absolute():
        source = (request_path.parent / source).resolve()
    if not source.is_file():
        raise VaultError(f"Original file not found: {source}")
    if original.get("expected") == "pdf" and not is_pdf(source):
        raise VaultError(f"Recovered file is not a PDF: {source}")
    suffix = original.get("extension") or source.suffix
    if not isinstance(suffix, str) or not re.fullmatch(r"\.[A-Za-z0-9]{1,12}", suffix):
        raise VaultError(f"Unsafe original extension: {suffix!r}")
    target = vault / "originals" / f"{slug}{suffix.lower()}"
    mode = original.get("mode", "copy")
    body: str | None = None
    body_file = payload.get("body_file")
    if body_file:
        body_path = Path(body_file)
        if not body_path.is_absolute():
            body_path = (request_path.parent / body_path).resolve()
        if not body_path.is_file():
            raise VaultError(f"Body file not found: {body_path}")
        body = body_path.read_text(encoding="utf-8")

    move_warning: str | None = None
    with vault_lock(vault):
        if not raw_path.is_file():
            raise VaultError(f"Raw source not found: {raw_path}")
        manifest = load_manifest(manifest_path)
        manifest_entry = next(
            (item for item in manifest["sources"] if isinstance(item, dict) and item.get("slug") == slug),
            None,
        )
        if manifest_entry is None:
            raise VaultError(f"Slug not found in manifest: {slug}")
        source_is_target = source.resolve() == target.resolve()
        if target.exists() and not source_is_target:
            raise VaultError(f"Original target already exists: {target}")

        raw_before = raw_path.read_text(encoding="utf-8")
        manifest_before = manifest_path.read_text(encoding="utf-8")
        updates = dict(payload.get("frontmatter", {}))
        updates["original_path"] = f"originals/{target.name}"
        updates["original_filename"] = original.get("filename") or source.name
        raw_after = update_frontmatter_content(raw_before, updates)
        if body is not None:
            frontmatter_lines, _ = split_frontmatter(raw_after)
            raw_after = "---\n" + "\n".join(frontmatter_lines) + "\n---\n\n" + body.rstrip("\r\n") + "\n"
        manifest_entry.update(payload.get("manifest", {}))
        # The index is derived. If it is missing or malformed, regenerate it after the commit.
        index_before: str | None = None
        index_after: str | None = None
        needs_rebuild = False
        if payload.get("mark_pending"):
            try:
                index_before = index_path.read_text(encoding="utf-8")
                index_after = pending_index(index_before, slug, str(manifest_entry.get("type", "?")))
            except (OSError, VaultError):
                index_before = index_after = None
                needs_rebuild = True

        staged: Path | None = None
        created_target = False
        try:
            if not source_is_target:
                descriptor, temporary = tempfile.mkstemp(prefix=f".{slug}.", suffix=suffix, dir=target.parent)
                os.close(descriptor)
                staged = Path(temporary)
                shutil.copy2(source, staged)
                if original.get("expected") == "pdf" and not is_pdf(staged):
                    raise VaultError(f"Staged recovery is not a PDF: {source}")
            atomic_write_text(raw_path, raw_after)
            if staged:
                os.replace(staged, target)
                created_target = True
            atomic_write_json(manifest_path, manifest)
            if index_after is not None and index_after != index_before:
                atomic_write_text(index_path, index_after)
        except Exception:
            atomic_write_text(raw_path, raw_before)
            atomic_write_text(manifest_path, manifest_before)
            if index_before is not None:
                atomic_write_text(index_path, index_before)
            if created_target:
                target.unlink(missing_ok=True)
            raise
        finally:
            if staged:
                staged.unlink(missing_ok=True)

        if needs_rebuild:
            rebuild_locked(vault)

        if mode == "move" and not source_is_target:
            try:
                source.unlink()
            except OSError as error:
                move_warning = f"attachment committed but source cleanup failed: {error}"

    if args.cleanup_request:
        cleanup_request_files(payload, request_path)
    result = {"status": "attached", "slug": slug, "original_path": f"originals/{target.name}"}
    if move_warning:
        result["warning"] = move_warning
    print(json.dumps(result, ensure_ascii=False))


def command_index_add(args: argparse.Namespace) -> None:
    vault = require_vault(args.vault)
    index = vault / "wiki/index.md"
    with vault_lock(vault):
        content = index.read_text(encoding="utf-8")
        atomic_write_text(index, pending_index(content, args.slug, args.type))
    print(f"Indexed pending source: {args.slug}")


def command_update_frontmatter(args: argparse.Namespace) -> None:
    path = Path(args.file)
    if not path.is_file():
        raise VaultError(f"File not found: {path}")
    updates = parse_updates(args.updates)
    with path_lock(path):
        content = path.read_text(encoding="utf-8")
        atomic_write_text(path, update_frontmatter_content(content, updates))
    print(f"Updated {path}: {', '.join(updates)}")


def command_replace_body(args: argparse.Namespace) -> None:
    path = Path(args.file)
    body_path = Path(args.body_file)
    if not path.is_file() or not body_path.is_file():
        raise VaultError("replace-body requires existing markdown and body files")
    with path_lock(path):
        frontmatter, _ = split_frontmatter(path.read_text(encoding="utf-8"))
        body = body_path.read_text(encoding="utf-8")
        content = "---\n" + "\n".join(frontmatter) + "\n---\n\n" + body.rstrip("\r\n") + "\n"
        atomic_write_text(path, content)
    if args.cleanup:
        body_path.unlink(missing_ok=True)
    print(f"Replaced body in {path}")


def command_update_manifest(args: argparse.Namespace) -> None:
    vault = require_vault(args.vault)
    path = vault / "raw/.manifest.json"
    updates = parse_updates(args.updates)
    immutable = {"file", "ingested", "slug", "title"} & updates.keys()
    if immutable:
        raise VaultError(f"Cannot update immutable manifest fields: {', '.join(sorted(immutable))}")
    if "type" in updates and updates["type"] not in SOURCE_TYPES:
        raise VaultError(f"type must be one of: {', '.join(sorted(SOURCE_TYPES))}")
    with vault_lock(vault):
        manifest = load_manifest(path)
        for source in manifest.get("sources", []):
            if source.get("slug") == args.slug:
                source.update(updates)
                validate_manifest_data(manifest, path)
                raw_path = vault / "raw" / f"{args.slug}.md"
                synced = {key: updates[key] for key in ("type", "compiled") if key in updates}
                if synced and raw_path.is_file():
                    # Keep raw frontmatter and manifest state identical for fields both store.
                    raw_before = raw_path.read_text(encoding="utf-8")
                    atomic_write_text(raw_path, update_frontmatter_content(raw_before, synced))
                    try:
                        atomic_write_json(path, manifest)
                    except Exception:
                        atomic_write_text(raw_path, raw_before)
                        raise
                else:
                    atomic_write_json(path, manifest)
                print(f"Updated {args.slug}: {', '.join(updates)}")
                return
    raise VaultError(f"Slug not found in manifest: {args.slug}")


def command_mark_compiled(args: argparse.Namespace) -> None:
    vault = require_vault(args.vault).resolve()
    manifest_path = vault / "raw/.manifest.json"
    slugs = list(dict.fromkeys(args.slugs))
    refused: dict[str, str] = {}
    marked: list[str] = []
    report: dict[str, Any] | None = None
    with vault_lock(vault):
        manifest = load_manifest(manifest_path)
        entries = {item["slug"]: item for item in manifest["sources"]}
        pending: list[tuple[str, Path, str, str]] = []
        for slug in slugs:
            raw_path = vault / "raw" / f"{slug}.md"
            if not SLUG_RE.fullmatch(slug):
                refused[slug] = "invalid slug"
            elif slug not in entries:
                refused[slug] = "not in manifest"
            elif not raw_path.is_file():
                refused[slug] = "raw file missing"
            elif not (vault / "wiki/summaries" / f"{slug}.md").is_file():
                refused[slug] = "summary missing; write wiki/summaries/<slug>.md first"
            else:
                raw_before = raw_path.read_text(encoding="utf-8")
                try:
                    raw_after = update_frontmatter_content(raw_before, {"compiled": True})
                except VaultError:
                    refused[slug] = "raw file has no valid frontmatter"
                    continue
                pending.append((slug, raw_path, raw_before, raw_after))
        if pending:
            manifest_before = manifest_path.read_text(encoding="utf-8")
            written: list[tuple[Path, str]] = []
            try:
                for slug, raw_path, raw_before, raw_after in pending:
                    atomic_write_text(raw_path, raw_after)
                    written.append((raw_path, raw_before))
                    entries[slug]["compiled"] = True
                atomic_write_json(manifest_path, manifest)
            except Exception:
                for raw_path, raw_before in written:
                    atomic_write_text(raw_path, raw_before)
                atomic_write_text(manifest_path, manifest_before)
                raise
            marked = [item[0] for item in pending]
            agent = load_agent(vault)
            agent["stats"]["total_compiles"] += 1
            save_agent(vault, agent)
        if args.rebuild:
            report = rebuild_locked(vault, {"last_compiled"} if marked else set())
    result: dict[str, Any] = {"marked": marked, "refused": refused}
    if report is not None:
        result["rebuild"] = report
    print(json.dumps(result, ensure_ascii=False))
    if refused:
        raise SystemExit(1)


def command_update_state(args: argparse.Namespace) -> None:
    vault = require_vault(args.vault)
    path = vault / "wiki/.state.json"
    updates = parse_updates(args.updates)
    with vault_lock(vault):
        state = load_json(path) if path.exists() else {"version": 1}
        if not isinstance(state, dict):
            raise VaultError(f"State has an invalid structure: {path}")
        state.update(updates)
        atomic_write_json(path, state)
    print(f"Updated {path}: {', '.join(updates)}")


def slugify(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")


def command_derive_slug(args: argparse.Namespace) -> None:
    parts = [slugify(value) for value in (args.entity, args.year, args.keyword) if slugify(value)]
    base = "-".join(parts) or "untitled"
    vault = Path(args.vault)
    candidate = base
    number = 2
    while (vault / "raw" / f"{candidate}.md").exists() or any((vault / "originals").glob(f"{candidate}.*")):
        candidate = f"{base}-{number}"
        number += 1
    print(candidate)


def link_target(value: str) -> str:
    """Normalize a wikilink to the note name Obsidian resolves: no alias, heading, folder, or extension."""
    target = value.split("|", 1)[0].split("#", 1)[0].strip().replace("\\", "/")
    target = target.rsplit("/", 1)[-1]
    if target.lower().endswith(".md"):
        target = target[:-3]
    return target.strip().lower().replace(" ", "-")


def wikilink_targets(text: str) -> list[str]:
    targets: list[str] = []
    for raw_link in WIKILINK_RE.findall(text):
        target = link_target(raw_link)
        if target and target not in targets:
            targets.append(target)
    return targets


def visible_markdown(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(path for path in folder.glob("*.md") if path.is_file() and not path.name.startswith("."))


WIKI_KINDS = {"concepts": "concept", "summaries": "summary", "outputs": "output"}


def wiki_documents(vault: Path, folder: str) -> list[dict[str, Any]]:
    documents: list[dict[str, Any]] = []
    for path in visible_markdown(vault / "wiki" / folder):
        if folder == "outputs" and path.name.startswith("lint-"):
            continue
        frontmatter, body, valid = read_document(path)
        documents.append(
            {
                "path": path,
                "slug": path.stem,
                "kind": WIKI_KINDS[folder],
                "frontmatter": frontmatter,
                "body": body,
                "valid": valid,
            }
        )
    return documents


def document_title(document: dict[str, Any]) -> str:
    title = document["frontmatter"].get("title")
    if isinstance(title, str) and title.strip():
        return " ".join(title.split())
    match = re.search(r"(?m)^# (.+)$", document["body"])
    if match:
        return " ".join(match.group(1).split())
    return document["slug"].replace("-", " ").title()


def concept_sources(document: dict[str, Any], source_lookup: dict[str, str]) -> tuple[list[str], bool]:
    """Return a concept's sources and whether they were declared in frontmatter.

    Legacy concepts without a `sources` field fall back to body wikilinks that name known sources.
    """
    declared = [str(item) for item in as_list(document["frontmatter"].get("sources"))]
    if declared:
        return list(dict.fromkeys(declared)), True
    derived = [source_lookup[target] for target in wikilink_targets(document["body"]) if target in source_lookup]
    return list(dict.fromkeys(derived)), False


def summary_concepts(document: dict[str, Any], concept_lookup: dict[str, str]) -> list[str]:
    declared = [str(item) for item in as_list(document["frontmatter"].get("concepts_extracted"))]
    if declared:
        return declared
    return [concept_lookup[target] for target in wikilink_targets(document["body"]) if target in concept_lookup]


def content_lines(body: str) -> int:
    return sum(1 for line in body.splitlines() if line.strip())


def editorial_hits(body: str) -> list[str]:
    lowered = body.lower()
    return [word for word in EDITORIAL_WORDS if re.search(rf"\b{re.escape(word)}\b", lowered)]


def markdown_escape(value: Any, *, preserve_brackets: bool = False) -> str:
    text = html.escape(str(value).replace("\r", " ").replace("\n", " "), quote=False)
    text = text.replace("\\", "\\\\").replace("|", "\\|")
    if not preserve_brackets:
        text = text.replace("[", "\\[").replace("]", "\\]")
    return text


def markdown_path(value: str) -> str:
    return quote(value, safe="/-._~")


def render_index(
    summaries: list[dict[str, Any]],
    pending: list[dict[str, Any]],
    concepts: list[dict[str, Any]],
    outputs: list[dict[str, Any]],
    updated: str,
) -> str:
    lines = ["---", 'title: "Vault Index"', f"updated: {scalar(updated)}", "---", "", "# Vault Index", ""]
    lines.extend([f"## Source Summaries ({len(summaries)} compiled)", ""])
    if summaries:
        lines.extend(["| Source | Type | Concepts |", "|---|---|---|"])
        for row in summaries:
            concept_slugs = [
                str(item)
                for item in row.get("concepts", [])
                if isinstance(item, str) and SLUG_RE.fullmatch(item)
            ][:4]
            links = ", ".join(f"[[{item}]]" for item in concept_slugs)
            summary_href = markdown_path(f"summaries/{row['slug']}.md")
            lines.append(
                f"| [{markdown_escape(row['title'])}]({summary_href}) | "
                f"{markdown_escape(row['type'])} | {markdown_escape(links, preserve_brackets=True)} |"
            )
    else:
        lines.append("_No sources compiled yet._")
    lines.extend(["", f"## Pending Compilation ({len(pending)})", ""])
    if pending:
        lines.extend(f"- `{row['slug']}` ({row.get('type', '?')})" for row in pending)
    else:
        lines.append("_No sources pending._")
    lines.extend(["", f"## Concepts ({len(concepts)})", ""])
    if concepts:
        lines.extend(["| Concept | Sources |", "|---|---|"])
        for row in concepts:
            concept_href = markdown_path(f"concepts/{row['slug']}.md")
            lines.append(
                f"| [{markdown_escape(row['title'])}]({concept_href}) | {row['source_count']} |"
            )
    else:
        lines.append("_No concepts extracted yet._")
    lines.extend(["", "## Recent Outputs", ""])
    if outputs:
        for row in outputs:
            output_href = markdown_path(f"outputs/{row['slug']}.md")
            lines.append(
                f"- [{markdown_escape(row['title'])}]({output_href}) "
                f"({row['created'][:10]})"
            )
    else:
        lines.append("_No queries filed yet._")
    return "\n".join(lines) + "\n"


def load_state_or_default(path: Path) -> tuple[dict[str, Any], bool]:
    """Load derived vault state; a missing or corrupt file is regenerated rather than fatal."""
    try:
        state = load_json(path)
    except VaultError:
        return default_state(), path.exists()
    if not isinstance(state, dict):
        return default_state(), True
    return state, False


def rebuild_locked(vault: Path, stamps: set[str] | None = None) -> dict[str, Any]:
    """Regenerate index, backlinks, and stats. Caller must hold the vault lock."""
    wiki = vault / "wiki"
    manifest = load_manifest(vault / "raw/.manifest.json")
    sources = manifest["sources"]
    source_lookup = {item["slug"].lower(): item["slug"] for item in sources}
    pending = sorted((item for item in sources if not item.get("compiled")), key=lambda item: item["slug"])
    concept_docs = wiki_documents(vault, "concepts")
    concept_lookup = {document["slug"].lower(): document["slug"] for document in concept_docs}
    summary_docs = {document["slug"]: document for document in wiki_documents(vault, "summaries")}
    output_docs = wiki_documents(vault, "outputs")

    summaries: list[dict[str, Any]] = []
    missing_summaries: list[str] = []
    disconnected: list[str] = []
    for source in (item for item in sources if item.get("compiled")):
        slug = source["slug"]
        document = summary_docs.get(slug)
        if document is None:
            missing_summaries.append(slug)
            continue
        summaries.append(
            {
                "slug": slug,
                "title": source.get("title") or document_title(document),
                "type": source.get("type", "?"),
                "concepts": summary_concepts(document, concept_lookup),
                "ingested": str(source.get("ingested", "")),
            }
        )
        if not WIKILINK_RE.search(document["body"]):
            disconnected.append(slug)
    summaries.sort(key=lambda item: item["ingested"], reverse=True)

    concepts: list[dict[str, Any]] = []
    long_concepts: list[str] = []
    thin_concepts: list[str] = []
    undeclared: list[str] = []
    for document in concept_docs:
        source_list, declared = concept_sources(document, source_lookup)
        concepts.append({"slug": document["slug"], "title": document_title(document), "source_count": len(source_list)})
        if content_lines(document["body"]) > CONCEPT_MAX_LINES:
            long_concepts.append(document["slug"])
        if len(document["body"].split()) < CONCEPT_MIN_WORDS:
            thin_concepts.append(document["slug"])
        if not declared:
            undeclared.append(document["slug"])
    concepts.sort(key=lambda item: str(item["title"]).lower())

    recent = sorted(output_docs, key=lambda document: document["path"].stat().st_mtime, reverse=True)[:5]
    outputs = [
        {"slug": document["slug"], "title": document_title(document), "created": str(document["frontmatter"].get("created", ""))}
        for document in recent
    ]

    now = utc_now()
    atomic_write_text(wiki / "index.md", render_index(summaries, pending, concepts, outputs, now))
    backlinks: dict[str, list[str]] = {}
    for document in concept_docs + list(summary_docs.values()) + output_docs:
        for target in wikilink_targets(document["body"]):
            backlinks.setdefault(target, [])
            if document["slug"] not in backlinks[target]:
                backlinks[target].append(document["slug"])
    atomic_write_json(wiki / "_backlinks.json", backlinks)

    state_path = wiki / ".state.json"
    state, state_reset = load_state_or_default(state_path)
    state["stats"] = {
        "source_count": len(sources),
        "compiled_count": sum(1 for item in sources if item.get("compiled")),
        "pending_count": len(pending),
        "concept_count": len(concepts),
        "summary_count": len(summaries),
        "output_count": len(output_docs),
    }
    state["last_rebuilt"] = now
    for stamp in stamps or set():
        state[stamp] = now
    atomic_write_json(state_path, state)

    report: dict[str, Any] = {
        "sources": len(sources),
        "summaries": len(summaries),
        "concepts": len(concepts),
        "outputs": len(output_docs),
        "pending": len(pending),
        "missing_summaries": missing_summaries,
        "disconnected_summaries": disconnected,
    }
    for key, values in (
        ("long_concepts", long_concepts),
        ("thin_concepts", thin_concepts),
        ("concepts_without_sources_field", undeclared),
    ):
        if values:
            report[key] = values[:20]
    if state_reset:
        report["state_reset"] = True
    return report


def command_rebuild(args: argparse.Namespace) -> None:
    vault = require_vault(args.vault)
    stamps = set(args.stamp or [])
    with vault_lock(vault):
        report = rebuild_locked(vault, stamps)
    print(json.dumps(report, ensure_ascii=False))


LINT_CRITICAL = ("critical",)
LINT_WARNINGS = (
    "manifest",
    "schema",
    "stale",
    "broken_links",
    "orphaned",
    "duplicate_aliases",
    "originals",
    "trees",
)
LINT_SUGGESTIONS = ("thin", "long", "style")


def lint_findings(vault: Path) -> tuple[dict[str, list[str]], dict[str, Any]]:
    wiki = vault / "wiki"
    findings: dict[str, list[str]] = {key: [] for key in (*LINT_CRITICAL, *LINT_WARNINGS, *LINT_SUGGESTIONS)}
    manifest_path = vault / "raw/.manifest.json"
    manifest_ok = True
    candidates: list[Any] = []
    try:
        payload = load_json(manifest_path)
        if not isinstance(payload, dict) or not isinstance(payload.get("sources"), list):
            raise VaultError(f"Manifest has an invalid structure: {manifest_path}")
        candidates = payload["sources"]
    except VaultError as error:
        findings["critical"].append(f"{error}; cross-checks against raw files were skipped")
        manifest_ok = False

    sources: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()
    for index, item in enumerate(candidates):
        if not isinstance(item, dict):
            findings["critical"].append(f"manifest source {index}: entry must be an object")
            continue
        slug = item.get("slug")
        if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
            findings["critical"].append(f"manifest source {index}: invalid slug {slug!r}")
            continue
        if slug in seen_slugs:
            findings["critical"].append(f"manifest source {slug}: duplicate entry")
            continue
        seen_slugs.add(slug)
        if item.get("file", f"{slug}.md") != f"{slug}.md":
            findings["critical"].append(f"manifest source {slug}: inconsistent file path")
        if not isinstance(item.get("compiled"), bool):
            findings["critical"].append(f"manifest source {slug}: compiled must be true or false")
        source_type = item.get("type")
        if not isinstance(source_type, str) or not TYPE_RE.fullmatch(source_type):
            findings["critical"].append(f"manifest source {slug}: invalid type {source_type!r}")
        elif source_type not in SOURCE_TYPES:
            findings["manifest"].append(
                f"source {slug}: unsupported type {source_type!r}; retype with `update-manifest {slug} type=<type>`"
            )
        sources.append(item)

    source_slugs = {item["slug"] for item in sources}
    source_lookup = {slug.lower(): slug for slug in source_slugs}
    raw_files = {path.stem: path for path in visible_markdown(vault / "raw")}
    if manifest_ok:
        for slug in sorted(source_slugs - raw_files.keys()):
            findings["critical"].append(f"manifest source {slug}: raw file missing")
        for slug in sorted(raw_files.keys() - source_slugs):
            findings["orphaned"].append(f"raw/{slug}.md: missing from manifest")
    for item in sources:
        slug = item["slug"]
        if item.get("compiled") is True and not (wiki / "summaries" / f"{slug}.md").is_file():
            findings["critical"].append(f"compiled source {slug}: summary file missing")
        if slug not in raw_files:
            continue
        raw_frontmatter, _ = parse_frontmatter(raw_files[slug])
        if not raw_frontmatter:
            findings["critical"].append(f"raw/{slug}.md: missing or malformed frontmatter")
        elif raw_frontmatter.get("compiled") is not item.get("compiled"):
            findings["critical"].append(f"source {slug}: raw and manifest compiled state differ")

    state_path = wiki / ".state.json"
    try:
        state = load_json(state_path)
        if not isinstance(state, dict) or not isinstance(state.get("stats"), dict):
            raise VaultError(f"State has an invalid structure: {state_path}")
    except VaultError as error:
        findings["stale"].append(f"{error}; run rebuild to regenerate it")

    concept_docs = wiki_documents(vault, "concepts")
    summary_docs = wiki_documents(vault, "summaries")
    output_docs = wiki_documents(vault, "outputs")
    targets = {document["slug"].lower() for document in concept_docs + summary_docs}
    aliases: dict[str, set[str]] = {}
    for document in concept_docs:
        name = f"concepts/{document['path'].name}"
        frontmatter = document["frontmatter"]
        if not document["valid"]:
            findings["schema"].append(f"{name}: missing or malformed frontmatter; run normalize")
        source_list, declared = concept_sources(document, source_lookup)
        if source_list and not declared:
            findings["schema"].append(f"{name}: no `sources` field ({len(source_list)} derivable from links; run normalize)")
        if not source_list:
            findings["orphaned"].append(f"{name}: zero sources linked")
        unknown = [slug for slug in source_list if slug.lower() not in source_lookup]
        if declared and unknown and manifest_ok:
            findings["stale"].append(f"{name}: sources not in manifest: {', '.join(unknown[:5])}")
        if source_list and not frontmatter.get("updated"):
            findings["stale"].append(f"{name}: sources present but updated date missing")
        words = len(document["body"].split())
        if words < CONCEPT_MIN_WORDS:
            findings["thin"].append(f"{name}: {words} words (minimum {CONCEPT_MIN_WORDS})")
        lines = content_lines(document["body"])
        if lines > CONCEPT_MAX_LINES:
            findings["long"].append(f"{name}: {lines} lines (split above {CONCEPT_MAX_LINES})")
        aliases[document["slug"]] = {
            document_title(document).lower(),
            *(str(item).lower() for item in as_list(frontmatter.get("aliases"))),
        }
    for document in summary_docs:
        name = f"summaries/{document['path'].name}"
        if manifest_ok and document["slug"] not in source_slugs:
            findings["orphaned"].append(f"{name}: missing from manifest")
        if not document["valid"]:
            findings["schema"].append(f"{name}: missing or malformed frontmatter")
        elif not WIKILINK_RE.search(document["body"]):
            findings["orphaned"].append(f"{name}: no [[wikilinks]] to concepts")
    for document in concept_docs + summary_docs:
        hits = editorial_hits(document["body"])
        if hits:
            findings["style"].append(
                f"{document['path'].parent.name}/{document['path'].name}: editorial wording ({', '.join(hits)})"
            )

    backlink_counts: dict[str, int] = {}
    concept_slugs = {document["slug"].lower(): document["slug"] for document in concept_docs}
    for document in concept_docs + summary_docs + output_docs:
        for raw_link in WIKILINK_RE.findall(document["body"]):
            target = link_target(raw_link)
            if not target:
                continue
            if target not in targets:
                folder = document["path"].parent.name
                findings["broken_links"].append(f"{folder}/{document['path'].name}: [[{raw_link}]] has no target")
            elif target in concept_slugs and target != document["slug"].lower():
                backlink_counts[concept_slugs[target]] = backlink_counts.get(concept_slugs[target], 0) + 1
    names = sorted(aliases)
    for index, left in enumerate(names):
        for right in names[index + 1 :]:
            overlap = aliases[left] & aliases[right]
            if overlap:
                findings["duplicate_aliases"].append(f"{left} <-> {right}: {sorted(overlap)}")

    for slug, path in raw_files.items():
        frontmatter, _ = parse_frontmatter(path)
        original = frontmatter.get("original_path")
        if original and not (vault / str(original)).is_file():
            findings["originals"].append(f"raw/{path.name}: original_path {original!r} not found")
        if frontmatter.get("has_tree") is True:
            try:
                load_json(vault / "raw" / f"{slug}.tree.json")
            except VaultError as error:
                findings["trees"].append(str(error))
    originals = vault / "originals"
    if originals.is_dir():
        for path in sorted(originals.iterdir()):
            if not path.is_file():
                continue
            if path.name.startswith("."):
                findings["originals"].append(f"originals/{path.name}: leftover temporary file from an interrupted write")
            elif path.stem not in raw_files:
                findings["originals"].append(f"originals/{path.name}: no matching raw file")

    top_concepts = [slug for slug, _ in sorted(backlink_counts.items(), key=lambda item: (-item[1], item[0]))[:5]]
    context = {
        "concept_count": len(concept_docs),
        "top_concepts": top_concepts,
        "pending": sum(1 for item in sources if item.get("compiled") is False),
    }
    return findings, context


def render_lint_report(findings: dict[str, list[str]], summary: str, timestamp: str) -> str:
    day = timestamp[:10]
    lines = [
        "---",
        f"title: {scalar('Vault Lint ' + day)}",
        f"created: {scalar(timestamp)}",
        "type: lint",
        "---",
        "",
        f"# Vault Lint {day}",
        "",
        f"**Summary**: {summary}",
        "",
    ]
    for key, values in findings.items():
        if not values:
            continue
        lines.extend([f"## {key.replace('_', ' ').title()} ({len(values)})", ""])
        lines.extend("- `" + value.replace("`", "'") + "`" for value in values)
        lines.append("")
    lines.extend(["## Model Checks", "", "_Not run._", ""])
    return "\n".join(lines)


def command_lint(args: argparse.Namespace) -> None:
    vault = require_vault(args.vault)
    findings, context = lint_findings(vault)
    counts = {key: len(values) for key, values in findings.items() if values}
    critical = counts.get("critical", 0)
    warnings = sum(counts.get(key, 0) for key in LINT_WARNINGS)
    suggestions = sum(counts.get(key, 0) for key in LINT_SUGGESTIONS)
    summary = f"{critical} critical, {warnings} warnings, {suggestions} suggestions."
    limit = args.limit if args.limit and args.limit > 0 else None
    payload: dict[str, Any] = {
        "critical": critical,
        "warnings": warnings,
        "suggestions": suggestions,
        **context,
        "counts": counts,
        "findings": {key: values[:limit] if limit else values for key, values in findings.items() if values},
    }
    if limit and any(len(values) > limit for values in findings.values()):
        payload["truncated"] = f"showing at most {limit} per category; use --limit 0 for all"
    if args.report:
        timestamp = utc_now()
        report = vault / "wiki/outputs" / f"lint-{timestamp[:10]}.md"
        if report.exists():
            report = report.with_name(f"lint-{timestamp[:10]}-{timestamp[11:19].replace(':', '')}.md")
        with vault_lock(vault):
            atomic_write_text(report, render_lint_report(findings, summary, timestamp))
            state_path = vault / "wiki/.state.json"
            state, _ = load_state_or_default(state_path)
            state["last_lint"] = timestamp
            atomic_write_json(state_path, state)
        payload["report"] = str(report)
    print(json.dumps(payload, indent=1, ensure_ascii=False))
    if critical:
        raise SystemExit(2)


def inbox_files(vault: Path) -> list[Path]:
    files: list[Path] = []
    for folder in ("inbox", "Clippings"):
        directory = vault / folder
        if directory.is_dir():
            files.extend(
                path
                for path in sorted(directory.iterdir())
                if path.is_file() and not path.name.startswith(".") and path.suffix.lower() in INBOX_SUFFIXES
            )
    return files


def command_status(args: argparse.Namespace) -> None:
    vault = require_vault(args.vault)
    manifest = load_manifest(vault / "raw/.manifest.json")
    state, _ = load_state_or_default(vault / "wiki/.state.json")
    sources = manifest.get("sources", [])
    pending = [item for item in sources if not item.get("compiled")]
    stats = state.get("stats", {})
    if not isinstance(stats, dict):
        stats = {}
    configured = []
    try:
        source_config = load_json(vault / "sources.json")
        if not isinstance(source_config, dict) or not isinstance(source_config.get("configured_sources", []), list):
            raise VaultError("Source configuration must be an object with configured_sources")
        configured = [
            item
            for item in source_config.get("configured_sources", [])
            if isinstance(item, dict) and item.get("enabled")
        ]
    except VaultError:
        pass
    legacy_types = sum(1 for item in sources if item.get("type") not in SOURCE_TYPES)
    staging = vault / ".staging"
    leftovers = [path for path in staging.iterdir() if path.is_file()] if staging.is_dir() else []
    print("=== Knowledge Vault Status ===")
    print(f"Sources:    {len(sources)} total, {len(sources) - len(pending)} compiled, {len(pending)} pending")
    for source in pending[:20]:
        print(f"  - {source.get('slug', '?')} ({source.get('type', '?')})")
    if len(pending) > 20:
        print(f"  ... {len(pending) - 20} more")
    print(f"Concepts:   {stats.get('concept_count', 0)}")
    print(f"Summaries:  {stats.get('summary_count', 0)}")
    print(f"Outputs:    {stats.get('output_count', 0)}")
    print(f"Research:   {len(configured)} configured")
    print(f"Inbox:      {len(inbox_files(vault))} waiting")
    print(f"Compiled:   {state.get('last_compiled') or 'never'} | Lint: {state.get('last_lint') or 'never'}")
    if legacy_types:
        print(f"Warning:    {legacy_types} source(s) use legacy types; run lint for fixes")
    if leftovers:
        print(f"Staging:    {len(leftovers)} leftover file(s) in .vault/.staging from interrupted work")


def command_agent_reset(args: argparse.Namespace) -> None:
    vault = require_vault(args.vault)
    with vault_lock(vault):
        agent = default_agent()
        atomic_write_json(vault / "agent.json", agent)
        atomic_write_text(vault / "agent.md", render_agent(agent))
    print("Agent reset. Retrieval patterns cleared.")


CJK_RE = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯]")


def stem(token: str) -> str:
    if token.endswith(("species", "series")):
        return token
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def tokenize(text: str) -> list[str]:
    """Lowercase, accent-folded, stopword-free tokens; CJK runs become character bigrams."""
    folded = "".join(char for char in unicodedata.normalize("NFKD", text) if not unicodedata.combining(char)).casefold()
    tokens: list[str] = []
    for token in re.findall(r"[^\W_]+", folded):
        if CJK_RE.search(token):
            tokens.extend(token[index : index + 2] for index in range(max(len(token) - 1, 1)))
        elif token not in STOPWORDS and (len(token) > 1 or token.isdigit()):
            tokens.append(stem(token))
    return tokens


def query_terms(words: list[str]) -> list[str]:
    return list(dict.fromkeys(tokenize(" ".join(words))))[:12]


def bm25_scores(documents: list[dict[str, Any]], terms: list[str], k1: float = 1.2, b: float = 0.75) -> list[float]:
    count = len(documents)
    if not count or not terms:
        return [0.0] * count
    average = sum(document["length"] for document in documents) / count or 1.0
    frequency = {term: sum(1 for document in documents if term in document["tf"]) for term in terms}
    scores: list[float] = []
    for document in documents:
        score = 0.0
        norm = k1 * (1 - b + b * document["length"] / average)
        for term in terms:
            tf = document["tf"].get(term, 0.0)
            if tf:
                idf = math.log(1 + (count - frequency[term] + 0.5) / (frequency[term] + 0.5))
                score += idf * tf * (k1 + 1) / (tf + norm)
        scores.append(score)
    return scores


SEARCH_WEIGHTS = {"title": 3.0, "aliases": 3.0, "slug": 2.0, "keys": 1.5, "headings": 1.5, "body": 1.0}
KIND_WEIGHTS = {"concept": 1.15, "summary": 1.0, "output": 0.9, "pending": 0.85}


def index_document(document: dict[str, Any]) -> dict[str, Any]:
    frontmatter = document["frontmatter"]
    body = document["body"]
    fields = {
        "title": document_title(document),
        "aliases": " ".join(str(item) for item in as_list(frontmatter.get("aliases"))),
        "slug": document["slug"].replace("-", " ").replace("_", " "),
        "keys": " ".join(
            str(item) for key in ("tags", "concepts_extracted", "related") for item in as_list(frontmatter.get(key))
        ),
        "headings": " ".join(re.findall(r"(?m)^#{1,6}\s+(.+)$", body)),
        "body": body,
    }
    tf: dict[str, float] = {}
    length = 0.0
    for field, text in fields.items():
        tokens = tokenize(text)
        weight = SEARCH_WEIGHTS[field]
        for token in tokens:
            tf[token] = tf.get(token, 0.0) + weight
        length += len(tokens) * weight
    return {**document, "tf": tf, "length": length or 1.0}


def search_corpus(vault: Path) -> tuple[list[dict[str, Any]], str | None]:
    documents = [
        index_document(document)
        for folder in ("concepts", "summaries", "outputs")
        for document in wiki_documents(vault, folder)
    ]
    warning = None
    try:
        manifest = load_manifest(vault / "raw/.manifest.json")
    except VaultError as error:
        return documents, f"pending sources skipped: {error}"
    for item in manifest["sources"]:
        if item.get("compiled"):
            continue
        path = vault / "raw" / f"{item['slug']}.md"
        frontmatter, body, valid = read_document(path)
        if not valid and not body:
            continue
        documents.append(
            index_document(
                {"path": path, "slug": item["slug"], "kind": "pending", "frontmatter": frontmatter, "body": body, "valid": valid}
            )
        )
    return documents, warning


def clean_snippet(text: str, width: int = 180) -> str:
    text = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", text)
    text = re.sub(r"\[\[([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = " ".join(text.replace("**", "").replace("__", "").split()).lstrip("-*> ")
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


def best_snippet(body: str, terms: set[str]) -> str:
    best, best_hits = "", 0
    for line in body.splitlines():
        text = line.strip()
        if not text or text.startswith(("#", "---", "|---", "<!--")):
            continue
        hits = len(terms & set(tokenize(text)))
        if hits > best_hits:
            best, best_hits = text, hits
    return clean_snippet(best) if best else ""


def search_vault(vault: Path, words: list[str], limit: int, kinds: set[str] | None = None) -> dict[str, Any]:
    terms = query_terms(words)
    documents, warning = search_corpus(vault)
    if kinds:
        documents = [document for document in documents if document["kind"] in kinds]
    scores = bm25_scores(documents, terms)
    source_lookup = {path.stem.lower(): path.stem for path in visible_markdown(vault / "raw")}
    agent = load_agent(vault)
    cited = {slug: int(data.get("cited", 0)) for slug, data in agent["sources"].items()}
    term_set = set(terms)
    pattern_boost: dict[str, float] = {}
    for pattern in agent["patterns"]:
        pattern_terms = {str(item) for item in pattern.get("terms", [])}
        if pattern_terms:
            overlap = len(pattern_terms & term_set) / len(pattern_terms)
            if overlap >= 0.6:
                for slug in pattern.get("slugs", []):
                    pattern_boost[slug] = max(pattern_boost.get(slug, 0.0), 0.2 * overlap)
    ranked: list[tuple[float, dict[str, Any]]] = []
    for document, score in zip(documents, scores):
        if score <= 0:
            continue
        coverage = sum(1 for term in terms if term in document["tf"]) / len(terms)
        score *= KIND_WEIGHTS.get(document["kind"], 1.0) * (0.75 + 0.25 * coverage)
        score *= 1 + 0.05 * min(cited.get(document["slug"], 0), 10) + pattern_boost.get(document["slug"], 0.0)
        ranked.append((score, document))
    ranked.sort(key=lambda item: (-item[0], item[1]["slug"]))
    results: list[dict[str, Any]] = []
    for score, document in ranked[:limit]:
        slug = document["slug"]
        result: dict[str, Any] = {
            "kind": document["kind"],
            "slug": slug,
            "title": document_title(document),
            "path": str(document["path"]),
            "score": round(score, 2),
            "snippet": best_snippet(document["body"], term_set),
        }
        if document["kind"] == "concept":
            result["sources"] = len(concept_sources(document, source_lookup)[0])
        if document["kind"] in {"summary", "pending"}:
            raw_frontmatter, _ = parse_frontmatter(vault / "raw" / f"{slug}.md")
            result["tree"] = (vault / "raw" / f"{slug}.tree.json").is_file()
            original = raw_frontmatter.get("original_path")
            if original and (vault / str(original)).is_file():
                result["original"] = str(vault / str(original))
        results.append(result)
    return {"terms": terms, "searched": len(documents), "results": results, "warning": warning}


def command_search(args: argparse.Namespace) -> None:
    vault = require_vault(args.vault)
    report = search_vault(vault, args.terms, max(1, args.limit), set(args.kind) if args.kind else None)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
        return
    if report["warning"]:
        print(f"Warning: {report['warning']}")
    if not report["terms"]:
        print("No searchable keywords. Use content words such as names, methods, or outcomes.")
        return
    if not report["results"]:
        print(f"No matches for {' '.join(report['terms'])} in {report['searched']} documents.")
        return
    print(f"Top {len(report['results'])} of {report['searched']} documents for: {' '.join(report['terms'])}")
    for rank, result in enumerate(report["results"], 1):
        flags = []
        if "sources" in result:
            flags.append(f"{result['sources']} sources")
        if result.get("tree"):
            flags.append("tree")
        if result.get("original"):
            flags.append(f"original {result['original']}")
        suffix = f" [{'; '.join(flags)}]" if flags else ""
        print(f"{rank}. {result['kind']} {result['slug']} | {result['title']}{suffix}")
        print(f"   {result['path']}" + (f" | {result['snippet']}" if result["snippet"] else ""))


def preference_summary(vault: Path) -> str:
    _, body = parse_frontmatter(vault / "preferences.md")
    parts: list[str] = []
    for match in re.finditer(r"(?ms)^## (.+?)\n(.*?)(?=^## |\Z)", body):
        value = " ".join(match.group(2).split())
        if value and value.lower() not in {"none.", "none"}:
            parts.append(f"{match.group(1).strip()}: {value[:200]}")
    return "; ".join(parts)


def command_pending(args: argparse.Namespace) -> None:
    vault = require_vault(args.vault)
    manifest = load_manifest(vault / "raw/.manifest.json")
    sources = manifest["sources"]
    by_slug = {item["slug"]: item for item in sources}
    pending = [item for item in sources if not item.get("compiled")]
    notes: list[str] = []
    if args.slugs:
        wanted = list(dict.fromkeys(args.slugs))
        notes = [
            f"{slug}: {'already compiled' if slug in by_slug else 'not in manifest'}"
            for slug in wanted
            if slug not in by_slug or by_slug[slug].get("compiled")
        ]
        pending = [by_slug[slug] for slug in wanted if slug in by_slug and not by_slug[slug].get("compiled")]
    rows: list[dict[str, Any]] = []
    for item in sorted(pending, key=lambda value: value["slug"]):
        frontmatter, body = parse_frontmatter(vault / "raw" / f"{item['slug']}.md")
        rows.append(
            {
                "slug": item["slug"],
                "type": item.get("type", "?"),
                "title": " ".join(str(item.get("title") or item["slug"]).split()),
                "words": len(body.split()),
                "fulltext": frontmatter.get("has_fulltext") is not False,
                "tree": frontmatter.get("has_tree") is True,
            }
        )
    source_lookup = {slug.lower(): slug for slug in by_slug}
    concepts = []
    if rows:
        for document in wiki_documents(vault, "concepts"):
            source_list, _ = concept_sources(document, source_lookup)
            concepts.append(
                {
                    "slug": document["slug"],
                    "title": document_title(document),
                    "aliases": [str(item) for item in as_list(document["frontmatter"].get("aliases"))][:4],
                    "sources": len(source_list),
                }
            )
    preferences = preference_summary(vault) if rows else ""
    if args.json:
        print(json.dumps({"pending": rows, "concepts": concepts, "preferences": preferences, "notes": notes}, ensure_ascii=False))
        return
    for note in notes:
        print(f"Note: {note}")
    if not rows:
        print("Nothing pending. All sources are compiled.")
        return
    print(f"Pending: {len(rows)} of {len(sources)} sources")
    for row in rows:
        flags = [row["type"], f"{row['words']} words"]
        if not row["fulltext"]:
            flags.append("abstract-only")
        if row["tree"]:
            flags.append("tree")
        print(f"- {row['slug']} | {' | '.join(flags)} | {row['title']}")
    print(f"Existing concepts: {len(concepts)}")
    for concept in concepts:
        aliases = f" (aka {', '.join(concept['aliases'])})" if concept["aliases"] else ""
        print(f"- {concept['slug']}: {concept['title']}{aliases} [{concept['sources']} sources]")
    if preferences:
        print(f"Preferences: {preferences}")


def tree_roots(tree: Any) -> tuple[list[Any], Any]:
    if isinstance(tree, dict):
        nodes = tree.get("nodes", tree.get("structure", []))
        return (nodes if isinstance(nodes, list) else []), tree.get("doc_description")
    if isinstance(tree, list):
        return tree, None
    raise VaultError("Tree JSON must be an object or array")


def flatten_tree(nodes: list[Any], depth: int = 0, trail: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    flat: list[dict[str, Any]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        title = " ".join(str(node.get("title") or "(untitled)").split())
        summary = " ".join(str(node.get("summary") or node.get("prefix_summary") or "").split())
        flat.append(
            {
                "title": title,
                "summary": summary,
                "start": node.get("start_index"),
                "end": node.get("end_index"),
                "depth": depth,
                "trail": (*trail, title),
            }
        )
        children = node.get("nodes") or []
        if isinstance(children, list):
            flat.extend(flatten_tree(children, depth + 1, (*trail, title)))
    return flat


def page_range(node: dict[str, Any]) -> str:
    if node["start"] is None or node["end"] is None:
        return ""
    return f"pages {node['start']}-{node['end']}"


def truncate(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    if text.startswith("#"):
        text = "\\" + text
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def render_tree_outline(tree: Any, max_nodes: int = 80, summary_chars: int = 320) -> tuple[str, int, bool]:
    nodes, description = tree_roots(tree)
    flat = flatten_tree(nodes)
    lines: list[str] = []
    if description:
        lines.extend([truncate(description, 600), ""])
    for node in flat[:max_nodes]:
        pages = f" *({page_range(node)})*" if page_range(node) else ""
        lines.extend([f"{'#' * min(3 + node['depth'], 6)} {truncate(node['title'], 160)}{pages}", ""])
        if node["summary"]:
            lines.extend([truncate(node["summary"], summary_chars), ""])
    truncated = len(flat) > max_nodes
    if truncated:
        lines.append(f"_Outline truncated: {len(flat) - max_nodes} more sections are in the tree JSON._")
    return "\n".join(lines).rstrip() + "\n", len(flat), truncated


def replace_section(body: str, heading: str, content: str) -> str:
    pattern = re.compile(rf"(?ms)^## {re.escape(heading)}[ \t]*\n.*?(?=^## |\Z)")
    section = f"## {heading}\n\n{content.strip()}\n\n"
    if pattern.search(body):
        return pattern.sub(lambda _match: section, body, count=1).rstrip() + "\n"
    return (body.rstrip() + "\n\n" if body.strip() else "") + section.rstrip() + "\n"


def attach_tree(vault: Path, slug: str) -> dict[str, Any]:
    if not SLUG_RE.fullmatch(slug):
        raise VaultError(f"Invalid source slug: {slug!r}")
    raw_path = vault / "raw" / f"{slug}.md"
    tree_path = vault / "raw" / f"{slug}.tree.json"
    if not raw_path.is_file():
        raise VaultError(f"Raw source not found: {raw_path}")
    outline, nodes, truncated = render_tree_outline(load_json(tree_path))
    with vault_lock(vault):
        frontmatter, body = split_frontmatter(raw_path.read_text(encoding="utf-8"))
        content = join_document(frontmatter, replace_section(body, "Document Map", outline))
        content = update_frontmatter_content(content, {"has_tree": True, "tree_path": tree_path.name})
        atomic_write_text(raw_path, content)
    return {"status": "tree-attached", "slug": slug, "sections": nodes, "truncated": truncated}


def command_attach_tree(args: argparse.Namespace) -> None:
    vault = require_vault(args.vault)
    print(json.dumps(attach_tree(vault, args.slug), ensure_ascii=False))


def command_tree(args: argparse.Namespace) -> None:
    vault = require_vault(args.vault)
    if not SLUG_RE.fullmatch(args.slug):
        raise VaultError(f"Invalid source slug: {args.slug!r}")
    nodes, description = tree_roots(load_json(vault / "raw" / f"{args.slug}.tree.json"))
    flat = flatten_tree(nodes)
    if not flat:
        print("Tree has no sections.")
        return
    terms = query_terms(args.terms)
    if not terms:
        limit = args.limit or 150
        if description:
            print(truncate(description, 300))
        for node in flat[:limit]:
            pages = f" ({page_range(node)})" if page_range(node) else ""
            print(f"{'  ' * node['depth']}- {truncate(node['title'], 120)}{pages}")
        if len(flat) > limit:
            print(f"... {len(flat) - limit} more sections; pass keywords to rank them")
        return
    documents = []
    for node in flat:
        tf: dict[str, float] = {}
        tokens = [(token, 2.0) for token in tokenize(node["title"])] + [(token, 1.0) for token in tokenize(node["summary"])]
        for token, weight in tokens:
            tf[token] = tf.get(token, 0.0) + weight
        documents.append({"tf": tf, "length": sum(weight for _, weight in tokens) or 1.0, "node": node})
    ranked = sorted(
        ((score, document["node"]) for score, document in zip(bm25_scores(documents, terms), documents) if score > 0),
        key=lambda item: -item[0],
    )
    if not ranked:
        print(f"No tree sections match {' '.join(terms)}. Run without keywords to see the outline.")
        return
    for rank, (_, node) in enumerate(ranked[: args.limit or 5], 1):
        pages = f" ({page_range(node)})" if page_range(node) else ""
        print(f"{rank}. {truncate(' > '.join(node['trail']), 160)}{pages}")
        if node["summary"]:
            print(f"   {truncate(node['summary'], 300)}")


def command_agent_record(args: argparse.Namespace) -> None:
    vault = require_vault(args.vault)
    cited = list(dict.fromkeys(args.cited or []))
    invalid = [slug for slug in cited if not SLUG_RE.fullmatch(slug)]
    if invalid:
        raise VaultError(f"Invalid cited slugs: {', '.join(invalid)}")
    terms = sorted(set(query_terms(args.terms or [])))[:8]
    with vault_lock(vault):
        known = {
            path.stem
            for folder in ("raw", "wiki/concepts", "wiki/summaries", "wiki/outputs")
            for path in visible_markdown(vault / folder)
        }
        ignored = [slug for slug in cited if slug not in known]
        cited = [slug for slug in cited if slug in known]
        agent = load_agent(vault)
        stats = agent["stats"]
        stats["total_queries"] += 1
        stats["cache_hits" if args.tier <= 2 else "tier3_fallbacks"] += 1
        now = utc_now()
        for slug in cited:
            entry = agent["sources"].setdefault(slug, {})
            entry["cited"] = int(entry.get("cited", 0)) + 1
            entry["last"] = now
        if terms and cited:
            def similarity(pattern: dict[str, Any]) -> float:
                left, right = set(pattern["terms"]), set(terms)
                return len(left & right) / len(left | right) if left | right else 0.0

            match = max(agent["patterns"], key=similarity, default=None)
            if match is not None and similarity(match) >= 0.5:
                match["hits"] = int(match.get("hits", 0)) + 1
                match["slugs"] = (cited + [slug for slug in match.get("slugs", []) if slug not in cited])[:6]
                match["last"] = now
            else:
                agent["patterns"].append({"terms": terms, "slugs": cited[:6], "hits": 1, "last": now})
        if stats["total_queries"] % AGENT_DECAY_EVERY == 0:
            # Exponential decay keeps recent retrieval behaviour ahead of stale patterns.
            for entry in agent["sources"].values():
                entry["cited"] = int(entry.get("cited", 0)) // 2
            agent["sources"] = {slug: entry for slug, entry in agent["sources"].items() if entry["cited"] > 0}
            for pattern in agent["patterns"]:
                pattern["hits"] = int(pattern.get("hits", 0)) // 2
            agent["patterns"] = [pattern for pattern in agent["patterns"] if pattern["hits"] > 0]
        ordered_sources = sorted(
            agent["sources"].items(), key=lambda item: (item[1].get("cited", 0), str(item[1].get("last", ""))), reverse=True
        )
        agent["sources"] = dict(ordered_sources[: AGENT_LIMITS["sources"]])
        agent["patterns"] = sorted(
            agent["patterns"], key=lambda item: (item.get("hits", 0), str(item.get("last", ""))), reverse=True
        )[: AGENT_LIMITS["patterns"]]
        save_agent(vault, agent)
    message = f"Recorded tier-{args.tier} query: {len(cited)} cited, {stats['total_queries']} total."
    if ignored:
        message += f" Ignored unknown slugs: {', '.join(ignored)}."
    print(message)


def command_normalize(args: argparse.Namespace) -> None:
    """Fill missing canonical frontmatter fields on legacy wiki articles without touching their bodies."""
    vault = require_vault(args.vault)
    changed: list[str] = []
    with vault_lock(vault):
        manifest = load_manifest(vault / "raw/.manifest.json")
        source_lookup = {item["slug"].lower(): item["slug"] for item in manifest["sources"]}
        concept_docs = wiki_documents(vault, "concepts")
        concept_lookup = {document["slug"].lower(): document["slug"] for document in concept_docs}
        plans: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for document in concept_docs:
            frontmatter = document["frontmatter"]
            updates: dict[str, Any] = {}
            if not (isinstance(frontmatter.get("title"), str) and frontmatter["title"].strip()):
                updates["title"] = document_title(document)
            source_list, declared = concept_sources(document, source_lookup)
            if not declared and source_list:
                updates["sources"] = source_list
            if not frontmatter.get("updated") and (frontmatter.get("compiled") or frontmatter.get("created")):
                updates["updated"] = str(frontmatter.get("compiled") or frontmatter.get("created"))
            plans.append((document, updates))
        for document in wiki_documents(vault, "summaries"):
            frontmatter = document["frontmatter"]
            updates = {}
            if not (isinstance(frontmatter.get("title"), str) and frontmatter["title"].strip()):
                updates["title"] = document_title(document)
            if not as_list(frontmatter.get("concepts_extracted")):
                derived = summary_concepts(document, concept_lookup)
                if derived:
                    updates["concepts_extracted"] = derived
            if not frontmatter.get("source_file") and document["slug"].lower() in source_lookup:
                updates["source_file"] = f"raw/{source_lookup[document['slug'].lower()]}.md"
            plans.append((document, updates))
        for document, updates in plans:
            if not updates:
                continue
            changed.append(f"{document['path'].parent.name}/{document['path'].name}: {', '.join(updates)}")
            if args.dry_run:
                continue
            path = document["path"]
            content = path.read_text(encoding="utf-8")
            if document["valid"]:
                atomic_write_text(path, update_frontmatter_content(content, updates))
            else:
                atomic_write_text(path, render_markdown(updates, content))
    print(
        json.dumps(
            {"dry_run": bool(args.dry_run), "updated": len(changed), "files": changed[:30]},
            ensure_ascii=False,
        )
    )


def render_tree_node(node: Any, depth: int, output: list[str]) -> None:
    if not isinstance(node, dict):
        return
    title = str(node.get("title") or "(untitled)").strip()
    start, end = node.get("start_index"), node.get("end_index")
    pages = f"  *(pages {start}-{end})*" if start is not None and end is not None else ""
    output.extend([f"{'#' * min(max(depth, 2), 6)} {title}{pages}", ""])
    summary = str(node.get("summary") or "").strip()
    if summary:
        output.extend([summary, ""])
    for child in node.get("nodes") or []:
        render_tree_node(child, depth + 1, output)


def command_render_tree(args: argparse.Namespace) -> None:
    tree = load_json(Path(args.tree))
    nodes, description = tree_roots(tree)
    output: list[str] = []
    if description:
        output.extend(["## Overview", "", str(description).strip(), ""])
    for node in nodes:
        render_tree_node(node, 2, output)
    rendered = "\n".join(output).rstrip() + "\n"
    if args.output:
        atomic_write_text(Path(args.output), rendered)
        print(f"Rendered tree to {args.output}")
    else:
        print(rendered, end="")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=f"knowledge-vault {VERSION}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init", help="Initialize a project vault")
    init.add_argument("target", nargs="?", default=".")
    init.add_argument("--track", action="store_true", help="Do not create the privacy-first .vault/.gitignore")
    init.set_defaults(handler=command_init)

    ingest = subparsers.add_parser("ingest", help="Atomically ingest a structured request")
    ingest.add_argument("--request", required=True)
    ingest.add_argument("--vault", default=".vault")
    ingest.add_argument("--cleanup-request", action="store_true")
    ingest.set_defaults(handler=command_ingest)

    attach = subparsers.add_parser("attach-original", help="Atomically attach a recovered source artifact")
    attach.add_argument("--request", required=True)
    attach.add_argument("--vault", default=".vault")
    attach.add_argument("--cleanup-request", action="store_true")
    attach.set_defaults(handler=command_attach_original)

    index_add = subparsers.add_parser("index-add", help="Idempotently add a pending index entry")
    index_add.add_argument("slug")
    index_add.add_argument("type")
    index_add.add_argument("--vault", default=".vault")
    index_add.set_defaults(handler=command_index_add)

    frontmatter = subparsers.add_parser("update-frontmatter")
    frontmatter.add_argument("file")
    frontmatter.add_argument("updates", nargs="+")
    frontmatter.set_defaults(handler=command_update_frontmatter)

    replace_body = subparsers.add_parser("replace-body")
    replace_body.add_argument("file")
    replace_body.add_argument("body_file")
    replace_body.add_argument("--cleanup", action="store_true")
    replace_body.set_defaults(handler=command_replace_body)

    manifest = subparsers.add_parser("update-manifest")
    manifest.add_argument("slug")
    manifest.add_argument("updates", nargs="+")
    manifest.add_argument("--vault", default=".vault")
    manifest.set_defaults(handler=command_update_manifest)

    compiled = subparsers.add_parser("mark-compiled", help="Mark sources compiled once their summaries exist")
    compiled.add_argument("slugs", nargs="+", metavar="slug")
    compiled.add_argument("--rebuild", action="store_true", help="Rebuild index/backlinks and stamp last_compiled")
    compiled.add_argument("--vault", default=".vault")
    compiled.set_defaults(handler=command_mark_compiled)

    state = subparsers.add_parser("update-state")
    state.add_argument("vault")
    state.add_argument("updates", nargs="+")
    state.set_defaults(handler=command_update_state)

    derive = subparsers.add_parser("derive-slug")
    derive.add_argument("entity")
    derive.add_argument("year")
    derive.add_argument("keyword")
    derive.add_argument("vault", nargs="?", default=".vault")
    derive.set_defaults(handler=command_derive_slug)

    rebuild = subparsers.add_parser("rebuild")
    rebuild.add_argument("vault", nargs="?", default=".vault")
    rebuild.add_argument("--stamp", action="append", choices=sorted(STATE_STAMPS), help="Also record this timestamp")
    rebuild.set_defaults(handler=command_rebuild)

    lint = subparsers.add_parser("lint")
    lint.add_argument("vault", nargs="?", default=".vault")
    lint.add_argument("--limit", type=int, default=15, help="Findings shown per category; 0 shows all")
    lint.add_argument("--report", action="store_true", help="Write wiki/outputs/lint-<date>.md and stamp last_lint")
    lint.set_defaults(handler=command_lint)

    search = subparsers.add_parser("search", help="Rank wiki and pending sources for keywords")
    search.add_argument("terms", nargs="+")
    search.add_argument("--limit", type=int, default=6)
    search.add_argument("--kind", action="append", choices=["concept", "summary", "output", "pending"])
    search.add_argument("--json", action="store_true")
    search.add_argument("--vault", default=".vault")
    search.set_defaults(handler=command_search)

    pending = subparsers.add_parser("pending", help="List sources awaiting compilation with existing concepts")
    pending.add_argument("slugs", nargs="*", metavar="slug")
    pending.add_argument("--json", action="store_true")
    pending.add_argument("--vault", default=".vault")
    pending.set_defaults(handler=command_pending)

    tree = subparsers.add_parser("tree", help="Show or rank a source's PageIndex tree sections")
    tree.add_argument("slug")
    tree.add_argument("terms", nargs="*")
    tree.add_argument("--limit", type=int, default=0)
    tree.add_argument("--vault", default=".vault")
    tree.set_defaults(handler=command_tree)

    attach_tree_parser = subparsers.add_parser("attach-tree", help="Add a tree outline section to a raw source")
    attach_tree_parser.add_argument("slug")
    attach_tree_parser.add_argument("--vault", default=".vault")
    attach_tree_parser.set_defaults(handler=command_attach_tree)

    record = subparsers.add_parser("agent-record", help="Record which sources answered a query")
    record.add_argument("--tier", type=int, required=True, choices=[1, 2, 3, 4])
    record.add_argument("--cited", nargs="*", default=[])
    record.add_argument("--terms", nargs="*", default=[])
    record.add_argument("--vault", default=".vault")
    record.set_defaults(handler=command_agent_record)

    normalize = subparsers.add_parser("normalize", help="Fill missing canonical frontmatter on legacy wiki articles")
    normalize.add_argument("--dry-run", action="store_true")
    normalize.add_argument("--vault", default=".vault")
    normalize.set_defaults(handler=command_normalize)

    status = subparsers.add_parser("status")
    status.add_argument("vault", nargs="?", default=".vault")
    status.set_defaults(handler=command_status)

    reset = subparsers.add_parser("agent-reset")
    reset.add_argument("vault", nargs="?", default=".vault")
    reset.set_defaults(handler=command_agent_reset)

    render_tree = subparsers.add_parser("render-tree")
    render_tree.add_argument("tree")
    render_tree.add_argument("--output")
    render_tree.set_defaults(handler=command_render_tree)
    return parser


def main() -> None:
    # Titles and snippets are Unicode; Windows pipes otherwise default to a legacy code page.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args()
    try:
        args.handler(args)
    except (VaultError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
