"""Run experiments 1 and 2 from SCOPE.md against simulated workers, then draw two charts."""

import argparse
import asyncio
import os
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx
import matplotlib

matplotlib.use("Agg")  # draw straight to a file, without opening a window
import matplotlib.pyplot as plt

import load_test

FOLDER = Path(__file__).parent
ROUTER_PORT = 8000
WORKER_PORTS = [8001, 8002, 8003, 8004]
START_TIMEOUT_SECONDS = 20

POLICIES = ["round_robin", "least_loaded", "cache_aware"]
SEEDS = [1, 2, 3]
CONCURRENCY = 8
EXPERIMENTS = [
    {"number": 1, "name": "shared prompts", "hot": False},
    {"number": 2, "name": "one hot prompt", "hot": True},
]

COLORS = {"round_robin": "#257de0", "least_loaded": "#f47230", "cache_aware": "#00b894"}


def build_router():
    """Compile the router, so we never measure an old version of it."""
    subprocess.run(["cmake", "-S", ".", "-B", "build"], cwd=FOLDER, check=True)
    subprocess.run(["cmake", "--build", "build"], cwd=FOLDER, check=True)


def check_ports_free():
    """Stop if something is already listening, since it would get our requests."""
    for port in [ROUTER_PORT, *WORKER_PORTS]:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                sys.exit(f"port {port} is in use. Stop that program first.")


def wait_until_healthy(process, port):
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            sys.exit(f"the program for port {port} stopped while starting")
        try:
            if httpx.get(f"http://127.0.0.1:{port}/health").status_code == 200:
                return
        except httpx.TransportError:
            pass  # not listening yet
        time.sleep(0.1)
    sys.exit(f"nothing answered on port {port} after {START_TIMEOUT_SECONDS} seconds")


def run_once(policy, requests):
    check_ports_free()
    processes = []
    try:
        for port in WORKER_PORTS:
            command = [sys.executable, "-m", "uvicorn", "worker:app",
                       "--port", str(port), "--log-level", "warning"]
            processes.append(subprocess.Popen(command, cwd=FOLDER))
        for process, port in zip(processes, WORKER_PORTS):
            wait_until_healthy(process, port)

        # The router starts last, so it never sees a worker that is not ready.
        router = subprocess.Popen([FOLDER / "build" / "router"],
                                  env={**os.environ, "POLICY": policy})
        processes.append(router)
        wait_until_healthy(router, ROUTER_PORT)

        url = f"http://127.0.0.1:{ROUTER_PORT}"
        return asyncio.run(load_test.run(url, requests, CONCURRENCY))
    finally:
        # Router first, so it does not see the workers go away.
        for process in reversed(processes):
            process.terminate()
        for process in processes:
            process.wait()


def run_experiment(experiment, count, out):
    """Return {policy: [one summary per seed]}."""
    summaries = {policy: [] for policy in POLICIES}
    # Go through all policies for one seed before the next seed. If the machine
    # slows down for a while, that does not fall on one policy only.
    for seed in SEEDS:
        requests = load_test.make_requests(count, seed, experiment["hot"])
        for policy in POLICIES:
            print(f"\nexperiment {experiment['number']}, seed {seed}, {policy}", flush=True)
            rows = run_once(policy, requests)
            csv_name = f"results_exp{experiment['number']}_{policy}_seed{seed}.csv"
            load_test.save_csv(rows, out / csv_name)
            load_test.report(rows)
            if not any(row["ok"] for row in rows):
                sys.exit("stopping, because there is nothing to report")
            summaries[policy].append(load_test.summarize(rows))
    return summaries


def middle_low_high(runs, key):
    values = [run[key] for run in runs]
    return statistics.median(values), min(values), max(values)


def print_table(experiment, summaries):
    print(f"\nExperiment {experiment['number']}: {experiment['name']}")
    print("Median of 3 runs (lowest to highest)")
    print(f"{'policy':<14}{'p50 TTFT ms':<22}{'p99 TTFT ms':<22}{'cache hit rate':<26}failed per run")
    for policy, runs in summaries.items():
        p50 = "{:.0f} ({:.0f} to {:.0f})".format(*middle_low_high(runs, "p50_ms"))
        p99 = "{:.0f} ({:.0f} to {:.0f})".format(*middle_low_high(runs, "p99_ms"))
        hits = "{:.1%} ({:.1%} to {:.1%})".format(*middle_low_high(runs, "hit_rate"))
        failed = ", ".join(str(run["failed"]) for run in runs)
        print(f"{policy:<14}{p50:<22}{p99:<22}{hits:<26}{failed}")


def draw_bars(axis, summaries, keys, label):
    """Draw one group of bars per key and one bar per policy, with a low-high line."""
    width = 0.26
    for i, (policy, runs) in enumerate(summaries.items()):
        for group, key in enumerate(keys):
            middle, low, high = middle_low_high(runs, key)
            x = group + (i - 1) * width
            axis.bar(x, middle, width * 0.92, color=COLORS[policy],
                     label=policy if group == 0 else None)
            axis.errorbar(x, middle, [[middle - low], [high - middle]],
                          color="#191919", capsize=4, linewidth=1.2)
            axis.annotate(label.format(middle), (x, high), xytext=(0, 5),
                          textcoords="offset points", ha="center", fontsize=9)
    axis.spines[["top", "right"]].set_visible(False)
    axis.grid(axis="y", color="#e5e5e5")
    axis.set_axisbelow(True)


def draw_chart(experiment, summaries, count, quick, path):
    figure, (left, right) = plt.subplots(1, 2, figsize=(10, 5), width_ratios=[2, 1])

    draw_bars(left, summaries, ["p50_ms", "p99_ms"], "{:.0f}")
    left.set_xticks([0, 1], ["p50", "p99"])
    left.set_ylabel("Time to first token (ms), lower is better")

    draw_bars(right, summaries, ["hit_rate"], "{:.0%}")
    right.set_xticks([])
    right.set_ylim(0, 1)
    right.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1))
    right.set_ylabel("Cache hit rate, higher is better")

    title = f"Experiment {experiment['number']}: {experiment['name']}, simulated workers"
    if quick:
        title = "QUICK TEST, not a result. " + title
    figure.suptitle(title)
    figure.text(0.5, 0.015, f"Bars and numbers: median of {len(SEEDS)} runs of {count} requests. "
                "Black lines: lowest to highest run.", ha="center", fontsize=9, color="#666666")
    handles, labels = left.get_legend_handles_labels()
    figure.legend(handles, labels, loc="upper center", bbox_to_anchor=(0.5, 0.94),
                  ncols=3, frameon=False)
    figure.tight_layout(rect=(0, 0.04, 1, 0.91))
    figure.savefig(path, dpi=150)
    plt.close(figure)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true",
                        help="send 200 requests per run instead of 1,000, to test the script")
    args = parser.parse_args()

    count = 200 if args.quick else 1000
    out = FOLDER / ("results_quick" if args.quick else "results")
    out.mkdir(exist_ok=True)

    build_router()
    tables = []
    for experiment in EXPERIMENTS:
        summaries = run_experiment(experiment, count, out)
        chart_path = out / f"experiment{experiment['number']}.png"
        draw_chart(experiment, summaries, count, args.quick, chart_path)
        tables.append((experiment, summaries))

    # Print both tables at the end, so they are not lost between the runs.
    for experiment, summaries in tables:
        print_table(experiment, summaries)
    print(f"\nCharts and CSV files are in {out}")


if __name__ == "__main__":
    main()
