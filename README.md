# KV-Aware LLM Router

An LLM server can skip part of its work when it has already processed the start of a
prompt and still has the result in its KV cache. This project is a C++ router that sends
each request to the worker with the shortest estimated wait. The estimate depends on how
busy the worker is and how much of the prompt it has already processed.

**The workers are simulated.** They sleep instead of running a model, and their speeds are
made-up round numbers. The results compare routing policies with each other. They do not
predict the speed of a real LLM server.

## Results in brief

In experiments 1 and 2, `cache_aware` had a lower time to first token than `least_loaded`
on one measure and tied with it on the other:

| Time to first token | p50 | p99 |
|---|---|---|
| Experiment 1: shared prompts | **53% lower** (370 ms vs 782 ms) | **Tie** (1293 ms vs 1296 ms) |
| Experiment 2: one hot prompt | **Tie** (270 ms vs 272 ms) | **34% lower** (788 ms vs 1191 ms) |

In experiment 3, the script killed one worker during traffic in each of 3 runs. No requests
failed.

## How it works

```mermaid
flowchart LR
    client["Load test<br/>(Python, 8 clients)"] -->|POST /generate| router["Router (C++)<br/>pending work and<br/>chunk list per worker"]
    router --> w0["worker-0<br/>(simulated)"]
    router --> w1["worker-1<br/>(simulated)"]
    router --> w2["worker-2<br/>(simulated)"]
    router --> w3["worker-3<br/>(simulated)"]
```

Each worker handles one request at a time. It splits a prompt into chunks of 64 tokens,
where one word counts as one token, and keeps recent chunks in a fixed-size cache. Tokens
found in the cache cost no prefill time. Prefill is the work done on the prompt before the
first output token.

The router keeps its own list of the chunks it has sent to each worker, with the same size
limit and removal rule as the worker's cache. The `POLICY` environment variable sets how it
picks a worker:

| Policy | Picks |
|---|---|
| `round_robin` | the next worker in turn |
| `least_loaded` | the worker with the least pending work |
| `cache_aware` | the lowest value of pending work + time for uncached tokens |

If a worker does not respond, the router clears its list for that worker, tries another
one, and skips the failed worker until its health check passes.

## Experiments 1 and 2: comparing the policies

Each run sends 1,000 requests from 8 clients and starts with empty caches. Every policy ran
3 times with the same 3 seeds. The tables show the median run, with the lowest and highest
in parentheses. No requests failed in any of these 18 runs.

Each prompt is a shared prefix of 1,024 tokens followed by 64 unique tokens. There are 32
prefixes. They do not all fit in one worker's cache, but they do fit across four.

Time to first token is the total time seen by the client minus the decode time. Cache hit
rate is the share of prompt tokens found in a worker's cache.

### Experiment 1: shared prompts

Requests are spread evenly at random over the 32 prefixes.

![Experiment 1: time to first token and cache hit rate for the three policies](results/experiment1.png)

| Policy | p50 (ms) | p99 (ms) | Cache hit rate |
|---|---|---|---|
| `round_robin` | 782 (780 to 814) | 2503 (2273 to 2791) | 41% (39% to 42%) |
| `least_loaded` | 782 (780 to 782) | 1296 (1295 to 1298) | 42% (40% to 42%) |
| `cache_aware` | 370 (360 to 377) | 1293 (1293 to 1294) | 80% (80% to 81%) |

`cache_aware` had a p50 53% below `least_loaded`. Its cache hit rate was 80%, compared with
42% for `least_loaded`.

**At p99 it tied with `least_loaded`.** The medians are 3 ms apart. The slowest
`cache_aware` requests had nothing in the cache and also waited behind another request.

### Experiment 2: one hot prompt

80% of requests use one prefix. The other 20% are spread over the other 31.

![Experiment 2: time to first token and cache hit rate for the three policies](results/experiment2.png)

| Policy | p50 (ms) | p99 (ms) | Cache hit rate |
|---|---|---|---|
| `round_robin` | 338 (323 to 409) | 1745 (1722 to 1991) | 81% (81% to 81%) |
| `least_loaded` | 272 (272 to 307) | 1191 (1102 to 1250) | 81% (80% to 81%) |
| `cache_aware` | 270 (270 to 270) | 788 (784 to 820) | 89% (89% to 90%) |

`cache_aware` had the lowest p99, 34% below `least_loaded`.

**At p50 it tied with `least_loaded`.** The medians are 2 ms apart. Most requests use the
hot prefix. The two policies that ignore the cache already had an 81% hit rate, so
`cache_aware` could save little time on a typical request.

## Experiment 3: killing a worker

This experiment runs on a local Kubernetes cluster with `cache_aware` only. Each run sends
1,000 requests from 8 clients and kills `worker-2` with SIGKILL after about a quarter of
them, so the worker gets no chance to finish its requests. Kubernetes then restarts it.
Recovery time is from the kill until that worker completes its first new request.

| Seed | Requests | Failed | Retries | Recovery time |
|---|---|---|---|---|
| 1 | 1,000 | 0 | 2 | 2.82 s |
| 2 | 1,000 | 0 | 2 | 2.53 s |
| 3 | 1,000 | 0 | 3 | 3.04 s |

Median recovery time was 2.82 s. The router sent the interrupted requests to other workers,
so the clients saw no failures.

## How to run it

You need Python 3.11+, CMake 3.14+, a C++17 compiler, Git, curl, Docker, kind, and kubectl.
Docker must be running. Ports 8000 to 8004 and 30080 must be free.

Install the Python packages:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Run all three experiments:

```bash
./run_all.sh           # full run, replaces the files in results/
./run_all.sh --quick   # fewer requests, to test the scripts, writes to results_quick/
```

`run_all.sh` creates the cluster for experiment 3 and deletes it at the end. It stops if the
cluster already exists.

To start the cluster and send a request yourself:

```bash
./up.sh
curl -X POST http://127.0.0.1:30080/generate \
  -H 'Content-Type: application/json' \
  -d '{"prompt": "hello world", "output_tokens": 20}'
curl http://127.0.0.1:30080/stats
./down.sh
```

The charts and the experiment 3 table are in [results/](results/). The CSV files with one
row per request are not in Git. A full run creates them again.

## Limitations

- **The workers are simulated.** There is no model and no GPU. The defaults of 0.5 ms per
  uncached prompt token, 10 ms per output token, and 256 cached chunks per worker are not
  measurements. Other values could change the size of the gains or the ties.
- **The router knows more than it would with real servers.** It uses the same speeds and
  cache rules as the workers, and it knows the output length in advance.
- **Workers handle one request at a time.** Real LLM servers usually process several
  together, which changes how waiting behaves.
- **The traffic is synthetic.** All prompts have the same length, all requests ask for 20
  output tokens, and there are always 8 clients. Only two traffic patterns were tested.
- **There are only 3 runs per policy.** The ranges show the lowest and highest run. They are
  not confidence intervals.
- **Everything ran on one computer.** The Kubernetes cluster has a single node, so no result
  includes delays between machines.
- **The worker library versions differ between experiments.** Experiments 1 and 2 used the
  FastAPI and uvicorn versions in `requirements.txt`, and experiment 3 used the ones in
  `Dockerfile.worker`.
- **Experiment 3 tests `cache_aware` only.** It kills one worker once per run. It does not
  show how the other policies handle a failure.
- **There is one router and a fixed list of 4 workers.** If the router stops, requests fail,
  and its chunk lists are lost.
