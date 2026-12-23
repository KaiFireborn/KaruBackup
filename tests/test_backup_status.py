import fcntl
import importlib
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
status = importlib.import_module('backup_status')


class StatusTests(unittest.TestCase):
    def test_reset_marker_recovers_success_for_matching_destination(self):
        from backup_log import record_run
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'generated/job'
            folder.mkdir(parents=True)
            for name, value in {'copy.sh': '', 'destination.kf': '/backup/',
                                'exec_every_n_sec.kf': '3600', 'last_executed_on.kf': '0'}.items():
                (folder / name).write_text(value)
            with patch('backup_log.HISTORY', root / 'history.sqlite3'):
                record_run(folder, 0, [], [])
                report = status.collect_status(folder.parent)
                job = report['jobs'][0]
                self.assertEqual(job['state'], 'Due')
                self.assertTrue(job['last_success'].startswith('Today '), job)
                (folder / 'destination.kf').write_text('/different/')
                self.assertEqual(status.collect_status(folder.parent)['jobs'][0]['last_success'], 'Never')

    def test_malformed_metadata_does_not_hide_other_jobs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('healthy', 'bad-time', 'bad-target'):
                job = root / name
                job.mkdir()
                for file, text in {'copy.sh': '', 'destination.kf': '/backup/',
                                   'exec_every_n_sec.kf': '3600', 'last_executed_on.kf': '0'}.items():
                    (job / file).write_text(text)
            (root / 'bad-time/last_executed_on.kf').write_text('9' * 30)
            (root / 'bad-target/destination_base.kf').write_bytes(b'\xff')
            self.assertEqual({job['name']: job['state'] for job in status.collect_status(root)['jobs']},
                             {'healthy': 'Due', 'bad-time': 'Unavailable', 'bad-target': 'Unavailable'})

    def test_job_columns_align_and_only_running_progress_is_colored(self):
        jobs = [{'name': '日本語', 'kind': 'restic', 'state': 'Running', 'percent': 50, 'detail': 'first detail', 'destination': '/backup/', 'target': 'Expansion'},
                {'name': 'plain_copy', 'kind': 'naive rsync', 'state': 'Due', 'percent': None, 'detail': 'second detail', 'destination': ''}]
        with (patch.object(status, 'collect_status', return_value={'updated': 0, 'jobs': jobs}),
              patch.object(status.shutil, 'get_terminal_size', return_value=os.terminal_size((120, 24))),
              patch.object(status, 'color', side_effect=lambda text, code: f'<{code}>{text}</>' if code else text),
              redirect_stdout(StringIO()) as out):
            status.show_status()
        rendered = out.getvalue().splitlines()
        first, second = [line for line in rendered if ' detail' in line]
        self.assertTrue(first.startswith('  日本語'))
        self.assertIn('<36>━━━━━', first)
        self.assertIn('Expansion', first)
        self.assertNotIn('[restic]', first)
        import re
        from unicodedata import east_asian_width

        def column(line, label):
            prefix = re.sub(r'<[^>]*>', '', line).split(label, 1)[0]
            return sum(2 if east_asian_width(char) in ('W', 'F') else 1 for char in prefix)

        self.assertEqual(column(first, 'first detail'), column(second, 'second detail'))

    def test_reports_backup_kind_in_json_and_terminal(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for mode in ('restic_basic', 'rsync_remote', 'rclone_basic', 'custom'):
                folder = root / mode
                folder.mkdir()
                for name, text in {'copy.sh': f'#!/bin/bash\n# {mode}\n', 'destination.kf': '/backup/',
                                   'exec_every_n_sec.kf': '3600', 'last_executed_on.kf': '0'}.items():
                    (folder / name).write_text(text)
            command = [sys.executable, Path(__file__).resolve().parents[1] / 'src/backup_status.py', '--jobs-dir', tmp]
            report = json.loads(subprocess.check_output([*command, '--json'], text=True))
            self.assertEqual({job['kind'] for job in report['jobs']}, {'restic', 'naive rsync', 'naive rclone', 'custom'})
            self.assertTrue(all(job['percent'] is None and job['eta'] is None for job in report['jobs']))
            table = subprocess.check_output(command, text=True)
            self.assertIn('Destination', table)
            self.assertIn(' restic', table)

    def test_scheduled_jobs_are_listed_by_next_run(self):
        with TemporaryDirectory() as tmp, patch.object(status.time, 'time', return_value=5000):
            root = Path(tmp)
            for name, last_success in [('a_later', '4000'), ('z_sooner', '3000')]:
                folder = root / name
                folder.mkdir()
                for file, text in {'copy.sh': '', 'destination.kf': '/backup/',
                                   'exec_every_n_sec.kf': '3600', 'last_executed_on.kf': last_success}.items():
                    (folder / file).write_text(text)
            self.assertEqual([job['name'] for job in status.collect_status(root)['jobs']], ['z_sooner', 'a_later'])

    def test_lock_probe_does_not_take_an_idle_job_lock(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / 'copy.lock').touch()
            with patch.object(fcntl, 'flock', side_effect=AssertionError('viewer must not take locks')):
                self.assertFalse(status.is_running(folder))

    def test_small_terminal_frame_keeps_refresh_clock_visible(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / ('job' * 30)
            folder.mkdir()
            for name, text in {'copy.sh': '', 'destination.kf': '/very-long/' * 30,
                               'exec_every_n_sec.kf': '3600', 'last_executed_on.kf': '0'}.items():
                (folder / name).write_text(text)
            with (folder / 'copy.lock').open('w') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with (patch.object(status, 'JOB_DIR', folder.parent),
                      patch.object(status.shutil, 'get_terminal_size', return_value=os.terminal_size((80, 4))),
                      patch.dict(os.environ, {'NO_COLOR': '1'}), redirect_stdout(StringIO()) as out,
                      patch.object(out, 'isatty', return_value=True)):
                    status.show_status()
            lines = out.getvalue().splitlines()
            self.assertLessEqual(len(lines), 4)
            self.assertTrue(all(len(line) < 80 for line in lines))
            self.assertIn('updated', lines[0])

    def test_locked_job_without_progress_is_running(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'generated/job'
            folder.mkdir(parents=True)
            (folder / 'copy.sh').touch()
            (folder / 'destination.kf').write_text('/backup/')
            (folder / 'exec_every_n_sec.kf').write_text('3600')
            (folder / 'last_executed_on.kf').write_text('0')
            with (folder / 'copy.lock').open('w') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                info = os.fstat(lock.fileno())
                key = (os.major(info.st_dev), os.minor(info.st_dev), info.st_ino)
                with (patch.object(status, 'JOB_DIR', folder.parent),
                      patch.object(status, 'active_locks', return_value={key}),
                      redirect_stdout(StringIO()) as out):
                    status.show_status()
                self.assertIn('Running (1)', out.getvalue())
                self.assertIn('no progress sample yet', out.getvalue())

    def test_running_job_distinguishes_old_scripts_from_missing_samples(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            script = folder / 'copy.sh'
            script.write_text('#!/bin/bash\n# restic_basic\nrestic backup /source\n')
            self.assertEqual(status.running_detail(folder, 160), 'progress not enabled in this script')
            script.write_text('#!/bin/bash\n# restic_basic\nRESTIC_PROGRESS_FPS=1 restic --json backup /source\n')
            self.assertEqual(status.running_detail(folder, 160), 'no progress sample yet')

    def test_full_transfer_is_not_job_completion(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            sample = folder / 'progress.kf'
            sample.write_text(f'[{os.getpid()}, 100, 100, "0s"]')
            os.utime(sample, (110, 110))
            detail, percent, eta = status.running_progress(folder, 111)
            self.assertIn('transfer at 100%, job still running', detail)
            self.assertEqual((percent, eta), (None, None))

    def test_old_sample_does_not_show_an_eta(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            sample = folder / 'progress.kf'
            sample.write_text(f'[{os.getpid()}, 100, 40, 20]')
            os.utime(sample, (100, 100))
            with (folder / 'copy.lock').open('w') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertIn('last progress', status.running_detail(folder, 160))
                self.assertNotIn('ETA', status.running_detail(folder, 160))
