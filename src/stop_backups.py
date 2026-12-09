"""Stop current scheduled copies for this checkout without disabling cron."""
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


def stop_current():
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
                print(f'Asked scheduler {pid} to stop.')
            except (FileNotFoundError, ProcessLookupError):
                os.close(fd)
                del pending[fd]
        if not pending:
            print('No scheduled backups running in this checkout.')
            return 0
        poll = select.poll()
        for fd in pending:
            poll.register(fd, select.POLLIN)
        deadline = time.monotonic() + 10
        while pending:
            ready = poll.poll(max(0, int((deadline - time.monotonic()) * 1000)))
            if not ready:
                print('A scheduler is still stopping; check again before regenerating.', file=sys.stderr)
                return 1
            for fd, _ in ready:
                poll.unregister(fd)
                os.close(fd)
                del pending[fd]
        print('Scheduled runs stopped. Cron is still enabled.')
        return 0
    finally:
        for fd in pending:
            os.close(fd)


if __name__ == '__main__':
    try:
        sys.exit(stop_current())
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError) as error:
        sys.exit(f'Could not stop scheduled backups: {error}')
