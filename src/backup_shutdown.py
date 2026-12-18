import os
import subprocess
from contextlib import contextmanager

SHUTDOWN = 77


class ShutdownRequested(SystemExit):
    pass


@contextmanager
def watch_shutdown():
    try:
        monitor = subprocess.Popen(
            ['stdbuf', '-oL', 'gdbus', 'monitor', '--system', '--dest',
             'org.freedesktop.login1', '--object-path', '/org/freedesktop/login1'],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    except OSError:
        yield lambda: None
        return
    assert monitor.stdout is not None
    fd = monitor.stdout.fileno()
    os.set_blocking(fd, False)
    pending = b''

    def check():
        nonlocal pending
        try:
            data = os.read(fd, 4096)
        except BlockingIOError:
            return
        *lines, pending = (pending + data).split(b'\n')
        pending = pending[-1024:]
        if any(b'org.freedesktop.login1.Manager.PrepareForShutdown (true,)' in line for line in lines):
            raise ShutdownRequested(SHUTDOWN)

    try:
        try:
            state = subprocess.run(
                ['busctl', '--system', '--timeout=1s', 'get-property', 'org.freedesktop.login1',
                 '/org/freedesktop/login1', 'org.freedesktop.login1.Manager', 'PreparingForShutdown'],
                capture_output=True, timeout=1, check=False,
            )
            if state.returncode == 0 and state.stdout.strip() == b'b true':
                raise ShutdownRequested(SHUTDOWN)
        except (OSError, subprocess.TimeoutExpired):
            pass
        yield check
    finally:
        monitor.stdout.close()
        if monitor.poll() is None:
            monitor.kill()
        monitor.wait()
