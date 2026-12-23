#!/bin/sh
# Foreground PulseAudio for Soloist (logs to stderr). The .pa file is a
# template: @RUN@ and @RATE@ are filled in from the settings.
O=$(cd "$(dirname "$0")" && pwd)
. "$O/lib.sh"
setup_env
sed -e "s#@RUN@#$RUN#g" -e "s#@RATE@#$AUDIO_RATE#g" "$O/etc/soloist.pa.in" > "$RUN/soloist.pa" || exit 1
exec "$LD_SO" --library-path "$O/lib" "$O/bin/pulseaudio" \
    --daemonize=no -n -F "$RUN/soloist.pa" \
    --exit-idle-time=-1 --dl-search-path="$O/modules" --use-pid-file=no \
    --system=no --high-priority=no --realtime=no --log-target=stderr "$@"
