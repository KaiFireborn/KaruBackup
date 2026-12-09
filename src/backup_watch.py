"""Interactive terminal view for generated backup jobs."""
import os
import re
import select
import shutil
import subprocess
import sys
from pathlib import Path

from backup_log import terminal_text
from backup_run_control import LINE_LIMIT, TAIL_LINES, active_token, job_revision, request_abort
from backup_status import collect_status, fit_line

KEYS = re.compile(rb'\x1b(?:\[|O)[ABCD]|[aArRqQ\r\n]')


def draw(jobs, selected, details, message, output, full):
    columns, rows = shutil.get_terminal_size()
    lines = ['KaruBackup · ↑↓ select · → details · r run now · a abort · q quit']
    if jobs and details:
        job = jobs[selected]
        lines.extend([f"{job['name']} · {job['state']}", job['destination'], job['detail'], '',
                      'Recent output (← back):', *output[-max(1, rows - 9):]])
    elif jobs:
        capacity = max(1, rows - 3)
        start = max(0, selected - capacity + 1)
        for index, job in enumerate(jobs[start:start + capacity], start):
            percent = f" {job['percent']}%" if job['percent'] is not None else ''
            target = f" · {job['destination']}" if full and job['destination'] else ''
            lines.append(f"{'>' if index == selected else ' '} {job['name']} · {job['state']}{percent} · {job['detail']}{target}")
    else:
        lines.append('No generated jobs')
    if message:
        lines.append(message)
    if len(lines) >= rows:
        lines = lines[:max(1, rows - 2)] + ([message] if message else [])
    print('\033[H\033[2J' + '\n'.join(fit_line(line, columns) for line in lines), end='', flush=True)


def tail(folder):
    try:
        with (folder / 'run-output.kf').open(encoding='utf-8') as stream:
            return [terminal_text(line) for line in stream.read(TAIL_LINES * (LINE_LIMIT + 1)).splitlines()[-TAIL_LINES:]]
    except (OSError, ValueError):
        return []


def watch(jobs_dir, fd, *, full=False):
    checkout = Path(__file__).resolve().parents[1]
    controls = jobs_dir.resolve() == checkout / 'generated'
    selected_name = None
    details = False
    pending = None
    message = ''
    buffer = b''
    launches = {}
    while True:
        jobs = collect_status(jobs_dir, include_job_id=True)['jobs']
        names = [job['id'] for job in jobs]
        if pending and pending[1] not in names:
            pending = None
            message = 'Job is no longer available.'
        selected = names.index(selected_name) if selected_name in names else 0
        for name, launch in list(launches.items()):
            if (status := launch.poll()) is not None:
                if status and status != 130:
                    message = f'{terminal_text(name)}: could not start or did not complete; see details.'
                del launches[name]
        output = tail(jobs_dir / names[selected]) if details and names else []
        draw(jobs, selected, details, message, output, full)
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
                elif key == b'r' and (job['state'] == 'Running' or name in launches):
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
