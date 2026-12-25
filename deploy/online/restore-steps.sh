#!/bin/sh
# The database steps of restore.sh. They run in a "backup" container, which can read the
# backups and reach the database. Not for running by hand.
set -eu
FOLDER=/backups

case "$1" in
    check)
        if [ ! -f "$FOLDER/$2" ]; then
            echo "There is no $2 in the backup folder." >&2
            exit 1
        fi
        # Reads every part, so a cut-off file is found here.
        pg_restore --file=/dev/null "$FOLDER/$2"
        ;;
    load)
        # An earlier restore that stopped half-way can have left this one.
        dropdb --if-exists --force finsight_restore
        createdb finsight_restore
        pg_restore --exit-on-error --dbname=finsight_restore "$FOLDER/$2"
        ;;
    swap)
        # Nobody may be connected during a rename.
        psql --quiet --dbname=postgres --set=ON_ERROR_STOP=1 --output=/dev/null --command="
            SELECT pg_terminate_backend(pid) FROM pg_stat_activity
            WHERE datname IN ('finsight_app', 'finsight_restore')"
        # Both renames in one transaction: there is never a moment without finsight_app.
        psql --quiet --dbname=postgres --set=ON_ERROR_STOP=1 --single-transaction \
            --command="ALTER DATABASE finsight_app RENAME TO $2" \
            --command="ALTER DATABASE finsight_restore RENAME TO finsight_app"
        ;;
    *)
        echo "Unknown step: $1" >&2
        exit 1
        ;;
esac
