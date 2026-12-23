#!/usr/bin/env python3
"""Stream KaruBackup status to Waybar without polling while idle."""
import argparse
import ctypes
import html
import json
import os
import select
import struct
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CHECKOUT / 'src'))
from backup_status import STALE_AFTER, collect_status

# inotify(7): ignore reads except closes on the scheduler's lock file.
EVENT = struct.Struct('iIII')
CLOSE_WRITE = 0x00000008
CLOSE_READ = 0x00000010
MOVE = 0x00000040 | 0x00000080
CREATE = 0x00000100
DELETE = 0x00000200
SELF_CHANGE = 0x00000400 | 0x00000800
QUEUE_OVERFLOW = 0x00004000
IGNORED = 0x00008000
IS_DIR = 0x40000000
ENTRY_CHANGE = MOVE | CREATE | DELETE
MASK = CLOSE_WRITE | CLOSE_READ | ENTRY_CHANGE | SELF_CHANGE
STATUS_FILES = {b'progress.kf', b'copy.sh', b'last_attempt.kf', b'last_executed_on.kf',
                b'exec_every_n_sec.kf', b'MANUAL_ONLY.kf', b'destination.kf', b'destination_base.kf'}


class JobEvents:
    def __init__(self, checkout):
        self.checkout = checkout
        self.generated = checkout / 'generated'
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.fd = self.libc.inotify_init1(os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), 'Could not initialize inotify')
        self.keys = set()

    def watch(self, path):
        key = self.libc.inotify_add_watch(self.fd, os.fsencode(path), MASK)
        if key < 0 and path.exists():
            raise OSError(ctypes.get_errno(), f'Could not watch {path}')
        return key

    def refresh(self):
        self.root_key = self.watch(self.checkout)
        self.generated_key = self.watch(self.generated)
        keys = {self.root_key, self.generated_key} - {-1}
        for job in self.generated.glob('*'):
            if not job.is_symlink() and job.is_dir():
                key = self.watch(job)
                if key >= 0:
                    keys.add(key)
        for key in self.keys - keys:
            self.libc.inotify_rm_watch(self.fd, key)
        self.keys = keys

    def wait(self, timeout):
        if not select.select([self.fd], [], [], timeout)[0]:
            return True
        data = os.read(self.fd, 65536)
        at = 0
        changed = topology = False
        while at < len(data):
            key, mask, _, size = EVENT.unpack_from(data, at)
            at += EVENT.size
            name = data[at:at + size].rstrip(b'\0')
            at += size
            if (mask & (QUEUE_OVERFLOW | IGNORED | SELF_CHANGE)
                    or (mask & ENTRY_CHANGE and (key == self.root_key and name == b'generated'
                                                 or key == self.generated_key and mask & IS_DIR))):
                topology = True
            elif key not in (self.root_key, self.generated_key):
                # Progress can disappear just before the scheduler closes its lock.
                if name == b'copy.lock' and mask & (CLOSE_WRITE | CLOSE_READ):
                    changed = True
                elif name in STATUS_FILES and not mask & CLOSE_READ:
                    changed = True
        if topology:
            self.refresh()
        return changed or topology


def status_lines(jobs, *, limit, show_idle_jobs=True):
    running = [job for job in jobs if job['state'] == 'Running']
    listed = (running or (jobs if show_idle_jobs else []))[:limit]
    lines = []
    for job in listed:
        progress = f" {job['percent']}%" if job['percent'] is not None else ''
        summary = [f"{job['name']} — {job['state']}{progress}", job['detail']]
        if job.get('last_success'):
            summary.append('Last OK: ' + job['last_success'])
        lines.append(' · '.join(filter(None, summary)))
    if len(running) > limit:
        lines.append(f'+{len(running) - limit} more running')
    counts = Counter(job['state'] for job in jobs if job['state'] != 'Running')
    if counts:
        lines.append(' · '.join(f'{count} {state.lower()}' for state, count in counts.items()))
    if not jobs:
        lines.append('No generated jobs')
    return '\n'.join(lines)


def render(jobs):
    running = [job for job in jobs if job['state'] == 'Running']
    percent = running[0]['percent'] if running else None
    if running:
        if percent is None:
            text = '⟳'
        else:
            filled = 5 if percent == 100 else min(4, (percent + 10) // 20)
            completed = f'<span foreground="#ffd400">{"━" * filled}</span>' if filled else ''
            text = f"{completed}{'─' * (5 - filled)} {percent}%"
        if len(running) > 1:
            text += f' +{len(running) - 1}'
    else:
        states = Counter(job['state'] for job in jobs)
        if states['Retry later'] or states['Unavailable']:
            text = '!'
        elif states['Due']:
            text = f"◷ {states['Due']}"
        else:
            text = '✓' if states['Scheduled'] else '—'
    return {'text': text, 'tooltip': html.escape('KaruBackup\n' + status_lines(jobs, limit=8), quote=False),
            'class': 'running' if running else 'idle'}


def stream(checkout):
    events = JobEvents(checkout)
    try:
        events.refresh()
        previous = None
        while True:
            report = collect_status(events.generated)
            jobs = report['jobs']
            payload = render(jobs)
            if payload != previous:
                print(json.dumps(payload), flush=True)
                previous = payload
            due = [job['due'] for job in jobs if job.get('due') is not None
                   and job['due'] > report['updated']]
            delays = [max(0, min(due) - time.time())] if due else []
            # Recheck active lock holders even if a killed scheduler leaves no event.
            if any(job['state'] == 'Running' for job in jobs):
                delays.append(STALE_AFTER + 1)
            deadline = time.monotonic() + min(delays) if delays else None
            while True:
                remaining = None if deadline is None else deadline - time.monotonic()
                if (remaining is not None and remaining <= 0) or events.wait(remaining):
                    break
    finally:
        os.close(events.fd)


def popup(checkout):
    jobs = collect_status(checkout / 'generated')['jobs']
    body = html.escape(status_lines(jobs, limit=2, show_idle_jobs=False), quote=False)
    subprocess.run(['notify-send', '-a', 'KaruBackup', '-u', 'low', '-t', '4000',
                    '--', 'KaruBackup', body], check=False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkout', type=Path, default=CHECKOUT)
    parser.add_argument('--popup', action='store_true', help='show a short desktop notification')
    args = parser.parse_args()
    try:
        (popup if args.popup else stream)(args.checkout.resolve())
    except (BrokenPipeError, KeyboardInterrupt):
        pass
