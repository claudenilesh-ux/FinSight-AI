#!/bin/sh
# Brings a backup back (spec 15b, R9). Run it on the server, from the project folder:
#
#   sh deploy/online/restore.sh backups/finsight_app-20261225-103000.dump
#
# The backup is loaded into a new database next to the current one. Only when that has
# worked do the two change places. The old database is kept, so nothing is lost.
# The file must be in the backup folder (BACKUP_FOLDER, normally backups/).
set -eu
cd "$(dirname "$0")/../.."

FILE="${1:-}"
FILE="${FILE#backups/}"
case "$FILE" in
    "" | */*)
        echo "Usage: sh deploy/online/restore.sh backups/<file>.dump" >&2
        echo "The file must be in the backup folder; no other folder can be given." >&2
        exit 1
        ;;
esac
OLD="finsight_before_$(date -u +%Y%m%d_%H%M%S)"

compose() {
    docker compose --profile app --profile online "$@"
}

# Runs one step of restore-steps.sh next to the database, where the backups are.
step() {
    compose run --rm --no-deps -T --entrypoint sh backup /online/restore-steps.sh "$@" < /dev/null
}

echo "restore: project ${COMPOSE_PROJECT_NAME:-finsight}, file $FILE"
echo "restore: checking the whole file"
step check "$FILE"

# Runs on every way out, also after Ctrl-C or a lost connection: the app must run again.
CHANGING=no
start_again() {
    result=$?
    # From here on nothing may stop this script half-way: no signal, and no message that
    # cannot be shown because the terminal is gone.
    trap - EXIT
    trap '' HUP INT TERM PIPE
    set +e

    # "up", not "start": it also works when Docker's old "migrate" container was removed.
    # The output goes into a variable, because the terminal may be gone. A second Ctrl-C
    # can still end one try, so there are three.
    started=no
    for try in 1 2 3; do
        if output=$(compose up -d --no-build --no-deps --wait api worker backup 2>&1); then
            started=yes
            break
        fi
    done
    if [ "$started" = "no" ]; then
        result=1
        echo "$output" >&2
        echo "restore: the app did NOT start again. Run the usual start command:" >&2
        echo "  docker compose --profile app --profile online up -d --wait" >&2
    fi

    if [ "$result" -ne 0 ]; then
        echo "restore: FAILED" >&2
        if [ "$CHANGING" = "yes" ]; then
            # Only the database knows how far the last step came.
            found=$(compose exec -T db psql -U finsight -d postgres -Atc \
                "SELECT 1 FROM pg_database WHERE datname = '$OLD'" < /dev/null)
            if [ "$found" = "1" ]; then
                echo "restore: but the backup IS in use now. The old database is $OLD." >&2
            fi
        fi
    fi
    exit "$result"
}
trap start_again EXIT
trap 'exit 1' HUP INT TERM PIPE
compose stop api worker backup

echo "restore: loading it into a new database"
step load "$FILE"

echo "restore: bringing its tables up to date"
compose run --rm --no-deps -T migrate \
    sh -c 'DATABASE_URL="${DATABASE_URL%/*}/finsight_restore" alembic upgrade head' < /dev/null

# Jobs and saved results from after the backup do not belong to it. Waiting documents are
# queued again by the worker's regular check.
echo "restore: emptying the job queue and the saved results"
compose exec -T redis redis-cli -n 4 flushdb < /dev/null

echo "restore: changing places"
CHANGING=yes
step swap "$OLD"

echo "restore: done. The old database is kept as $OLD. When you no longer need it:"
echo "  docker compose exec db dropdb -U finsight $OLD"
