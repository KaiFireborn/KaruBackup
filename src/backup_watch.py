"""Interactive terminal view for generated backup jobs."""
import os
import re
import select
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

from backup_log import terminal_text
from backup_run_control import LINE_LIMIT, TAIL_LINES, active_token, job_revision, request_abort
from backup_status import COLORS, collect_status, format_status_lines, status_lines

KEYS = re.compile(rb'\x1b(?:\[|O)[ABCD]|[aArRqQ\r\n]')


def draw(report, selected, details, message, output, full, capture_active, size):
    columns, rows = size
    jobs = report['jobs']
    footer = [[('↑↓ select · → details · ← back · r run now · a abort · q quit', 2)]]
    if message:
        footer.append([(message, 33)])
    budget = max(3, rows - len(footer) - 1)

    if details and jobs:
        job = jobs[selected]
        lines = [[(job['name'], '1;36'), (f" · {job['state']}", COLORS[job['state']])],
                 [(job['destination'], 2)],
                 [('Last OK: ' + job.get('last_success', 'Unknown'), 0)],
                 [(job['detail'], 0)], [('Recent output:', '1;36')]]
        if not output:
            if job['state'] == 'Running' and not capture_active:
                output = ['Output capture is not active for this run (older scheduler or direct copy).',
                          'Reopen details on the next scheduled run.']
            elif job['state'] == 'Running':
                output = ['Waiting for the backup command to report output.']
            else:
                output = ['No output recorded for this job.']
        wrapped = [part for line in output for part in textwrap.wrap(line, width=max(1, columns - 1))]
        lines.extend([(part, 0)] for part in wrapped[-max(1, budget - len(lines)):])
    else:
        lines, selected_row = status_lines(report, terminal=True, columns=columns, full=full,
                                          selected=jobs[selected]['id'] if jobs else None)
        start = max(2, (selected_row or 0) - budget + 3)
        lines = lines[:2] + lines[start:start + budget - 2]
    return list(format_status_lines((lines + footer)[:max(1, rows - 1)], max(1, columns - 1)))


def refresh_screen(previous, frame, *, resized=False):
    # Overwrite changed rows in one write; clear only leftover text.
    updates = []
    for index, line in enumerate(frame):
        if resized or index >= len(previous) or line != previous[index]:
            updates.append(f'\033[{index + 1};1H{line}\033[K')
    if resized or len(frame) < len(previous):
        updates.append(f'\033[{len(frame) + 1};1H\033[J')
    if updates:
        print(''.join(updates), end='', flush=True)


def tail(folder):
    try:
        with (folder / 'run-output.kf').open(encoding='utf-8') as stream:
            return [terminal_text(line) for line in stream.read(TAIL_LINES * (LINE_LIMIT + 1)).splitlines()[-TAIL_LINES:]]
    except (OSError, ValueError):
        return []


def watch(jobs_dir, fd, *, full=False):
    print('\033[?1049h\033[?25l', end='', flush=True)
    try:
        watch_loop(jobs_dir, fd, full=full)
    finally:
        print('\033[?25h\033[?1049l', end='', flush=True)


def watch_loop(jobs_dir, fd, *, full):
    checkout = Path(__file__).resolve().parents[1]
    controls = jobs_dir.resolve() == checkout / 'generated'
    selected_name = None
    details = False
    pending = None
    message = ''
    buffer = b''
    launches = {}
    previous = []
    previous_size = None
    while True:
        report = collect_status(jobs_dir, include_job_id=True)
        jobs = report['jobs']
        names = [job['id'] for job in jobs]
        if pending and pending[1] not in names:
            pending = None
            message = 'Job is no longer available.'
        selected = names.index(selected_name) if selected_name in names else 0
        for name, launch in list(launches.items()):
            if (status := launch.poll()) is not None:
                if status == 75:
                    message = f'{terminal_text(name)}: skipped; required drive is not mounted.'
                elif status and status != 130:
                    message = f'{terminal_text(name)}: could not start or did not complete; see details.'
                del launches[name]
        waiting = [job['name'] for job in jobs if job['id'] in launches and job['state'] != 'Running']
        if waiting and pending is None and (not message or message.startswith('Queued: ') or message.startswith('Requested run: ')):
            message = 'Queued: ' + ', '.join(waiting)
        elif not waiting and message.startswith('Queued: '):
            message = ''
        output, capture_active = [], False
        if details and names:
            folder = jobs_dir / names[selected]
            capture_active = active_token(folder) is not None
            if capture_active or jobs[selected]['state'] != 'Running':
                output = tail(folder)
        size = shutil.get_terminal_size()
        frame = draw(report, selected, details, message, output, full, capture_active, size)
        refresh_screen(previous, frame, resized=size != previous_size)
        previous, previous_size = frame, size
        if not select.select([fd], [], [], 2)[0]:
            continue
        data = os.read(fd, 128)
        if not data:
            return
        buffer += data
        # Keep a split escape sequence for the next read.
        suffix = re.search(rb'\x1b(?:\[|O)?$', buffer)
        sequence = buffer[:suffix.start()] if suffix else buffer
        buffer = suffix.group() if suffix else b''
        for key in KEYS.findall(sequence):
            key = key.lower() if len(key) == 1 else key[-1:]
            if key == b'q':
                return
            if not names:
                continue
            job = jobs[selected]
            name = names[selected]
            folder = jobs_dir / name
            if key in (b'A', b'B', b'C', b'D'):
                pending, message = None, ''
                if key in (b'A', b'B'):
                    selected = (selected + (-1 if key == b'A' else 1)) % len(names)
                else:
                    details = key == b'C'
            elif key in (b'r', b'a'):
                pending = None
                token = active_token(folder) if key == b'a' and not folder.is_symlink() else None
                if not controls or folder.is_symlink():
                    message = 'Actions are available only for this checkout’s generated jobs.'
                elif key == b'r' and name in launches and job['state'] != 'Running':
                    message = 'This job is already queued.'
                elif key == b'r' and job['state'] == 'Running':
                    message = 'This job is already running.'
                elif key == b'a' and (job['state'] != 'Running' or token is None):
                    message = 'No controllable run for this job.'
                else:
                    try:
                        revision = job_revision(folder) if key == b'r' else token
                    except OSError:
                        message = 'Job changed; select it again.'
                    else:
                        pending = (key, name, revision)
                        verb = 'Run now' if key == b'r' else 'Abort current run'
                        message = f'{verb}: {job["name"]}? Enter to confirm.'
                        # Do not confirm with input read before the prompt was visible.
                        selected_name = name
                        break
            elif key in (b'\r', b'\n') and pending and pending[1] == name:
                action, name, revision = pending
                pending = None
                try:
                    if action == b'a':
                        message = 'Abort requested; schedule unchanged.' if request_abort(folder, revision) else 'That run has already ended.'
                    else:
                        launches[name] = subprocess.Popen(
                            [sys.executable, checkout / 'run_overdue_backups.py', f'--run-job={name}',
                             f'--job-revision={revision}'],
                            cwd=checkout, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True,
                        )
                        message = f'Requested run: {job["name"]}'
                except OSError as error:
                    message = terminal_text(str(error))
            selected_name = names[selected]
