import fcntl
import importlib
import json
import os
import pty
import select
import shlex
import shutil
import subprocess
import sys
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

generator = importlib.import_module("generate_jobs_from_json")
generate_job_files = generator.generate_job_files
processJob = generator.processJob


class JobTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix="karubackup test ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.root)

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

    def captureNotices(self):
        (self.root / "bin" / "notify-send").write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> notices\n'
        )

    def test_scheduled_success_sends_one_short_result(self):
        self.captureNotices()
        self.job["style"] = {"mode": "custom", "main_command": "true"}
        processJob("test-job", self.job)
        self.runOverdue()
        notices = (self.root / "notices").read_text().splitlines()
        self.assertEqual(len(notices), 1, notices)
        self.assertIn("Backup succeeded test-job", notices[0])
        self.assertNotIn(str(self.root), notices[0])

    def test_manual_failure_sends_one_result_and_preserves_exit_code(self):
        self.captureNotices()
        self.job["style"] = {"mode": "custom", "main_command": "true"}
        self.job["postcommand"] = "exit 9"
        processJob("test-job", self.job)
        result = subprocess.run([self.generated / "copy.sh"], capture_output=True)
        self.assertEqual(result.returncode, 9)
        notices = (self.root / "notices").read_text().splitlines()
        self.assertEqual(len(notices), 1, notices)
        self.assertIn("Backup failed test-job", notices[0])
        self.assertIn("Exit 9", notices[0])
        self.assertIn("-u normal --", notices[0])

    def test_manual_exec_failure_still_notifies(self):
        self.captureNotices()
        self.job["style"] = {"mode": "custom", "main_command": "exec false"}
        processJob("test-job", self.job)
        result = subprocess.run([self.generated / "copy.sh"], capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Backup failed test-job", (self.root / "notices").read_text())

    def test_terminated_manual_copy_does_not_report_success(self):
        self.captureNotices()
        self.job["style"] = {"mode": "custom", "main_command": 'kill -TERM "$$"'}
        processJob("test-job", self.job)
        result = subprocess.run([self.generated / "copy.sh"], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        notices = (self.root / "notices").read_text()
        self.assertIn("Backup failed test-job", notices)
        self.assertNotIn("Backup succeeded", notices)

    def test_job_allows_omitted_hooks_and_subfolders(self):
        for hook in ("precommand", "postcommand"):
            del self.job[hook]
        for side, path in (("source", self.source), ("remote", self.destination.parent.parent)):
            self.job[side]["mountpoint"] = str(path)
            del self.job[side]["path_from_mountpoint"]
        processJob("test-job", self.job)
        self.assertJobPaths(str(self.source) + "/", str(self.destination) + "/")

    def assertJobPaths(self, source, destination):
        assignments = [line for line in (self.generated / "copy.sh").read_text().splitlines()
                       if line.startswith(("SOURCE_DIR=", "DEST_DIR="))]
        paths = subprocess.check_output(
            ["bash", "-c", '\n'.join(assignments) + '\nprintf "%s\\n" "$SOURCE_DIR" "$DEST_DIR"'],
            text=True,
        ).splitlines()
        self.assertEqual(paths, [source, destination])

    def test_job_joins_local_subfolders_without_trailing_slashes(self):
        self.job["source"].update(mountpoint="/mnt/source", path_from_mountpoint="/data/")
        self.job["remote"].update(mountpoint="/mnt/backup/", path_from_mountpoint="copies")
        processJob("test-job", self.job)
        self.assertJobPaths("/mnt/source/data/", "/mnt/backup/copies/test/test-job/")

    def test_job_preserves_remote_absolute_and_relative_paths(self):
        self.job["style"] = {"mode": "rclone_remote"}
        for subfolder in ("data", "/data"):
            with self.subTest(subfolder=subfolder):
                self.job["source"].update(mountpoint="origin:", path_from_mountpoint=subfolder)
                self.job["remote"].update(mountpoint="backup:", path_from_mountpoint=subfolder)
                processJob("test-job", self.job)
                self.assertJobPaths(f"origin:{subfolder}/", f"backup:{subfolder}/test/test-job/")

    def test_job_joins_subfolder_ending_in_colon(self):
        self.job["remote"].update(mountpoint="/backup/", path_from_mountpoint="copies:")
        processJob("test-job", self.job)
        self.assertJobPaths(str(self.source) + "/", "/backup/copies:/test/test-job/")

    def test_job_preserves_relative_path_after_rclone_connection_string(self):
        self.job["style"] = {"mode": "rclone_remote"}
        base = ":alias,remote=/backup:"
        self.job["source"].update(mountpoint=base, path_from_mountpoint="copies/")
        self.job["remote"].update(mountpoint=base, path_from_mountpoint="copies/")
        processJob("test-job", self.job)
        self.assertJobPaths(base + "copies/", base + "copies/test/test-job/")

    def test_job_preserves_remote_roots_when_subfolders_are_omitted(self):
        self.job["style"] = {"mode": "rclone_remote"}
        for side in ("source", "remote"):
            del self.job[side]["path_from_mountpoint"]
        for base, destination in (("backup:", "backup:test/test-job/"),
                                  ("backup:/", "backup:/test/test-job/")):
            with self.subTest(base=base):
                self.job["source"]["mountpoint"] = "origin:"
                self.job["remote"]["mountpoint"] = base
                processJob("test-job", self.job)
                self.assertJobPaths("origin:/", destination)

    def test_job_rejects_empty_source_instead_of_copying_root(self):
        self.job["source"]["mountpoint"] = ""
        del self.job["source"]["path_from_mountpoint"]
        with self.assertRaisesRegex(ValueError, "source path is empty"):
            processJob("test-job", self.job)
        self.assertFalse((self.generated / "copy.sh").exists())

    def test_job_rejects_empty_destination_instead_of_using_working_directory(self):
        self.job["remote"]["mountpoint"] = ""
        del self.job["remote"]["path_from_mountpoint"]
        with self.assertRaisesRegex(ValueError, "destination path is empty"):
            processJob("test-job", self.job)
        self.assertFalse((self.generated / "copy.sh").exists())

    @unittest.skipUnless(shutil.which("rsync"), "requires rsync")
    def test_missing_destination_mount_cannot_modify_local_fallback(self):
        mount = self.root / "backup"
        self.job["remote"].update(mountpoint=str(mount), check_if_mounted=True)
        del self.job["remote"]["path_from_mountpoint"]
        self.destination.mkdir(parents=True)
        fallback = self.destination / "keep"
        fallback.write_text("untouched")
        processJob("test-job", self.job)
        result = self.runOverdue()
        self.assertIn("destination is not mounted", result.stderr)
        self.assertEqual(sorted(p.name for p in self.destination.iterdir()), ["keep"])
        self.assertEqual(fallback.read_text(), "untouched")
        self.assertEqual((self.generated / "last_executed_on.kf").read_text(), "0")
        self.assertEqual(self.verifyJob().returncode, 2)

    def test_scheduler_does_not_run_a_job_before_its_interval(self):
        self.job["style"] = {"mode": "custom", "main_command": "touch ran"}
        processJob("test-job", self.job)
        marker = self.generated / "last_executed_on.kf"
        marker.write_text(str(int((self.root / "bin").stat().st_mtime)))
        self.assertIn("Not overdue", self.runOverdue().stdout)
        self.assertFalse((self.root / "ran").exists())

    def test_failed_backup_waits_until_next_interval_and_notifies(self):
        self.job["style"] = {"mode": "custom", "main_command": "echo tried >> attempts; false"}
        self.captureNotices()
        processJob("test-job", self.job)
        self.runOverdue()
        self.runOverdue()
        self.assertEqual((self.root / "attempts").read_text().splitlines(), ["tried"])
        notices = (self.root / "notices").read_text().splitlines()
        self.assertEqual(len(notices), 1, notices)
        self.assertIn("Backup failed test-job", notices[0])
        self.assertIn("monitor_log.sh", notices[0])
        self.assertEqual((self.generated / "last_executed_on.kf").read_text(), "0")
        (self.generated / "last_attempt.kf").write_text("0")
        self.runOverdue()
        self.assertEqual((self.root / "attempts").read_text().splitlines(), ["tried", "tried"])

    def test_missing_drive_can_catch_up_on_next_check(self):
        self.captureNotices()
        mountpoint = self.root / "bin" / "mountpoint"
        mountpoint.write_text('#!/bin/sh\ntest -f connected || exit 32\n')
        mountpoint.chmod(0o700)
        self.job["remote"]["check_if_mounted"] = True
        self.job["style"] = {"mode": "custom", "main_command": "touch copied"}
        processJob("test-job", self.job)
        self.runOverdue()
        self.assertFalse((self.root / "copied").exists())
        self.assertFalse((self.generated / "last_attempt.kf").exists())
        notices = (self.root / "notices").read_text()
        self.assertIn('Backup skipped', notices)
        self.assertIn('is not connected', notices)
        self.assertIn('-u low -t 2500 -e', notices)
        self.assertNotIn('Backup failed', notices)
        self.runOverdue()
        self.assertEqual((self.root / "notices").read_text(), notices)
        (self.root / "connected").touch()
        self.runOverdue()
        self.assertTrue((self.root / "copied").exists())

    def test_mount_check_error_is_a_failed_attempt(self):
        self.captureNotices()
        mountpoint = self.root / "bin" / "mountpoint"
        mountpoint.write_text('#!/bin/sh\necho "permission denied" >&2\nexit 1\n')
        mountpoint.chmod(0o700)
        self.job["remote"]["check_if_mounted"] = True
        self.job["style"] = {"mode": "custom", "main_command": "touch copied"}
        processJob("test-job", self.job)
        result = self.runOverdue()
        self.assertIn("permission denied", result.stderr)
        self.assertIn("Could not check destination mount", (self.root / 'notices').read_text())
        self.assertFalse((self.root / "copied").exists())
        self.assertTrue((self.generated / "last_attempt.kf").exists())

    def test_background_hook_does_not_hold_scheduler_lock(self):
        self.job["precommand"] = 'sleep 20 >/dev/null 2>&1 & echo $! > helper-pid'
        self.job["style"] = {"mode": "custom", "main_command": "false"}
        processJob("test-job", self.job)
        self.runOverdue()
        pid = int((self.root / "helper-pid").read_text())
        try:
            with (self.generated / "copy.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.kill(pid, 15)

    def test_running_copy_blocks_a_second_copy(self):
        self.job["style"] = {"mode": "custom", "main_command": "touch copied"}
        processJob("test-job", self.job)
        with (self.generated / "copy.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.runOverdue()
            self.assertFalse((self.root / "copied").exists())
            self.assertFalse((self.generated / "last_attempt.kf").exists())
        self.runOverdue()
        self.assertTrue((self.root / "copied").exists())

    def test_backup_history_keeps_errors_but_not_transfer_progress(self):
        self.job["style"] = {
            "mode": "custom",
            "main_command": 'printf "noisy progress\\n"; printf "rsync: [sender] send_files failed to open \\"trouble.txt\\": Permission denied (13)\\n" >&2; false',
        }
        processJob("test-job", self.job)
        for _ in range(2):
            self.runOverdue()
            (self.generated / "last_attempt.kf").write_text("0")
        report = subprocess.check_output([sys.executable, SRC / "backup_log.py"], text=True)
        self.assertIn("test-job", report)
        self.assertIn(str(self.destination) + "/", report)
        self.assertIn("2 failures", report)
        self.assertIn("2x trouble.txt", report)
        self.assertNotIn("noisy progress", report)

    @unittest.skipUnless(shutil.which("rclone"), "requires rclone")
    def test_rclone_failure_keeps_error_details(self):
        self.job["style"] = {"mode": "rclone_basic"}
        shutil.rmtree(self.source)
        processJob("test-job", self.job)
        result = self.runOverdue()
        self.assertIn("directory not found", result.stderr)

    def test_bad_regeneration_leaves_working_jobs_untouched(self):
        processJob("test-job", self.job)
        original = (self.generated / "copy.sh").read_bytes()
        self.job["style"]["mode"] = "invalid"
        Path("jobs.jsonc").write_text(json.dumps({"jobs": {"test-job": self.job}}))
        with self.assertRaises(ValueError):
            generate_job_files()
        self.assertEqual((self.generated / "copy.sh").read_bytes(), original)

    def test_regeneration_preserves_timestamps_for_same_backup(self):
        processJob("test-job", self.job)
        (self.generated / "last_executed_on.kf").write_text("100")
        (self.generated / "last_attempt.kf").write_text("110")
        self.job["trigger"]["every_n_units"] = 2
        Path("jobs.jsonc").write_text(json.dumps({"jobs": {"test-job": self.job}}))
        generate_job_files()
        self.assertEqual((self.generated / "last_executed_on.kf").read_text(), "100")
        self.assertEqual((self.generated / "last_attempt.kf").read_text(), "110")
        self.assertEqual((self.generated / "exec_every_n_sec.kf").read_text(), "7200")

    def test_scheduler_skips_regeneration_lock(self):
        self.job["style"] = {"mode": "custom", "main_command": "touch copied"}
        processJob("test-job", self.job)
        with Path(".generation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("skipping", self.runOverdue().stdout)
        self.assertFalse((self.root / "copied").exists())

    def test_busy_generation_explains_lock_without_prompting_on_a_pipe(self):
        with Path(".generation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            result = subprocess.run([sys.executable, SRC / "generate_jobs_from_json.py"],
                                    input="y\n", capture_output=True, text=True, timeout=5, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Scheduled backups are running", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(Path("generated").exists())
        self.assertFalse(Path(".generation-request.lock").exists())

    def test_waiting_regeneration_blocks_new_checks_then_generates(self):
        Path("jobs.jsonc").write_text(json.dumps({"jobs": {"test-job": self.job}}))
        processJob("test-job", self.job)
        with Path(".generation.lock").open("a") as active, Path(".generation-request.lock").open("a") as request:
            fcntl.flock(active, fcntl.LOCK_SH)
            with subprocess.Popen([sys.executable, SRC / "generate_jobs_from_json.py", "--wait"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as generator_process:
                try:
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        try:
                            fcntl.flock(request, fcntl.LOCK_SH | fcntl.LOCK_NB)
                        except BlockingIOError:
                            break
                        fcntl.flock(request, fcntl.LOCK_UN)
                        time.sleep(0.01)
                    else:
                        self.fail("regeneration did not reserve its turn")
                    self.assertIn("skipping", self.runOverdue().stdout)
                    self.assertFalse(self.destination.exists())
                    fcntl.flock(active, fcntl.LOCK_UN)
                    output, errors = generator_process.communicate(timeout=5)
                    self.assertEqual(generator_process.returncode, 0, errors)
                    self.assertIn("Generated 1 jobs", output)
                finally:
                    if generator_process.poll() is None:
                        generator_process.terminate()

    def test_start_generate_prompts_and_can_leave_backups_alone(self):
        processJob("test-job", self.job)
        original = (self.generated / "copy.sh").read_bytes()
        shutil.copy2(ROOT / "start_generate.sh", self.root)
        (self.root / "src").symlink_to(SRC, target_is_directory=True)
        (self.root / ".venv/bin").mkdir(parents=True)
        (self.root / ".venv/bin/activate").write_text("")
        python = self.root / ".venv/bin/python"
        python.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} \"$@\"\n")
        python.chmod(0o700)
        Path("initial_setup_marker.kf").write_text("fixture")
        env = dict(os.environ, PATH=f"{self.root / '.venv/bin'}:{os.environ['PATH']}")
        master, slave = pty.openpty()
        try:
            with Path(".generation.lock").open("a") as active:
                fcntl.flock(active, fcntl.LOCK_SH)
                with subprocess.Popen([self.root / "start_generate.sh"], stdin=slave, stderr=slave,
                                      stdout=subprocess.PIPE, env=env) as process:
                    try:
                        output = b""
                        deadline = time.monotonic() + 5
                        while b"[Enter] Cancel:" not in output:
                            self.assertTrue(select.select([master], [], [], max(0, deadline - time.monotonic()))[0], output)
                            output += os.read(master, 4096)
                        os.write(master, b"\n")
                        self.assertEqual(process.wait(timeout=5), 1)
                    finally:
                        if process.poll() is None:
                            process.terminate()
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual((self.generated / "copy.sh").read_bytes(), original)

    def test_job_not_launched_when_regeneration_reserves_during_preparation(self):
        scheduler = importlib.import_module("run_overdue_backups")
        self.job["style"] = {"mode": "custom", "main_command": "touch copied"}
        processJob("test-job", self.job)

        @contextmanager
        def reserve_before_launch(_folder):
            with Path(".generation-request.lock").open("a") as request:
                fcntl.flock(request, fcntl.LOCK_EX)
                yield lambda _sample: None

        with patch.object(scheduler, "live_progress", reserve_before_launch):
            scheduler.run_overdue()
        self.assertFalse(Path("copied").exists())
        self.assertFalse((self.generated / "last_attempt.kf").exists())

    def test_admission_io_error_does_not_record_an_attempt(self):
        processJob("test-job", self.job)
        Path(".generation-request.lock").mkdir()
        notifier = self.root / "bin/notify-send"
        notifier.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > scheduler-notice\n')
        result = subprocess.run([sys.executable, ROOT / "run_overdue_backups.py"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Cannot check regeneration lock", Path("scheduler-notice").read_text())
        self.assertFalse((self.generated / "last_attempt.kf").exists())
        self.assertFalse(self.destination.exists())

    @unittest.skipUnless(shutil.which("lslocks") and hasattr(os, "pidfd_open"), "requires Linux pidfds and lslocks")
    def test_abort_does_not_signal_unrecognized_checkout_lock_holder(self):
        processJob("test-job", self.job)
        original = (self.generated / "copy.sh").read_bytes()
        with Path(".generation.lock").open("a") as holder:
            fcntl.flock(holder, fcntl.LOCK_SH)
            result = subprocess.run([sys.executable, SRC / "generate_jobs_from_json.py", "--abort-running"],
                                    capture_output=True, text=True, timeout=5, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("generation lock is still held", result.stderr)
        self.assertEqual((self.generated / "copy.sh").read_bytes(), original)

    @unittest.skipUnless(shutil.which("lslocks") and hasattr(os, "pidfd_open"), "requires Linux pidfds and lslocks")
    def test_abort_regeneration_stops_only_this_checkout_even_during_recovery(self):
        self.job["style"] = {"mode": "custom", "main_command": 'printf "%s\\n" "$$" > ready; exec sleep 60'}
        Path("jobs.jsonc").write_text(json.dumps({"jobs": {"test-job": self.job}}))
        processJob("test-job", self.job)
        other = self.root / "other"
        shutil.copytree("generated", other / "generated")
        Path("generated/scheduler.json").write_text('{"max_parallel": 2}')
        Path("generated").rename(".generated-previous")
        command = [sys.executable, ROOT / "run_overdue_backups.py"]
        with subprocess.Popen(command) as target, subprocess.Popen(command, cwd=other) as unrelated:
            try:
                ready = [self.root / "ready", other / "ready"]
                deadline = time.monotonic() + 5
                while not all(path.exists() and path.stat().st_size for path in ready) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(all(path.exists() and path.stat().st_size for path in ready))
                child = Path("/proc") / ready[0].read_text().strip()
                self.assertTrue(child.exists())
                result = subprocess.run([sys.executable, SRC / "generate_jobs_from_json.py", "--abort-running"],
                                        capture_output=True, text=True, timeout=15, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Generated 1 jobs", result.stdout)
                self.assertEqual(target.wait(timeout=2), 0)
                self.assertFalse(child.exists())
                self.assertIsNone(unrelated.poll())
                self.assertEqual((self.generated / "last_executed_on.kf").read_text(), "0")
                self.assertFalse((self.generated / "last_attempt.kf").exists())
            finally:
                for process in (target, unrelated):
                    if process.poll() is None:
                        process.terminate()

    def test_invalid_generated_shell_leaves_old_scripts(self):
        processJob("test-job", self.job)
        original = (self.generated / "copy.sh").read_bytes()
        self.job["precommand"] = "if true; then"
        Path("jobs.jsonc").write_text(json.dumps({"jobs": {"test-job": self.job}}))
        with self.assertRaises(subprocess.CalledProcessError):
            generate_job_files()
        self.assertEqual((self.generated / "copy.sh").read_bytes(), original)

    def test_invalid_interval_leaves_old_schedule(self):
        processJob("test-job", self.job)
        for interval in (1.5, 0, -2, True):
            with self.subTest(interval=interval):
                self.job["trigger"]["every_n_units"] = interval
                Path("jobs.jsonc").write_text(json.dumps({"jobs": {"test-job": self.job}}))
                with self.assertRaises(ValueError):
                    generate_job_files()
                self.assertEqual((self.generated / "exec_every_n_sec.kf").read_text(), "3600")

    def test_scheduler_uses_previous_jobs_after_interrupted_generation(self):
        self.job["style"] = {"mode": "custom", "main_command": "touch copied"}
        processJob("test-job", self.job)
        Path("generated").rename(".generated-previous")
        self.runOverdue()
        self.assertTrue(Path("copied").exists())
        self.assertGreater(int((self.generated / "last_executed_on.kf").read_text()), 0)

    def test_shutdown_signal_stops_backup_without_marking_an_attempt(self):
        monitor = self.root / 'bin/gdbus'
        monitor.write_text('''#!/bin/sh
while [ ! -e running ]; do sleep .02; done
echo 'org.freedesktop.login1.Manager.PrepareForShutdown (true,)'
''')
        monitor.chmod(0o700)
        self.job['style'] = {'mode': 'custom', 'main_command': 'touch running; sleep 30; touch finished'}
        processJob('test-job', self.job)
        result = subprocess.run([sys.executable, ROOT / 'run_overdue_backups.py'], timeout=5, check=False)
        self.assertEqual(result.returncode, 77)
        self.assertTrue(Path('running').exists())
        self.assertFalse(Path('finished').exists())
        self.assertFalse((self.generated / 'last_attempt.kf').exists())
        self.assertEqual((self.generated / 'last_executed_on.kf').read_text(), '0')

    def test_shutdown_signal_also_stops_direct_copy(self):
        monitor = self.root / 'bin/gdbus'
        monitor.write_text('''#!/bin/sh
while [ ! -e running ]; do sleep .02; done
echo 'org.freedesktop.login1.Manager.PrepareForShutdown (true,)'
''')
        monitor.chmod(0o700)
        self.captureNotices()
        self.job['style'] = {'mode': 'custom', 'main_command': 'touch running; sleep 30; touch finished'}
        processJob('test-job', self.job)
        result = subprocess.run([self.generated / 'copy.sh'], timeout=5, check=False)
        self.assertEqual(result.returncode, 143)
        self.assertTrue(Path('running').exists())
        self.assertFalse(Path('finished').exists())
        self.assertFalse((self.root / 'notices').exists())

    def test_scheduler_stop_leaves_running_job_due(self):
        self.job["style"] = {"mode": "custom", "main_command": "touch running; sleep 30"}
        processJob("test-job", self.job)
        with subprocess.Popen([sys.executable, ROOT / "run_overdue_backups.py"]) as scheduler:
            try:
                deadline = time.monotonic() + 3
                while not Path("running").exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(Path("running").exists())
                report = subprocess.check_output([sys.executable, SRC / "backup_status.py"], text=True)
                self.assertIn("Running (1)", report)
                scheduler.terminate()
                self.assertEqual(scheduler.wait(timeout=4), 0)
            finally:
                if scheduler.poll() is None:
                    scheduler.kill()
        self.assertFalse((self.generated / "progress.kf").exists())
        self.assertFalse((self.generated / "last_attempt.kf").exists())
        self.assertEqual((self.generated / "last_executed_on.kf").read_text(), "0")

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

    @unittest.skipUnless(shutil.which("rclone"), "requires rclone")
    def test_generated_rclone_run_exposes_transfer_filename(self):
        self.job["style"] = {"mode": "rclone_basic"}
        name = "backup-layout-test-" + "x" * 35 + ".bin"
        (self.source / name).write_bytes(b'x' * (1024 * 1024))
        processJob("test-job", self.job)
        with patch.dict(os.environ, {"RCLONE_BWLIMIT": "96k"}):
            self.runOverdue()
        output = (self.generated / "run-output.kf").read_text()
        self.assertIn(name, output)
        self.assertIn("Transferring:", output)
        self.assertIn("Succeeded in", output)

    @unittest.skipUnless(shutil.which("rclone"), "requires rclone")
    def test_rclone_name_limit_skips_and_preserves_oversized_paths(self):
        self.job['style'] = {'mode': 'rclone_basic', 'max_component_bytes': 143}
        oversized = 'é' * 72 + '[x]'
        (self.source / oversized).write_text('new contents')
        (self.source / ('d' * 144)).mkdir()
        (self.source / ('d' * 144) / 'child').write_text('excluded subtree')
        long_link = 'l' * 136
        (self.source / long_link).symlink_to('notes')
        self.destination.mkdir(parents=True)
        (self.destination / oversized).write_text('old contents')
        (self.destination / ('d' * 144)).mkdir()
        (self.destination / ('d' * 144) / 'older').write_text('preserve')
        processJob('test-job', self.job)
        with patch.dict(os.environ, {'RCLONE_DELETE_EXCLUDED': 'true'}):
            self.runOverdue()
        self.assertEqual((self.destination / oversized).read_text(), 'old contents')
        self.assertEqual((self.destination / 'notes').read_text(), 'backup me')
        self.assertEqual((self.destination / ('d' * 144) / 'older').read_text(), 'preserve')
        self.assertFalse((self.destination / ('d' * 144) / 'child').exists())
        self.assertFalse((self.destination / long_link).is_symlink())
        skipped = [json.loads(line) for line in (self.generated / 'skipped-long-names.log').read_text().splitlines()]
        self.assertCountEqual(skipped, [oversized, 'd' * 144 + '/', long_link + '.rclonelink'])
        self.assertEqual(self.verifyJob().returncode, 0)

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

    def test_existing_restic_repository_needs_no_separate_probe(self):
        self.job["style"] = {"mode": "restic_basic", "insecure_no_password": True}
        restic = self.root / "bin" / "restic"
        restic.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> commands\n')
        restic.chmod(0o700)
        processJob("test-job", self.job)
        self.runOverdue()
        commands = (self.root / "commands").read_text().splitlines()
        self.assertEqual(len(commands), 1)
        self.assertIn("--json backup", commands[0])

    def test_restic_does_not_retry_backup_if_init_fails(self):
        self.job["style"] = {"mode": "restic_basic", "insecure_no_password": True}
        restic = self.root / "bin" / "restic"
        restic.write_text('#!/bin/sh\ncase "$*" in\n'
                          '*"--json backup"*) echo backup >> commands; exit 10;;\n'
                          '*init) echo init >> commands; exit 11;;\n'
                          'esac\nexit 99\n')
        restic.chmod(0o700)
        processJob("test-job", self.job)
        result = subprocess.run([self.generated / "copy.sh"], capture_output=True)
        self.assertEqual(result.returncode, 11)
        self.assertEqual((self.root / "commands").read_text().splitlines(), ["backup", "init"])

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
    def test_restic_does_not_initialize_on_missing_mount(self):
        self.resticJob()
        mount = self.root / "backup"
        mount.mkdir()
        self.job["remote"].update(mountpoint=str(mount), path_from_mountpoint="", check_if_mounted=True)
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

    @unittest.skipUnless(shutil.which("restic"), "requires restic")
    def test_restic_backup_and_check_without_password(self):
        self.job["style"] = {"mode": "restic_basic", "insecure_no_password": True}
        processJob("test-job", self.job)
        restic = ["restic", "--insecure-no-password", "-r", str(self.destination)]
        self.assertFalse(self.destination.exists())
        subprocess.run([self.generated / "copy.sh"], capture_output=True, check=True)
        config = (self.destination / "config").read_bytes()
        subprocess.run([self.generated / "copy.sh"], capture_output=True, check=True)
        self.assertEqual((self.destination / "config").read_bytes(), config)
        result = self.verifyJob()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(subprocess.check_output([*restic, "dump", "latest", str(self.source / "notes")]), b"backup me")

    @unittest.skipUnless(shutil.which("restic"), "requires restic")
    def test_restic_does_not_initialize_with_wrong_password(self):
        restic = self.resticJob()
        processJob("test-job", self.job)
        subprocess.run([*restic, "init"], capture_output=True, check=True)
        config = (self.destination / "config").read_bytes()
        Path(restic[-1]).write_text("wrong test password")
        result = subprocess.run([self.generated / "copy.sh"], capture_output=True, check=False)
        self.assertEqual(result.returncode, 12, result.stderr)
        self.assertEqual((self.destination / "config").read_bytes(), config)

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
