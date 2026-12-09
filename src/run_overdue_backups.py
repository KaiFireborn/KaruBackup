import argparse
import fcntl
import os
import signal
import sqlite3
import sys
import time
import subprocess
from pathlib import Path

from backup_log import record_run, run_copy
from backup_notifications import notify_result
from backup_run_control import RunAborted, RunControl, job_revision
from backup_status import copy_mode, elapsed, live_progress
# run overdue jobs from cron or a timer

base_dir = "generated"


def read_mark_contents(filename):
    with open(filename, "r") as outfile:
        content = int(outfile.read().strip())
    return content


def run_job(folder, *, force=False):
    with open(os.path.join(folder, "copy.lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("\tAlready running.")
            return 1

        success_file = os.path.join(folder, "last_executed_on.kf")
        attempt_file = os.path.join(folder, "last_attempt.kf")
        last_success = read_mark_contents(success_file)
        last_attempt = read_mark_contents(attempt_file) if os.path.exists(attempt_file) else 0
        interval = read_mark_contents(os.path.join(folder, "exec_every_n_sec.kf"))
        if not force and max(last_success, last_attempt) + interval >= time.time():
            print("\tNot overdue.")
            return

        def mark_attempt():
            with open(attempt_file, "w") as marker:
                marker.write(str(int(time.time())))

        print("\tRun requested." if force else "\tOverdue!")
        started = time.monotonic()
        env = dict(os.environ, KARUBACKUP_SUPERVISED="1")
        control = RunControl(folder)
        try:
            with live_progress(folder) as update, control.publish():
                try:
                    status, errors, files = run_copy([os.path.join(folder, "copy.sh")], progress=update,
                                                    env=env, output=control.output, tick=control.tick,
                                                    kind=copy_mode(Path(folder)))
                finally:
                    control.flush()
        except RunAborted:
            # Leave scheduling markers alone: aborting a run does not disable the job.
            print("\tCurrent run aborted.", flush=True)
            control.output('Current run aborted; schedule unchanged.')
            control.flush()
            return 130
        except OSError as e:
            mark_attempt()
            save_history(folder, 1, [str(e)], [])
            raise
        if status == 75:
            control.output('Skipped: required drive is not mounted.')
            control.flush()
            for line in errors:
                print(line, file=sys.stderr)
            print("\tSkipping: Required drive is not mounted.")
            return 75
        mark_attempt()
        if status:
            control.output(f'Failed (exit {status}) after {elapsed(int(time.monotonic() - started))}.')
            control.flush()
            save_history(folder, status, errors, files)
            for line in errors:
                print(line, file=sys.stderr)
            print(f"\tBackup failed (exit {status}); see monitor_log.sh", flush=True)
            notify_result(os.path.basename(folder), status, time.monotonic() - started, scheduled=True)
            return status if status > 0 else 128 - status
        try:
            subprocess.run([os.path.join(folder, "remember_current_timestamp.sh")], check=True)
        except (OSError, subprocess.CalledProcessError) as e:
            save_history(folder, 1, [str(e)], [])
            raise
        save_history(folder, 0, [], [])
        control.output(f'Succeeded in {elapsed(int(time.monotonic() - started))}.')
        control.flush()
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
    parser = argparse.ArgumentParser(description='Run overdue backups or one selected job.')
    parser.add_argument('--run-job', help='run the selected generated job now')
    parser.add_argument('--job-revision', help=argparse.SUPPRESS)
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, stop_scheduler)
    with open(".generation.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            print("jobs are being generated; skipping this check")
            if args.run_job is not None:
                sys.exit(1)
        else:
            if args.run_job is not None:
                folder = Path(base_dir) / args.run_job
                if (folder.parent != Path(base_dir) or folder.name != args.run_job or folder.is_symlink()
                        or not (folder / 'copy.sh').is_file() or args.run_job in ('.', '..')):
                    parser.error('unknown generated job')
                if args.job_revision is not None and job_revision(folder) != args.job_revision:
                    parser.error('job changed; select and confirm it again')
                sys.exit(run_job(str(folder), force=True) or 0)
            elif os.path.isdir(base_dir):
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
