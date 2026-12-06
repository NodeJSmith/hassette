#!/bin/bash
# Re-run everything. Output lands next to this script.
cd "$(dirname "$0")"
P311=/home/jessica/.local/bin/python3.11
P314=/home/jessica/.local/share/uv/python/cpython-3.14-linux-x86_64-gnu/bin/python3.14
$P311 -I probe.py out-3.11.json
$P314 -I probe.py out-3.14.json
uv run --no-project --with anyio==4.14.2 --python $P311 python -I probe.py outh-3.11.json all h
uv run --no-project --with anyio==4.14.2 --python $P314 python -I probe.py outh-3.14.json all h
python3 -I matrix.py matrix.md out-3.11.json out-3.14.json outh-3.11.json outh-3.14.json   # later files override the skipped 'h' rows
PROBE_DEBUG=1 $P311 -I probe.py dbg-3.11.json baseline,c1_strong,c2_3,c3_del all
PROBE_DEBUG=1 $P314 -I probe.py dbg-3.14.json baseline,c1_strong,c2_3,c3_del all
for P in $P311 $P314; do $P -I info.py; $P -I perf.py; done
