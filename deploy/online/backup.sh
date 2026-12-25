#!/bin/sh
# Makes the automatic database backups (spec 15b, R7 and R8). Runs in the "backup"
# container, which has the same PostgreSQL programs as the database.
#
#   sh backup.sh           keeps running: a backup each time the newest one is old enough
#   sh backup.sh healthy   for Docker's health check: is the newest backup new enough?
#
# A backup is finsight_app-20261225-103000.dump (UTC time). Restore: restore.sh.
set -u
# New files can be read only by their owner: they hold everything in the database.
umask 077

FOLDER="${BACKUP_INSIDE_FOLDER:-/backups}"
EVERY_HOURS="${BACKUP_EVERY_HOURS:-24}"
KEEP="${BACKUP_KEEP:-14}"
RETRY_SECONDS=300

# check_number NAME VALUE MOST: stops when VALUE is not a whole number from 1 to MOST.
check_number() {
    good=yes
    case "$2" in
        "" | *[!0-9]* | 0* | ????*) good=no ;;
    esac
    if [ "$good" = "yes" ] && [ "$2" -gt "$3" ]; then
        good=no
    fi
    if [ "$good" = "no" ]; then
        echo "$1 must be a whole number from 1 to $3, not '$2'." >&2
        exit 1
    fi
}

# The names of all finished backups, oldest first. Only names of exactly our shape, so
# no other file in the folder is ever counted or deleted. A name with a time in the future
# (the clock was once wrong) is left out too: it would count as the newest one for ever.
backups() {
    now="finsight_app-$(date -u +%Y%m%d-%H%M%S).dump"
    ls "$FOLDER" | grep -E '^finsight_app-[0-9]{8}-[0-9]{6}\.dump$' | sort |
        awk -v now="$now" '$0 <= now'
}

# The age of the newest backup in seconds. Nothing when there is none.
newest_age() {
    newest=$(backups | tail -n 1)
    if [ -z "$newest" ]; then
        return
    fi
    # finsight_app-20261225-103000.dump becomes "2026-12-25 10:30:00".
    when=$(echo "$newest" | sed -E 's/^.*-(....)(..)(..)-(..)(..)(..)\.dump$/\1-\2-\3 \4:\5:\6/')
    made=$(date -u -d "$when" +%s 2>/dev/null) || return
    echo $(($(date -u +%s) - made))
}

# is_newer_than SECONDS: true when the newest backup is younger than that.
is_newer_than() {
    age=$(newest_age)
    [ -n "$age" ] && [ "$age" -lt "$1" ]
}

# Writes to unfinished.part first. The file gets its real name only when it is complete,
# so a half-written file never looks like a backup. After a failure it is removed: the
# database is often on the same disk and needs the space.
make_backup() {
    name="finsight_app-$(date -u +%Y%m%d-%H%M%S).dump"
    part="${FOLDER:?}/unfinished.part"
    if ! pg_dump --format=custom --dbname=finsight_app --file="$part"; then
        echo "backup: FAILED, pg_dump did not finish" >&2
        rm -f "$part"
        return 1
    fi
    # Read all of it once. (pg_restore --list reads only the start of the file.)
    if ! pg_restore --file=/dev/null "$part"; then
        echo "backup: FAILED, the new file cannot be read" >&2
        rm -f "$part"
        return 1
    fi
    if ! mv "$part" "$FOLDER/$name"; then
        echo "backup: FAILED, the file could not get its name" >&2
        rm -f "$part"
        return 1
    fi
    echo "backup: saved $name"
}

# Only after a good backup: deletes the oldest ones, so KEEP of them are left.
delete_old_backups() {
    backups | head -n "-$KEEP" | while read -r old; do
        rm -f "${FOLDER:?}/${old:?}"
        echo "backup: deleted the old $old"
    done
}

# Waits, but still stops at once when Docker asks.
wait_seconds() {
    sleep "$1" &
    wait $!
}

check_number BACKUP_EVERY_HOURS "$EVERY_HOURS" 168
check_number BACKUP_KEEP "$KEEP" 365

if [ "${1:-}" = "healthy" ]; then
    # One hour later than planned is still fine.
    is_newer_than $(((EVERY_HOURS + 1) * 3600))
    exit
fi

trap 'exit 0' TERM INT
echo "backup: every $EVERY_HOURS hours, the newest $KEEP are kept"
while true; do
    if is_newer_than $((EVERY_HOURS * 3600)); then
        wait_seconds 60
    elif make_backup; then
        delete_old_backups
    else
        wait_seconds "$RETRY_SECONDS"
    fi
done
