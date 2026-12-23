#!/bin/sh
# Foreground Spotify Soloist. The API key is read from etc/api.key (mode 600)
# and never echoed. Soloist 2.x supports `setup-api-key` (stored in $O/data, so
# the key is not exposed in ps); older 1.x builds fall back to `-k`.
# Extra args (e.g. -w 127.0.0.1:0, -v) are passed through.
O=$(cd "$(dirname "$0")" && pwd)
. "$O/lib.sh"
setup_env
KEYFILE="$O/etc/api.key"
[ -s "$KEYFILE" ] || { echo "soloist: no API key in $KEYFILE" >&2; exit 1; }
KEY=$(tr -d '\r\n\t ' < "$KEYFILE")
mkdir -p "$O/data"
# Prefer storing the key via setup-api-key (Soloist 2.x) so -k does not appear in ps.
KEY_ARG=""
if printf '%s\n' "$KEY" | "$LD_SO" --library-path "$O/lib" "$O/bin/soloist" setup-api-key -D "$O/data" > /dev/null 2>&1; then
    chmod 700 "$O/data/credentials" 2>/dev/null
    chmod 600 "$O/data/credentials/api_key" 2>/dev/null
else
    KEY_ARG="-k $KEY"
fi
# Volume initialisation:
# - master/pin (Midi): ALSA Master already scales output with Alice, so Soloist
#   starts at SOLOIST_INITIAL_VOLUME (100) to avoid double attenuation;
# - alice (Lite): start at Alice's current scaled volume.
# SOLOIST_ARGS can override -i.
INITIAL=""
case "$VOLUME_MODE" in
    alice)
        if v=$(alice_volume); then INITIAL="-i $v"; fi ;;
    master|pin)
        [ -n "$SOLOIST_INITIAL_VOLUME" ] && INITIAL="-i $SOLOIST_INITIAL_VOLUME" ;;
esac
# shellcheck disable=SC2086  # KEY_ARG, INITIAL, SOLOIST_ARGS are option lists on purpose
exec "$LD_SO" --library-path "$O/lib" "$O/bin/soloist" \
    -n "$DEVICE_NAME" $KEY_ARG -D "$O/data" -C "$CACHE_DIR" -z "$CACHE_LIMIT_MB" \
    $INITIAL $SOLOIST_ARGS "$@"
