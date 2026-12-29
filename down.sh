#!/bin/bash
# Delete the kind cluster and everything in it.
set -euo pipefail
cd "$(dirname "$0")"
kind delete cluster --name kv-router --kubeconfig build/kubeconfig
