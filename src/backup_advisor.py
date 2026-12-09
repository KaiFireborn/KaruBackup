"""Report recent backup timings without changing the history or configuration."""
import argparse
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from statistics import median

from backup_log import HISTORY, KEEP_DAYS, KEEP_RUNS, terminal_text
from backup_status import elapsed


def report(path):
    if not path.is_file():
        print('No backup history yet.')
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        if not db.execute('PRAGMA table_info(timings)').fetchone():
            print('No measured backup durations yet; older history has no timings.')
            return
        rows = db.execute('SELECT job, destination, outcome, duration FROM timings '
                          'WHERE finished >= ? ORDER BY rowid DESC LIMIT ?',
                          (int(time.time()) - KEEP_DAYS * 86400, KEEP_RUNS)).fetchall()
    grouped = defaultdict(list)
    for job, destination, outcome, seconds in rows:
        grouped[job, destination].append((outcome, seconds))
    if not grouped:
        print('No recent backup history.')
    for (job, destination), runs in sorted(grouped.items()):
        counts = Counter(result for result, _ in runs)
        samples = [seconds for result, seconds in runs if result == 'success' and seconds is not None]
        print(f'{terminal_text(job)} → {terminal_text(destination)}')
        print('  ' + ', '.join(f'{counts[result]} {result}' for result in ('success', 'failed', 'aborted', 'skipped')))
        if not samples:
            print('  No measured successful durations yet.')
            continue
        typical = median(samples)
        tip = ''
        if len(samples) >= 3:
            if typical <= 180 and max(samples) <= 300:
                tip = '; consider short priority'
            elif typical >= 900:
                tip = '; consider bulk priority'
        print(f'  last {elapsed(round(samples[0]))}, median {elapsed(round(typical))} ({len(samples)} measured){tip}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('history', nargs='?', type=Path, default=Path(__file__).resolve().parents[1] / HISTORY)
    report(parser.parse_args().history)
