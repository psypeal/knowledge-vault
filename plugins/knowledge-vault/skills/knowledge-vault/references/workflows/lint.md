# Lint

## Procedure

1. Run the deterministic checks and write the dated report:

   ```text
   <python> "${KV_PLUGIN_ROOT}/scripts/kv.py" lint --report
   ```

   The output is compact JSON: totals, `counts` per category, at most 15 `findings` per category, `concept_count`, `top_concepts` (most linked), and the `report` path. It checks manifest, raw, and summary consistency; legacy types; concept and summary frontmatter; broken `[[wikilinks]]`; orphans; thin, long, and editorial articles; duplicate aliases; preserved originals; and PageIndex trees. Exit code 2 means critical integrity findings; the report is still written. A second report on the same day gets a time suffix instead of overwriting the first. The full finding lists are in the report, so do not rerun with `--limit 0` unless you are fixing them.

2. Model checks run only when `concept_count >= 5`:
   - **Contradictions:** read the articles in `top_concepts` and list conflicting claims, citing both sources.
   - **Gaps:** from those articles' Limitations and Related sections, suggest 1-3 missing topics that would connect the vault.

   Replace `_Not run._` under `## Model Checks` in the report with these results, or with `Vault too small for contradiction and gap checks.` when skipped.

3. Reply: `Vault lint: X critical, Y warnings, Z suggestions.` Name the categories behind any critical findings and offer cleanup when there is something to fix. Do not echo article contents.
