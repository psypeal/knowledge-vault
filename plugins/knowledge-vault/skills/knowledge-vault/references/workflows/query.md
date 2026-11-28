# Query

Question: `$ARGUMENTS`

Stop at the first tier that answers the question. Compiled knowledge usually suffices; trees and source pages are for exact detail.

## Procedure

1. **Search.** Turn the question into 3-8 plain keywords (names, methods, outcomes, synonyms; letters, digits, and hyphens only) and run:

   ```text
   <python> "${KV_PLUGIN_ROOT}/scripts/kv.py" search <keyword> <keyword> ...
   ```

   Each result shows its kind, slug, path, a matching snippet, and `tree` or `original <path>` flags. If nothing matches, retry once with synonyms. If there is still nothing, say the vault has no coverage and suggest ingest or collect. A `pending` result is an uncompiled source; it can answer the question, but mention that it is not compiled yet.

2. **Read compiled knowledge.** Open the 1-3 most relevant result files. Most queries end here: answer concisely and cite sources with `[[slug]]`.

3. **Tree** (only when step 2 lacks a specific figure, quote, threshold, or method detail, and the result is flagged `tree`):

   ```text
   <python> "${KV_PLUGIN_ROOT}/scripts/kv.py" tree <slug> <keyword> <keyword> ...
   ```

   It ranks the tree's sections and prints their page ranges. Pick the single best section.

4. **Source pages.** Extract only that page range from the original shown in the search result:

   ```text
   <python> "${KV_PLUGIN_ROOT}/scripts/extract_pdf.py" <original-path> --first <start> --last <end>
   ```

   For a PDF without a tree, read `.vault/raw/<slug>.md` first, then extract at most 5 pages you can locate from it. For non-PDF originals, read the raw file. If `pdftotext` is missing, answer from the earlier tiers and say that page-level verification was unavailable. Cite the page range with the `[[slug]]`.

5. **Record the result** after answering, with the highest tier used and the slugs whose content supported the answer:

   ```text
   <python> "${KV_PLUGIN_ROOT}/scripts/kv.py" agent-record --tier <2|3|4> --cited <slug> ... --terms <same keywords>
   ```

   This one-line update improves later search ranking. Skip it if no vault content was used.

Do not read `preferences.md`, `writing-rules.md`, or anything in `.vault/inbox/` or `.vault/Clippings/`.

## Filing an answer

Only when the user asks to file or save it, write `.vault/wiki/outputs/<YYYY-MM-DD>-<topic-slug>.md` with frontmatter `title`, `created`, `question`, and `sources: [...]`, then run `<python> "${KV_PLUGIN_ROOT}/scripts/kv.py" rebuild`. When the answer connects two concepts that are not yet related, add each to the other's `related` list only if two or more sources support the link directly, or one source supports it explicitly; record weaker, inferred links only in the output.
