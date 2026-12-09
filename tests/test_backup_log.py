import importlib
import sqlite3
import sys
import unittest
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

backup_log = importlib.import_module("backup_log")


class BackupLogTests(unittest.TestCase):
    def test_rclone_transfer_stats_are_output_not_errors(self):
        stats = 'Transferred: 1 MiB / 8 MiB, 12%, 500 KiB/s, ETA 14s\nTransferring:\n * image.bin: 12% / 8 MiB, 500 KiB/s, 14s'
        output, progress = [], []
        status, errors, _ = backup_log.run_copy(
            [sys.executable, '-c', f'import sys; print({stats!r}, file=sys.stderr)'],
            output=output.append, progress=progress.append, kind='rclone_basic',
        )
        self.assertEqual((status, errors), (0, []))
        self.assertEqual(progress, [(12, '14s')])
        self.assertIn('* image.bin: 12% / 8 MiB, 500 KiB/s, 14s', output)

    def test_copy_reports_rsync_progress_without_logging_it_as_an_error(self):
        updates = []
        status, errors, _ = backup_log.run_copy([
            sys.executable, "-c", "print('  128  25%  1.00MB/s  0:00:15', end='\\r')",
        ], progress=updates.append)
        self.assertEqual((status, errors), (0, []))
        self.assertEqual(updates, [(25, "0:00:15")])

    def test_report_handles_an_empty_database(self):
        with TemporaryDirectory() as tmp, patch.object(backup_log, "HISTORY", Path(tmp) / "history.sqlite3"):
            backup_log.HISTORY.touch()
            with redirect_stdout(StringIO()) as output:
                backup_log.show_report()
            self.assertIn("no recent backup runs", output.getvalue())

    def test_report_escapes_terminal_control_characters(self):
        with TemporaryDirectory() as tmp, patch.object(backup_log, "HISTORY", Path(tmp) / "history.sqlite3"):
            for _ in range(2):
                backup_log.record_run(Path(tmp) / "test-job", 1, [], ["problem\x1b.txt"])
            with redirect_stdout(StringIO()) as output:
                backup_log.show_report()
            self.assertIn(r"2x problem\x1b.txt", output.getvalue())
            self.assertNotIn("\x1b", output.getvalue())

    def test_run_history_drops_old_and_excess_entries(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE runs (finished INTEGER)")
            db.executemany("INSERT INTO runs VALUES (?)", [(0,), (99,), (100,), (101,)])
            with patch.object(backup_log, "KEEP_RUNS", 3), patch.object(backup_log, "KEEP_DAYS", 1):
                backup_log.prune_runs(db, 86401)
                self.assertEqual(db.execute("SELECT finished FROM runs").fetchall(), [(99,), (100,), (101,)])
                db.execute("INSERT INTO runs VALUES (102)")
                backup_log.prune_runs(db, 86401)
            self.assertEqual(db.execute("SELECT finished FROM runs").fetchall(), [(100,), (101,), (102,)])

    def test_error_excerpt_is_bounded(self):
        status, errors, files = backup_log.run_copy([
            sys.executable, "-c",
            ("import sys; print('x' * 200000, file=sys.stderr); "
             "[print(f'error {i}', file=sys.stderr) for i in range(50)]; sys.exit(4)"),
        ])
        self.assertEqual(status, 4)
        self.assertEqual(len(errors), backup_log.ERROR_LINES)
        self.assertEqual(errors[-1], "error 49")
        self.assertEqual(files, [])
