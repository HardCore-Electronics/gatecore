#!/bin/bash
# GC_DAEMON_EXTRA="--verify --serialize" adds daemon flags (0.2.2 diagnostics).
# Native (x86, WSL) regression test of gatecore-daemon's threading/framing/watchdog with the stub engine over a pty
# pair, driven by the host SDK (POSIX serial fallback). Needs g++, socat and a Python with numpy.
#   firmware/device-daemon/test/host_test.sh [python]
set -euo pipefail
cd "$(dirname "$0")"
PY=${1:-python3}
B=/tmp/gc_hosttest
mkdir -p $B
g++ -O2 -std=c++17 -Wall -Wextra -Wno-unused-parameter -DGATECORE_VERSION='"0.2.2-v1-stub"' \
    ../src/main.cpp ../src/gc01.cpp stub_infer.cpp -o $B/gatecore-daemon-stub -lz -lpthread
socat pty,raw,echo=0,link=$B/dev pty,raw,echo=0,link=$B/host & SOCAT=$!
sleep 0.5
touch $B/stub.kmodel
$B/gatecore-daemon-stub --model $B/stub.kmodel --dev $B/dev --heartbeat 2 \
    --stall-ms 1000 --no-kmsg --stats 100 ${GC_DAEMON_EXTRA:-} 2> $B/daemon.log & D=$!
sleep 0.5
set +e
$PY host_test.py $B/host $B/daemon.log
RC=$?
kill $D $SOCAT 2>/dev/null
echo "--- daemon log (tail) ---"; tail -n 25 $B/daemon.log
exit $RC
