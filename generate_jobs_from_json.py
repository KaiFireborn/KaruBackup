import json5
import subprocess
import os
import re
import shlex
import shutil
import traceback

APP_NAME = "KaruBackup"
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


def processJob(title, job):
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
        os.makedirs(f"./generated/{title}", exist_ok=True)
        writeTextToFile(
            f"./generated/{title}/excluded_dirs.txt", "\n".join(excluded_dirs_total)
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
        # TODO: check what unit kron and stuff use, assuming seconds
        interval = trigger["every_n_units"]
        manual_only, on_update = False, False
        if trigger["every_n_units"] == -1:
            manual_only = True
        elif trigger["every_n_units"] == 0:
            on_update = True  # check how rsync can be made to watch for fiel changes?
        elif trigger["every_n_units"] > 0:
            match trigger["unit"]:
                case "minute":
                    interval *= 1
                case "hour":
                    interval *= 60
                case "day":
                    interval *= 60 * 24
                case "week":
                    interval *= 60 * 24 * 7
                case _:
                    warn(
                        f"Invalid schedule option unit: {trigger['unit']}, allowed minute/hour/day/week",
                        abort=True,
                    )
        else:
            warn(
                f"Invalid schedule option mode: {trigger['every_n_units']}, allowed -1 to +inf "
            )

        return manual_only, on_update, interval

    def processStyle(style):
        if style["mode"] not in ACCEPTED_STYLE_MODES:
            warn(f"No style {style['mode']} found.", abort=True)
        return style

    def processCategory(category):
        return category

    def processDescription(description, category):
        return description + " " + category

    def resticCommand(style, remote_dir):
        return f'restic -r {fixPath(remote_dir)} -p {fixPath(style["password_file"])}'

    def generateVerificationFiles(
        source_dir, source_mountpoint, check_source,
        remote_dir, remote_mountpoint, check_remote, style,
    ):
        job_name = title
        generated_folder = f"./generated/{job_name}/"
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
            else:
                check_command = 'echo "no check for custom jobs" >&2; exit 2'
            with open("templates/verify.sh", "r") as infile:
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

    def generateTimerHelperFiles(job_name, manual_only, on_update, interval_minutes):
        generated_folder = f"./generated/{job_name}/"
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
rsync -a{remote_options} --delete --info=progress2 --stats --exclude-from="$EXCLUDE_FILE" --exclude-from="$EXCLUDE_FILE_INFERRED" "$SOURCE_DIR" "$DEST_DIR"
"""
        elif style_data["mode"] in ("rclone_basic", "rclone_remote"):
            return """rclone sync "$SOURCE_DIR" "$DEST_DIR" --links --exclude-from "$EXCLUDE_FILE" --exclude-from "$EXCLUDE_FILE_INFERRED" --log-level WARNING"""
        elif style_data["mode"] == "restic_basic":
            if not source_dir.startswith("/"):
                warn("restic_basic needs an absolute local source path", abort=True)
            password_file = style_data.get("password_file")
            if not isinstance(password_file, str) or not os.path.isabs(password_file):
                warn("restic_basic needs an absolute password_file path", abort=True)
            source_path = os.path.realpath(source_dir)
            if os.path.commonpath([source_path, os.path.realpath(password_file)]) == source_path:
                warn("restic password file must be outside the source", abort=True)
            if not remote_dir.startswith(("/", "sftp:", "rclone:")):
                warn("restic_basic needs an absolute repository path, sftp: or rclone:", abort=True)
            if remote_dir.startswith("/") and os.path.commonpath(
                [source_path, os.path.realpath(remote_dir)]
            ) == source_path:
                warn("restic repository must be outside the source", abort=True)
            return f"""SOURCE_DIR=$(realpath -e -- "$SOURCE_DIR")
PASSWORD_FILE=$(realpath -e -- {fixPath(password_file)})
if [[ "$PASSWORD_FILE" == "${{SOURCE_DIR%/}}/"* ]]; then
    echo "restic password file must be outside the source" >&2
    exit 1
fi
if [[ "$DEST_DIR" == /* ]]; then
    DEST_DIR=$(realpath -m -- "$DEST_DIR")
    if [[ "$DEST_DIR" == "$SOURCE_DIR" || "$DEST_DIR" == "${{SOURCE_DIR%/}}/"* ]]; then
        echo "restic repository must be outside the source" >&2
        exit 1
    fi
fi
restic -r "$DEST_DIR" -p "$PASSWORD_FILE" backup \\
    --exclude-file "$EXCLUDE_FILE" --exclude-file "$EXCLUDE_FILE_INFERRED" -- "$SOURCE_DIR"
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

    def generateNotificationCommand(kind, content):
        return f"""notify-send -a "{APP_NAME}" -t 5100 "{APP_NAME} - {kind}" "{content}" || true"""

    def getEnvVariablesForNotifs():
        return f"""# formatting
YW='\033[1;33m'
NC='\033[0m'
export DISPLAY=:0
export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{os.getuid()}/bus
        """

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
        script = f"""#!/bin/bash
# {style_data["mode"]}
set -e

{getEnvVariablesForNotifs()}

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
{generateNotificationCommand(style_data["mode"], "$JOB_NAME started. From $SOURCE_DIR to $DEST_DIR")}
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
{generateNotificationCommand(style_data["mode"], "$JOB_NAME finished in $MIN min $SEC sec")}
        """  # TODO: improve final notification with number of copied files and so on
        # precommand; match style: rsync from source to remote recursive, minimal, progress
        os.makedirs(f"./generated/{job_name}/", exist_ok=True)
        filename = f"./generated/{job_name}/copy.sh"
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
    manual_only, on_update, interval = processTrigger(job["trigger"])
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
    generateTimerHelperFiles(title, manual_only, on_update, interval)
    writeTextToFile(f"./generated/{title}/destination.kf", remote_dir)
    writeTextToFile(f"./generated/{title}/destination_base.kf", remote_mountpoint)
    generateVerificationFiles(
        source_dir, source_mountpoint, check_source,
        remote_dir, remote_mountpoint, check_remote, style_data,
    )


def clearGeneratedFolder():
    folder = "./generated/"
    for filename in os.listdir(folder):
        file_path = os.path.join(folder, filename)
        try:
            if os.path.isfile(file_path) or os.path.islink(file_path):
                os.unlink(file_path)
            elif os.path.isdir(file_path):
                shutil.rmtree(file_path)
        except Exception as e:
            print("Failed to delete %s. Reason: %s" % (file_path, e))
    print("Cleared generated/ folder")


def listJobs(verbose=False):
    # for every folder in generated, check when the job last attempted and last succesful from its log, potentially with extra data
    # also list jobs from jobs.jsonc which were configured but failed to be generated
    pass  # TODO


def generate_job_files():
    clearGeneratedFolder()
    config = readJson("jobs.jsonc")
    for title, job in config["jobs"].items():
        try:
            processJob(title, job)
            print("Processed job", title)
        except Exception as e:
            print(f"AE: Generating job {title} failed!!!", e)
            traceback.print_exc()


if __name__ == "__main__":
    generate_job_files()
