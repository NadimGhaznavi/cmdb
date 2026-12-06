#!/bin/sh
# Executed on the source host as cmdbagent. stdout is reserved for metadata.
set -eu
umask 077
base=$1
relative=$2
shift 2
mode=directory
if [ "$1" = --paths ]; then
    mode=paths
    shift
fi
[ "$#" -gt 0 ] || { echo 'Select source paths to back up.' >&2; exit 1; }

cd -- "$base"
base=$(pwd -P)
primary=$(realpath -e -- "$1")
for path in "$@"; do
    source=$(realpath -e -- "$path")
    [ "$source" != / ] && { [ -f "$source" ] || [ -d "$source" ]; } || {
        echo 'Select existing source files or directories other than /.' >&2; exit 1;
    }
    # Refuse to archive the backup destination recursively.
    case "$base/" in "$source/"*) echo 'Backup directory is inside the source directory.' >&2; exit 1 ;; esac
done
if [ "$mode" = directory ]; then
    [ "$#" -eq 1 ] && [ -d "$source" ] || { echo 'Select an existing application directory.' >&2; exit 1; }
    set -- "$source"
fi
directory=${relative%/*}
mkdir -p -- "$directory"
lock=$(printf '%s' "$primary" | sha256sum)
lock=${lock%% *}
exec 9>"$directory/.$lock.lock"
flock -n 9 || { echo 'A backup of this source is already running.' >&2; exit 1; }
temporary=$(mktemp "$directory/.backup-XXXXXXXX.part")
sources=
trap 'rm -f -- "$temporary"; [ -z "$sources" ] || rm -f -- "$sources"' EXIT
trap 'exit 1' HUP INT TERM
if [ "$mode" = paths ]; then
    sources=$(mktemp "$directory/.sources-XXXXXXXX.part")
    for path in "$@"; do printf '%s\0' "${path#/}"; done > "$sources"
    tar -czf "$temporary" -C / --null --verbatim-files-from -T "$base/$sources"
else
    tar -czf "$temporary" -C "${source%/*}/" -- "${source##*/}"
fi
size=$(stat -c %s -- "$temporary")
checksum=$(sha256sum < "$temporary")
checksum=${checksum%% *}
ln -- "$temporary" "$relative"
printf '%s %s\n' "$size" "$checksum"
