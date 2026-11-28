# Initialize

1. Run:

   ```text
   <python> "${KV_PLUGIN_ROOT}/scripts/kv.py" init
   ```

   This creates `.vault/` with default preferences, templates, a privacy-first `.vault/.gitignore`, and a short marked guidance block in `AGENTS.md` and `CLAUDE.md`. Re-running it preserves vault data, adds missing directories and templates, and refreshes the guidance block. An unmarked `## Knowledge Vault` section from an earlier release is replaced in place; the output names each file it changed. An existing vault that Git already tracks is left without the ignore file.
2. If the user already supplied a domain, source priority, concept granularity, or compilation focus, update `.vault/preferences.md` now. Otherwise keep the defaults; do not block initialization with an interview.
3. Report that the vault is ready. Mention that `<python> "${KV_PLUGIN_ROOT}/scripts/kv.py" init --track` removes the unchanged default ignore file so vault contents can be version-controlled. Suggest Obsidian or research-source setup only when relevant. For an existing vault, suggest lint when it has not been linted since upgrading.
