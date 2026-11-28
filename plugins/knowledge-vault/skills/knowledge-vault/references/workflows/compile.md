# Compile

Final reply: `Compiled N sources; created X and updated Y concepts.` or `Nothing pending.` Do not echo file contents.

## Procedure

1. List the work. Pass slugs from `$ARGUMENTS` to restrict it; pass none to compile everything pending:

   ```text
   <python> "${KV_PLUGIN_ROOT}/scripts/kv.py" pending [slug ...]
   ```

   It prints pending sources (type, size, `abstract-only`, `tree`), every existing concept with aliases and source counts, and the vault preferences. If it says nothing is pending, reply `Nothing pending.` and stop without reading anything else.

2. Work in batches of at most 5 sources. For each batch:
   1. Read each source's `.vault/raw/<slug>.md`. Decide which concepts it supports. Reuse an existing concept when its title or an alias matches; create a new concept only for a distinct topic that at least one source treats substantively.
   2. Write one summary per source at `.vault/wiki/summaries/<slug>.md` in the summary format below.
   3. For each concept the batch touches, read its existing file once (if any), merge all new evidence, and write it once in the concept format below.
   4. Commit the batch:

      ```text
      <python> "${KV_PLUGIN_ROOT}/scripts/kv.py" mark-compiled <slug> [<slug> ...] --rebuild
      ```

      The JSON lists `marked` and `refused` slugs (write the missing summary, then rerun for those). Fix what its `rebuild` report flags: add `[[concept]]` links to `disconnected_summaries`, split `long_concepts` (over 80 lines) by subtopic, and enrich `thin_concepts` (under 100 words) from their sources.

3. Do not read `index.md`, the manifest, `_backlinks.json`, other sources' summaries, or `agent.*`; the CLI maintains them.

## Summary format (`.vault/wiki/summaries/<slug>.md`, 150-400 words)

```markdown
---
title: "Summary: Source Title"
source_file: "raw/<slug>.md"
source_type: paper
compiled: "<ISO-UTC timestamp>"
concepts_extracted: [concept-a, concept-b]
---

# Source Title

**Citation**: Authors (Year). Venue. DOI or URL.

## Key Findings
## Methods
## Limitations
## Concepts

[[concept-a]], [[concept-b]]
```

Match sections to the source type: paper and report use Key Findings, Methods, Limitations; article uses Thesis, Evidence, Relevance; repo uses Architecture, Key Components, Usage; meeting uses Decisions, Action Items, Context; dataset uses Variables, Coverage, Limitations. For `abstract-only` sources, say so in the first line and do not infer methods or numbers.

## Concept format (`.vault/wiki/concepts/<concept-slug>.md`, 20-80 lines)

```markdown
---
title: "Concept Name"
aliases: [synonym, abbreviation]
sources: [source-slug-a, source-slug-b]
related: [other-concept]
created: "<ISO-UTC timestamp>"
updated: "<ISO-UTC timestamp>"
---

# Concept Name

Definition in one to three sentences.

## Evidence
Themes, not a source-by-source list. Cite every claim with [[source-slug]].

## Limitations and Open Questions

## Related
- [[other-concept]]: how they connect.
```

`sources` must list every source slug the article cites; the index and lint count sources from it. Keep `created` when updating an existing concept and set `updated` to now. Add each new `related` link to both concepts.

## Writing rules

- Flat, factual tone. Lead with the finding; one claim per sentence; numbers and methods instead of adjectives. No peacock or editorial words such as "groundbreaking" or "interestingly".
- At most two direct quotes per article.
- Split a concept that develops three or more distinct subtopics. Never leave a stub when several sources discuss the topic.
- Read `${KV_PLUGIN_ROOT}/skills/knowledge-vault/references/writing-rules.md` only when restructuring or splitting articles.
