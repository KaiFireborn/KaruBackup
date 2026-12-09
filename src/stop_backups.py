"""Abort in-progress scheduled backups for this checkout without changing schedules."""
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]


def lock_holders():
    result = subprocess.check_output(
        ['lslocks', '--json', '--notruncate', '-o', 'PID,TYPE,MODE,PATH'], text=True,
    )
    return {lock['pid'] for lock in json.loads(result)['locks'] or []
            if lock['type'] == 'FLOCK' and lock['mode'] == 'READ'
            and lock['path'] == str(ROOT / '.generation.lock')}


def abort_current():
    pending = {}
    try:
        for pid in lock_holders():
            try:
                fd = os.pidfd_open(pid)
            except ProcessLookupError:
                continue
            pending[fd] = pid
            proc = Path('/proc') / str(pid)
            try:
                args = (proc / 'cmdline').read_bytes().split(b'\0')
                cwd = (proc / 'cwd').resolve(strict=True)
                script = (cwd / os.fsdecode(args[1])).resolve() if len(args) > 1 else None
                if cwd != ROOT or script != ROOT / 'src/run_overdue_backups.py' or pid not in lock_holders():
                    os.close(fd)
                    del pending[fd]
                    continue
                signal.pidfd_send_signal(fd, signal.SIGTERM)
                print(f'Requested abort of current run (scheduler {pid}).')
            except (FileNotFoundError, ProcessLookupError):
                os.close(fd)
                del pending[fd]
        if not pending:
            print('No in-progress scheduled backups to abort in this checkout.')
            return 0
        poll = select.poll()
        for fd in pending:
            poll.register(fd, select.POLLIN)
        deadline = time.monotonic() + 10
        while pending:
            ready = poll.poll(max(0, int((deadline - time.monotonic()) * 1000)))
            if not ready:
                print('An abort is still in progress; check again before regenerating.', file=sys.stderr)
                return 1
            for fd, _ in ready:
                poll.unregister(fd)
                os.close(fd)
                del pending[fd]
        print('In-progress runs aborted. Future schedules unchanged.')
        return 0
    finally:
        for fd in pending:
            os.close(fd)


if __name__ == '__main__':
    try:
        sys.exit(abort_current())
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError) as error:
        sys.exit(f'Could not abort scheduled backups: {error}')
