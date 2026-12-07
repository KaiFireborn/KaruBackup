import fcntl
import importlib
import os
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
                self.assertIn('waiting for progress', out.getvalue())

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
