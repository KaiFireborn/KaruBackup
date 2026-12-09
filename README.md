# KaruBackup
Python scripts to automatically generate scheduled backup .sh jobs from a jsonc settings file (out-of-the-box currently only for linux)

## Requirements
Requires `python3` (with `pip`) and `cronie` (or alternatives for crontab -e) installed. You can enable cronie via `sudo systemctl enable --now cronie`

## Instructions
Edit `jobs.jsonc` and run `./start_generate.sh`. With no arguments, it runs `./initial_setup.sh` if needed, then generates the job scripts in `generated/`. Passing an option skips initial setup; set up a new checkout first.

## Documentation

`precommand` and `postcommand` can be left out. Use `mountpoint` for the base path and omit `path_from_mountpoint` when there's no subfolder. You don't need trailing slashes on folder names. For a remote prefix ending in `:`, keep the leading slash in the subfolder if you mean an absolute path (`host:/data` rather than `host:data`). A source with just `remote:` still uses `remote:/` as before.

### Explanations:
- `jobs.jsonc` - main config. See `schema.json`.
- `src/` - generator, scheduler, reporting code and verification template.
generated - the folder with generated job scripts and timestamp files. Do not alter since it's being overwritten anyway, but feel free to check the scripts. Perhaps something can be done better...
- `run_overdue_backups.py` - launcher for existing cron entries.
- `initial_setup.sh` - RUN THIS FILE FIRST (only needed once). Sets up a cron job that triggers the above script every 10 minutes (you can alter the interval, but it should't be shorter than your job intervals - otherwise the jobs won't be on time)
- `./start_generate.sh` - generates jobs and runs `./initial_setup.sh` if needed.

The scheduler skips a job that's already running. A failed copy is logged and sends a desktop notification if available, then waits one job interval. A missing mount leaves the job due so it can catch up on the next check. Exit code `75` is reserved for missing mounts. Regenerate existing scripts to pick up this behavior. Don't run `copy.sh` by hand while the same job is running from cron.

Regeneration checks the new scripts before replacing the old ones. Schedule-only changes keep the last-run timestamps. If the job files are busy, `./start_generate.sh` offers `w` to wait for running backups or `a` to abort scheduled runs in this checkout before regenerating. Enter cancels, and Ctrl+C cancels a wait. Use `--wait` or `--abort-running` to skip the prompt. The abort uses the same helper as `python3 src/stop_backups.py`, which stops scheduled runs without regenerating. It requires Linux pidfds and `lslocks`. Neither command changes cron or stops manual copies; don't regenerate while a manual copy is running.

## backup history

Run `./watch_backup_status.sh` for one row per job, grouped by state. Due jobs are ordered oldest first; scheduled jobs and retries are ordered by next run. The clock refreshes every two seconds; progress updates only when the copy tool reports it. Old progress samples show their age instead of an ETA. Regenerate the scripts when backups are idle to enable rclone and restic progress. For a single view with full destination paths, run `python3 src/backup_status.py --full | less`. Due jobs are eligible, not a promise that their drives are connected.

The status view labels each job as restic, naive (rsync or rclone), or custom. Use `python3 src/backup_status.py --json` for a read-only status snapshot.

The scheduler doesn't request a shutdown inhibitor. If it receives a stop signal during a copy, it stops the copy and leaves the job due for a later run. Don't wait on a backup before shutting down.

Run `bash monitor_log.sh` for a summary of scheduled runs, failures by destination, and file errors reported more than once. Not every backup tool error names a file. The history stays local in `irrelevant/`, keeps up to 2,000 runs from the last 30 days, and drops old entries when a run is recorded or the report is opened. It saves a short error excerpt, not transfer progress.

New cron entries no longer write `cron_output.log`. If you already have a cron entry, use `crontab -e` to replace its `>> .../cron_output.log 2>&1` with `>/dev/null 2>&1`. Old logs are not deleted by this change. Regenerate the scripts so the report knows the job destinations.

## restic

Install `restic` and add a separate job with `"style": {"mode": "restic_basic", "password_file": "/path/to/password-file"}`. Keep the password in that file, not in `jobs.jsonc`. Give the file mode `600` and keep it outside the source. Keep a separate copy of the password: without it you can't restore.

For separately protected storage, you can replace `password_file` with `"insecure_no_password": true`. Use `--insecure-no-password` instead of `-p PASSWORD_FILE` in every manual restic command below. This gives no password protection to anyone who can read the repository.

Use an absolute source path, including for mounted drives. For data on another machine, mount it first or run the job on that machine. The repository is under the destination base and optional subfolder, with `category/job_name` appended. Use a separate directory from any mirror, and keep it outside the source. For remote repositories use a prefix such as `sftp:backup-host:/` or `rclone:backup-remote:/` and set `remote.check_if_mounted` to `false`. Set up SSH or rclone so it works without prompting.

Generate the scripts and run `generated/JOB/copy.sh` or let cron run it. The first backup initializes a missing repository after mount checks. An existing repository is reused; a failed login doesn't trigger initialization. For removable destinations, set `remote.check_if_mounted` to `true`. KaruBackup doesn't delete snapshots on its own. Restic uses its own exclude pattern rules.

List versions with `restic -r REPO -p PASSWORD_FILE snapshots` and restore a chosen version with `restic -r REPO -p PASSWORD_FILE restore SNAPSHOT_ID --target EMPTY_FOLDER`.

## checking backups

Run `generated/JOB/verify.sh` after any required drives are mounted. It doesn't run job hooks or update the backup. For rsync and rclone it uses the copy's excludes and reports missing, extra or changed files. Rclone reads both sides, so checking a remote can use as much bandwidth as downloading the backup.

For restic it checks the repository, not the current source. It doesn't lock the repository, so run it when no backup or maintenance is running. Add `--read-data` to read and verify all stored data. Exit codes: `0` passed, `1` mirror differs, `2` the check failed or is unavailable. Custom jobs have no built-in check.
