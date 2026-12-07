import os
import time
import subprocess
# Executes OVERDUE job scripts in generated; Intended to be called by a systemd timer at intervals (preferably shorter than job intervals).

current_timestamp = time.time()
base_dir = "generated"


def read_mark_contents(filename):
    with open(filename, "r") as outfile:
        content = int(outfile.read().strip())
    return content


for job in os.listdir(base_dir):
    print("Checking", job)
    subfolder_path = os.path.join(base_dir, job)

    if os.path.exists(os.path.join(subfolder_path, "MANUAL_ONLY.kf")):
        print("\tSkipping: Manual only.")
        continue

    try:
        last_execution = read_mark_contents(
            os.path.join(subfolder_path, "last_executed_on.kf")
        )
        exec_interval = read_mark_contents(
            os.path.join(subfolder_path, "exec_every_n_sec.kf")
        )

        if exec_interval + last_execution < current_timestamp:
            print("\tOverdue!")
            for script in ("copy.sh", "remember_current_timestamp.sh"):
                subprocess.run([os.path.join(subfolder_path, script)], check=True)
            print("\tJob scripts ran.")
        else:
            print("\tNot overdue.")
    except Exception as e:
        print("\tFail.", e)
        continue
