# KaruBackup Status for KDE Plasma 6

Requires Plasma 6, the Plasma5Support `executable` data engine (package `plasma5support` on Arch), and `python3` on Plasma’s `PATH`.

## install

Run this from the KaruBackup checkout. No `sudo` is needed:

```sh
kpackagetool6 --type Plasma/Applet --install extras/kde/org.karubackup.status
```

Add **KaruBackup Status** from **Add Widgets** to the desktop or panel. Right-click the widget, open **Configure KaruBackup Status**, and enter the absolute path to your trusted KaruBackup checkout (not its `generated` directory). On a panel, click the widget icon to open the job list.

The widget refreshes every five seconds using `src/backup_status.py --json --jobs-dir <checkout>/generated`. It does not start backups or change jobs.

Run `./extras/kde/update_widget.sh` from the checkout to upgrade the installed widget and restart Plasma Shell on systems that manage it with systemd. The desktop and panel briefly disappear; your apps and backups keep running.

To uninstall it:

```sh
kpackagetool6 --type Plasma/Applet --remove org.karubackup.status
```
