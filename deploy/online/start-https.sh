#!/bin/sh
# Checks the settings for going online, then starts Caddy (spec 15b, R2 and R3).
# Runs inside the "https" container. The password is never printed.
set -eu

stop() {
    echo "$1" >&2
    exit 1
}

SITE_ADDRESS="${SITE_ADDRESS:-}"
DEMO_USER="${DEMO_USER:-demo}"
DEMO_PASSWORD="${DEMO_PASSWORD:-}"

# In these patterns, [!...] means "any character that is not one of these".
case "$SITE_ADDRESS" in
    "") stop "Set SITE_ADDRESS in .env to your web address, such as demo.example.com." ;;
    *[!A-Za-z0-9.-]* | .* | -*)
        stop "SITE_ADDRESS must be only a host name, such as demo.example.com (no http://, port or path)." ;;
esac

case "$DEMO_USER" in
    *[!A-Za-z0-9._-]*) stop "DEMO_USER may have only letters, digits, '.', '_' and '-'." ;;
esac

if [ -z "$DEMO_PASSWORD" ]; then
    stop "Set DEMO_PASSWORD in .env. FinSight never goes online without a password."
fi
length=$(printf '%s' "$DEMO_PASSWORD" | wc -c)
if [ "$length" -lt 12 ]; then
    stop "DEMO_PASSWORD must have at least 12 characters."
fi
# bcrypt, the hash we use, reads at most 72 bytes.
if [ "$length" -gt 72 ]; then
    stop "DEMO_PASSWORD must have at most 72 characters."
fi

# Through standard input: an argument would show in the list of running programs.
DEMO_PASSWORD_HASH=$(printf '%s\n' "$DEMO_PASSWORD" | caddy hash-password --algorithm bcrypt --bcrypt-cost 10)
unset DEMO_PASSWORD
export SITE_ADDRESS DEMO_USER DEMO_PASSWORD_HASH

exec caddy run --config /online/Caddyfile --adapter caddyfile
