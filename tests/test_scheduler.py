import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from backup_schedule import worker_slot


class SchedulerTests(unittest.TestCase):
    def test_distinct_tags_do_not_allow_overlapping_writes_and_reads(self):
        with TemporaryDirectory() as tmp:
            generated = Path(tmp)
            (generated / 'scheduler.json').write_text('{"max_parallel": 2}')
            reader = generated / 'reader'
            writer = generated / 'writer'
            for job in (reader, writer):
                job.mkdir()
                (job / 'schedule.json').write_text(json.dumps({'priority': 'short', 'resources': [job.name]}))
            (reader / 'source.kf').write_text('/twin')
            (reader / 'destination.kf').write_text('/backup/twin')
            (writer / 'source.kf').write_text('/mnt/supernote')
            (writer / 'destination.kf').write_text('/twin/Backups/Supernote')
            with worker_slot(reader) as reading, worker_slot(writer) as writing:
                self.assertTrue(reading)
                self.assertFalse(writing)
            with worker_slot(writer) as writing:
                self.assertTrue(writing)

    def test_short_job_overlaps_bulk_but_shared_resource_waits(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            generated = root / 'generated'
            generated.mkdir()
            (generated / 'scheduler.json').write_text('{"max_parallel": 2}')
            for name, priority, resource in [('alpha', 'bulk', 'judgment'), ('beta', 'short', 'usb'),
                                             ('gamma', 'bulk', 'judgment')]:
                folder = generated / name
                folder.mkdir()
                (folder / 'source.kf').write_text(f'/source/{name}')
                (folder / 'destination.kf').write_text(f'/backup/{name}')
                (folder / 'schedule.json').write_text(json.dumps({'priority': priority, 'resources': [resource]}))
                (folder / 'last_executed_on.kf').write_text('0')
                (folder / 'exec_every_n_sec.kf').write_text('3600')
                copy = folder / 'copy.sh'
                copy.write_text('#!/bin/sh\n' +
                                ('while [ ! -e alpha.started ]; do sleep .05; done\n' if name == 'beta' else '') +
                                f'touch {name}.started\n' +
                                ('while [ ! -e release ]; do sleep .05; done\n' if name == 'alpha' else ''))
                copy.chmod(0o700)
                stamp = folder / 'remember_current_timestamp.sh'
                stamp.write_text('#!/bin/sh\ndate +%s > "$(dirname "$0")/last_executed_on.kf"\n')
                stamp.chmod(0o700)
            notifier = root / 'notify-send'
            notifier.write_text('#!/bin/sh\nexit 0\n')
            notifier.chmod(0o700)
            env = dict(os.environ, PATH=str(root) + ':' + os.environ['PATH'])
            cmd = [sys.executable, ROOT / 'src/run_overdue_backups.py']
            with subprocess.Popen(cmd, cwd=root, env=env, stdout=subprocess.DEVNULL) as runner:
                try:
                    deadline = time.monotonic() + 3
                    while not all((root / f'{name}.started').is_file() for name in ('alpha', 'beta')):
                        self.assertLess(time.monotonic(), deadline, 'short and bulk did not overlap')
                        time.sleep(.025)
                    self.assertFalse((root / 'gamma.started').exists())
                    subprocess.run(cmd, cwd=root, env=env, check=True, timeout=2, capture_output=True)
                    self.assertFalse((root / 'gamma.started').exists())
                    # A manually requested short job still cannot share Judgment.
                    gamma = generated / 'gamma'
                    (gamma / 'schedule.json').write_text('{"priority":"short","resources":["judgment"]}')
                    (gamma / 'MANUAL_ONLY.kf').touch()
                    with subprocess.Popen(cmd + ['--run-job=gamma'], cwd=root, env=env,
                                          stdout=subprocess.PIPE, text=True) as manual:
                        try:
                            time.sleep(.25)
                            self.assertIsNone(manual.poll(), 'busy manual request exited instead of waiting')
                            self.assertFalse((root / 'gamma.started').exists())
                            (root / 'release').touch()
                            output, _ = manual.communicate(timeout=8)
                            self.assertEqual(manual.returncode, 0, output)
                        finally:
                            if manual.poll() is None:
                                manual.terminate()
                finally:
                    (root / 'release').touch()
                    runner.wait(timeout=8)
                self.assertTrue((root / 'gamma.started').exists())
