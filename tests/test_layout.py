import os
import pty
import select
import shutil
import signal
import subprocess
import sys
import termios
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


class LayoutTests(unittest.TestCase):
    def test_generator_help_does_not_require_a_virtualenv(self):
        with TemporaryDirectory() as tmp:
            checkout = Path(tmp)
            shutil.copy2(ROOT / 'start_generate.sh', checkout)
            shutil.copytree(ROOT / 'src', checkout / 'src')
            result = subprocess.run(['bash', checkout / 'start_generate.sh', '--help'],
                                    capture_output=True, text=True, check=True)
            self.assertIn('--abort-running', result.stdout)
            self.assertEqual(result.stderr, '')

    def test_watch_arrows_show_selected_job_details(self):
        with TemporaryDirectory() as tmp:
            checkout = Path(tmp)
            shutil.copytree(ROOT / 'src', checkout / 'src')
            for script in ('watch_backup_status.sh', 'run_overdue_backups.py'):
                shutil.copy2(ROOT / script, checkout)
            jobs = checkout / 'generated'
            jobs.mkdir()
            for name in ('alpha', 'beta'):
                job = jobs / name
                job.mkdir()
                for filename, text in {'copy.sh': '#!/bin/sh\necho fixture-output\nexec sleep 60\n', 'destination.kf': '/backup/' + name,
                                       'last_executed_on.kf': '0', 'exec_every_n_sec.kf': '1'}.items():
                    (job / filename).write_text(text)
                (job / 'copy.sh').chmod(0o700)
            master, slave = pty.openpty()
            try:
                with subprocess.Popen([checkout / 'watch_backup_status.sh'],
                                      stdin=slave, stdout=slave, stderr=slave) as watch:
                    try:
                        def expect(*texts):
                            data = b''
                            deadline = time.monotonic() + 3
                            while not all(text in data for text in texts):
                                self.assertTrue(select.select([master], [], [], max(0, deadline - time.monotonic()))[0], data)
                                data += os.read(master, 4096)
                            self.assertNotIn(b'\x1b[2J', data)
                            return data
                        expect(b'\x1b[1;33mDue (2)\x1b[0m', b'Job', b'> alpha')
                        os.write(master, b'\x1b[B\x1b[C')
                        expect(b'Recent output', b'No output recorded for this job.')
                        os.write(master, b'r\r')
                        expect(b'Run now: beta? Enter to confirm.')
                        # A pasted Enter from the same input batch is not confirmation.
                        time.sleep(0.25)
                        self.assertFalse((jobs / 'beta/active-run.kf').exists())
                        script = jobs / 'beta/copy.sh'
                        replacement = script.with_suffix('.new')
                        shutil.copy2(script, replacement)
                        replacement.replace(script)
                        os.write(master, b'\r')
                        expect(b'could not start or did not complete')
                        self.assertFalse((jobs / 'beta/run-output.kf').exists())
                        os.write(master, b'r')
                        expect(b'Run now: beta? Enter to confirm.')
                        os.write(master, b'\r')
                        expect(b'fixture-output')
                        self.assertTrue((jobs / 'beta/active-run.kf').exists())
                        os.write(master, b'a')
                        expect(b'Abort current run: beta? Enter to confirm.')
                        self.assertFalse(list((jobs / 'beta').glob('.abort-*')))
                        os.write(master, b'\r')
                        expect(b'Current run aborted; schedule unchanged.')
                        self.assertFalse((jobs / 'beta/active-run.kf').exists())
                        self.assertFalse(list((jobs / 'beta').glob('.abort-*')))
                        self.assertEqual((jobs / 'beta/last_executed_on.kf').read_text(), '0')
                        self.assertFalse((jobs / 'alpha/run-output.kf').exists())
                        os.write(master, b'q')
                        self.assertEqual(watch.wait(timeout=2), 0)
                        expect(b'\x1b[?25h\x1b[?1049l')
                    finally:
                        if watch.poll() is None:
                            watch.terminate()
            finally:
                os.close(master)
                os.close(slave)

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
        self.check_watch_exit(b'q', 0)

    def test_watch_restores_terminal_on_sigterm(self):
        self.check_watch_exit(None, 128 + signal.SIGTERM)

    def check_watch_exit(self, key, expected_status):
        with TemporaryDirectory() as tmp:
            master, slave = pty.openpty()
            try:
                original = termios.tcgetattr(slave)
                with subprocess.Popen([ROOT / 'watch_backup_status.sh', '--jobs-dir', tmp],
                                      stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as watch:
                    assert watch.stdout is not None
                    try:
                        self.assertTrue(select.select([watch.stdout], [], [], 3)[0])
                        self.assertIn(b'KaruBackup', watch.stdout.readline())
                        if key is None:
                            watch.terminate()
                        else:
                            os.write(master, key)
                        self.assertEqual(watch.wait(timeout=1), expected_status)
                        self.assertEqual(termios.tcgetattr(slave), original)
                    finally:
                        if watch.poll() is None:
                            watch.terminate()
            finally:
                os.close(master)
                os.close(slave)
