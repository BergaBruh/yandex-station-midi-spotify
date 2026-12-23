#!/bin/sh
# Control helper for Soloist (runs `soloist ctl` through the private runtime).
# Usage: soloist-ctl.sh status | now [--json] | play | pause | next | prev | volume <0-100> | ...
O=$(cd "$(dirname "$0")" && pwd)
. "$O/lib.sh"
case "${1:-}" in
    ""|-h|--help) exec "$LD_SO" --library-path "$O/lib" "$O/bin/soloist" ctl --help ;;
esac
for a in "$@"; do
    case "$a" in
        -D|--data-dir|-w|--ws) exec "$LD_SO" --library-path "$O/lib" "$O/bin/soloist" ctl "$@" ;;
    esac
done
exec "$LD_SO" --library-path "$O/lib" "$O/bin/soloist" ctl "$@" -D "$O/data"
