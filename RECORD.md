# KaruBackup change record

## Scheduled job fixes

- Started from `origin/alternative_schema` on `feat/restic-backups`. Existing branch tips were not changed.
- `copy.sh` now stops when a hook or the transfer fails. Desktop notification failures no longer affect the result. The scheduler only writes the timestamp after `copy.sh` completes successfully; a missing script does not count as a run.
- Precommands run before mount checks, so a job can mount a drive first. Copying still stops when a required mount is missing. No new mount commands are configured.
- Fixed the rsync command's missing quote and shell quoting for paths, and resolved generated helper files relative to their scripts. Existing sync options and the config shape are unchanged.
- Kept inferred excludes for relative local paths and left the original custom path substitutions in place for compatibility.
- Regression tests use synthetic paths and local files. No real backups, mounts, or cron jobs were run. `jobs.jsonc` was not changed.
