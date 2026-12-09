"""Per-run abort requests and a bounded output tail for the interactive viewer."""
import json
import os
import time
import uuid
from collections import deque
from contextlib import contextmanager
from pathlib import Path

from backup_log import terminal_text

TAIL_LINES = 20
LINE_LIMIT = 400


def job_revision(folder):
    script = (folder / 'copy.sh').stat()
    return f'{script.st_dev}:{script.st_ino}:{script.st_ctime_ns}'


class RunAborted(Exception):
    pass


class RunControl:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.token = uuid.uuid4().hex
        self.request = self.folder / f'.abort-{self.token}'
        self.active = self.folder / 'active-run.kf'
        self.tail = deque(maxlen=TAIL_LINES)
        self.next_flush = 0.0
        self.next_check = 0.0
        self.dirty = False

    @contextmanager
    def publish(self):
        self.write('active-run.kf', self.token)
        self.write('run-output.kf', '')
        try:
            yield self
        finally:
            for path in (self.active, self.request):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    def write(self, name, text):
        path = self.folder / name
        temp = path.with_suffix('.tmp')
        try:
            fd = os.open(temp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as out:
                out.write(text)
            temp.replace(path)
        except OSError:
            pass

    def output(self, line):
        if line.startswith('{"message_type":"status"'):
            try:
                info = json.loads(line)
                files = info.get('current_files') or []
                if not files:
                    return
                line = 'Current: ' + ', '.join(str(path)[:160] for path in files[:3])
            except (TypeError, ValueError, AttributeError):
                return
        self.tail.append(terminal_text(line[:LINE_LIMIT])[:LINE_LIMIT])
        self.dirty = True

    def tick(self):
        now = time.monotonic()
        if now >= self.next_check:
            self.next_check = now + 0.5
            if self.request.exists():
                raise RunAborted
        if self.dirty and now >= self.next_flush:
            self.flush()
            self.next_flush = now + 1

    def flush(self):
        self.write('run-output.kf', '\n'.join(self.tail))
        self.dirty = False


def active_token(folder):
    try:
        token = (folder / 'active-run.kf').read_text(encoding='utf-8').strip()
    except (OSError, ValueError):
        return None
    return token if len(token) == 32 and all(c in '0123456789abcdef' for c in token) else None


def request_abort(folder, token):
    if token is None or active_token(folder) != token:
        return False
    path = folder / f'.abort-{token}'
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    if active_token(folder) != token:
        path.unlink(missing_ok=True)
        return False
    return True
