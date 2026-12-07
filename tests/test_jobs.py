import json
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

    def verifyJob(self):
        return subprocess.run(
            [self.generated / "verify.sh"], capture_output=True, text=True, check=False,
        )

    @unittest.skipUnless(shutil.which("rsync"), "requires rsync")
    def test_rsync_verify_checks_content_and_leaves_destination_alone(self):
        (self.source / ".karubackup_ignore.txt").write_text("inferred\n")
        (self.source / "inferred").touch()
        (self.source / ".backup_write_test").write_text("keep this")
        processJob("test-job", self.job)
        self.runOverdue()
        result = self.verifyJob()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual((self.destination / ".backup_write_test").read_text(), "keep this")
        note = self.destination / "notes"
        stat = note.stat()
        note.write_text("different")
        os.utime(note, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        (self.destination / "extra").touch()
        result = self.verifyJob()
        self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
        self.assertIn("notes", result.stdout)
        self.assertIn("extra", result.stdout)
        self.assertTrue((self.destination / "extra").exists())

    def test_verify_reports_a_failed_tool_as_error(self):
        rsync = self.root / "bin" / "rsync"
        rsync.write_text("#!/bin/sh\necho 'connection refused' >&2\nexit 12\n")
        rsync.chmod(0o700)
        self.destination.mkdir(parents=True)
        processJob("test-job", self.job)
        result = self.verifyJob()
        self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
        self.assertIn("connection refused", result.stderr)

    @unittest.skipUnless(shutil.which("rclone"), "requires rclone")
    def test_rclone_verify_checks_remote_files(self):
        self.job["style"] = {"mode": "rclone_remote"}
        self.job["remote"]["mountpoint"] = "verifydest:/"
        (self.source / "link").symlink_to("notes")
        with patch.dict(os.environ, {"RCLONE_CONFIG_VERIFYDEST_TYPE": "local", "RCLONE_LOG_LEVEL": "ERROR"}):
            processJob("test-job", self.job)
            self.runOverdue()
            result = self.verifyJob()
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            (self.destination / "notes").unlink()
            result = self.verifyJob()
            self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
            self.assertIn("notes", result.stdout)
            shutil.rmtree(self.destination)
            result = self.verifyJob()
            self.assertEqual(result.returncode, 2, result.stderr + result.stdout)

    @unittest.skipUnless(shutil.which("rclone"), "requires rclone")
    def test_rclone_verify_reads_encrypted_files(self):
        self.job["style"] = {"mode": "rclone_remote"}
        self.job["remote"]["mountpoint"] = "verifycrypt:"
        self.job["remote"]["path_from_mountpoint"] = "copies/"
        env = {
            "RCLONE_CONFIG_VERIFYCRYPT_TYPE": "crypt",
            "RCLONE_CONFIG_VERIFYCRYPT_REMOTE": str(self.root / "encrypted"),
            "RCLONE_CONFIG_VERIFYCRYPT_PASSWORD": subprocess.check_output(
                ["rclone", "obscure", "test-only"], text=True,
            ).strip(),
        }
        with patch.dict(os.environ, env):
            processJob("test-job", self.job)
            self.runOverdue()
            result = self.verifyJob()
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            (self.source / "notes").write_text("different")
            result = self.verifyJob()
            self.assertEqual(result.returncode, 1, result.stderr + result.stdout)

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
            result = self.verifyJob()
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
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

    def resticJob(self, prefix="/"):
        password_file = self.root / "test password"
        password_file.touch(mode=0o600)
        password_file.write_text("test-only")
        self.job["style"] = {"mode": "restic_basic", "password_file": str(password_file)}
        self.job["remote"]["mountpoint"] = prefix
        return ["restic", "--no-cache", "-r", prefix + str(self.destination).lstrip("/"), "-p", str(password_file)]

    @unittest.skipUnless(shutil.which("restic"), "requires restic")
    def test_restic_restores_an_older_snapshot(self):
        restic = self.resticJob()
        self.job["trigger"]["every_n_units"] = -1
        (self.source / ".karubackup_ignore.txt").write_text("inferred\n")
        (self.source / "inferred").touch()
        processJob("test-job", self.job)
        subprocess.run([*restic, "init"], capture_output=True, check=True)
        self.runOverdue()
        self.assertEqual(json.loads(subprocess.check_output([*restic, "snapshots", "--json"])), [])

        subprocess.run([self.generated / "copy.sh"], capture_output=True, check=True)
        snapshots = subprocess.check_output([*restic, "snapshots", "--json"])
        [first] = json.loads(snapshots)
        (self.source / "notes").write_text("new content")
        subprocess.run([self.generated / "copy.sh"], capture_output=True, check=True)
        snapshots = subprocess.check_output([*restic, "snapshots", "--json"])
        self.assertEqual(len(json.loads(snapshots)), 2)
        locks = self.destination / "locks"
        locks.chmod(0o500)
        try:
            subprocess.run([self.generated / "verify.sh", "--read-data"], capture_output=True, check=True)
        finally:
            locks.chmod(0o700)

        target = self.root / "restore"
        subprocess.run([*restic, "restore", first["id"], "--target", target], capture_output=True, check=True)
        old_source = target / self.source.relative_to("/")
        self.assertEqual((old_source / "notes").read_text(), "backup me")
        self.assertFalse((old_source / "skip").exists())
        self.assertFalse((old_source / "inferred").exists())

    @unittest.skipUnless(shutil.which("restic"), "requires restic")
    def test_restic_missing_repository_stays_overdue(self):
        self.resticJob()
        processJob("test-job", self.job)
        self.runOverdue()
        self.assertFalse(self.destination.exists())
        self.assertEqual((self.generated / "last_executed_on.kf").read_text(), "0")

    @unittest.skipUnless(shutil.which("restic"), "requires restic")
    def test_restic_follows_the_source_link(self):
        restic = self.resticJob()
        link = self.root / "source link"
        link.symlink_to(self.source, target_is_directory=True)
        self.job["source"]["path_from_mountpoint"] = str(link).lstrip("/")
        self.checkResticRemote(restic)

    def test_restic_rechecks_password_link_after_precommand(self):
        self.resticJob()
        password_file = Path(self.job["style"]["password_file"])
        password_file.unlink()
        (self.source / "notes").rename(self.source / "password")
        self.job["precommand"] = f'ln -s "{self.source / "password"}" "{password_file}"'
        processJob("test-job", self.job)
        result = subprocess.run([self.generated / "copy.sh"], capture_output=True, text=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("password file must be outside", result.stderr)

    def test_restic_rechecks_repository_link_after_precommand(self):
        self.resticJob()
        self.destination.parent.mkdir(parents=True)
        self.job["precommand"] = f'ln -s "{self.source}" "{self.destination}"'
        processJob("test-job", self.job)
        result = subprocess.run([self.generated / "copy.sh"], capture_output=True, text=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("repository must be outside", result.stderr)

    def test_restic_rejects_password_file_inside_source(self):
        self.job["style"] = {
            "mode": "restic_basic", "password_file": str(self.source / "password"),
        }
        with self.assertRaisesRegex(ValueError, "password file must be outside"):
            processJob("test-job", self.job)

    @unittest.skipUnless(shutil.which("restic") and shutil.which("rclone"), "requires restic and rclone")
    def test_restic_writes_to_rclone_repository(self):
        restic = self.resticJob("rclone:testrepo:/")
        with patch.dict(os.environ, {"RCLONE_CONFIG_TESTREPO_TYPE": "local"}):
            self.checkResticRemote(restic)

    @unittest.skipUnless(shutil.which("restic"), "requires restic")
    def test_restic_writes_to_sftp_repository(self):
        server = next((path for path in ("/usr/lib/ssh/sftp-server", "/usr/lib/openssh/sftp-server") if os.path.isfile(path)), None)
        if server is None:
            self.skipTest("requires sftp-server")
        ssh = self.root / "bin" / "ssh"
        ssh.write_text(f'#!/bin/sh\n[ "$1" = testhost ] || exit 1\nexec {server}\n')
        ssh.chmod(0o700)
        self.checkResticRemote(self.resticJob("sftp:testhost:/"))

    def checkResticRemote(self, restic):
        processJob("test-job", self.job)
        subprocess.run([*restic, "init"], capture_output=True, check=True)
        self.runOverdue()
        self.assertGreater(int((self.generated / "last_executed_on.kf").read_text()), 0)
        [snapshot] = json.loads(subprocess.check_output([*restic, "snapshots", "--json"]))
        subprocess.run([self.generated / "verify.sh"], capture_output=True, check=True)
        data = subprocess.check_output([*restic, "dump", snapshot["id"], str(self.source / "notes")])
        self.assertEqual(data, b"backup me")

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
