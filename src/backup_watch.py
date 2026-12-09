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
from backup_status import COLORS, collect_status, print_status_lines, status_lines

KEYS = re.compile(rb'\x1b(?:\[|O)[ABCD]|[aArRqQ\r\n]')


def draw(report, selected, details, message, output, full):
    columns, rows = shutil.get_terminal_size()
    jobs = report['jobs']
    footer = [[('↑↓ select · → details · ← back · r run now · a abort · q quit', 2)]]
    if message:
        footer.append([(message, 33)])
    budget = max(3, rows - len(footer) - 1)
    print('\033[H\033[2J', end='')
    if details and jobs:
        job = jobs[selected]
        lines = [[(job['name'], '1;36'), (f" · {job['state']}", COLORS[job['state']])],
                 [(job['destination'], 2)], [(job['detail'], 0)], [('Recent output:', '1;36')]]
        output = output or ['No output captured for this run yet.']
        wrapped = [part for line in output for part in textwrap.wrap(line, width=max(1, columns - 1))]
        lines.extend([(part, 0)] for part in wrapped[-max(1, budget - len(lines)):])
    else:
        lines, selected_row = status_lines(report, terminal=True, columns=columns, full=full,
                                          selected=jobs[selected]['id'] if jobs else None)
        start = max(2, (selected_row or 0) - budget + 3)
        lines = lines[:2] + lines[start:start + budget - 2]
    print_status_lines(lines + footer, columns)
    sys.stdout.flush()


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
        report = collect_status(jobs_dir, include_job_id=True)
        jobs = report['jobs']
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
        draw(report, selected, details, message, output, full)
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
