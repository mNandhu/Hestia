#!/bin/sh
# Lists the GPUs of the given hosts, the one with the most free memory first, for a
# service's `choose` command (D43). The service needs those hosts as `nodes` and an
# argument named `gpu` whose choices are the GPU numbers.
#
#   choose: [examples/choose-gpu.sh, compute2, compute3]
#
# Hosts are asked at once over ssh; one that doesn't answer is left out.
for node in "$@"; do
  ssh -n -o BatchMode=yes -o ConnectTimeout=5 "$node" \
    nvidia-smi --query-gpu=memory.free,index --format=csv,noheader,nounits |
    sed "s/^/$node, /" &
done | sort -t, -k2,2nr | awk -F', ' '
  # nvidia-smi reports its own failures on stdout too: only rows of numbers count.
  $2 ~ /^[0-9]+$/ && $3 ~ /^[0-9]+$/ {
    n++; printf "node=%s\ngpu=%s\nreason=%.1f GB free\n\n", $1, $3, $2 / 1024
  }
  END { if (!n) { print "reason=No GPU answered"; exit 1 } }'
