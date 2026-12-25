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

if [ $# -ne 1 ]; then
    echo "Usage: sh deploy/online/restore.sh backups/<file>.dump" >&2
    exit 1
fi
FILE=$(basename "$1")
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

# Only what runs now is stopped, and started again on every way out.
RUNNING=""
for service in api worker backup; do
    if compose ps --services --status running | grep -qx "$service"; then
        RUNNING="$RUNNING $service"
    fi
done
start_again() {
    result=$?
    trap - EXIT
    if [ -n "$RUNNING" ]; then
        # No quotes: each name is one word of its own.
        compose start $RUNNING || result=1
    fi
    if [ "$result" -ne 0 ]; then
        echo "restore: FAILED" >&2
    fi
    exit "$result"
}
trap start_again EXIT
trap 'exit 1' INT TERM
if [ -n "$RUNNING" ]; then
    compose stop $RUNNING
fi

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
step swap "$OLD"

echo "restore: done. The old database is kept as $OLD. When you no longer need it:"
echo "  docker compose exec db dropdb -U finsight $OLD"
