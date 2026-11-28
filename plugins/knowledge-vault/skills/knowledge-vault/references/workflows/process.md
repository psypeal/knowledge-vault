# Process Inbox

## Procedure

1. List non-hidden Markdown, HTML, PDF, EPUB, and text files in `.vault/inbox/` and `.vault/Clippings/`. If there are none, reply `Inbox empty.` and stop.
2. If any PDFs are queued, run `<python> "${KV_PLUGIN_ROOT}/scripts/build_tree.py" --check` once. When it is ready and more than three PDFs are queued, report the count and ask before building trees, because each tree uses the configured model API. A declined tree batch still uses normal condensed ingestion.
3. Ingest each item with the ingest workflow, one at a time, with these differences:
   - Use a title-based slug for Markdown and HTML clippings. For PDFs, infer author or organization, year, keyword, and type from metadata or first-page text.
   - Set `original.path` to the item's absolute path and `original.mode` to `move`. The CLI copies and validates the file, commits the raw file, manifest, and index, and only then removes the inbox item.
   - Never move or delete an inbox item yourself. A `skipped` result means it is already in the vault; leave the item in place and report it.
4. After all ingests, follow the compile workflow once for the complete pending batch.

Report: `Processed N clippings, M PDFs (T trees built), compiled X sources, extracted K concepts.` Omit zero-valued clauses and list any items left in place with the reason.
