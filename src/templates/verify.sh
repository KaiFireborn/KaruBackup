#!/bin/bash
set -e

SOURCE_DIR={source_dir}
DEST_DIR={remote_dir}
SOURCE_MOUNT={source_mountpoint}
DEST_MOUNT={remote_mountpoint}
EXCLUDE_FILE="$(dirname "$0")/excluded_dirs.txt"
EXCLUDE_FILE_INFERRED=/dev/null

{mount_checks}
if [[ "${{SOURCE_DIR%%/*}}" != *:* && -f "${{SOURCE_DIR}}.karubackup_ignore.txt" ]]; then
    EXCLUDE_FILE_INFERRED="${{SOURCE_DIR}}.karubackup_ignore.txt"
fi

{check_command}
