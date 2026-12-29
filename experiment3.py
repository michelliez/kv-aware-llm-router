"""Run experiment 3 from SCOPE.md: kill one simulated worker during traffic on kind.

Start the cluster with ./up.sh first.
"""

import argparse
import asyncio
import csv
import statistics
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import httpx

import load_test

FOLDER = Path(__file__).parent
KUBECONFIG = FOLDER / "build" / "kubeconfig"  # written by up.sh
NODE = "kv-router-control-plane"
ROUTER_URL = "http://127.0.0.1:30080"

SEEDS = [1, 2, 3]
CONCURRENCY = 8
VICTIM = "worker-2"  # chosen before any run, and the same in every run


def run_command(command):
    """Run a command and return what it printed. Stop the script if it fails."""
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        sys.exit(f"{' '.join(command)} failed:\n{result.stderr}")
    return result.stdout


def kubectl(*args):
    return run_command(["kubectl", "--kubeconfig", str(KUBECONFIG), *args])


def restart_everything():
    """Give every worker an empty cache and the router empty lists and counters."""
    # Workers first, so the new router never sees a worker that is not ready.
    for name in ["statefulset/worker", "deployment/router"]:
        kubectl("rollout", "restart", name)
        kubectl("rollout", "status", name, "--timeout=120s")
    # The NodePort can start working a moment after the router pod is ready.
    run_command(["curl", "--silent", "--show-error", "--fail", "--retry", "30", "--retry-delay", "1",
                 "--retry-all-errors", ROUTER_URL + "/health"])


def requests_sent():
    """Return how many times the router sent a request to any worker, retries included."""
    return sum(httpx.get(ROUTER_URL + "/stats").json()["requests_sent"])


def pod_id():
    """Return the victim pod's unique ID. Its replacement has the same name but a new ID."""
    return kubectl("get", "pod", VICTIM, "--output=jsonpath={.metadata.uid}")


def delete_victim():
    """Force-delete the pod and return the time just before, in seconds.

    This runs inside the node, so the time comes from the same clock as the worker's log.
    """
    delete = (f"kubectl --kubeconfig /etc/kubernetes/admin.conf delete pod {VICTIM} "
              "--force --grace-period=0 --wait=false")
    output = run_command(["docker", "exec", NODE, "sh", "-c", f"date +%s.%N && {delete}"])
    return float(output.splitlines()[0])


def first_completed_request():
    """Return when the new pod completed its first request, or None if it never did."""
    # uvicorn logs a request when its response is sent, which is when it completes.
    for line in kubectl("logs", VICTIM, "--timestamps").splitlines():
        if '"POST /generate' in line and line.endswith("200 OK"):
            return datetime.fromisoformat(line.split()[0]).timestamp()
    return None


async def send_and_delete(requests):
    """Send all requests, and delete the victim after a quarter of them were sent."""
    traffic = asyncio.create_task(load_test.run(ROUTER_URL, requests, CONCURRENCY))
    # to_thread() runs a normal blocking function without pausing the traffic.
    while await asyncio.to_thread(requests_sent) < len(requests) / 4:
        await asyncio.sleep(0.1)
    deleted_at = await asyncio.to_thread(delete_victim)
    return await traffic, deleted_at


def run_once(seed, count, out):
    restart_everything()
    if requests_sent() != 0:
        sys.exit("something else is sending requests to the router")
    old_id = pod_id()

    requests = load_test.make_requests(count, seed)
    rows, deleted_at = asyncio.run(send_and_delete(requests))
    load_test.save_csv(rows, out / f"results_exp3_seed{seed}.csv")

    # Every send after a request's first one is a retry.
    retries = requests_sent() - count

    kubectl("rollout", "status", "statefulset/worker", "--timeout=120s")
    if pod_id() == old_id:
        sys.exit(f"{VICTIM} was not replaced, so this run is not valid")
    completed_at = first_completed_request()

    return {
        "seed": seed,
        "requests": count,
        "failed": sum(not row["ok"] for row in rows),
        "retries": retries,
        # Empty if the traffic ended before the new worker completed a request.
        "recovery_s": None if completed_at is None else round(completed_at - deleted_at, 2),
    }


def print_table(results):
    print(f"\nExperiment 3: force-delete {VICTIM} during traffic, cache_aware, simulated workers")
    print(f"{'seed':<8}{'requests':<12}{'failed':<10}{'retries':<10}recovery time")
    for r in results:
        recovery = "did not recover before traffic ended" if r["recovery_s"] is None else f"{r['recovery_s']:.2f} s"
        print(f"{r['seed']:<8}{r['requests']:<12}{r['failed']:<10}{r['retries']:<10}{recovery}")

    times = [r["recovery_s"] for r in results]
    if None not in times:
        print(f"Median recovery time (lowest to highest): "
              f"{statistics.median(times):.2f} s ({min(times):.2f} to {max(times):.2f})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true",
                        help="send 100 requests per run instead of 1,000, to test the script")
    args = parser.parse_args()

    if not KUBECONFIG.exists():
        sys.exit("the cluster is not running. Start it with ./up.sh")

    count = 100 if args.quick else 1000
    out = FOLDER / ("results_quick" if args.quick else "results")
    out.mkdir(exist_ok=True)

    results = []
    for seed in SEEDS:
        print(f"\nexperiment 3, seed {seed}", flush=True)
        results.append(run_once(seed, count, out))
        print(results[-1], flush=True)

    with open(out / "experiment3.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, results[0].keys())
        writer.writeheader()
        writer.writerows(results)

    print_table(results)
    if args.quick:
        print("QUICK TEST, not a result.")


if __name__ == "__main__":
    main()
