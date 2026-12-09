import os
import pty
import select
import shutil
import subprocess
import sys
import time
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

    @unittest.skipUnless(shutil.which('lslocks') and hasattr(os, 'pidfd_open'), 'requires Linux pidfds and lslocks')
    def test_stop_only_interrupts_the_scheduler_in_its_checkout(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            running = []
            try:
                for name in ('target', 'other'):
                    checkout = root / name
                    job = checkout / 'generated/job'
                    job.mkdir(parents=True)
                    shutil.copytree(ROOT / 'src', checkout / 'src')
                    for file in ('last_executed_on.kf', 'exec_every_n_sec.kf'):
                        (job / file).write_text('0')
                    script = job / 'copy.sh'
                    script.write_text('#!/bin/sh\nprintf "%s\\n" "$$" > ready\nexec sleep 60\n')
                    script.chmod(0o700)
                    running.append(subprocess.Popen([sys.executable, checkout / 'src/run_overdue_backups.py'],
                                                    cwd=checkout, stdout=subprocess.DEVNULL))
                for _ in range(100):
                    if all((root / name / 'ready').exists() for name in ('target', 'other')):
                        break
                    time.sleep(0.03)
                else:
                    self.fail('Fixture schedulers did not launch copies')
                stop = [sys.executable, root / 'target/src/stop_backups.py']
                target_pid = int((root / 'target/ready').read_text())
                subprocess.run(stop, cwd=root, check=True, timeout=15)
                self.assertEqual(running[0].wait(timeout=2), 0)
                self.assertFalse(Path(f'/proc/{target_pid}').exists())
                self.assertIsNone(running[1].poll())
                self.assertFalse((root / 'target/generated/job/progress.kf').exists())
                subprocess.run(stop, cwd=root, check=True, timeout=5)
            finally:
                for process in running:
                    if process.poll() is None:
                        process.terminate()
                    process.wait(timeout=5)

    def test_watch_quits_on_q_without_enter(self):
        with TemporaryDirectory() as tmp:
            master, slave = pty.openpty()
            try:
                with subprocess.Popen([ROOT / 'watch_backup_status.sh', '--jobs-dir', tmp],
                                      stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as watch:
                    assert watch.stdout is not None
                    try:
                        self.assertTrue(select.select([watch.stdout], [], [], 3)[0])
                        self.assertIn(b'KaruBackup', watch.stdout.readline())
                        os.write(master, b'q')
                        self.assertEqual(watch.wait(timeout=1), 0)
                    finally:
                        if watch.poll() is None:
                            watch.terminate()
            finally:
                os.close(master)
                os.close(slave)
