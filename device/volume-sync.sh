#!/bin/sh
# volume-sync: optional volume supervisor for Soloist (busybox sh).
# Modes (VOLUME_MODE in lib.sh / etc/soloist.conf):
#   master (Midi default) - not needed; ALSA Master scales audio natively with Alice.
#   pin    - keeps Soloist's internal stream pinned at 100% so station Master is the
#            single volume control (replaces external volpin daemons).
#   alice  - Station Lite mode: watches $ALICE_VOLUME_FILE (0-20) and sets Soloist
#            to the same share (0-100; muted -> 0).
O=$(cd "$(dirname "$0")" && pwd)
. "$O/lib.sh"
VSLOG="$RUN/volume.log"
mkdir -p "$RUN"

log() { log_to "$VSLOG" "$@"; }

trap 'end_nap; log "volume sync stop"; exit 0' INT TERM

case "$VOLUME_MODE" in
    alice)
        log "volume sync start (mode=alice)"
        last=$(alice_volume)
        while :; do
            nap 1
            v=$(alice_volume) || continue
            [ "$v" = "$last" ] && continue
            # Soloist answers ctl only once it is up; keep "last" so we retry
            if ldr "$O/bin/soloist" ctl volume "$v" -D "$O/data" > /dev/null 2>&1; then
                log "alice volume -> soloist $v"
                last=$v
            fi
        done
        ;;
    pin)
        target=${SOLOIST_INITIAL_VOLUME:-100}
        log "volume sync start (mode=pin, target=$target)"
        while :; do
            nap 2
            out=$(ldr "$O/bin/soloist" ctl now --json -D "$O/data" 2>/dev/null) || continue
            cur=$(printf '%s\n' "$out" | sed -n 's/.*"volume"[ \t]*:[ \t]*\([0-9][0-9]*\).*/\1/p' | head -n 1)
            [ -n "$cur" ] && [ "$cur" != "$target" ] || continue
            if ldr "$O/bin/soloist" ctl volume "$target" -D "$O/data" > /dev/null 2>&1; then
                log "pinned soloist volume $cur -> $target"
            fi
        done
        ;;
    *)
        log "volume sync idle (mode=$VOLUME_MODE)"
        exit 0
        ;;
esac
