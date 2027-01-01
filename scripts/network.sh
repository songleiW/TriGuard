#!/bin/sh
set -eu
if [ "$(uname -s)" != "Linux" ] || [ "$#" -eq 0 ]; then
    echo "Usage on Linux: sh scripts/network.sh COMMAND [ARGS...]" >&2
    exit 2
fi
for tool in unshare ip tc; do
    command -v "$tool" >/dev/null || { echo "Missing $tool" >&2; exit 2; }
done
exec unshare --user --map-root-user --net -- sh -eu -c '
    ip link set lo up
    tc qdisc add dev lo root netem delay 500us rate 8gbit limit 10000
    tc qdisc show dev lo >&2
    exec "$@"
' sh "$@"
