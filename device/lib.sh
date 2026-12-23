# lib.sh - shared settings and helpers for the Soloist scripts (busybox sh).
# Sourced after the caller has set O (install directory).
# Settings below are defaults for Yandex Station Midi; override in $O/etc/soloist.conf.
[ -n "$O" ] || { echo "lib.sh: O is not set" >&2; exit 1; }

DEVICE_NAME="Станция Миди"        # name shown in Spotify Connect
WLAN_IF=wlan0                     # interface that carries the home network
P2P_IF=p2p0                       # Wi-Fi Direct interface whose IPv4LL is removed; empty = leave alone
RUN=/tmp/soloist-run              # runtime dir in RAM: sockets, FIFOs, logs
CACHE_DIR=/tmp/soloist-cache      # Soloist cache, always a dedicated tmpfs
CACHE_SIZE=32m                    # hard cap of that tmpfs (Midi has 974 MB RAM)
CACHE_LIMIT_MB=100                # Soloist -z (its minimum is 100, the tmpfs is the real cap)
WS_ADDR=127.0.0.1:0               # WebSocket API listen address for soloist ctl (port 0 = auto)
SOLOIST_ARGS=""                   # extra Soloist options
NET_HOST=apresolve.spotify.com    # must resolve before Soloist starts
BRIDGE_JOURNAL=/tmp/quasar-conv.jsonl  # Quasar Bridge conversation_log (voice control)
LOG_MAX=262144                    # rotate each log above this many bytes (one .1 copy kept)
# Volume mode:
#   master (Midi default) - ALSA default goes through softvol "Master Playback Volume"
#          controlled by Alice/buttons/Yandex app; Soloist starts at 100% (no double
#          attenuation), Spotify app slider acts as relative trim (0-100% of Master).
#   pin    - like master, plus volume-sync.sh keeps Soloist pinned at 100% so station
#          volume is the sole volume knob.
#   alice  - legacy Station Lite mode: Soloist scales its own volume to Alice's level.
VOLUME_MODE=""
VOLUME_SYNC=""                    # legacy alias: 1 -> alice, 0 -> master
SOLOIST_INITIAL_VOLUME=100        # Soloist -i in master/pin mode
ALICE_VOLUME_FILE=/data/quasar/data/last_vendor_volume   # Alice's level, written by maind
ALICE_MUTE_FILE=/data/quasar/data/is_speaker_muted      # 1 = muted
ALICE_VOLUME_MAX=20               # top of Alice's scale (0-20 on Midi and Lite)
CP15_FILE=/proc/sys/abi/cp15_barrier  # used only on armhf; arm64 does not touch kernel ABI
MOUNTS=/proc/mounts
APLAY=/usr/bin/aplay              # the station's own 32-bit aplay: system libasound, dmix shared with Alice
ALSA_DEVICE=default               # default -> pcm.speakers (softvol Master -> plug -> 4ch 96kHz dmix)
AUDIO_RATE=48000                  # PulseAudio pipe-sink & aplay sample rate (48000 -> 96000 exact 2x)
AUDIO_PRIO=1                      # 1 = raise aplay scheduling priority (chrt/nice) if permitted

[ -r "$O/etc/soloist.conf" ] && . "$O/etc/soloist.conf"

if [ -z "$VOLUME_MODE" ]; then
    case "$VOLUME_SYNC" in
        1) VOLUME_MODE=alice ;;
        *) VOLUME_MODE=master ;;
    esac
fi

if [ -e "$O/lib/ld-linux-aarch64.so.1" ]; then
    LD_SO="$O/lib/ld-linux-aarch64.so.1"
    KIT_ARCH=arm64
else
    LD_SO="$O/lib/ld-linux-armhf.so.3"
    KIT_ARCH=armhf
fi

# Rotate by copy + truncate, so writers that keep the file open (pulse) follow.
rotate() {
    s=$(wc -c < "$1" 2>/dev/null) || return 0
    [ "${s:-0}" -gt "$LOG_MAX" ] || return 0
    cp -f "$1" "$1.1" && : > "$1"
    return 0
}

log_to() {   # log_to FILE MESSAGE...
    f=$1; shift
    rotate "$f"
    echo "$(date -u '+%F %T') $*" >> "$f"
}

# kill -0 succeeds on a zombie, so look at the process state instead.
# Strip up to the last ')' so process names containing spaces never shift fields.
running() {
    [ -n "$1" ] && [ -r "/proc/$1/stat" ] || return 1
    st=$(sed 's/.*) //' "/proc/$1/stat" 2>/dev/null | awk '{print $1}')
    [ -n "$st" ] && [ "$st" != Z ]
}

# Interruptible sleep: a trap runs during `wait`, not during a foreground sleep.
# The sleep's pid is kept in NAP so a stopping script can kill it (end_nap):
# otherwise the sleep outlives the script by up to its full length.
# BusyBox ash treats bare `sleep` as a NOFORK builtin, which forks a subshell
# carrying the parent script's cmdline; invoking /bin/sleep avoids duplicate
# `sh .../soloist-svc.sh` entries in ps and /proc/*/cmdline.
case "$(command -v sleep 2>/dev/null)" in
    /*) SLEEP_BIN=$(command -v sleep) ;;
    *)  if [ -x /bin/sleep ]; then SLEEP_BIN=/bin/sleep; else SLEEP_BIN=sleep; fi ;;
esac
NAP=""
nap() { "$SLEEP_BIN" "$1" & NAP=$!; wait "$NAP"; NAP=""; }
end_nap() { [ -n "$NAP" ] && kill "$NAP" 2>/dev/null; NAP=""; }

wait_gone() {   # wait_gone PID SECONDS
    i=0
    while [ $i -lt $(( $2 * 5 )) ] && running "$1"; do sleep 0.2; i=$((i+1)); done
    ! running "$1"
}

# Alice's volume as Soloist's 0-100; nothing (status 1) if unreadable.
alice_volume() {
    v=$(tr -d ' \r\n' < "$ALICE_VOLUME_FILE" 2>/dev/null)
    case "$v" in ''|*[!0-9]*) return 1 ;; esac
    m=$(tr -d ' \r\n' < "$ALICE_MUTE_FILE" 2>/dev/null)
    [ "$m" = 1 ] && { echo 0; return 0; }
    [ "$v" -gt "$ALICE_VOLUME_MAX" ] && v=$ALICE_VOLUME_MAX
    echo $(( v * 100 / ALICE_VOLUME_MAX ))
}

# Private Debian trixie runtime through its own loader. Never a global
# LD_LIBRARY_PATH: that would break Yandex's host binaries.
ldr() {
    "$LD_SO" --library-path "$O/lib" "$@"
}

setup_env() {
    export HOME="$O/home"
    export XDG_RUNTIME_DIR="$RUN"
    export PULSE_RUNTIME_PATH="$RUN/pulse"
    export PULSE_STATE_PATH="$O/home/pulse-state"
    export PULSE_SERVER="unix:$RUN/pulse/native"
    mkdir -p "$HOME" "$PULSE_STATE_PATH" "$RUN/pulse"
    chmod 700 "$RUN" "$RUN/pulse"
}
