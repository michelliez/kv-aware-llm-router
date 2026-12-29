#!/bin/bash
# Run all three experiments. Creates the kind cluster for experiment 3 and deletes it after.
# Add --quick to send fewer requests, to test the scripts.
set -euo pipefail  # stop at the first error
cd "$(dirname "$0")"

if [ $# -gt 1 ] || [ "${1:---quick}" != "--quick" ]; then
    echo "usage: ./run_all.sh [--quick]" >&2
    exit 1
fi

# Check now, so we never delete a cluster that this script did not create.
clusters=$(kind get clusters)
if grep -qx kv-router <<< "$clusters"; then
    echo "the kv-router cluster already exists. Delete it with ./down.sh first." >&2
    exit 1
fi

# "$@" passes --quick on, if it was given.
# The cluster starts after experiments 1 and 2, so it does not slow them down.
python3 experiments.py "$@"

trap ./down.sh EXIT  # delete the cluster when this script ends, even after an error
./up.sh
python3 experiment3.py "$@"
