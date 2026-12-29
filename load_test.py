"""Send the same fixed set of requests every time and save one CSV row for each."""

import argparse
import asyncio
import csv
import math
import random
import time

import httpx

CHUNK_TOKENS = 64

# Experiments 1 and 2 in SCOPE.md.
PREFIXES = 32
PREFIX_TOKENS = 16 * CHUNK_TOKENS
UNIQUE_TOKENS = 64
OUTPUT_TOKENS = 20
PROMPT_TOKENS = PREFIX_TOKENS + UNIQUE_TOKENS

# Experiment 2 only: this share of requests uses prefix 0.
HOT_SHARE = 0.8

TIMEOUT_SECONDS = 60

COLUMNS = [
    "request", "prefix", "ok", "total_ms", "ttft_ms",
    "queue_ms", "prefill_ms", "decode_ms", "cached_tokens",
]


def make_requests(count, seed, hot=False):
    """Return a list of (request number, prefix number, prompt).

    Prefixes are picked evenly, unless `hot` is true. Then most requests use prefix 0
    and the rest are spread evenly over the others.
    """
    rng = random.Random(seed)
    requests = []
    for i in range(count):
        if not hot:
            prefix = rng.randrange(PREFIXES)
        elif rng.random() < HOT_SHARE:
            prefix = 0
        else:
            prefix = rng.randrange(1, PREFIXES)
        words = [f"p{prefix}w{j}" for j in range(PREFIX_TOKENS)]
        words += [f"r{i}w{j}" for j in range(UNIQUE_TOKENS)]
        requests.append((i, prefix, " ".join(words)))
    return requests


async def send(http, url, number, prefix, prompt):
    """Send one request and return its CSV row."""
    row = {"request": number, "prefix": prefix, "ok": False}
    body = {"prompt": prompt, "output_tokens": OUTPUT_TOKENS}
    start = time.perf_counter()
    try:
        response = await http.post(url + "/generate", json=body)
        response.raise_for_status()
    except httpx.HTTPError as error:
        print(f"request {number} failed: {error!r}")
        return row
    total_ms = (time.perf_counter() - start) * 1000

    row.update(response.json())
    row["ok"] = True
    row["total_ms"] = total_ms
    row["ttft_ms"] = total_ms - row["decode_ms"]
    return row


async def client(http, url, remaining, rows):
    """Send one request at a time until none remain."""
    # All clients share `remaining`, so each request is taken exactly once.
    for number, prefix, prompt in remaining:
        rows.append(await send(http, url, number, prefix, prompt))


async def run(url, requests, concurrency):
    """Send every request, with at most `concurrency` in progress at once."""
    remaining = iter(requests)
    rows = []
    # httpx allows 100 connections by default. Allow one per client, so no
    # request waits inside httpx and has that wait counted as server time.
    limits = httpx.Limits(max_connections=concurrency)
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, limits=limits) as http:
        clients = [client(http, url, remaining, rows) for _ in range(concurrency)]
        await asyncio.gather(*clients)
    return sorted(rows, key=lambda row: row["request"])


def percentile(values, p):
    """Return the smallest value that at least p% of the values do not exceed."""
    return sorted(values)[math.ceil(len(values) * p / 100) - 1]


def summarize(rows):
    """Return the numbers we report for one run. At least one request must be ok."""
    good = [row for row in rows if row["ok"]]
    ttfts = [row["ttft_ms"] for row in good]
    cached = sum(row["cached_tokens"] for row in good)
    return {
        "p50_ms": percentile(ttfts, 50),
        "p99_ms": percentile(ttfts, 99),
        "hit_rate": cached / (len(good) * PROMPT_TOKENS),
        "failed": len(rows) - len(good),
    }


def save_csv(rows, path):
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def report(rows):
    print(f"requests:       {len(rows)}")
    if not any(row["ok"] for row in rows):
        print("every request failed")
        return
    summary = summarize(rows)
    print(f"failed:         {summary['failed']}")
    print(f"p50 TTFT:       {summary['p50_ms']:.0f} ms")
    print(f"p99 TTFT:       {summary['p99_ms']:.0f} ms")
    print(f"cache hit rate: {summary['hit_rate']:.1%}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8001")
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--hot", action="store_true", help="send 80%% of requests to one prefix")
    parser.add_argument("--out", default="results.csv")
    args = parser.parse_args()

    requests = make_requests(args.requests, args.seed, args.hot)
    rows = asyncio.run(run(args.url, requests, args.concurrency))

    save_csv(rows, args.out)
    report(rows)


if __name__ == "__main__":
    main()
