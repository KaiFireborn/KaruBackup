#!/bin/bash
set -e

cd -- "$(dirname -- "$0")"
kpackagetool6 --type Plasma/Applet --upgrade ./org.karubackup.status
systemctl --user restart plasma-plasmashell.service
