#!/bin/bash
# Create the kind cluster, build both images, and start 4 simulated workers and the router.
set -euo pipefail  # stop at the first error
cd "$(dirname "$0")"

# Keep this cluster's login in its own file, so your default kubectl cluster stays as it is.
mkdir -p build
export KUBECONFIG="$PWD/build/kubeconfig"

kind create cluster --name kv-router --config k8s/kind.yaml
docker build -f Dockerfile.worker -t kv-router-worker:local .
docker build -f Dockerfile.router -t kv-router-router:local .
# The node cannot see images on this computer until they are copied in.
kind load docker-image --name kv-router kv-router-worker:local kv-router-router:local

# Workers first, so the router never sees a worker that is not ready.
kubectl apply -f k8s/workers.yaml
kubectl rollout status statefulset/worker --timeout=120s
kubectl apply -f k8s/router.yaml
kubectl rollout status deployment/router --timeout=120s

# The NodePort can start working a moment after the router pod is ready.
if ! curl --silent --fail --retry 30 --retry-delay 1 --retry-all-errors \
    http://127.0.0.1:30080/health > /dev/null; then
    echo "the router did not answer on port 30080" >&2
    exit 1
fi

echo "The router is at http://127.0.0.1:30080"
