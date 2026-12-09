import os
import pty
import select
import signal
import subprocess
import sys
import termios
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


class LayoutTests(unittest.TestCase):
    def test_existing_cron_entry_works_with_code_in_src(self):
        self.assertTrue((ROOT / 'src/run_overdue_backups.py').is_file())
        with TemporaryDirectory() as tmp:
            (Path(tmp) / 'generated').mkdir()
            subprocess.run([sys.executable, ROOT / 'run_overdue_backups.py'], cwd=tmp, check=True)

    def test_watch_shortcut_runs_from_another_directory(self):
        with TemporaryDirectory() as tmp:
            result = subprocess.check_output([ROOT / 'watch_backup_status.sh', '--help'], cwd=tmp, text=True)
        self.assertIn('--watch', result)

    def test_watch_quits_on_q_without_enter(self):
        self.check_watch_exit(b'q', 0)

    def test_watch_restores_terminal_on_sigterm(self):
        self.check_watch_exit(None, 128 + signal.SIGTERM)

    def check_watch_exit(self, key, expected_status):
        with TemporaryDirectory() as tmp:
            master, slave = pty.openpty()
            try:
                original = termios.tcgetattr(slave)
                with subprocess.Popen([ROOT / 'watch_backup_status.sh', '--jobs-dir', tmp],
                                      stdin=slave, stdout=slave, stderr=slave) as watch:
                    try:
                        with os.fdopen(os.dup(master), 'rb') as output:
                            self.assertTrue(select.select([output], [], [], 3)[0])
                            self.assertIn(b'KaruBackup', output.readline())
                        if key is None:
                            watch.terminate()
                        else:
                            os.write(master, key)
                        exit_status = watch.wait(timeout=1)
                        self.assertEqual(termios.tcgetattr(slave), original)
                        self.assertEqual(exit_status, expected_status)
                    finally:
                        if watch.poll() is None:
                            watch.terminate()
            finally:
                os.close(master)
                os.close(slave)
