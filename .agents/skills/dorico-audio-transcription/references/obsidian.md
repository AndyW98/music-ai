# Obsidian Memory vault (long-term memory)

The user's Obsidian **Memory** vault is the default long-term memory for this workflow. Use it to recall what previous runs found about a recording and to record bugs so later runs avoid them. Hindsight (see [hindsight.md](hindsight.md)) is optional and secondary; if neither is reachable, continue the transcription without memory and say so.

## Reaching the vault

- Use the Obsidian MCP tools: `vault_list`, `vault_read`, `vault_get_document_map`, `vault_append`, `vault_patch`, `vault_write`. They talk to the Obsidian Local REST API plugin.
- The tools only work while Obsidian is running with the **Memory** vault open. If a call returns "Obsidian is not reachable", **ask the user to start Obsidian**, then retry once. The endpoint has been seen to become reachable after a retry a few turns later; do not loop on the call.
- `vault_read` returns a `version` token. Pass it as `ifMatch` on the next write. Obsidian re-indexes and bumps the version on its own, so an `ifMatch` mismatch is normal: re-read and re-apply the change.
- Write paths are vault-relative, e.g. `Lumière - Clair Obscur Expedition 33 (transcription).md`.

## At the start of a run (recall)

1. `vault_list` the vault root and look for a note for this recording (title or artist in the filename).
2. Read it. Pull out: the workflow-created project path and its **Project Info version**, audio provenance and conversion path, tempo/meter/key findings (and whether they were verified), the latest comparison and detector-check numbers with their limits, the section map, open questions, and any bugs already hit on this material.
3. Read `Transcription bugs and fixes.md` if it exists — it is the shared bug log for every recording, not just this one.
4. Verify recalled claims against the current files and CLI (`compare.py --help`, `docs/usage.md`, `read_project_info`). Memory is a lead, not proof. A previous score, reference edition, or score-derived transcription recalled from memory must **not** supply pitches or rhythms to an audio-only draft.

## After verified work (retain)

Append a dated section to the recording's note with: what changed, settings (grid, key, articulation, dynamics, fader), the render and report paths, the measured result with its limits, and what is still wrong. Then update the frontmatter fields `updated` and `last-pass` with `vault_patch`.

Keep numbers exact (F1, precision, recall, matched/unmatched counts, dBFS). Label hypotheses as hypotheses (e.g. "B minor is still a hypothesis"). Update or qualify stale findings instead of repeating them.

## When a bug appears (store it)

A bug is anything that cost a pass or produced a wrong result: a malformed MusicXML measure, a wrong `<backup>` duration, an alignment that latched a spurious offset, an instrument preset with a limited range, a stale cache, a wrong CLI assumption.

When the cause and fix are verified:

1. Append an entry to **`Transcription bugs and fixes.md`** in the vault (create it if missing) with this shape:
   - **Symptom** — what the report or render showed (numbers help, e.g. "render 242 s vs 222 s reference, F1 0.03").
   - **Cause** — the actual defect.
   - **Fix** — what was changed.
   - **Rule for next time** — the check that would have caught it before importing or exporting.
   - **Where** — the run folder / script that shows the fixed version.
2. Add a one-line pointer in the recording's own note if the bug was specific to that material.
3. Do not log a bug you have not verified; if the fix is unproven, say so in the entry.

## If the vault cannot be reached

Continue the transcription. State in the final report that the run's findings and any bugs were not saved to long-term memory, and where they are on disk so they can be copied later. Do not create a vault, install the plugin, or change Obsidian settings as part of a transcription run.
