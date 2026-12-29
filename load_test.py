"""Send the same fixed set of requests every time and save one CSV row for each."""

import argparse
import asyncio
import csv
import math
import random
import time

import httpx

CHUNK_TOKENS = 64

# Experiment 1 in SCOPE.md.
PREFIXES = 32
PREFIX_TOKENS = 16 * CHUNK_TOKENS
UNIQUE_TOKENS = 64
OUTPUT_TOKENS = 20
PROMPT_TOKENS = PREFIX_TOKENS + UNIQUE_TOKENS

TIMEOUT_SECONDS = 60

COLUMNS = [
    "request", "prefix", "ok", "total_ms", "ttft_ms",
    "queue_ms", "prefill_ms", "decode_ms", "cached_tokens",
]


def make_requests(count, seed):
    """Return a list of (request number, prefix number, prompt)."""
    rng = random.Random(seed)
    requests = []
    for i in range(count):
        prefix = rng.randrange(PREFIXES)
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


def report(rows):
    good = [row for row in rows if row["ok"]]
    print(f"requests:       {len(rows)}")
    print(f"failed:         {len(rows) - len(good)}")
    if not good:
        return
    ttfts = [row["ttft_ms"] for row in good]
    cached = sum(row["cached_tokens"] for row in good)
    print(f"p50 TTFT:       {percentile(ttfts, 50):.0f} ms")
    print(f"p99 TTFT:       {percentile(ttfts, 99):.0f} ms")
    print(f"cache hit rate: {cached / (len(good) * PROMPT_TOKENS):.1%}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8001")
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--out", default="results.csv")
    args = parser.parse_args()

    requests = make_requests(args.requests, args.seed)
    rows = asyncio.run(run(args.url, requests, args.concurrency))

    with open(args.out, "w", newline="") as f:
        writer = csv.DictWriter(f, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    report(rows)


if __name__ == "__main__":
    main()
