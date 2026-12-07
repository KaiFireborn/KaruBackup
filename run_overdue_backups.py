import fcntl
import os
import time
import subprocess
# run overdue jobs from cron or a timer

base_dir = "generated"


def read_mark_contents(filename):
    with open(filename, "r") as outfile:
        content = int(outfile.read().strip())
    return content


def run_job(folder):
    with open(os.path.join(folder, "copy.lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("\tAlready running.")
            return

        success_file = os.path.join(folder, "last_executed_on.kf")
        attempt_file = os.path.join(folder, "last_attempt.kf")
        last_success = read_mark_contents(success_file)
        last_attempt = read_mark_contents(attempt_file) if os.path.exists(attempt_file) else 0
        interval = read_mark_contents(os.path.join(folder, "exec_every_n_sec.kf"))
        if max(last_success, last_attempt) + interval >= time.time():
            print("\tNot overdue.")
            return

        def mark_attempt():
            with open(attempt_file, "w") as marker:
                marker.write(str(int(time.time())))

        print("\tOverdue!")
        try:
            result = subprocess.run([os.path.join(folder, "copy.sh")], check=False)
        except OSError:
            mark_attempt()
            raise
        if result.returncode == 75:
            print("\tSkipping: Required drive is not mounted.")
            return
        mark_attempt()
        result.check_returncode()

        subprocess.run([os.path.join(folder, "remember_current_timestamp.sh")], check=True)
        print("\tBackup succeeded.")


for job in os.listdir(base_dir):
    print("Checking", job)
    subfolder_path = os.path.join(base_dir, job)
    if not os.path.isdir(subfolder_path):
        continue

    if os.path.exists(os.path.join(subfolder_path, "MANUAL_ONLY.kf")):
        print("\tSkipping: Manual only.")
        continue

    try:
        run_job(subfolder_path)
    except Exception as e:
        print("\tFail.", e, flush=True)
        env = os.environ.copy()
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus")
        try:
            subprocess.run(
                ["notify-send", "-a", "KaruBackup", f"{job} failed", str(e)], env=env, check=False
            )
        except OSError:
            pass
