import argparse
import fcntl
import json
import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from backup_log import terminal_text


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


def read_progress(folder):
    try:
        pid, started, percent, eta = json.loads((folder / 'progress.kf').read_text())
        os.kill(pid, 0)
        with (folder / 'copy.lock').open() as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return started, percent, eta
        return None
    except (OSError, ValueError, TypeError):
        return None


def show_status():
    groups = {state: [] for state in ('Running', 'Due', 'Retry later', 'Scheduled', 'Manual', 'Unavailable')}
    now = int(time.time())
    for folder in sorted(Path('generated').glob('*')):
        if not (folder / 'copy.sh').is_file():
            continue
        try:
            target = (folder / 'destination.kf').read_text()
            interval = int((folder / 'exec_every_n_sec.kf').read_text())
            success = int((folder / 'last_executed_on.kf').read_text())
            candidate = folder / 'last_attempt.kf'
            attempt = int(candidate.read_text()) if candidate.exists() else 0
        except (OSError, ValueError):
            groups['Unavailable'].append(terminal_text(folder.name))
            continue
        progress = read_progress(folder)
        detail = 'last success ' + (datetime.fromtimestamp(success).strftime('%b %d %H:%M') if success else 'never')
        due = max(attempt, success) + interval
        if progress is not None:
            started, percent, eta = progress
            state = 'Running'
            detail = f'{max(0, now - started)}s elapsed'
            if percent is not None:
                filled = percent // 10
                detail += f"  [{'#' * filled}{'-' * (10 - filled)}] {percent}%"
            if eta is not None and eta != '-':
                detail += f'  ETA {eta}s' if isinstance(eta, int) else f'  ETA {terminal_text(eta)}'
        elif (folder / 'MANUAL_ONLY.kf').exists():
            state = 'Manual'
        elif due <= now:
            state = 'Due'
        else:
            state = 'Retry later' if attempt > success else 'Scheduled'
            detail += ' · next ' + datetime.fromtimestamp(due).strftime('%b %d %H:%M')
        groups[state].append(f'{terminal_text(folder.name)} -> {terminal_text(target)}  ({detail})')
    if not any(groups.values()):
        print('no generated jobs')
    for state, jobs in groups.items():
        if jobs:
            title = f'{state} ({len(jobs)})'
            print(f'\033[1m{title}\033[0m' if sys.stdout.isatty() else title)
            for job in jobs:
                print('  ' + job)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Show generated backup jobs and live progress.')
    parser.add_argument('--watch', action='store_true', help='refresh every two seconds')
    args = parser.parse_args()
    try:
        while True:
            if args.watch and sys.stdout.isatty():
                print('\033[H\033[2J', end='')
            show_status()
            if not args.watch:
                break
            time.sleep(2)
    except KeyboardInterrupt:
        pass
