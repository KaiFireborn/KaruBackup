import argparse
import json
import json5
import subprocess
import os
import re
import shlex
import shutil
import fcntl
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from backup_schedule import parallel_limit, schedule
from stop_backups import StopError, abort_current

ACCEPTED_STYLE_MODES = [
    "custom", "rsync_basic", "rsync_remote", "rclone_basic", "rclone_remote", "restic_basic"
]
INITIALLY_OVERDUE = True


def readJson(filename):
    with open(filename, "r") as infile:
        return json5.load(infile)


def writeTextToFile(filename, text, append=False):
    with open(filename, "w+" if not append else "a+") as outfile:
        outfile.write(text)  # TODO: check this
    return os.path.abspath(filename)


def log(message):
    print(message)
    writeTextToFile("./log.txt", message + "\n", append=True)


def warn(warning, abort=False):
    log(warning)
    if abort:
        raise ValueError(warning)


def checkDir(path):
    if "~" in path:
        warn("Don't use ~ instead of /home/username/ in jobs.jsonc!", abort=True)
    return os.path.isfile(path) or os.path.isdir(path)


def checkAndWarnDirs(dirs, note, abort=False):
    messages = ""
    for dir in dirs:
        if not checkDir(dir):
            message = f"{note} {dir} is not valid directory.\n"
            messages += message
    if len(messages) > 0:
        warn(messages, abort=abort)


def getDirWeight(
    included, excluded
):  # something something about number of files or whatever
    pass


def fixPath(path):
    return shlex.quote(path)


def processJob(title, job, output="generated"):
    folder = f"{output}/{title}"

    def joinPath(base, subpath, remote_prefix=False):
        if not subpath:
            return base
        if not base or remote_prefix:
            return base + subpath
        return base.rstrip("/") + "/" + subpath.lstrip("/")

    def joinEndpoint(base, subpath):
        remote_prefix = base.endswith(":") and (
            "/" not in base or base.startswith(":") or "," in base.split("/", 1)[0]
        )
        return joinPath(base, subpath, remote_prefix)

    def processSource(source_dict):
        source_mountpoint = source_dict["mountpoint"]
        check_source = source_dict["check_if_mounted"]
        source_dir = joinEndpoint(source_mountpoint, source_dict.get("path_from_mountpoint", ""))

        if not source_dir:
            warn("source path is empty", abort=True)
        if not source_dir.endswith("/"):
            source_dir += "/"

        excluded = source_dict[
            "explicit_exclude"
        ]  # TODO: validation: all of these must be subdirectories of root_dir
        # checkAndWarnDirs(excluded, "Excluded", abort=False) FIXME: reenable
        excluded_dirs_total = (
            excluded  # + (all_dirs in root - included) # TODO: handle this
        )
        os.makedirs(folder, exist_ok=True)
        writeTextToFile(
            f"{folder}/excluded_dirs.txt", "\n".join(excluded_dirs_total)
        )

        if "~" in source_dir:
            warn("Don't use ~ instead of /home/username/ in jobs.jsonc!", abort=True)
        return source_dir, source_mountpoint, check_source

    def processRemote(remote_dict, style, job_name, category):
        remote_mountpoint = remote_dict["mountpoint"]
        check_remote = remote_dict["check_if_mounted"]
        subpath = remote_dict.get("path_from_mountpoint", "")
        if not (remote_mountpoint or subpath):
            warn("destination path is empty", abort=True)
        suffix = f"{category}/{job_name}/"
        remote_dir = joinEndpoint(remote_mountpoint, joinPath(subpath, suffix))
        if "~" in remote_dir:
            warn("Don't use ~ instead of /home/username/ in jobs.jsonc!", abort=True)
        return remote_dir, remote_mountpoint, check_remote

    def processTrigger(trigger):
        count = trigger["every_n_units"]
        minutes = {"minute": 1, "hour": 60, "day": 1440, "week": 10080}
        if type(count) is not int or (count != -1 and count < 1):
            raise ValueError("use -1 for manual jobs or a positive integer interval")
        if trigger["unit"] not in minutes:
            raise ValueError("use minute, hour, day or week")
        return count == -1, -1 if count == -1 else count * minutes[trigger["unit"]]

    def processStyle(style):
        if style["mode"] not in ACCEPTED_STYLE_MODES:
            warn(f"No style {style['mode']} found.", abort=True)
        if "max_component_bytes" in style:
            limit = style["max_component_bytes"]
            if style["mode"] not in ("rclone_basic", "rclone_remote") or type(limit) is not int or limit < 1:
                raise ValueError("max_component_bytes must be a positive integer for an rclone mirror")
        return style

    def rcloneCommand(style, report='""'):
        limit = style.get('max_component_bytes')
        if limit is None:
            return 'rclone'
        helper = fixPath(str(Path(__file__).resolve().with_name('rclone_name_guard.py')))
        return f'python3 {helper} {limit} "$SOURCE_DIR" "$EXCLUDE_FILE" "$EXCLUDE_FILE_INFERRED" {report}'

    def processCategory(category):
        return category

    def processDescription(description, category):
        return description + " " + category

    def resticCommand(style, remote_dir):
        auth = "--insecure-no-password" if style.get("insecure_no_password") is True else f'-p {fixPath(style["password_file"])}'
        return f"restic -r {fixPath(remote_dir)} {auth}"

    def generateVerificationFiles(
        source_dir, source_mountpoint, check_source,
        remote_dir, remote_mountpoint, check_remote, style,
    ):
        generated_folder = folder + "/"
        os.makedirs(generated_folder, exist_ok=True)

        if style["mode"] == "restic_basic":
            script = f"""#!/bin/bash
DEST_MOUNT={fixPath(remote_mountpoint)}
{generateMountpointChecks(False, check_remote, 2)}
case "$#:$1" in
    0:|1:--read-data) ;;
    *) echo "usage: $0 [--read-data]" >&2; exit 2 ;;
esac
{resticCommand(style, remote_dir)} --no-lock check "$@" || exit 2
"""
        else:
            mode = style["mode"]
            if mode in ("rsync_basic", "rsync_remote"):
                remote_options = " -s" if mode == "rsync_remote" else ""
                check_command = f'''if [[ "${{DEST_DIR%%/*}}" == *:* ]]; then
    rsync{remote_options} --list-only -- "$DEST_DIR" >/dev/null || exit 2
elif [[ ! -d "$DEST_DIR" ]]; then
    echo "destination directory not found: $DEST_DIR" >&2
    exit 2
fi
if ! changes=$(rsync -anci{remote_options} --delete --out-format='%i %n%L' \\
    --exclude-from="$EXCLUDE_FILE" --exclude-from="$EXCLUDE_FILE_INFERRED" \\
    -- "$SOURCE_DIR" "$DEST_DIR"); then
    echo "rsync check failed" >&2
    exit 2
fi
if [[ -n "$changes" ]]; then
    printf '%s\\n' "$changes"
    exit 1
fi
echo "mirror matches"'''
            elif mode in ("rclone_basic", "rclone_remote"):
                check_command = '''for endpoint in "$SOURCE_DIR" "$DEST_DIR"; do
    rclone lsjson --stat --links -- "$endpoint" >/dev/null || exit 2
done
log=$(mktemp) || exit 2
trap 'rm -f -- "$log"' EXIT
if changes=$(rclone check --download --links --log-level NOTICE --log-format '' --combined - \\
    --exclude-from "$EXCLUDE_FILE" --exclude-from "$EXCLUDE_FILE_INFERRED" \\
    -- "$SOURCE_DIR" "$DEST_DIR" 2>"$log"); then
    echo "mirror matches"
    exit 0
fi
cat "$log" >&2
printf '%s\\n' "$changes" | grep -E '^[+*-] ' || true
if ! grep -q '^! ' <<< "$changes" && grep -Eq '^NOTICE: Failed to check: [0-9]+ differences found$' "$log"; then
    exit 1
fi
exit 2'''
                if style.get('max_component_bytes'):
                    check_command = check_command.replace('rclone check ', f'{rcloneCommand(style)} check ')
                    check_command = '\n'.join(line for line in check_command.split('\n')
                                               if not line.lstrip().startswith('--exclude-from'))
            else:
                check_command = 'echo "no check for custom jobs" >&2; exit 2'
            with (Path(__file__).resolve().parent / "templates/verify.sh").open() as infile:
                script = infile.read().format(
                    source_dir=fixPath(source_dir),
                    remote_dir=fixPath(remote_dir),
                    source_mountpoint=fixPath(source_mountpoint),
                    remote_mountpoint=fixPath(remote_mountpoint),
                    mount_checks=generateMountpointChecks(check_source, check_remote, 2),
                    check_command=check_command,
                )

        verification_script_name = "verify.sh"
        writeTextToFile(generated_folder + verification_script_name, script)
        subprocess.run(["chmod", "+x", generated_folder + verification_script_name])

    def generateTimerHelperFiles(manual_only, interval_minutes):
        generated_folder = folder + "/"
        os.makedirs(generated_folder, exist_ok=True)

        if manual_only:
            writeTextToFile(generated_folder + "MANUAL_ONLY.kf", "")

        timemark_marker_filename = "last_executed_on.kf"
        timemark_content = f"""#!/bin/sh
date +%s > "$(dirname "$0")/{timemark_marker_filename}"
        """
        timemark_script_filename = "remember_current_timestamp.sh"
        writeTextToFile(generated_folder + timemark_script_filename, timemark_content)
        subprocess.run(["chmod", "+x", generated_folder + timemark_script_filename])

        if INITIALLY_OVERDUE:
            writeTextToFile(generated_folder + timemark_marker_filename, "0")
        else:
            subprocess.run([generated_folder + timemark_script_filename])

        interval_content = str(interval_minutes * 60)  # to unix timestamp format
        interval_filename = "exec_every_n_sec.kf"
        writeTextToFile(generated_folder + interval_filename, interval_content)

    def generateMainCommand(style_data, source_dir, remote_dir):
        if style_data["mode"] in ("rsync_basic", "rsync_remote"):
            remote_options = ""
            if style_data["mode"] == "rsync_remote":
                endpoints = (source_dir, remote_dir)
                remote_paths = [path for path in endpoints if ":" in path.split("/", 1)[0]]
                if len(remote_paths) != 1 or not re.match(
                    r"^(?:[^\s:@/]+@)?(?:\[[^\]]+\]|[^\s:@/]+):(?!:)", remote_paths[0]
                ):
                    warn("rsync_remote needs one SSH endpoint (host:path)", abort=True)
                remote_options = " -zs --mkpath"
            return f"""
if [[ "$DEST_DIR" == /* ]]; then
    mkdir -p "$DEST_DIR"
fi
rsync -a{remote_options} --delete --info=progress2 --out-format='%n%L' --stats --exclude-from="$EXCLUDE_FILE" --exclude-from="$EXCLUDE_FILE_INFERRED" "$SOURCE_DIR" "$DEST_DIR"
"""
        elif style_data["mode"] in ("rclone_basic", "rclone_remote"):
            command = '''rclone sync "$SOURCE_DIR" "$DEST_DIR" --links --exclude-from "$EXCLUDE_FILE" --exclude-from "$EXCLUDE_FILE_INFERRED" --log-level NOTICE --stats 5s --stats-file-name-length 0 --stats-log-level NOTICE'''
            if style_data.get('max_component_bytes'):
                if ':' in source_dir.split('/', 1)[0]:
                    raise ValueError('max_component_bytes requires a local rclone source')
                launcher = rcloneCommand(style_data, '"$SCRIPT_DIR/skipped-long-names.log"')
                command = command.replace('rclone sync ', f'{launcher} sync ', 1)
                command = command.replace('--exclude-from "$EXCLUDE_FILE" --exclude-from "$EXCLUDE_FILE_INFERRED" ', '')
            return command
        elif style_data["mode"] == "restic_basic":
            if not source_dir.startswith("/"):
                warn("restic_basic needs an absolute local source path", abort=True)
            password_file = style_data.get("password_file")
            source_path = os.path.realpath(source_dir)
            password_check = ""
            auth = "--insecure-no-password"
            if style_data.get("insecure_no_password") is True:
                if "password_file" in style_data:
                    warn("choose insecure_no_password or password_file, not both", abort=True)
            else:
                if not isinstance(password_file, str) or not os.path.isabs(password_file):
                    raise ValueError("restic_basic needs an absolute password_file path")
                if os.path.commonpath([source_path, os.path.realpath(password_file)]) == source_path:
                    warn("restic password file must be outside the source", abort=True)
                auth = '-p "$PASSWORD_FILE"'
                password_check = f"""PASSWORD_FILE=$(realpath -e -- {fixPath(password_file)})
if [[ "$PASSWORD_FILE" == "${{SOURCE_DIR%/}}/"* ]]; then
    echo "restic password file must be outside the source" >&2
    exit 1
fi
"""
            if not remote_dir.startswith(("/", "sftp:", "rclone:")):
                warn("restic_basic needs an absolute repository path, sftp: or rclone:", abort=True)
            if remote_dir.startswith("/") and os.path.commonpath(
                [source_path, os.path.realpath(remote_dir)]
            ) == source_path:
                warn("restic repository must be outside the source", abort=True)
            return f"""SOURCE_DIR=$(realpath -e -- "$SOURCE_DIR")
{password_check}if [[ "$DEST_DIR" == /* ]]; then
    DEST_DIR=$(realpath -m -- "$DEST_DIR")
    if [[ "$DEST_DIR" == "$SOURCE_DIR" || "$DEST_DIR" == "${{SOURCE_DIR%/}}/"* ]]; then
        echo "restic repository must be outside the source" >&2
        exit 1
    fi
fi
backup_snapshot() {{
    RESTIC_PROGRESS_FPS=1 restic -r "$DEST_DIR" {auth} --json backup \\
        --exclude-file "$EXCLUDE_FILE" --exclude-file "$EXCLUDE_FILE_INFERRED" -- "$SOURCE_DIR"
}}
# Only a missing repository should take the slower initialization path.
if backup_snapshot; then
    :
else
    repo_status=$?
    if [ "$repo_status" -ne 10 ]; then
        exit "$repo_status"
    fi
{generateMountpointChecks(False, job["remote"]["check_if_mounted"], 75)}
    if [[ "$DEST_DIR" == /* && -e "$DEST_DIR" ]]; then
        if [[ ! -d "$DEST_DIR" ]] || ! entries=$(ls -A -- "$DEST_DIR") || [[ -n "$entries" ]]; then
            echo "refusing to initialize a nonempty repository path: $DEST_DIR" >&2
            exit 1
        fi
    fi
    restic -r "$DEST_DIR" {auth} init
    backup_snapshot
fi
"""
        elif (
            style_data["mode"] == "custom"
        ):  # FIXME: this behavior not really needed anymore
            # Keep the original substitution rules for existing custom commands.
            return style_data["main_command"].format(
                excluded_dirs_abs_path=os.path.abspath(f"./generated/{title}/excluded_dirs.txt"),
                source_dir=source_dir.replace(" ", "\\ "),
                remote_dir=remote_dir.replace(" ", "\\ "),
            )

    def checkCommand(command):
        if not command.strip():
            return ""
        return f"""{{
:
{command}
}}
status=$?
if [ "$status" -ne 0 ]; then
    exit "$status"
fi"""


    def generateMountpointChecks(check_source, check_dest, status=1):
        result = ""
        template = """if mountpoint -q -- "${type_uc}_MOUNT"; then
    :
else
    mount_status=$?
    if [ "$mount_status" -eq 32 ] || {{ [ "$mount_status" -eq 1 ] && [ ! -e "${type_uc}_MOUNT" ] && [ -x "$(dirname -- "${type_uc}_MOUNT")" ]; }}; then
        echo "{type_lc} is not mounted: ${type_uc}_MOUNT" >&2
        exit {status}
    fi
    echo "could not check {type_lc} mount: ${type_uc}_MOUNT" >&2
    exit {error_status}
fi\n"""
        if check_source:
            result += template.format(type_lc="source", type_uc="SOURCE", status=status, error_status=2 if status == 2 else 1)
        if check_dest:
            result += template.format(type_lc="destination", type_uc="DEST", status=status, error_status=2 if status == 2 else 1)
        return result

    def generateCopyJob(
        source_dir,
        source_mountpoint,
        check_source,
        remote_dir,
        remote_mountpoint,
        check_remote,
        job_name,
        description,
        category,
        precommand,
        maincommand,
        postcommand,
        style_data,
    ):
        notifier = fixPath(str(Path(__file__).resolve().with_name("backup_notifications.py")))
        script = f"""#!/bin/bash
# {style_data["mode"]}
set -e

# Keep custom hooks and commands in a separate shell from the manual notifier.
if [[ "${{KARUBACKUP_SUPERVISED:-}}" != 1 ]]; then
    exec python3 {notifier} {fixPath(job_name)} "$0" "$@"
fi

YW='\033[1;33m'
NC='\033[0m'

echo {fixPath(f"-=- {description}")}

#params
SCRIPT_DIR="$(dirname "$(readlink -f "$0")")"
JOB_NAME={fixPath(job_name)}

SOURCE_MOUNT={fixPath(source_mountpoint)}
DEST_MOUNT={fixPath(remote_mountpoint)}
SOURCE_DIR={fixPath(source_dir)}
DEST_DIR={fixPath(remote_dir)}
EXCLUDE_FILE="$SCRIPT_DIR/excluded_dirs.txt" # by job
EXCLUDE_FILE_INFERRED="$SCRIPT_DIR/excluded_dirs_inferred.txt"

#job
echo "${{YW}}-=- STARTING SYNC JOB -=-${{NC}}"
START_TIME=$(date +%s)

{checkCommand(precommand)}
{'echo "${YW}-=- Precommand ran.${NC}"' if precommand else ""}

{generateMountpointChecks(check_source, check_remote, 75)}
if [[ "${{SOURCE_DIR%%/*}}" != *:* && -f "${{SOURCE_DIR}}.karubackup_ignore.txt" ]]; then
    cat "${{SOURCE_DIR}}.karubackup_ignore.txt" > "$EXCLUDE_FILE_INFERRED"
else
    : > "$EXCLUDE_FILE_INFERRED"
fi

{checkCommand(maincommand)}
echo "${{YW}}-=- Maincommand ran.${{NC}}"

{checkCommand(postcommand)}
{'echo "${YW}-=- Postcommand ran.${NC}"' if postcommand else ""}

# calculate time elapsed
END_TIME=$(date +%s)
DURATION=$((END_TIME - START_TIME))
MIN=$((DURATION / 60))
SEC=$((DURATION % 60))
echo ""
echo "${{YW}}-=- SYNC JOB FINISHED IN ${{MIN}}min ${{SEC}}sec -=-${{NC}}"
        """
        # precommand; match style: rsync from source to remote recursive, minimal, progress
        os.makedirs(folder, exist_ok=True)
        filename = f"{folder}/copy.sh"
        writeTextToFile(filename, script)
        subprocess.run(["chmod", "+x", filename])

    category = processCategory(job["category"])
    description = processDescription(job["description"], category)
    style_data = processStyle(job["style"])

    source_dir, source_mountpoint, check_source = processSource(job["source"])
    remote_dir, remote_mountpoint, check_remote = processRemote(
        job["remote"], style_data, title, category
    )
    precommand = job.get("precommand", "")
    maincommand = generateMainCommand(style_data, source_dir, remote_dir)
    postcommand = job.get("postcommand", "")
    manual_only, interval = processTrigger(job["trigger"])
    generateCopyJob(
        source_dir,
        source_mountpoint,
        check_source,
        remote_dir,
        remote_mountpoint,
        check_remote,
        title,
        description,
        category,
        precommand,
        maincommand,
        postcommand,
        style_data,
    )
    generateTimerHelperFiles(manual_only, interval)
    writeTextToFile(f"{folder}/destination.kf", remote_dir)
    writeTextToFile(f"{folder}/destination_base.kf", remote_mountpoint)
    writeTextToFile(f"{folder}/source.kf", source_dir)
    data = schedule(job.get('schedule', {}))
    if style_data['mode'] == 'custom' or precommand.strip() or postcommand.strip():
        data['resources'] = []
    writeTextToFile(f"{folder}/schedule.json", json.dumps(data))
    generateVerificationFiles(
        source_dir, source_mountpoint, check_source,
        remote_dir, remote_mountpoint, check_remote, style_data,
    )


class GenerationBusy(Exception):
    pass


class BackupsRunning(Exception):
    pass


@contextmanager
def lock_generation(wait, abort_running):
    with ExitStack() as locks:
        if wait or abort_running:
            request = locks.enter_context(open(".generation-request.lock", "a"))
            try:
                fcntl.flock(request, fcntl.LOCK_EX | (fcntl.LOCK_NB if abort_running else 0))
            except BlockingIOError:
                raise GenerationBusy from None
        lock = locks.enter_context(open(".generation.lock", "a"))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            if not abort_running:
                raise BackupsRunning from None
            abort_current(Path.cwd())
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise GenerationBusy from None
        if not (wait or abort_running):
            request = locks.enter_context(open(".generation-request.lock", "a"))
            try:
                fcntl.flock(request, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                raise GenerationBusy from None
        yield


def generate_job_files(*, wait=False, abort_running=False):
    generated = Path("generated")
    previous = Path(".generated-previous")
    with lock_generation(wait, abort_running), TemporaryDirectory(dir=".") as tmp:
        if previous.exists():
            if generated.exists():
                shutil.rmtree(previous)
            else:
                previous.rename(generated)
        config = readJson("jobs.jsonc")
        jobs = config["jobs"]
        staged = Path(tmp) / "new"
        staged.mkdir()
        (staged / 'scheduler.json').write_text(json.dumps(config.get('scheduler', {})))
        parallel_limit(staged)
        for title, job in jobs.items():
            if Path(title).name != title or title in ("", ".", ".."):
                raise ValueError("invalid job name")
            processJob(title, job, str(staged))
            new = staged / title
            old = generated / title
            for script in new.glob("*.sh"):
                subprocess.run(["bash", "-n", script], check=True)
                if not os.access(script, os.X_OK):
                    raise ValueError(f"script isn't executable: {script.name}")
            if all((old / name).is_file() and (old / name).read_bytes() == (new / name).read_bytes()
                   for name in ("copy.sh", "excluded_dirs.txt")):
                for name in ("last_executed_on.kf", "last_attempt.kf"):
                    if (old / name).is_file():
                        shutil.copyfile(old / name, new / name)
        if generated.exists():
            generated.rename(previous)
        try:
            staged.rename(generated)
        except OSError:
            if previous.exists():
                previous.rename(generated)
            raise
        if previous.exists():
            shutil.rmtree(previous)
        print(f"Generated {len(jobs)} jobs")


def main():
    parser = argparse.ArgumentParser(description="Regenerate backup jobs.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--wait", action="store_true", help="wait for active scheduled backups to finish")
    mode.add_argument("--abort-running", action="store_true", help="stop this checkout's active scheduled backups first")
    args = parser.parse_args()
    if args.wait:
        print("Waiting for current backups if needed. Press Ctrl+C to cancel the wait.", file=sys.stderr)
    try:
        try:
            generate_job_files(wait=args.wait, abort_running=args.abort_running)
        except BackupsRunning:
            print("Scheduled backups are running or another regeneration is in progress; no job files changed.", file=sys.stderr)
            if not (sys.stdin.isatty() and sys.stderr.isatty()):
                print("Retry later or use ./start_generate.sh --wait or --abort-running.", file=sys.stderr)
                return 1
            print("[w] Wait, [a] Abort scheduled backups in this checkout, [Enter] Cancel: ",
                  end="", file=sys.stderr, flush=True)
            answer = sys.stdin.readline().strip().lower()
            if answer == "a":
                generate_job_files(abort_running=True)
            elif answer in ("w", "y", "yes"):
                print("Waiting for current backups. Press Ctrl+C to cancel the wait.", file=sys.stderr)
                generate_job_files(wait=True)
            else:
                return 1
    except GenerationBusy:
        print("The generation lock is still held; no job files were changed. Try again later.", file=sys.stderr)
        return 1
    except StopError as error:
        print(f"Could not stop scheduled backups: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nRegeneration interrupted.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
