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


def elapsed(seconds):
    minutes, seconds = divmod(max(0, seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours}h {minutes:02}m' if hours else f'{minutes}m {seconds:02}s' if minutes else f'{seconds}s'


def running_detail(folder, now):
    path = folder / 'progress.kf'
    try:
        with path.open() as sample:
            updated = int(os.fstat(sample.fileno()).st_mtime)
            pid, started, percent, eta = json.load(sample)
        os.kill(pid, 0)
        detail = f'{elapsed(now - started)} elapsed'
        if percent is None:
            return detail + ' · waiting for progress'
        if not isinstance(percent, int) or not 0 <= percent <= 100:
            return detail + ' · progress unavailable'
        filled = percent // 5
        detail += f"  [{'━' * filled}{'─' * (20 - filled)}] {percent:3}%"
        age = max(0, now - updated)
        if age > STALE_AFTER:
            return detail + f' · last progress {elapsed(age)} ago'
        if isinstance(eta, int):
            detail += f' · ETA {elapsed(eta)}'
        elif isinstance(eta, str) and eta not in ('', '-'):
            detail += ' · ETA ' + terminal_text(eta)
        return detail
    except (OSError, ValueError, TypeError):
        return 'waiting for progress (no sample from this run)'


def show_status(watch=False):
    groups = {state: [] for state in ('Running', 'Due', 'Retry later', 'Scheduled', 'Manual', 'Unavailable')}
    now = int(time.time())
    locks = active_locks()
    for folder in sorted(JOB_DIR.glob('*')):
        if not (folder / 'copy.sh').is_file():
            continue
        try:
            target = (folder / 'destination.kf').read_text()
            interval = int((folder / 'exec_every_n_sec.kf').read_text())
            success = int((folder / 'last_executed_on.kf').read_text())
            candidate = folder / 'last_attempt.kf'
            attempt = int(candidate.read_text()) if candidate.exists() else 0
        except (OSError, ValueError):
            groups['Unavailable'].append((terminal_text(folder.name), '', 'missing job metadata'))
            continue
        detail = 'last success ' + (datetime.fromtimestamp(success).strftime('%b %d %H:%M') if success else 'never')
        due = max(attempt, success) + interval
        if is_running(folder, locks):
            state = 'Running'
            detail = running_detail(folder, now)
        elif (folder / 'MANUAL_ONLY.kf').exists():
            state = 'Manual'
        elif due <= now:
            state = 'Due'
        else:
            state = 'Retry later' if attempt > success else 'Scheduled'
            detail += ' · next ' + datetime.fromtimestamp(due).strftime('%b %d %H:%M')
        groups[state].append((terminal_text(folder.name), terminal_text(target), detail))
    clock = datetime.fromtimestamp(now).strftime('%H:%M:%S')
    terminal = sys.stdout.isatty()
    columns, rows = shutil.get_terminal_size()
    lines: list[tuple[str, str | int]] = [('KaruBackup · updated ' + clock, '1;36')]
    compact = terminal and rows < 2 + sum(1 + 2 * len(jobs) for jobs in groups.values() if jobs)
    if not any(groups.values()):
        lines.append(('no generated jobs', 2))
    for state, jobs in groups.items():
        if jobs:
            title = f'{state} ({len(jobs)})'
            lines.append((title, f'1;{COLORS[state]}'))
            for name, target, detail in jobs:
                if terminal:
                    name = fit_line(name, max(8, min(31, columns // 2)))
                lines.append((f'  {name:<30} {detail}', 36 if state == 'Running' else 0))
                if target and not compact:
                    lines.append(('    ↳ ' + target, 2))
    if terminal and watch and len(lines) >= rows:
        limit = max(1, rows - 2)
        lines = lines[:limit] + [(f'+ {len(lines) - limit} more lines · enlarge terminal', 2)] if rows > 2 else lines[:1]
    for line, tint in lines:
        print(color(fit_line(line, columns) if terminal else line, tint))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Show generated backup jobs and live progress.')
    parser.add_argument('--watch', action='store_true', help='refresh every two seconds')
    args = parser.parse_args()
    try:
        while True:
            if args.watch and sys.stdout.isatty():
                print('\033[H\033[2J', end='')
            show_status(watch=args.watch)
            sys.stdout.flush()
            if not args.watch:
                break
            time.sleep(2)
    except KeyboardInterrupt:
        pass
