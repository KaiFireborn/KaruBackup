import argparse
import json
import os
import select
import shutil
import signal
import sys
import termios
import time
import tty
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unicodedata import combining, east_asian_width

from backup_log import latest_successes, terminal_text

JOB_DIR = Path('generated')
COLORS = {'Running': 36, 'Due': 33, 'Retry later': 31, 'Scheduled': 32, 'Manual': 35, 'Unavailable': 31}
STALE_AFTER = 15
KINDS = {'restic_basic': 'restic', 'rsync_basic': 'naive rsync', 'rsync_remote': 'naive rsync',
         'rclone_basic': 'naive rclone', 'rclone_remote': 'naive rclone', 'custom': 'custom'}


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


def text_width(text):
    return sum(0 if combining(char) else 2 if east_asian_width(char) in ('W', 'F') else 1 for char in text)


def pad_column(text, width):
    return text + ' ' * max(0, width - text_width(text))


def elapsed(seconds):
    minutes, seconds = divmod(max(0, seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours}h {minutes:02}m' if hours else f'{minutes}m {seconds:02}s' if minutes else f'{seconds}s'


def copy_mode(folder):
    try:
        with (folder / 'copy.sh').open() as script:
            script.readline(128)
            return script.readline(128).removeprefix('# ').strip()
    except (OSError, UnicodeError):
        return ''


def missing_progress(folder):
    try:
        script = (folder / 'copy.sh').read_text()
    except (OSError, UnicodeError):
        return 'no progress sample yet'
    lines = script.splitlines()
    mode = lines[1].removeprefix('# ').strip() if len(lines) > 1 else ''
    option = {'restic_basic': 'RESTIC_PROGRESS_FPS=', 'rsync_basic': '--info=progress2',
              'rsync_remote': '--info=progress2', 'rclone_basic': '--stats ',
              'rclone_remote': '--stats '}.get(mode)
    if option and option not in script:
        return 'progress not enabled in this script'
    return 'no progress sample yet'


def running_progress(folder, now):
    path = folder / 'progress.kf'
    try:
        with path.open() as sample:
            updated = int(os.fstat(sample.fileno()).st_mtime)
            pid, started, percent, eta = json.load(sample)
        os.kill(pid, 0)
        detail = f'{elapsed(now - started)} elapsed'
        if percent is None:
            return detail + ' · ' + missing_progress(folder), None, None
        if not isinstance(percent, int) or not 0 <= percent <= 100:
            return detail + ' · progress unavailable', None, None
        age = max(0, now - updated)
        if percent == 100:
            detail += ' · transfer at 100%, job still running'
            if age > STALE_AFTER:
                detail += f' · last progress {elapsed(age)} ago'
            return detail, None, None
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
        return missing_progress(folder), None, None


def running_detail(folder, now):
    return running_progress(folder, now)[0]


def short_destination(folder, target):
    try:
        base = (folder / 'destination_base.kf').read_text().rstrip('/')
    except OSError:
        base = ''
    if base.startswith('/'):
        return Path(base).name or '/'
    if base:
        return base.removeprefix('rclone:').removeprefix('sftp:').split(':', 1)[0] or base
    return target.split(':', 1)[0] if ':' in target and not target.startswith('/') else target.rstrip('/') or '/'


def success_label(timestamp, now):
    if not timestamp:
        return 'Never'
    completed = datetime.fromtimestamp(timestamp)
    days = (datetime.fromtimestamp(now).date() - completed.date()).days
    if days in (0, 1):
        return completed.strftime(('Today' if days == 0 else 'Yesterday') + ' %H:%M')
    return completed.strftime('%b %d %H:%M')


def collect_status(jobs_dir, *, include_job_id=False):
    now = int(time.time())
    locks = active_locks()
    jobs = []
    history = latest_successes(jobs_dir.parent)
    for folder in sorted(jobs_dir.glob('*')):
        if not (folder / 'copy.sh').is_file():
            continue
        kind = KINDS.get(copy_mode(folder), 'unknown')
        job = {'name': terminal_text(folder.name), 'destination': '', 'kind': kind,
               'state': 'Unavailable', 'detail': 'missing job metadata', 'percent': None, 'eta': None}
        if include_job_id:
            job['id'] = folder.name
        jobs.append(job)
        try:
            target = (folder / 'destination.kf').read_text()
            interval = int((folder / 'exec_every_n_sec.kf').read_text())
            success = int((folder / 'last_executed_on.kf').read_text())
            candidate = folder / 'last_attempt.kf'
            attempt = int(candidate.read_text()) if candidate.exists() else 0
            last_success = success_label(max(success, history.get((folder.name, target), 0)), now)
            detail = ''
            due = max(attempt, success) + interval
            next_run = datetime.fromtimestamp(due).strftime('%b %d %H:%M') if due > now else ''
            short_target = short_destination(folder, target)
        except (OSError, ValueError, OverflowError):
            continue
        if is_running(folder, locks):
            state = 'Running'
            detail, job['percent'], job['eta'] = running_progress(folder, now)
        elif (folder / 'MANUAL_ONLY.kf').exists():
            state = 'Manual'
        elif due <= now:
            state = 'Due'
        else:
            state = 'Retry later' if attempt > success else 'Scheduled'
            detail = 'Next ' + next_run
        job.update(destination=terminal_text(target), target=terminal_text(short_target),
                   state=state, detail=detail, last_success=last_success,
                   due=due if state in ('Due', 'Scheduled', 'Retry later') else None)
    order = {state: index for index, state in enumerate(COLORS)}
    jobs.sort(key=lambda job: (order[job['state']], job.get('due') or 0, job['name'].casefold()))
    return {'updated': now, 'jobs': jobs}


def status_lines(report, *, terminal, columns, full=False, selected=None):
    groups = {state: [] for state in COLORS}
    for job in report['jobs']:
        groups[job['state']].append(job)
    now = report['updated']
    clock = datetime.fromtimestamp(now).strftime('%H:%M:%S')
    lines: list[list[tuple[str, str | int]]] = [[('KaruBackup · updated ' + clock, '1;36')]]
    selected_row = None
    name_width = max(3, max((text_width(job['name']) for job in report['jobs']), default=0))
    if terminal:
        name_width = min(name_width, max(8, columns // 3))
    kind_width = max(len(kind) for kind in KINDS.values())
    target_width = max(11, max((text_width(job.get('target', '')) for job in report['jobs']), default=0))
    if terminal:
        target_width = min(16, target_width)
    progress_width = 15 if not terminal or columns >= 100 else 4
    show_target = not terminal or columns >= 75
    success_width = max(7, max((len(job.get('last_success', '')) for job in report['jobs']), default=0))
    if not any(groups.values()):
        lines.append([('no generated jobs', 2)])
    else:
        target_header = pad_column('Destination', target_width) + '  ' if show_target else ''
        lines.append([('  ' + pad_column('Job', name_width) + '  ' + pad_column('Kind', kind_width)
                       + '  ' + pad_column('Last OK', success_width) + '  ' + target_header
                       + pad_column('Progress' if progress_width > 4 else '%', progress_width) + '  Details', 2)])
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
                    progress = f"{'━' * filled}{'─' * (10 - filled)} {percent:3}%"
                elif percent is not None:
                    progress = f'{percent:3}%'
                if terminal:
                    name = fit_line(name, name_width + 1)
                destination = job.get('target', '')
                if terminal:
                    destination = fit_line(destination, target_width + 1)
                prefix = '  '
                if selected is not None and job.get('id') == selected:
                    selected_row = len(lines)
                    prefix = '> '
                lines.append([(prefix + pad_column(name, name_width) + '  ', 0),
                              (pad_column(job['kind'], kind_width) + '  ', 2),
                              (pad_column(job.get('last_success', ''), success_width) + '  ', 0),
                              (pad_column(destination, target_width) + '  ' if show_target else '', 0),
                              (pad_column(progress, progress_width), 36 if progress else 0),
                              ('  ' + detail, 0)])
                if full and target:
                    lines.append([('    ' + target, 2)])
    return lines, selected_row


def format_status_lines(lines, columns=None):
    for segments in lines:
        text = ''.join(segment for segment, _ in segments)
        fitted = fit_line(text, columns) if columns is not None else text
        if not fitted:
            yield ''
            continue
        clipped = fitted != text
        remaining = len(fitted) - int(clipped)
        parts = []
        for segment, tint in segments:
            if remaining <= 0:
                break
            parts.append(color(segment[:remaining], tint))
            remaining -= len(segment)
        yield ''.join(parts) + ('…' if clipped else '')


def print_status_lines(lines, columns=None):
    for line in format_status_lines(lines, columns):
        print(line)


def show_status(watch=False, jobs_dir=None, full=False):
    report = collect_status(JOB_DIR if jobs_dir is None else jobs_dir)
    terminal = sys.stdout.isatty()
    columns, rows = shutil.get_terminal_size()
    lines, _ = status_lines(report, terminal=terminal, columns=columns, full=full)
    if terminal and watch and len(lines) >= rows:
        limit = max(1, rows - 2)
        lines = lines[:limit] + [[(f'+ {len(lines) - limit} more lines · enlarge terminal', 2)]] if rows > 2 else lines[:1]
    print_status_lines(lines, columns if terminal else None)


@contextmanager
def watch_input(enabled):
    if not enabled or not sys.stdin.isatty():
        yield None
        return
    fd = sys.stdin.fileno()
    previous = termios.tcgetattr(fd)

    def terminate(signum, _frame):
        raise SystemExit(128 + signum)

    previous_handler = signal.signal(signal.SIGTERM, terminate)
    try:
        tty.setcbreak(fd)
        yield fd
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSANOW, previous)
        finally:
            signal.signal(signal.SIGTERM, previous_handler)


def wait_for_quit(fd):
    if fd is None:
        time.sleep(2)
        return False
    deadline = time.monotonic() + 2
    while select.select([fd], [], [], max(0, deadline - time.monotonic()))[0]:
        keys = os.read(fd, 128)
        if not keys or b'q' in keys.lower():
            return True
        if time.monotonic() >= deadline:
            break
    return False


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Show generated backup jobs and live progress.')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--watch', action='store_true', help='refresh every two seconds; press q to quit')
    mode.add_argument('--json', action='store_true', help='print one machine-readable status snapshot')
    parser.add_argument('--jobs-dir', type=Path, default=JOB_DIR, help='directory containing generated jobs')
    parser.add_argument('--full', action='store_true', help='include full destination paths')
    args = parser.parse_args()
    try:
        with watch_input(args.watch) as fd:
            if fd is not None and sys.stdout.isatty():
                from backup_watch import watch
                watch(args.jobs_dir, fd, full=args.full)
                sys.exit(0)
            while True:
                if args.watch and sys.stdout.isatty():
                    print('\033[H\033[2J', end='')
                if args.json:
                    print(json.dumps(collect_status(args.jobs_dir)))
                else:
                    show_status(watch=args.watch, jobs_dir=args.jobs_dir, full=args.full)
                sys.stdout.flush()
                if not args.watch or wait_for_quit(fd):
                    break
    except KeyboardInterrupt:
        pass
