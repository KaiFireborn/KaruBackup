import html
import os
import signal
import subprocess
import sys
import time


def notify_result(job, status, elapsed, *, scheduled=False):
    if status == 0:
        title, urgency = "Backup succeeded", "normal"
        minutes, seconds = divmod(int(elapsed), 60)
        detail = f"{minutes}m {seconds:02d}s" if minutes else f"{seconds}s"
    else:
        title, urgency = "Backup failed", "critical"
        detail = f"Exit {status}" if status is not None else "Job could not complete"
        if scheduled:
            detail += ". See monitor_log.sh."
        else:
            detail += ". See terminal output."

    label = job.replace("_", " ")
    body = html.escape(f"{label} · {detail}", quote=False)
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
    started = time.monotonic()
    env = dict(os.environ, KARUBACKUP_SUPERVISED="1")
    with subprocess.Popen(["bash", script, *args], env=env) as copy:
        def forward(signum, _frame):
            copy.send_signal(signum)

        for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, forward)
        status = copy.wait()

    if status < 0:
        status = 128 - status
    if status != 75:
        notify_result(job, status, time.monotonic() - started)
    return status


if __name__ == "__main__":
    job, script, *args = sys.argv[1:]
    sys.exit(run_manual(job, script, args))
