import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


class LayoutTests(unittest.TestCase):
    def test_existing_cron_entry_works_with_code_in_src(self):
        self.assertTrue((ROOT / '.src/run_overdue_backups.py').is_file())
        with TemporaryDirectory() as tmp:
            (Path(tmp) / 'generated').mkdir()
            subprocess.run([sys.executable, ROOT / 'run_overdue_backups.py'], cwd=tmp, check=True)

    def test_watch_shortcut_runs_from_another_directory(self):
        with TemporaryDirectory() as tmp:
            result = subprocess.check_output([ROOT / 'backup_status_watch.sh', '--help'], cwd=tmp, text=True)
        self.assertIn('--watch', result)
