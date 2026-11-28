# Writing Quality Rules

Reference for restructuring, splitting, and repairing summaries and concept articles. The compile workflow carries a short version of these rules; read this file only when an article needs restructuring.

## Tone and Voice

- **Tone**: flat, factual, precise. State what the source found and let the data imply significance.
- **Avoid**: peacock words ("groundbreaking", "revolutionary", "profound"), editorial voice ("interestingly", "importantly"), rhetorical questions, and intensifiers ("truly", "deeply"). Lint flags these as `style`.
- **Do**: lead with the key finding, one claim per sentence, short sentences, plain past or present tense, and specifics (numbers, dates, methods) instead of adjectives.

## Quote Discipline

At most two direct quotes per article. Keep the most informative and paraphrase the rest.

## Anti-Cramming

If a concept develops three or more distinct subtopics, split it into separate concepts. Prefer a new page over overstuffing an existing one. Lint flags concepts over 80 non-blank lines as `long`.

## Anti-Thinning

Enriching articles matters more than creating them. A two-sentence stub when four sources discuss the topic is a failure. Lint flags concepts under 100 words as `thin`.

## Length Targets

| Article type | Target lines |
|:-------------|:-------------|
| Concept (1-2 sources) | 20-40 |
| Concept (3+ sources) | 40-80 |
| Summary | 15-40 |
| Output (query result) | 20-50 |

## Structure

- Concepts: definition, then evidence organized by theme with `[[source-slug]]` citations, then limitations and open questions, then related concepts. Keep `sources` in frontmatter identical to the sources cited.
- Summaries by source type:

| Source type | Structure emphasis |
|:-----------|:------------------|
| paper, report, book, thesis | Key findings -> Methods -> Limitations |
| article, clip | Thesis -> Evidence -> Relevance |
| repo | Architecture -> Key components -> Usage |
| meeting | Decisions -> Action items -> Context |
| dataset | Variables -> Coverage -> Limitations |

## Splitting Checklist

1. Create each new concept with the canonical frontmatter (`title`, `aliases`, `sources`, `related`, `created`, `updated`).
2. Move evidence and its citations; do not duplicate paragraphs across articles.
3. Update `related` in both directions and replace links to the old article where the topic moved.
4. Run `kv.py rebuild` and confirm it reports no `long_concepts`, `thin_concepts`, or `disconnected_summaries` for the touched articles.
