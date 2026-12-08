# KaruBackup for Waybar

Add `custom/karubackup` to your Waybar `modules-right` (or another module list), and add the following module configuration. Substitute the full script path, quoting it as one `/bin/sh` argument and then JSON-escaping the command as a string (for example, use Python's `shlex.quote` followed by `json.dumps` if the path contains a single quote). Python 3 and Linux inotify are required. Click uses `notify-send`; omit `on-click` if you only want the tooltip.

```jsonc
"custom/karubackup": {
    "exec": "exec python3 '/absolute/path/to/KaruBackup/extras/waybar/karubackup.py'",
    "return-type": "json",
    "format": "{text}",
    "on-click": "python3 '/absolute/path/to/KaruBackup/extras/waybar/karubackup.py' --popup",
    "exec-on-event": false,
    "restart-interval": 10
}
```

Do not add an `interval`: Waybar reads a persistent JSON stream. The helper sleeps on local filesystem events or until the next job becomes due. While a job runs, it additionally checks for stale status if no events arrive. It queries no remote. The popup takes one fresh snapshot when clicked; it does not run a background refresh loop or start a backup.

`↓` means idle, `↓ …` means active but no percentage yet, and `━━─── 42%` shows the current job's progress. `+N` indicates additional active jobs; hover for job names, progress and available ETAs. Click for a brief desktop notification, not a separate window. This uses the scheduler's progress data, so running `copy.sh` directly does not appear as live progress. Use `bash monitor_log.sh` to inspect actual backup results. A due job can still be waiting for a mount or the next scheduler check.

Optional CSS (adapt to your theme):

```css
#custom-karubackup { padding: 0 4px; }
#custom-karubackup.running { color: #5eead4; }
```

Reload Waybar after changing its config. No KaruBackup regeneration, scheduler edits, or extra service is needed for this widget.
