import fcntl
import os
import signal
import sqlite3
import sys
import time
import subprocess

from backup_log import record_run, run_copy
from backup_notifications import notify_result
from backup_status import live_progress
# run overdue jobs from cron or a timer

base_dir = "generated"


def read_mark_contents(filename):
    with open(filename, "r") as outfile:
        content = int(outfile.read().strip())
    return content


def run_job(folder):
    with open(os.path.join(folder, "copy.lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("\tAlready running.")
            return

        success_file = os.path.join(folder, "last_executed_on.kf")
        attempt_file = os.path.join(folder, "last_attempt.kf")
        last_success = read_mark_contents(success_file)
        last_attempt = read_mark_contents(attempt_file) if os.path.exists(attempt_file) else 0
        interval = read_mark_contents(os.path.join(folder, "exec_every_n_sec.kf"))
        if max(last_success, last_attempt) + interval >= time.time():
            print("\tNot overdue.")
            return

        def mark_attempt():
            with open(attempt_file, "w") as marker:
                marker.write(str(int(time.time())))

        print("\tOverdue!")
        started = time.monotonic()
        env = dict(os.environ, KARUBACKUP_SUPERVISED="1")
        try:
            with live_progress(folder) as update:
                status, errors, files = run_copy([os.path.join(folder, "copy.sh")], progress=update, env=env)
        except OSError as e:
            mark_attempt()
            save_history(folder, 1, [str(e)], [])
            raise
        if status == 75:
            for line in errors:
                print(line, file=sys.stderr)
            print("\tSkipping: Required drive is not mounted.")
            return
        mark_attempt()
        if status:
            save_history(folder, status, errors, files)
            for line in errors:
                print(line, file=sys.stderr)
            print(f"\tBackup failed (exit {status}); see monitor_log.sh", flush=True)
            notify_result(os.path.basename(folder), status, time.monotonic() - started, scheduled=True)
            return
        try:
            subprocess.run([os.path.join(folder, "remember_current_timestamp.sh")], check=True)
        except (OSError, subprocess.CalledProcessError) as e:
            save_history(folder, 1, [str(e)], [])
            raise
        save_history(folder, 0, [], [])
        print("\tBackup succeeded.")
        notify_result(os.path.basename(folder), 0, time.monotonic() - started, scheduled=True)


def save_history(folder, status, errors, files):
    try:
        record_run(folder, status, errors, files)
    except (OSError, sqlite3.Error) as e:
        print(f"could not save backup history: {e}", file=sys.stderr)


def run_overdue():
    for job in os.listdir(base_dir):
        print("Checking", job)
        subfolder_path = os.path.join(base_dir, job)
        if not os.path.isdir(subfolder_path):
            continue

        if os.path.exists(os.path.join(subfolder_path, "MANUAL_ONLY.kf")):
            print("\tSkipping: Manual only.")
            continue

        try:
            run_job(subfolder_path)
        except Exception as e:
            print("\tFail.", e, flush=True)
            notify_result(job, None, 0, scheduled=True)


def stop_scheduler(_signum, _frame):
    raise SystemExit(0)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, stop_scheduler)
    with open(".generation.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            print("jobs are being generated; skipping this check")
        else:
            if os.path.isdir(base_dir):
                run_overdue()
            else:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    print("jobs are being updated; skipping this check")
                else:
                    if not os.path.isdir(base_dir) and os.path.isdir(".generated-previous"):
                        os.rename(".generated-previous", base_dir)
                    run_overdue()
