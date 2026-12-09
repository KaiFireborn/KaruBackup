# KaruBackup Status for KDE Plasma 6

Requires Plasma 6, the Plasma5Support `executable` data engine (package `plasma5support` on Arch), and `python3` on Plasma’s `PATH`. Opening the terminal watch also requires Konsole.

## install

Run this from the KaruBackup checkout. No `sudo` is needed:

```sh
kpackagetool6 --type Plasma/Applet --install extras/kde/org.karubackup.status
```

Add **KaruBackup Status** from **Add Widgets** to the desktop or panel. Right-click the widget, open **Configure KaruBackup Status**, and enter the absolute path to your trusted KaruBackup checkout (not its `generated` directory). Click the panel widget to open `watch_backup_status.sh` in Konsole. Press `q` to quit without pressing Enter. To open the native job list instead, right-click and choose **Show Backup Jobs**. On the desktop widget, the list stays visible and its terminal button opens the watch.

The panel shows a sync icon while a backup is running, a warning when a job is unavailable or waiting to retry, a clock when jobs are due, a check when scheduled jobs are waiting, and a minus when no jobs are scheduled. A due job can still be waiting for a mount or the next scheduler check. Horizontal panels also show the due count or, during a run, the first available percentage and `+N` for additional running jobs. Hover for counts by state and a preview of job details, including any available ETA. Hover over a job in the native list for its full destination and details.

The widget refreshes every five seconds using `src/backup_status.py --json --jobs-dir <checkout>/generated`. It does not start backups or change jobs.

Run `./extras/kde/update_widget.sh` from the checkout to upgrade the installed widget and restart Plasma Shell on systems that manage it with systemd. The desktop and panel briefly disappear; your apps and backups keep running.

To uninstall it:

```sh
kpackagetool6 --type Plasma/Applet --remove org.karubackup.status
```

To run the status-display tests from the checkout, use Qt 6's `qmltestrunner` (on Arch, `/usr/lib/qt6/bin/qmltestrunner`):

```sh
QT_QPA_PLATFORM=offscreen /usr/lib/qt6/bin/qmltestrunner -input tests/qml
```
