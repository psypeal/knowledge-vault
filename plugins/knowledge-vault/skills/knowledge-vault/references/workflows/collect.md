# Collect

`$ARGUMENTS` holds the search query and optional filters: `--count N` (default 10) and `--since YYYY`.

## Procedure

1. Read `.vault/sources.json` for enabled research servers, then confirm the matching MCP tools are visible in this session. If none are, route to setup-sources.
2. Search each enabled server with the query and filters. Request only metadata and abstracts at this stage.
3. Deduplicate across servers by DOI, then by normalized title.
4. Present a numbered table and let the user choose (for example `1,3,5` or `all`):

   | # | Title | First author | Year | DOI | Server |
   |---|---|---|---|---|---|

5. Ingest each selected result with the ingest workflow as `type: paper`, one at a time:
   - Put `doi`, `year`, and `authors` in the request `frontmatter`, and the DOI URL in `source`.
   - Set `has_fulltext: true` only when the server returned the full text or a real PDF; otherwise build the body from the abstract and set `has_fulltext: false`.
   - A `skipped` result means the DOI is already in the vault; report it and continue.
6. Finish with one line of counts. If any item is abstract-only and Unpaywall or Sci-Hub is configured, offer enrich-references; then offer to compile the new sources in one batch.
