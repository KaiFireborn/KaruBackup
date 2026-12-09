"""Checkout-wide admission for scheduled and manual backup workers."""
import fcntl
import json
import os
import re
from contextlib import ExitStack, contextmanager
from pathlib import Path

BUSY = 76
PRIORITIES = ('short', 'normal', 'bulk')


def parallel_limit(generated):
    path = Path(generated) / 'scheduler.json'
    try:
        value = json.loads(path.read_text()).get('max_parallel', 1)
    except FileNotFoundError:
        return 1
    if type(value) is not int or not 1 <= value <= 8:
        raise ValueError('scheduler.max_parallel must be an integer from 1 to 8')
    return value


def schedule(data):
    priority = data.get('priority', 'normal')
    resources = data.get('resources', [])
    if priority not in PRIORITIES or not isinstance(resources, list) or any(
        not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9_-]+', name) for name in resources
    ):
        raise ValueError('invalid job priority or resources')
    return {'priority': priority, 'resources': resources}


def job_schedule(folder):
    try:
        return schedule(json.loads((Path(folder) / 'schedule.json').read_text()))
    except FileNotFoundError:
        return schedule({})


def endpoint(path):
    if not path:
        return None
    path = path.removeprefix('rclone:').removeprefix('sftp:')
    prefix, sep, relative = path.partition(':')
    if sep and '/' not in prefix:
        return prefix, os.path.normpath('/' + relative.lstrip('/'))
    return '', os.path.realpath(path)


def overlaps(a, b):
    return bool(a and b and a[0] == b[0] and os.path.commonpath((a[1], b[1])) in (a[1], b[1]))


def conflicts(job, other):
    if not job['write'] or not other['write'] or not job['read'] or not other['read']:
        return True
    if not job['resources'] or not other['resources'] or set(job['resources']) & set(other['resources']):
        return True
    return any(overlaps(a, b) for a, b in ((job['write'], other['write']),
                                         (job['write'], other['read']), (job['read'], other['write'])))


def take_lock(file):
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def worker_slot(folder):
    folder = Path(folder)
    limit = parallel_limit(folder.parent)
    job = job_schedule(folder)
    for field, filename in [('read', 'source.kf'), ('write', 'destination.kf')]:
        try:
            job[field] = endpoint((folder / filename).read_text())
        except FileNotFoundError:
            job[field] = None
    with ExitStack() as slots:
        free = []
        active = []
        with (folder.parent / '.admission.lock').open('a') as admission:
            fcntl.flock(admission, fcntl.LOCK_EX)
            for index in range(limit):
                slot = (folder.parent / f'.worker-{index}.lock').open('a+')
                slots.enter_context(slot)
                if take_lock(slot):
                    free.append(slot)
                else:
                    slot.seek(0)
                    active.append(json.load(slot))
            priority = job['priority']
            reserved = limit > 1 and priority != 'short' and sum(
                other['priority'] != 'short' for other in active) >= limit - 1
            bulk_busy = priority == 'bulk' and any(other['priority'] == 'bulk' for other in active)
            chosen = free[0] if free and not reserved and not bulk_busy and not any(
                conflicts(job, other) for other in active) else None
            if chosen:
                chosen.seek(0)
                chosen.truncate()
                json.dump(job, chosen)
                chosen.flush()
            for slot in free:
                if slot is not chosen:
                    slot.close()
        yield chosen is not None
