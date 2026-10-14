#!/bin/sh
# Prepara la cartella dati con i permessi giusti, poi avvia l'app come utente non privilegiato.
# PUID/PGID (default 1000) permettono di adattarsi a CasaOS, NAS e simili.
set -e

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
DATA="${DATA_DIR:-/data}"

if [ "$(id -u)" = "0" ]; then
    mkdir -p "$DATA"
    chown -R "$PUID:$PGID" "$DATA"
    exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups -- "$@"
fi

exec "$@"
