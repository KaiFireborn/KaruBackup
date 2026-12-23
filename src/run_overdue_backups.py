import argparse
import fcntl
import html
import os
import signal
import sqlite3
import sys
import syslog
import time
import subprocess
from contextlib import ExitStack, contextmanager
from pathlib import Path

from backup_log import record_run, run_copy
from backup_notifications import notify, notify_missing_mount, notify_result
from backup_run_control import RunAborted, RunControl, job_revision
from backup_schedule import BUSY, PRIORITIES, job_schedule, parallel_limit, take_lock, worker_slot
from backup_shutdown import SHUTDOWN, watch_shutdown
from backup_status import copy_mode, elapsed, live_progress
# run overdue jobs from cron or a timer

base_dir = "generated"


class RegenerationWaiting(Exception):
    pass


class AdmissionError(Exception):
    pass


@contextmanager
def admit_copy():
    with ExitStack() as locks:
        try:
            request = locks.enter_context(open(".generation-request.lock", "a"))
            fcntl.flock(request, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RegenerationWaiting from None
        except OSError as error:
            raise AdmissionError(str(error)) from error
        yield


def report_admission_error(error):
    detail = f"Cannot check regeneration lock: {error}"
    print(detail, file=sys.stderr)
    syslog.openlog("karubackup")
    syslog.syslog(syslog.LOG_ERR, detail)
    notify("Backup scheduler stopped", html.escape(detail), "critical")


def read_mark_contents(filename):
    with open(filename, "r") as outfile:
        content = int(outfile.read().strip())
    return content


def run_job(folder, *, force=False, ready_fd=None):
    with worker_slot(folder) as admitted:
        if ready_fd is not None:
            os.close(ready_fd)
        if not admitted:
            print('\tBackup slot or resource busy.')
            return BUSY
        return copy_job(folder, force=force)


def copy_job(folder, *, force=False):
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
            with watch_shutdown() as check_shutdown, live_progress(folder) as update, control.publish():
                def tick():
                    check_shutdown()
                    control.tick()

                check_shutdown()
                try:
                    status, errors, files = run_copy([os.path.join(folder, "copy.sh")], progress=update,
                                                    env=env, output=control.output, tick=tick,
                                                    kind=copy_mode(Path(folder)), start_guard=admit_copy())
                finally:
                    control.flush()
        except RunAborted:
            # Leave scheduling markers alone: aborting a run does not disable the job.
            print("\tCurrent run aborted.", flush=True)
            control.output('Current run aborted; schedule unchanged.')
            control.flush()
            save_history(folder, 130, [], [], started, 'aborted')
            return 130
        except OSError as e:
            mark_attempt()
            save_history(folder, 1, [str(e)], [], started)
            raise
        if status == 75:
            control.output('Skipped: required drive is not mounted.')
            control.flush()
            for line in errors:
                print(line, file=sys.stderr)
            print("\tSkipping: Required drive is not mounted.")
            save_history(folder, 75, [], [], started, 'skipped')
            notify_missing_mount(Path(folder).parent, errors)
            return 75
        mark_attempt()
        if status:
            control.output(f'Failed (exit {status}) after {elapsed(int(time.monotonic() - started))}.')
            control.flush()
            save_history(folder, status, errors, files, started)
            for line in errors:
                print(line, file=sys.stderr)
            print(f"\tBackup failed (exit {status}); see monitor_log.sh", flush=True)
            notify_result(os.path.basename(folder), status, time.monotonic() - started, scheduled=True, errors=errors)
            return 1 if status in (BUSY, SHUTDOWN) else status if status > 0 else 128 - status
        try:
            subprocess.run([os.path.join(folder, "remember_current_timestamp.sh")], check=True)
        except (OSError, subprocess.CalledProcessError) as e:
            save_history(folder, 1, [str(e)], [], started)
            raise
        save_history(folder, 0, [], [], started)
        control.output(f'Succeeded in {elapsed(int(time.monotonic() - started))}.')
        control.flush()
        print("\tBackup succeeded.")
        notify_result(os.path.basename(folder), 0, time.monotonic() - started, scheduled=True)


def save_history(folder, status, errors, files, started, outcome=None):
    try:
        record_run(folder, status, errors, files, duration=time.monotonic() - started, outcome=outcome)
    except (OSError, sqlite3.Error) as e:
        print(f"could not save backup history: {e}", file=sys.stderr)


def run_serial():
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
        except RegenerationWaiting:
            print("job regeneration is waiting; skipping the remaining checks")
            return
        except AdmissionError as error:
            report_admission_error(error)
            return 1
        except Exception as e:
            print("\tFail.", e, flush=True)
            notify_result(job, None, 0, scheduled=True)


def run_overdue():
    limit = parallel_limit(base_dir)
    with open('.dispatcher.lock', 'a') as lock:
        if not take_lock(lock):
            return
        if limit == 1:
            return run_serial()
        candidates = sorted((folder for folder in Path(base_dir).iterdir()
                             if folder.is_dir() and not folder.is_symlink()
                             and (folder / 'copy.sh').is_file() and not (folder / 'MANUAL_ONLY.kf').exists()),
                            key=lambda folder: (PRIORITIES.index(job_schedule(folder)['priority']), folder.name))
        jobs = candidates.copy()
        workers = {}
        deferred = []
        retry_at = {}
        try:
            while jobs or workers:
                while jobs and len(workers) < limit:
                    job = jobs.pop(0)
                    read_fd, write_fd = os.pipe()
                    with os.fdopen(read_fd, 'rb') as ready:
                        try:
                            try:
                                with admit_copy():
                                    worker = subprocess.Popen([sys.executable, __file__, f'--due-job={job.name}',
                                                               f'--ready-fd={write_fd}'], pass_fds=(write_fd,))
                                    workers[worker] = job
                            except RegenerationWaiting:
                                # Let existing workers finish without admitting more jobs.
                                for worker in workers:
                                    worker.wait()
                                return
                            except AdmissionError as error:
                                report_admission_error(error)
                                for worker in workers:
                                    worker.wait()
                                return 1
                        finally:
                            os.close(write_fd)
                        # Let higher-priority workers claim their resources first.
                        ready.read(1)
                released = False
                for worker, job in list(workers.items()):
                    status = worker.poll()
                    if status is None:
                        continue
                    del workers[worker]
                    if status == SHUTDOWN:
                        return
                    if status == BUSY:
                        deferred.append(job)
                    else:
                        # Revisit jobs that become due or get plugged in during a long run.
                        if status in (0, 75):
                            retry_at[job] = time.monotonic() + 60
                        released = True
                if released and deferred:
                    jobs = sorted(jobs + deferred, key=candidates.index)
                    deferred.clear()
                if workers:
                    now = time.monotonic()
                    ready = [job for job, when in retry_at.items() if when <= now]
                    for job in ready:
                        del retry_at[job]
                    if ready:
                        jobs = sorted(jobs + ready + deferred, key=candidates.index)
                        deferred.clear()
                    time.sleep(.2)
        finally:
            for worker in workers:
                if worker.poll() is None:
                    worker.terminate()
            for worker in workers:
                worker.wait()


def stop_scheduler(_signum, _frame):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise SystemExit(0)


def run_requested_job(name, revision, parser):
    folder = Path(base_dir) / name
    if folder.parent != Path(base_dir) or folder.name != name or name in ('.', '..'):
        parser.error('unknown generated job')
    while True:
        with open('.generation.lock', 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                if folder.is_symlink() or not (folder / 'copy.sh').is_file():
                    parser.error('unknown generated job')
                if revision is None:
                    revision = job_revision(folder)
                elif job_revision(folder) != revision:
                    parser.error('job changed; select and confirm it again')
                try:
                    result = run_job(str(folder), force=True)
                except RegenerationWaiting:
                    pass
                else:
                    if result != BUSY:
                        return result or 0
        time.sleep(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description='Run overdue backups or one selected job.')
    parser.add_argument('--run-job', help='run the selected generated job now')
    parser.add_argument('--due-job', help=argparse.SUPPRESS)
    parser.add_argument('--ready-fd', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--job-revision', help=argparse.SUPPRESS)
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, stop_scheduler)
    if args.run_job is not None:
        try:
            sys.exit(run_requested_job(args.run_job, args.job_revision, parser))
        except AdmissionError as error:
            report_admission_error(error)
            sys.exit(1)
    with open(".generation.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            print("jobs are being generated; skipping this check")
            if args.due_job is not None:
                sys.exit(1)
        else:
            name = args.due_job
            if name is not None:
                folder = Path(base_dir) / name
                if (folder.parent != Path(base_dir) or folder.name != name or folder.is_symlink()
                        or not (folder / 'copy.sh').is_file() or name in ('.', '..')):
                    parser.error('unknown generated job')
                if args.job_revision is not None and job_revision(folder) != args.job_revision:
                    parser.error('job changed; select and confirm it again')
                try:
                    sys.exit(run_job(str(folder), ready_fd=args.ready_fd) or 0)
                except RegenerationWaiting:
                    sys.exit('Job regeneration is waiting; no copy was started.')
                except AdmissionError as error:
                    report_admission_error(error)
                    sys.exit(1)
            elif os.path.isdir(base_dir):
                sys.exit(run_overdue())
            else:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    print("jobs are being updated; skipping this check")
                else:
                    if not os.path.isdir(base_dir) and os.path.isdir(".generated-previous"):
                        os.rename(".generated-previous", base_dir)
                    if os.path.isdir(base_dir):
                        fcntl.flock(lock, fcntl.LOCK_SH)
                        sys.exit(run_overdue())
