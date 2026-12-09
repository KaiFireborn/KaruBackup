# KaruBackup for Waybar

Add `custom/karubackup` to your Waybar `modules-right` (or another module list), and add the following module configuration. Quote each script path for `/bin/sh`, then JSON-escape the command (for example, use Python's `shlex.quote` followed by `json.dumps`). Python 3 and Linux inotify are required. The example uses Kitty for the click action; use your terminal emulator's equivalent command or omit `on-click` for a tooltip-only widget.

```jsonc
"custom/karubackup": {
    "exec": "exec python3 '/absolute/path/to/KaruBackup/extras/waybar/karubackup.py'",
    "return-type": "json",
    "format": "{text}",
    "on-click": "kitty --title KaruBackup '/absolute/path/to/KaruBackup/watch_backup_status.sh'",
    "exec-on-event": false,
    "restart-interval": 10
}
```

Do not add an `interval`: Waybar reads a persistent JSON stream. The helper sleeps on local filesystem events or until the next job becomes due. While a job runs, it additionally checks for stale status if no events arrive. It queries no remote. The terminal watch refreshes only while it is open and does not start a backup.

When idle, `✓` means the scheduled jobs are waiting for their next run, `◷ 2` means two jobs are due, `!` means a job is unavailable or waiting to retry, and `—` means no scheduled jobs. A due job can still be waiting for a mount or the next scheduler check.

`⟳` means a backup is running without a percentage, and `━━─── 42%` shows the current job's progress when known. `+N` indicates additional active jobs; hover for job names, progress and available ETAs. Click to open the live terminal view and press `q` to close it. This uses the scheduler's progress data, so running `copy.sh` directly does not appear as live progress. Use `bash monitor_log.sh` to inspect actual backup results.

Optional CSS (adapt to your theme):

```css
#custom-karubackup { padding: 0 4px; }
#custom-karubackup.running { color: #5eead4; }
```

Reload Waybar after changing its config. No KaruBackup regeneration, scheduler edits, or extra service is needed for this widget.
