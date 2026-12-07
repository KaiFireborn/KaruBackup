import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from generate_jobs_from_json import processJob

ROOT = Path(__file__).resolve().parents[1]


class JobTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix="karubackup test ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.root)
        shutil.copytree(ROOT / "templates", "templates")
        self.source = self.root / "source's files"
        self.source.mkdir()
        (self.source / "notes").write_text("backup me")
        (self.source / "skip").write_text("skip me")
        self.job = {
            "description": "Test backup",
            "category": "test",
            "source": {
                "mountpoint": "/",
                "path_from_mountpoint": str(self.source).lstrip("/"),
                "check_if_mounted": False,
                "explicit_exclude": ["skip"],
            },
            "remote": {
                "mountpoint": "/",
                "path_from_mountpoint": str(self.root / "backup").lstrip("/") + "/",
                "check_if_mounted": False,
            },
            "precommand": "",
            "postcommand": "",
            "trigger": {"unit": "hour", "every_n_units": 1},
            "style": {"mode": "rsync_basic"},
        }
        self.generated = self.root / "generated" / "test-job"
        self.destination = self.root / "backup" / "test" / "test-job"
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        notify = bin_dir / "notify-send"
        notify.write_text("#!/bin/sh\nexit 1\n")
        notify.chmod(0o700)
        env = patch.dict(os.environ, {"PATH": f"{bin_dir}:{os.environ['PATH']}"})
        env.start()
        self.addCleanup(env.stop)

    def runOverdue(self):
        return subprocess.run(
            [sys.executable, ROOT / "run_overdue_backups.py"],
            capture_output=True, text=True, check=True,
        )

    @unittest.skipUnless(shutil.which("rsync"), "requires rsync")
    def test_rsync_copies_with_spaces_and_ignores_notification_failure(self):
        processJob("test-job", self.job)
        result = subprocess.run([self.generated / "copy.sh"], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.destination / "notes").read_text(), "backup me")
        self.assertFalse((self.destination / "skip").exists())

    def test_failed_copy_stays_overdue_even_with_successful_notifications(self):
        notify = self.root / "bin" / "notify-send"
        notify.write_text("#!/bin/sh\nexit 0\n")
        self.job["source"]["path_from_mountpoint"] = "tmp/"
        self.job["remote"]["path_from_mountpoint"] = "tmp/"
        self.job["style"] = {"mode": "custom", "main_command": "false"}
        self.job["postcommand"] = "touch post-ran"
        processJob("test-job", self.job)
        self.runOverdue()
        self.assertEqual((self.generated / "last_executed_on.kf").read_text(), "0")
        self.assertFalse((self.root / "post-ran").exists())

    def test_failed_command_list_stays_overdue(self):
        self.job["style"] = {"mode": "custom", "main_command": "false && true"}
        processJob("test-job", self.job)
        self.runOverdue()
        self.assertEqual((self.generated / "last_executed_on.kf").read_text(), "0")

    def test_successful_copy_updates_timestamp(self):
        self.job["style"] = {"mode": "custom", "main_command": "true"}
        processJob("test-job", self.job)
        self.runOverdue()
        self.assertGreater(int((self.generated / "last_executed_on.kf").read_text()), 0)

    def test_custom_command_preserves_quoted_placeholders(self):
        self.job["source"]["mountpoint"] = ""
        self.job["source"]["path_from_mountpoint"] = "source's"
        self.job["style"] = {"mode": "custom", "main_command": 'printf "%s" "{source_dir}" > argument'}
        processJob("test-job", self.job)
        self.runOverdue()
        self.assertEqual((self.root / "argument").read_text(), "source's/")

    def test_custom_command_preserves_option_with_embedded_placeholder(self):
        self.job["style"] = {
            "mode": "custom",
            "main_command": 'printf "%s\\n" "--exclude-from={excluded_dirs_abs_path}" > argument',
        }
        processJob("test-job", self.job)
        self.runOverdue()
        self.assertEqual(
            (self.root / "argument").read_text().splitlines(),
            [f"--exclude-from={self.generated / 'excluded_dirs.txt'}"],
        )

    @unittest.skipUnless(shutil.which("rclone"), "requires rclone")
    def test_rclone_reads_inferred_excludes_for_relative_local_source(self):
        self.job["source"]["mountpoint"] = ""
        self.job["source"]["path_from_mountpoint"] = self.source.name
        self.job["style"] = {"mode": "rclone_basic"}
        (self.source / ".karubackup_ignore.txt").write_text("notes\n")
        (self.source / "keep").write_text("backup me")
        processJob("test-job", self.job)
        self.runOverdue()
        self.assertTrue((self.destination / "keep").exists())
        self.assertFalse((self.destination / "notes").exists())

    @unittest.skipUnless(shutil.which("rclone"), "requires rclone")
    def test_rclone_remote_accepts_a_named_source_and_destination(self):
        self.job["style"] = {"mode": "rclone_remote"}
        self.job["source"]["mountpoint"] = "testsource:/"
        self.job["remote"]["mountpoint"] = "testdest:/"
        env = {"RCLONE_CONFIG_TESTSOURCE_TYPE": "local", "RCLONE_CONFIG_TESTDEST_TYPE": "local"}
        with patch.dict(os.environ, env):
            processJob("test-job", self.job)
            self.runOverdue()
        self.assertEqual((self.destination / "notes").read_text(), "backup me")
        self.assertFalse((self.destination / "skip").exists())

    @unittest.skipUnless(shutil.which("rsync"), "requires rsync")
    def test_rsync_remote_accepts_an_ssh_destination(self):
        self.job["style"] = {"mode": "rsync_remote"}
        self.job["remote"]["mountpoint"] = "testhost:/"
        ssh = self.root / "bin" / "test-ssh"
        ssh.write_text('#!/bin/sh\n[ "$1" = testhost ] || exit 1\nshift\nexec "$@"\n')
        ssh.chmod(0o700)
        with patch.dict(os.environ, {"RSYNC_RSH": '"' + str(ssh) + '"'}):
            processJob("test-job", self.job)
            self.runOverdue()
        self.assertEqual((self.destination / "notes").read_text(), "backup me")
        self.assertFalse((self.destination / "skip").exists())

    def test_rsync_remote_rejects_invalid_ssh_endpoints(self):
        self.job["style"] = {"mode": "rsync_remote"}
        for source, dest in (("/", "/"), ("source:/", "dest:/"), ("/", "dest::/")):
            with self.subTest(source=source, dest=dest):
                self.job["source"]["mountpoint"] = source
                self.job["remote"]["mountpoint"] = dest
                with self.assertRaisesRegex(ValueError, "one SSH endpoint"):
                    processJob("test-job", self.job)

    def test_rsync_basic_does_not_create_relative_destination_parents(self):
        self.job["remote"]["mountpoint"] = ""
        self.job["remote"]["path_from_mountpoint"] = "missing/"
        processJob("test-job", self.job)
        self.runOverdue()
        self.assertFalse((self.root / "missing").exists())

    def test_precommand_runs_before_mount_check(self):
        self.job["source"]["check_if_mounted"] = True
        self.job["source"]["mountpoint"] = str(self.source) + "/"
        self.job["source"]["path_from_mountpoint"] = ""
        self.job["precommand"] = "touch pre-ran"
        self.job["style"] = {"mode": "custom", "main_command": "touch main-ran"}
        processJob("test-job", self.job)
        self.runOverdue()
        self.assertTrue((self.root / "pre-ran").exists())
        self.assertFalse((self.root / "main-ran").exists())

    def test_missing_copy_script_stays_overdue(self):
        processJob("test-job", self.job)
        (self.generated / "copy.sh").unlink()
        self.runOverdue()
        self.assertEqual((self.generated / "last_executed_on.kf").read_text(), "0")
