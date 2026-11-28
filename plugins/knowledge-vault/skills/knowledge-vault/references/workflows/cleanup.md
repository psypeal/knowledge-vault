# Cleanup

Repair what lint finds. Work from the findings; never read the whole wiki. Below, `kv.py` means `<python> "${KV_PLUGIN_ROOT}/scripts/kv.py"`.

## Procedure

1. Fill missing canonical frontmatter on legacy articles (bodies are not touched), then list the findings:

   ```text
   <python> "${KV_PLUGIN_ROOT}/scripts/kv.py" normalize
   <python> "${KV_PLUGIN_ROOT}/scripts/kv.py" lint --limit 0
   ```

2. Apply deterministic repairs:

   | Finding | Repair |
   |---|---|
   | compiled source: summary file missing | `kv.py update-manifest <slug> compiled=false` to requeue it, then run the compile workflow |
   | raw and manifest compiled state differ | `kv.py update-manifest <slug> compiled=false`, then compile it |
   | unsupported (legacy) type | `kv.py update-manifest <slug> type=<closest supported type>` |
   | leftover temporary file in `originals/` | Remove the file; it is an interrupted write |
   | raw file or summary missing from manifest | Report it and ask; it is usually a renamed slug. Never delete without approval |

   `update-manifest` keeps the raw frontmatter in sync for `type` and `compiled`.

3. Model repairs. Read only the flagged articles and, when needed, their cited raw sources:
   - **long**: split by subtopic into new concepts; update `sources`, `related`, and links in both directions.
   - **thin**: enrich from the raw sources in its `sources` list, or flag it if the sources do not support more.
   - **style**: rewrite the flagged sentences in a flat, factual tone.
   - **orphaned** (concept with zero sources): link supporting sources or remove the concept after approval.
   - **orphaned** (summary without links) and **broken_links**: add supported `[[links]]`, create the missing concept, or remove the link.
   - **duplicate_aliases**: merge the concepts or drop the shared alias.

   Read `${KV_PLUGIN_ROOT}/skills/knowledge-vault/references/writing-rules.md` before splitting or restructuring.

4. Rebuild and stamp the cleanup:

   ```text
   <python> "${KV_PLUGIN_ROOT}/scripts/kv.py" rebuild --stamp last_cleanup
   ```

5. Offer the original-file backfill only when legacy items lack preserved originals:

   ```text
   <python> "${KV_PLUGIN_ROOT}/scripts/backfill_candidates.py" .vault
   ```

   If `total_missing` is zero, skip. Otherwise show the counts for `from_zotero`, `from_doi`, `from_url`, and `unrecoverable`, and ask which recoverable categories to process. For each approved item:
   - **Zotero:** use the stored key to obtain a real local PDF attachment. Extracted text is not a PDF.
   - **DOI:** follow the enrich-references workflow for that slug.
   - **URL:** write `{"url": "<source>", "output": "<slug>.recovered.pdf", "expected": "pdf"}` to `.vault/.staging/<slug>.download.json` and run `<python> "${KV_PLUGIN_ROOT}/scripts/download.py" --request .vault/.staging/<slug>.download.json`.

   Attach each validated PDF without changing the slug or body by writing `.vault/.staging/<slug>.attach.json`:

   ```json
   {
     "slug": "<slug>",
     "original": {"path": "<slug>.recovered.pdf", "mode": "move", "expected": "pdf", "filename": "incoming.pdf"},
     "frontmatter": {"has_tree": false}
   }
   ```

   Use an absolute path and `"mode": "copy"` for a file owned by Zotero or an MCP server. Then run `<python> "${KV_PLUGIN_ROOT}/scripts/kv.py" attach-original --request .vault/.staging/<slug>.attach.json --cleanup-request`. When PageIndex is ready, add a tree with `<python> "${KV_PLUGIN_ROOT}/scripts/build_tree.py" .vault/originals/<slug>.pdf <slug> .vault --attach`; it appends a Document Map and keeps the existing body.

6. Report counts: frontmatter normalized, deterministic fixes, articles split, enriched, or rewritten, originals preserved, trees built, and failed or unrecoverable items with their slugs. Do not echo article contents.
