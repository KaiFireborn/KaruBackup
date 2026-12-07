# KaruBackup
Python scripts to automatically generate scheduled backup .sh jobs from a jsonc settings file (out-of-the-box currently only for linux)

## Requirements
Requires `python3` (with `pip`) and `cronie` (or alternatives for crontab -e) installed. You can enable cronie via `sudo systemctl enable --now cronie`

## Instructions
Ajust `jobs.jsonc` (according to the schema specified) and (re-)run `./start_generate.sh`. This will execute `./initial_setup.sh` if needed (to potentially install dependencies and ajust crontab to periodically execute `./run_overdue_backups.py`) and then `./generate_jobs_from_json.py`, which creates all scripts necessary for your jobs in `./generated/`. 

## Documentation
### Explanations:
- `jobs.jsonc` - main config. See jobs_syntax.txt for help.
- `generate_jobs_from_json.py` - generates jobs 
generated - the folder with generated job scripts and timestamp files. Do not alter since it's being overwritten anyway, but feel free to check the scripts. Perhaps something can be done better...
- `run_overdue_backups.py` - checks every job in `generated`, and runs it if it's overdue according to the jobs config. 
- `initial_setup.sh` - RUN THIS FILE FIRST (only needed once). Sets up a cron job that triggers the above script every 10 minutes (you can alter the interval, but it should't be shorter than your job intervals - otherwise the jobs won't be on time)
- `./start_generate.sh` - runs `./generate_jobs_from_json.py` and `./initial_setup.sh` if not run before.

## restic

Install `restic` and add a separate job with `"style": {"mode": "restic_basic", "password_file": "/path/to/password-file"}`. Keep the password in that file, not in `jobs.jsonc`. Give the file mode `600` and keep it outside the source. Keep a separate copy of the password: without it you can't restore.

Use an absolute source path, including for mounted drives. For data on another machine, mount it first or run the job on that machine. The repository path is `remote.mountpoint + remote.path_from_mountpoint + category + "/" + job_name + "/"`, just like copy destinations. Use a separate directory from any mirror, and keep it outside the source. For remote repositories use a prefix such as `sftp:backup-host:/` or `rclone:backup-remote:/` and set `remote.check_if_mounted` to `false`. Set up SSH or rclone so it works without prompting.

Initialize once with `restic -r REPO -p PASSWORD_FILE init`. For removable drives, check the mount first. Generate the scripts and run `generated/JOB/copy.sh` to take a snapshot. KaruBackup doesn't initialize repositories or delete snapshots on its own. Restic uses its own exclude pattern rules.

List versions with `restic -r REPO -p PASSWORD_FILE snapshots` and restore a chosen version with `restic -r REPO -p PASSWORD_FILE restore SNAPSHOT_ID --target EMPTY_FOLDER`.

## checking backups

Run `generated/JOB/verify.sh` after any required drives are mounted. It doesn't run job hooks or update the backup. For rsync and rclone it uses the copy's excludes and reports missing, extra or changed files. Rclone reads both sides, so checking a remote can use as much bandwidth as downloading the backup.

For restic it checks the repository, not the current source. It doesn't lock the repository, so run it when no backup or maintenance is running. Add `--read-data` to read and verify all stored data. Exit codes: `0` passed, `1` mirror differs, `2` the check failed or is unavailable. Custom jobs have no built-in check.
