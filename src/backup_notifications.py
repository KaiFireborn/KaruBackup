import fcntl
import html
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from backup_log import stop_copy
from backup_schedule import worker_slot
from backup_shutdown import SHUTDOWN, ShutdownRequested, watch_shutdown


def notify_result(job, status, elapsed, *, scheduled=False, errors=()):
    if status == 0:
        title, urgency = "Backup succeeded", "normal"
        minutes, seconds = divmod(int(elapsed), 60)
        detail = f"{minutes}m {seconds:02d}s" if minutes else f"{seconds}s"
    else:
        title, urgency = "Backup failed", "normal"
        detail = f"Exit {status}" if status is not None else "Job could not complete"
        messages = '\n'.join(errors).lower()
        for text, reason in (
            ('could not check destination mount', 'Could not check destination mount'),
            ('could not check source mount', 'Could not check source mount'),
            ('no space left', 'Destination or local disk out of space'),
            ('permission denied', 'Permission denied'),
            ('host key', 'SSH host key check failed'),
            ('ssh_fx_bad_message', 'SFTP server rejected an operation (Bad message)'),
            ('connection refused', 'Connection refused'),
            ('timed out', 'Connection timed out'),
        ):
            if text in messages:
                detail = reason
                break
        if scheduled:
            detail += ". See monitor_log.sh."
        else:
            detail += ". See terminal output."

    label = job.replace("_", " ")
    body = html.escape(f"{label} · {detail}", quote=False)
    notify(title, body, urgency)


def notify(title, body, urgency):
    env = os.environ.copy()
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus")
    try:
        subprocess.run(
            ["notify-send", "-a", "KaruBackup", "-u", urgency, "--", title, body],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=False, timeout=5,
        )
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        pass


def run_manual(job, script, args):
    folder = Path(script).resolve().parent
    with (folder.parent.parent / '.generation.lock').open('a') as generation:
        try:
            fcntl.flock(generation, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Jobs are being generated; try again later.', file=sys.stderr)
            return 1
        with (folder / 'copy.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print('This backup is already running.', file=sys.stderr)
                return 1
            with worker_slot(folder) as admitted:
                if not admitted:
                    print('Backup slot or resource busy; try again later.', file=sys.stderr)
                    return 1
                return run_manual_copy(job, script, args)


def run_manual_copy(job, script, args):
    started = time.monotonic()
    env = dict(os.environ, KARUBACKUP_SUPERVISED="1")
    try:
        with watch_shutdown() as check_shutdown, subprocess.Popen(
            ["bash", script, *args], env=env, process_group=0,
        ) as copy:
            def forward(signum, _frame):
                raise ShutdownRequested(128 + signum)

            handlers = {}
            try:
                for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
                    handlers[signum] = signal.signal(signum, forward)
                while True:
                    check_shutdown()
                    try:
                        status = copy.wait(timeout=0.2)
                        break
                    except subprocess.TimeoutExpired:
                        pass
            except BaseException:
                stop_copy(copy)
                raise
            finally:
                for signum, handler in handlers.items():
                    signal.signal(signum, handler)
    except ShutdownRequested as event:
        return 143 if event.code == SHUTDOWN else event.code

    if status < 0:
        status = 128 - status
    if status != 75:
        notify_result(job, status, time.monotonic() - started)
    return status


if __name__ == "__main__":
    job, script, *args = sys.argv[1:]
    sys.exit(run_manual(job, script, args))
