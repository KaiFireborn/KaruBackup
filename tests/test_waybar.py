import fcntl
import json
import os
import select
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

MODULE = Path(__file__).resolve().parents[1] / 'extras/waybar/karubackup.py'


class WaybarTests(unittest.TestCase):
    def test_job_becomes_due_without_file_changes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            job = root / 'generated/home'
            job.mkdir(parents=True)
            for name, value in {'copy.sh': '', 'destination.kf': '/backup',
                                'last_executed_on.kf': str(int(time.time())),
                                'exec_every_n_sec.kf': '2'}.items():
                (job / name).write_text(value)
            with subprocess.Popen([sys.executable, MODULE, '--checkout', root],
                                  stdout=subprocess.PIPE, bufsize=0) as stream:
                try:
                    output = stream.stdout
                    assert output is not None
                    for state, text in (('Scheduled', '✓'), ('Due', '◷ 1')):
                        self.assertTrue(select.select([output], [], [], 4)[0], state)
                        frame = json.loads(output.readline())
                        self.assertIn(f'home — {state}', frame['tooltip'])
                        self.assertEqual(frame['text'], text)
                finally:
                    stream.terminate()

    def test_popup_is_a_one_shot_status_report(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            notifier = root / 'notify-send'
            notifier.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            notifier.chmod(0o700)
            result = subprocess.run([sys.executable, MODULE, '--checkout', root, '--popup'],
                                    env=dict(os.environ, PATH=f'{root}:{os.environ["PATH"]}'),
                                    check=True, capture_output=True, text=True, timeout=3)
            self.assertEqual(result.stdout.splitlines(),
                             ['-a', 'KaruBackup', '-u', 'low', '-t', '4000', '--',
                              'KaruBackup', 'No generated jobs'])

    def test_stream_tracks_progress_and_regeneration(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            generated = root / 'generated'
            job = generated / 'Home & notes'
            job.mkdir(parents=True)
            for name, data in {'copy.sh': '#!/bin/bash\n# restic_basic\n',
                               'destination.kf': '/private/backup/',
                               'destination_base.kf': '/private/backup',
                               'exec_every_n_sec.kf': '3600',
                               'last_executed_on.kf': '0'}.items():
                (job / name).write_text(data)
            with subprocess.Popen([sys.executable, MODULE, '--checkout', root],
                                  stdout=subprocess.PIPE, bufsize=0) as stream:
                try:
                    output = stream.stdout
                    assert output is not None

                    def frame():
                        self.assertTrue(select.select([output], [], [], 3)[0], 'no Waybar update')
                        line = output.readline()
                        self.assertTrue(line, 'Waybar stream closed')
                        return json.loads(line)

                    def frame_matching(predicate):
                        for _ in range(4):
                            current = frame()
                            if predicate(current):
                                return current
                        self.fail('No matching Waybar update')

                    idle = frame()
                    self.assertEqual(idle['text'], '◷ 1')
                    self.assertIn('Home &amp; notes', idle['tooltip'])
                    self.assertNotIn('/private/', idle['tooltip'])
                    self.assertFalse(select.select([output], [], [], 0.15)[0])
                    with (job / 'copy.lock').open('w') as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX)
                        sample = job / 'progress.tmp'
                        sample.write_text(json.dumps([os.getpid(), int(time.time()), None, None]))
                        sample.replace(job / 'progress.kf')
                        active = frame_matching(lambda event: event['class'] == 'running')
                        self.assertEqual(active['text'], '⟳')
                        self.assertIn('Running', active['tooltip'])
                        for percent, filled, remaining in ((32, '━━', '───'), (63, '━━━', '──')):
                            sample = job / 'progress.tmp'
                            sample.write_text(json.dumps([os.getpid(), int(time.time()), percent, 30]))
                            sample.replace(job / 'progress.kf')
                            current = frame_matching(lambda event: event['text'].endswith(f' {percent}%'))
                            self.assertEqual(current['text'],
                                             f'<span foreground="#ffd400">{filled}</span>{remaining} {percent}%')
                            self.assertIn('ETA 30s', current['tooltip'])
                        (job / 'progress.kf').unlink()
                    frame_matching(lambda event: event['class'] == 'idle')
                    generated.rename(root / 'previous')
                    generated.mkdir()
                    current = frame_matching(lambda event: 'No generated jobs' in event['tooltip'])
                    self.assertEqual(current['text'], '—')
                    self.assertIn('No generated jobs', current['tooltip'])
                finally:
                    stream.terminate()
