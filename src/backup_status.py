import argparse
import json
import os
import shutil
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unicodedata import combining, east_asian_width

from backup_log import terminal_text

JOB_DIR = Path('generated')
COLORS = {'Running': 36, 'Due': 33, 'Retry later': 31, 'Scheduled': 32, 'Manual': 35, 'Unavailable': 31}
STALE_AFTER = 15
KINDS = {'restic_basic': 'restic', 'rsync_basic': 'mirror · rsync', 'rsync_remote': 'mirror · rsync',
         'rclone_basic': 'mirror · rclone', 'rclone_remote': 'mirror · rclone', 'custom': 'custom'}


def color(text, code):
    if code and sys.stdout.isatty() and 'NO_COLOR' not in os.environ:
        return f'\033[{code}m{text}\033[0m'
    return text


@contextmanager
def live_progress(folder):
    path = Path(folder) / 'progress.kf'
    temp = path.with_suffix('.tmp')
    started = int(time.time())
    last_update = 0.0

    def update(progress):
        nonlocal last_update
        now = time.monotonic()
        if now - last_update < 1:
            return
        try:
            temp.write_text(json.dumps([os.getpid(), started, *progress]))
            temp.replace(path)
        except OSError:
            return
        last_update = now

    update((None, None))
    try:
        yield update
    finally:
        for file in (path, temp):
            try:
                file.unlink(missing_ok=True)
            except OSError:
                pass


def active_locks():
    locks = set()
    try:
        with Path('/proc/locks').open() as entries:
            for line in entries:
                fields = line.split()
                if fields[1:4] == ['FLOCK', 'ADVISORY', 'WRITE']:
                    major, minor, inode = fields[5].split(':')
                    locks.add((int(major, 16), int(minor, 16), int(inode)))
    except OSError:
        pass
    return locks


def is_running(folder, locks=None):
    try:
        stat = (folder / 'copy.lock').stat()
    except OSError:
        return False
    if (os.major(stat.st_dev), os.minor(stat.st_dev), stat.st_ino) in (
        active_locks() if locks is None else locks
    ):
        return True
    # Overlay mounts can report a different device for the same lock.
    try:
        pid, *_ = json.loads((folder / 'progress.kf').read_text())
        if not isinstance(pid, int) or pid <= 0:
            return False
        os.kill(pid, 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def fit_line(text, width):
    if width <= 1:
        return ''
    cells = 0
    cutoff = 0
    for i, char in enumerate(text):
        cells += 0 if combining(char) else 2 if east_asian_width(char) in ('W', 'F') else 1
        if cells < width - 1:
            cutoff = i + 1
        if cells >= width:
            return text[:cutoff] + '…'
    return text


def pad_column(text, width):
    cells = sum(0 if combining(char) else 2 if east_asian_width(char) in ('W', 'F') else 1 for char in text)
    return text + ' ' * max(0, width - cells)


def elapsed(seconds):
    minutes, seconds = divmod(max(0, seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours}h {minutes:02}m' if hours else f'{minutes}m {seconds:02}s' if minutes else f'{seconds}s'


def running_progress(folder, now):
    path = folder / 'progress.kf'
    try:
        with path.open() as sample:
            updated = int(os.fstat(sample.fileno()).st_mtime)
            pid, started, percent, eta = json.load(sample)
        os.kill(pid, 0)
        detail = f'{elapsed(now - started)} elapsed'
        if percent is None:
            return detail + ' · waiting for progress', None, None
        if not isinstance(percent, int) or not 0 <= percent <= 100:
            return detail + ' · progress unavailable', None, None
        age = max(0, now - updated)
        if age > STALE_AFTER:
            return detail + f' · last progress {elapsed(age)} ago', percent, None
        if isinstance(eta, int):
            detail += f' · ETA {elapsed(eta)}'
        elif isinstance(eta, str) and eta not in ('', '-'):
            detail += ' · ETA ' + terminal_text(eta)
        else:
            eta = None
        return detail, percent, eta
    except (OSError, ValueError, TypeError):
        return 'waiting for progress (no sample from this run)', None, None


def running_detail(folder, now):
    return running_progress(folder, now)[0]


def collect_status(jobs_dir):
    now = int(time.time())
    locks = active_locks()
    jobs = []
    for folder in sorted(jobs_dir.glob('*')):
        if not (folder / 'copy.sh').is_file():
            continue
        kind = 'unknown'
        try:
            with (folder / 'copy.sh').open() as script:
                script.readline(128)
                kind = KINDS.get(script.readline(128).removeprefix('# ').strip(), 'unknown')
        except (OSError, UnicodeError):
            pass
        job = {'name': terminal_text(folder.name), 'destination': '', 'kind': kind,
               'state': 'Unavailable', 'detail': 'missing job metadata', 'percent': None, 'eta': None}
        jobs.append(job)
        try:
            target = (folder / 'destination.kf').read_text()
            interval = int((folder / 'exec_every_n_sec.kf').read_text())
            success = int((folder / 'last_executed_on.kf').read_text())
            candidate = folder / 'last_attempt.kf'
            attempt = int(candidate.read_text()) if candidate.exists() else 0
        except (OSError, ValueError):
            continue
        detail = 'last success ' + (datetime.fromtimestamp(success).strftime('%b %d %H:%M') if success else 'never')
        due = max(attempt, success) + interval
        if is_running(folder, locks):
            state = 'Running'
            detail, job['percent'], job['eta'] = running_progress(folder, now)
        elif (folder / 'MANUAL_ONLY.kf').exists():
            state = 'Manual'
        elif due <= now:
            state = 'Due'
        else:
            state = 'Retry later' if attempt > success else 'Scheduled'
            detail += ' · next ' + datetime.fromtimestamp(due).strftime('%b %d %H:%M')
        job.update(destination=terminal_text(target), state=state, detail=detail)
    return {'updated': now, 'jobs': sorted(jobs, key=lambda job: list(COLORS).index(job['state']))}


def show_status(watch=False, jobs_dir=None):
    report = collect_status(JOB_DIR if jobs_dir is None else jobs_dir)
    groups = {state: [] for state in COLORS}
    for job in report['jobs']:
        groups[job['state']].append(job)
    now = report['updated']
    clock = datetime.fromtimestamp(now).strftime('%H:%M:%S')
    terminal = sys.stdout.isatty()
    columns, rows = shutil.get_terminal_size()
    lines: list[list[tuple[str, str | int]]] = [[('KaruBackup · updated ' + clock, '1;36')]]
    name_width = min(30, max(8, columns // 3)) if terminal else max(
        (sum(0 if combining(char) else 2 if east_asian_width(char) in ('W', 'F') else 1 for char in job['name'])
         for job in report['jobs']), default=3
    )
    kind_width = max(len(kind) + 2 for kind in KINDS.values())
    progress_width = 17 if not terminal or columns >= 80 else 4
    compact = terminal and rows < 2 + sum(1 + 2 * len(jobs) for jobs in groups.values() if jobs)
    if not any(groups.values()):
        lines.append([('no generated jobs', 2)])
    else:
        lines.append([('  ' + pad_column('Job', name_width) + '  ' + pad_column('Kind', kind_width)
                       + '  ' + pad_column('Progress' if progress_width > 4 else '%', progress_width) + '  Details', 2)])
    for state, jobs in groups.items():
        if jobs:
            title = f'{state} ({len(jobs)})'
            lines.append([(title, f'1;{COLORS[state]}')])
            for job in jobs:
                name, target, detail = job['name'], job['destination'], job['detail']
                percent = job['percent']
                progress = ''
                if percent is not None and progress_width > 4:
                    filled = percent // 10
                    progress = f"[{'━' * filled}{'─' * (10 - filled)}] {percent:3}%"
                elif percent is not None:
                    progress = f'{percent:3}%'
                if terminal:
                    name = fit_line(name, name_width + 1)
                lines.append([('  ' + pad_column(name, name_width) + '  ', 0),
                              (pad_column(f"[{job['kind']}]", kind_width) + '  ', 2),
                              (pad_column(progress, progress_width), 36 if progress else 0),
                              ('  ' + detail, 0)])
                if target and not compact:
                    lines.append([('    ↳ ' + target, 2)])
    if terminal and watch and len(lines) >= rows:
        limit = max(1, rows - 2)
        lines = lines[:limit] + [[(f'+ {len(lines) - limit} more lines · enlarge terminal', 2)]] if rows > 2 else lines[:1]
    for segments in lines:
        text = ''.join(segment for segment, _ in segments)
        fitted = fit_line(text, columns) if terminal else text
        if not fitted:
            print()
            continue
        clipped = fitted != text
        remaining = len(fitted) - int(clipped)
        for segment, tint in segments:
            if remaining <= 0:
                break
            print(color(segment[:remaining], tint), end='')
            remaining -= len(segment)
        print('…' if clipped else '')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Show generated backup jobs and live progress.')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--watch', action='store_true', help='refresh every two seconds')
    mode.add_argument('--json', action='store_true', help='print one machine-readable status snapshot')
    parser.add_argument('--jobs-dir', type=Path, default=JOB_DIR, help='directory containing generated jobs')
    args = parser.parse_args()
    try:
        while True:
            if args.watch and sys.stdout.isatty():
                print('\033[H\033[2J', end='')
            if args.json:
                print(json.dumps(collect_status(args.jobs_dir)))
            else:
                show_status(watch=args.watch, jobs_dir=args.jobs_dir)
            sys.stdout.flush()
            if not args.watch:
                break
            time.sleep(2)
    except KeyboardInterrupt:
        pass
