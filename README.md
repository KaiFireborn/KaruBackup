# KaruBackup
Python scripts to automatically generate scheduled backup .sh jobs from a jsonc settings file (out-of-the-box currently only for linux)

## Requirements
Requires `python3` (with `pip`) and `cronie` (or alternatives for crontab -e) installed. You can enable cronie via `sudo systemctl enable --now cronie`

## Instructions
Edit `jobs.jsonc` and run `./start_generate.sh`. With no arguments, it runs `./initial_setup.sh` if needed, then generates the job scripts in `generated/`. Passing an option skips initial setup; set up a new checkout first.

## Documentation
### Explanations:
- `jobs.jsonc` - main config. See `schema.json`.
- `src/generate_jobs_from_json.py` - generates jobs
generated - the folder with generated job scripts and timestamp files. Do not alter since it's being overwritten anyway, but feel free to check the scripts. Perhaps something can be done better...
- `run_overdue_backups.py` - checks every job in `generated`, and runs it if it's overdue according to the jobs config. 
- `initial_setup.sh` - RUN THIS FILE FIRST (only needed once). Sets up a cron job that triggers the above script every 10 minutes (you can alter the interval, but it should't be shorter than your job intervals - otherwise the jobs won't be on time)
- `./start_generate.sh` - runs `src/generate_jobs_from_json.py` and `./initial_setup.sh` if not run before.

### Desktop notifications

With `notify-send` and an active desktop session, success and failure notices use normal urgency and follow the desktop's usual timeout. Success shows elapsed time; a scheduled failure shows a short reason when recognized and points to `./monitor_log.sh`. Direct script failures point to terminal output. An absent required drive is a skip, not a failure. Its notice requests a 2.5-second timeout and is transient, so supporting desktops don't keep it in history. Scheduled runs and Run now show at most one skip notice per missing mount every six hours, without delaying the next retry.

### Regenerating while backups are running

`./start_generate.sh` checks the new scripts before replacing the old ones. Schedule-only changes keep the last-run timestamps. If the job files are busy, choose `w` to wait, `a` to abort this checkout's scheduled runs, or Enter to cancel. `--wait` and `--abort-running` skip the prompt. The standalone `python3 src/stop_backups.py` uses the same helper without regenerating. Aborting requires Linux pidfds and `lslocks` and leaves manual copies and future schedules alone.

Regenerate existing job scripts while backups are idle to pick up this change. Changing generated scripts can reset their last-run markers, so jobs may be due on the next scheduler check.

### Interactive watch

Open `./watch_backup_status.sh` or click the Waybar widget. Use up/down to select a job, right to see details and the latest output, left to go back, and `q` to quit. Press `r` to run the selected idle job or `a` to abort its current run, then Enter to confirm. Aborting leaves future schedules unchanged; quitting the viewer does not abort anything.

The main view uses the same colored groups, columns, and progress bars as the one-shot status report. The `Last OK` column shows today or yesterday with the time, or a date for older runs. If regeneration resets a job's schedule marker, the watch can still show the latest success retained in the local history for that job and destination. The detail view keeps only the last 20 output lines per job, clipped to 400 characters each and refreshed at most once a second during transfers. Rclone reports active transfers, rsync prints names as it starts files, and restic shows the current files it reports. Regenerate while backups are idle to get the updated rclone and rsync output flags; reopening the viewer alone cannot change the output of a running backup. Run and abort controls are limited to this checkout’s generated jobs; direct `copy.sh` runs and older scheduler processes cannot be aborted from the viewer.

### Long backups and interrupted transfers

- For a local-source rclone mirror on a backend with a filename limit, opt in with `style.max_component_bytes` (for example, 143 for the tested standard/base32 crypt setup). A preflight lists the source using the job's filters and excludes over-limit files and directory trees from both sync and verification. Existing remote copies of these excluded entries are preserved. `generated/<job>/skipped-long-names.log` lists the omissions from the latest preflight. The mirror covers only the included paths; keep a snapshot job for full coverage. The extra listing has a cost, so this is off by default.

- `python3 src/backup_advisor.py` shows recent measured outcomes, last successful duration, and median. Its priority tips are advisory only; it never edits configuration. Older runs do not have measured durations.
- To opt into parallel scheduling, set `"scheduler": {"max_parallel": 2}` in `jobs.jsonc`. Each job can have `"schedule": {"priority": "short", "resources": ["usb", "judgment"]}`. Give competing jobs the same resource name, including aliases for a shared backend. Untagged jobs and jobs with custom commands or hooks run alone. One slot is reserved for `short` jobs, and only one `bulk` job runs at a time. Overlapping writes and write/read paths are blocked for recognizable endpoints; use shared tags for aliases the scheduler cannot identify. Regenerate after editing. Existing configs default to one slot.

- Run `python3 src/stop_backups.py` to abort in-progress scheduled runs for this checkout, then run `./start_generate.sh` once they exit. The command uses Linux pidfds and `lslocks`; it leaves manual copies, lock files, and future schedules unchanged. An aborted job may run again at the next cron tick.
- Rsync skips unchanged completed files; remote rsync also uses deltas against existing files. The default does not retain partial files, and local rsync keeps its normal whole-file behavior.
- Restic starts the backup directly and only tries to initialize after restic reports a missing repository (exit 10, supported by restic 0.17.0 and later). Normal snapshots already reuse stored data; an interrupted run is not a completed snapshot. Rerun against the same repository to reuse data restic successfully saved and indexed.
- Rclone normally skips unchanged files on subsequent syncs. An interrupted file may have to start over. Leave default concurrency in place unless measurements on the actual backend justify changing it. For example, a job precommand can `export RCLONE_TRANSFERS=6` to test more parallel files; that can raise memory use and server load. Compare the same workload before and after. For big files on high-latency SFTP, only consider `RCLONE_SFTP_MULTITHREAD_UPLOAD=true` if the server supports concurrent writes at arbitrary offsets.
- These defaults do not make a first full backup fast. Closing a status viewer does not stop cron, but suspend pauses transfers and shutdown interrupts them. Give the first snapshot a longer connected session when possible. Keep checks and full restores separate from normal scheduled transfers.

### Desktop widgets

- [KDE Plasma widget](extras/kde/README.md)
- [Waybar module](extras/waybar/README.md): compact live progress, hover details, and an optional click popup.
