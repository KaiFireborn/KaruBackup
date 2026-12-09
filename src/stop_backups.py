"""Stop only scheduled backups holding this checkout's generation lock."""
import fcntl
import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEDULER = ROOT / 'src/run_overdue_backups.py'


class StopError(Exception):
    pass


def lock_holders(checkout):
    result = subprocess.check_output(
        ['lslocks', '--json', '--notruncate', '-o', 'PID,TYPE,MODE,PATH'], text=True, timeout=5,
    )
    return {lock['pid'] for lock in json.loads(result)['locks'] or []
            if lock['type'] == 'FLOCK' and lock['mode'] in ('READ', 'WRITE')
            and lock['path'] == str(checkout / '.generation.lock')
            and isinstance(lock['pid'], int) and lock['pid'] > 0}


def abort_current(checkout=ROOT):
    """Signal verified scheduler owners and wait for them to exit.

    The caller holds the exclusive admission lock so a copy cannot be spawning.
    """
    try:
        _abort_current(checkout.resolve())
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError) as error:
        raise StopError(str(error)) from error


def _abort_current(checkout):
    interpreters = {Path(sys.executable).resolve(), Path('/usr/bin/python3').resolve()}
    pending = set()
    try:
        for pid in lock_holders(checkout):
            try:
                fd = os.pidfd_open(pid)
            except ProcessLookupError:
                continue
            pending.add(fd)
            proc = Path('/proc') / str(pid)
            try:
                args = (proc / 'cmdline').read_bytes().split(b'\0')
                cwd = (proc / 'cwd').resolve(strict=True)
                executable = (proc / 'exe').resolve(strict=True)
                script = (cwd / os.fsdecode(args[1])).resolve() if len(args) >= 3 and args[1] else None
                options = args[2:-1]
                scheduled = not options or (len(options) == 2 and options[0].startswith(b'--due-job=')
                                            and options[1].startswith(b'--ready-fd='))
                if (cwd == checkout and executable in interpreters and script == SCHEDULER and scheduled
                        and pid in lock_holders(checkout)):
                    signal.pidfd_send_signal(fd, signal.SIGTERM)
                    print(f'Requested abort of current run (scheduler {pid}).', flush=True)
                    continue
            except (FileNotFoundError, ProcessLookupError):
                pass
            pending.remove(fd)
            os.close(fd)

        poll = select.poll()
        for fd in pending:
            poll.register(fd, select.POLLIN)
        deadline = time.monotonic() + 10
        while pending:
            ready = poll.poll(max(0, int((deadline - time.monotonic()) * 1000)))
            if not ready:
                raise TimeoutError('A scheduler has not stopped yet; no job files were changed.')
            for fd, _ in ready:
                poll.unregister(fd)
                pending.remove(fd)
                os.close(fd)
    finally:
        for fd in pending:
            os.close(fd)


if __name__ == '__main__':
    try:
        with (ROOT / '.generation-request.lock').open('a') as request:
            fcntl.flock(request, fcntl.LOCK_EX | fcntl.LOCK_NB)
            abort_current()
            with (ROOT / '.generation.lock').open('a') as tree:
                fcntl.flock(tree, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print('No running schedulers remain. Future schedules unchanged.')
    except (StopError, OSError, subprocess.SubprocessError, ValueError, AttributeError) as error:
        sys.exit(f'Could not stop scheduled backups: {error}')
