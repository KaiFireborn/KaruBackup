import json
import os
import re
import select
import signal
import sqlite3
import subprocess
import time
from collections import Counter, defaultdict, deque
from contextlib import closing, nullcontext
from pathlib import Path

HISTORY = Path("irrelevant/backup_history.sqlite3")
KEEP_DAYS = 30
KEEP_RUNS = 2000
ERROR_LINES = 12
FILE_LIMIT = 20

FILE_ERRORS = (
    re.compile(r'^rsync: .*?(?:failed to open|failed to read|read errors mapping|link_stat) "([^"]+)"', re.IGNORECASE),
    re.compile(r'^rsync: file has vanished: "([^"]+)"'),
    re.compile(r'^error: (?:open|lstat|stat|read) (.+?): ', re.IGNORECASE),
    re.compile(r'\bERROR\s*:\s+(.+?): (?:Failed to (?:copy|open|read|transfer|update|check)|[Cc]ouldn\'t (?:open|read))\b'),
)


def parse_progress(line):
    match = re.search(r"\b(\d{1,3})%.*?(?:ETA\s+([\w:-]+)|(\d+:\d+:\d+)\s*$)", line)
    if match and int(match[1]) <= 100:
        return int(match[1]), match[2] or match[3]
    if line.startswith('{"message_type":"status"'):
        try:
            info = json.loads(line)
            return min(100, int(info.get("percent_done", 0) * 100)), info.get("seconds_remaining")
        except (ValueError, TypeError):
            pass
    return None


def stop_copy(copy):
    try:
        os.killpg(copy.pid, signal.SIGTERM)
        copy.wait(timeout=2)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        pass
    try:
        os.killpg(copy.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_copy(command, progress=None, *, env=None, output=None, tick=None, kind=None, start_guard=None):
    errors = deque(maxlen=ERROR_LINES)
    files = set()

    def keep(raw, is_error):
        line = raw.decode(errors="replace").strip()
        if not line:
            return
        if output is not None:
            output(line)
        rclone = kind in ('rclone_basic', 'rclone_remote')
        if rclone and (line.startswith(('* ', 'Checks:', 'Elapsed time:', 'Errors:', 'Deleted:',
                                       'Renamed:', 'Listed:')) or line in ('Transferring:', 'Checking:')):
            return
        update = parse_progress(line)
        if update is not None:
            if progress is not None:
                progress(update)
            return
        if not is_error or (rclone and line.startswith('Transferred:')):
            return
        if line.startswith('{"message_type":"error"'):
            try:
                item = json.loads(line).get("item")
                if isinstance(item, str) and len(files) < FILE_LIMIT:
                    files.add(item[:512])
            except ValueError:
                pass
        errors.append(line[:512])
        if len(files) < FILE_LIMIT:
            for pattern in FILE_ERRORS:
                match = pattern.search(line)
                if match:
                    files.add(match[1][:512])
                    break
    copy = None
    try:
        with start_guard if start_guard is not None else nullcontext():
            copy = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, env=env)
        assert copy.stdout is not None and copy.stderr is not None
        # A background hook may still have stderr open after the copy exits.
        deadline = None
        pending = {copy.stdout: b"", copy.stderr: b""}
        while pending or copy.poll() is None:
            running = copy.poll() is None
            if running and tick is not None:
                tick()
            if not running:
                deadline = deadline or time.monotonic() + 0.2
                if time.monotonic() >= deadline:
                    break
            ready, _, _ = select.select(list(pending), [], [], 0.2)
            for stream in ready:
                chunk = os.read(stream.fileno(), 4096)
                if not chunk:
                    keep(pending.pop(stream), stream is copy.stderr)
                    continue
                *lines, tail = re.split(rb"[\r\n]", pending[stream] + chunk)
                for line in lines:
                    keep(line[:2048], stream is copy.stderr)
                pending[stream] = tail[:2048]
        for stream, tail in pending.items():
            keep(tail, stream is copy.stderr)
        return copy.wait(), list(errors), sorted(files)
    except BaseException:
        if copy is not None:
            stop_copy(copy)
        raise
    finally:
        if copy is not None:
            with copy:
                pass


def prune_runs(db, now):
    db.execute("DELETE FROM runs WHERE finished < ?", (now - KEEP_DAYS * 86400,))
    db.execute("DELETE FROM runs WHERE rowid IN (SELECT rowid FROM runs ORDER BY rowid DESC LIMIT -1 OFFSET ?)", (KEEP_RUNS,))


def terminal_text(value):
    return "".join(char if char.isprintable() else repr(char)[1:-1] for char in value)


def record_run(folder, status, errors, files, *, duration=None, outcome=None):
    folder = Path(folder)
    destination = folder / "destination.kf"
    target = destination.read_text() if destination.is_file() else "unknown destination"
    base = folder / "destination_base.kf"
    group = base.read_text() if base.is_file() else target
    HISTORY.parent.mkdir(exist_ok=True)
    fd = os.open(HISTORY, os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(fd)
    now = int(time.time())
    with closing(sqlite3.connect(HISTORY)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS runs (finished INTEGER, job TEXT, destination TEXT, base TEXT, status INTEGER, errors TEXT, files TEXT)")
        if outcome not in ('skipped', 'aborted'):
            db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?)", (
                now, folder.name, target, group, status, json.dumps(errors), json.dumps(files),
            ))
        if duration is not None:
            # Keep the old runs schema writable by already-running schedulers.
            db.execute("CREATE TABLE IF NOT EXISTS timings (finished INTEGER, job TEXT, destination TEXT, outcome TEXT, duration REAL)")
            db.execute("INSERT INTO timings VALUES (?, ?, ?, ?, ?)", (
                now, folder.name, target, outcome or ('failed' if status else 'success'), duration,
            ))
            db.execute("DELETE FROM timings WHERE finished < ?", (now - KEEP_DAYS * 86400,))
            db.execute("DELETE FROM timings WHERE rowid IN (SELECT rowid FROM timings ORDER BY rowid DESC LIMIT -1 OFFSET ?)", (KEEP_RUNS,))
        prune_runs(db, now)


def latest_successes(checkout):
    path = (checkout / HISTORY).resolve()
    if not path.is_file():
        return {}
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0.1)) as db:
            return {(job, destination): finished for job, destination, finished in db.execute(
                'SELECT job, destination, MAX(finished) FROM runs WHERE status = 0 GROUP BY job, destination')}
    except sqlite3.Error:
        return {}


def show_report():
    if not HISTORY.is_file():
        print("no backup runs recorded yet")
        return
    now = int(time.time())
    with closing(sqlite3.connect(HISTORY)) as db, db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'runs'").fetchone():
            print("no recent backup runs")
            return
        prune_runs(db, now)
        rows = db.execute("SELECT job, destination, base, status, errors, files FROM runs ORDER BY rowid").fetchall()
    if not rows:
        print("no recent backup runs")
        return

    jobs = defaultdict(list)
    destinations = Counter()
    for job, destination, group, status, errors, files in rows:
        jobs[job, destination].append((status, json.loads(errors), json.loads(files)))
        if status:
            destinations[group or destination] += 1

    print(f"scheduled backups: last {KEEP_DAYS} days, up to {KEEP_RUNS} runs")
    for (job, destination), runs in sorted(jobs.items()):
        failed = [(errors, files) for status, errors, files in runs if status]
        print(f"{terminal_text(job)} -> {terminal_text(destination)}: {len(runs) - len(failed)} ok, {len(failed)} failures")
        if failed:
            errors, _ = failed[-1]
            if errors:
                print(f"  last failure: {errors[-1]!r}")
            for path, count in Counter(path for _, files in failed for path in files).most_common(10):
                if count > 1:
                    print(f"  {count}x {terminal_text(path)}")

    if destinations:
        print("\nfailures by destination:")
        for destination, count in destinations.most_common():
            print(f"  {count:4} {'#' * min(count, 20)} {terminal_text(destination)}")


if __name__ == "__main__":
    show_report()
