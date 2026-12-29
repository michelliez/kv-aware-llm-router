# kv-router Scope

This list is final. If it is not here, it is not part of the project.

## 1. Worker (Python)

A fake LLM server. It sleeps instead of running a model.

- `POST /generate` takes `prompt` and `output_tokens`
- `GET /health` returns OK
- `GET /stats` returns queue length, cached chunks, and total chunks processed
- Handles one request at a time. Others wait in a queue.
- One word counts as one token. A chunk is 64 tokens.
- Each chunk's hash includes the hash before it, so matches only count from the start.
- Keeps saved chunks in a fixed-size cache and removes the least recently used first.
- Prefill time depends only on tokens that are not cached.
- Decode time depends on `output_tokens`.
- The response includes queue, prefill, and decode time in ms, plus cached tokens.
- Cache size and delays are set with environment variables.

## 2. Router (C++)

- `POST /generate` forwards to a worker and returns its response
- `GET /health` returns OK
- `GET /stats` returns requests sent to each worker and estimated pending work
- One router and a fixed list of 4 workers
- The policy is set with an environment variable. There are exactly three.
  1. `round_robin` takes turns
  2. `least_loaded` picks the worker with the least pending work
  3. `cache_aware` picks the lowest value of pending work + time for uncached tokens
- Keeps its own list of the chunks sent to each worker. The list has the same size
  limit and the same removal rule as the worker's cache.
- If a worker does not respond, clear its list, try another worker, and skip the
  failed one until its health check passes.
- The HTTP thread pool must be larger than the load test's concurrency.

## 3. Load test (Python)

- One script that sends requests and saves one CSV row per request
- Uses a fixed random seed, so every policy gets the same requests
- Workers and router restart between runs, so every run starts with empty caches
- Time to first token = total time seen by the client - decode time
- Reports p50 and p99 time to first token, cache hit rate, and failed requests

## 4. Experiments

Experiments 1 and 2 use 1,000 requests and 8 clients. Run each policy 3 times, one run
at a time, with the same 3 seeds for every policy. Report the median of the 3 runs and
show the lowest and highest.

1. **Shared prompts.** Requests are spread over 32 shared prefixes of 16 chunks each, so
   they do not all fit in one worker's cache but do fit across four. Each request has
   64 unique words after the prefix and asks for 20 output tokens. All three policies.
2. **One hot prompt.** 80% of requests use one prefix and the other 20% are spread
   over the other 31. All three policies.
3. **Worker failure.** Kill one worker process with SIGKILL during traffic on kind, so it
   gets no chance to finish its requests. `cache_aware` only. Every run starts with fresh
   pods. Report failed requests and recovery time. Recovery time is from the kill until
   that worker completes its first new request.

`run_all.sh` runs experiments 1 and 2, starts the cluster, runs experiment 3, and deletes
the cluster. `--quick` sends fewer requests, to test the scripts.

## 5. Kubernetes

- A local kind cluster
- One Dockerfile for the worker and one for the router
- Plain YAML that runs 1 router and 4 workers
- Workers use a StatefulSet, so each one has a fixed name
- Health checks use `GET /health`

## 6. README

- What it does, in a few sentences
- One architecture diagram
- Two charts, one for experiment 1 and one for experiment 2
- A small results table for experiment 3
- How to run it
- Limitations, including that the workers are simulated

## Do not build

Operator, autoscaling, rollback, tenants or quotas, Prometheus, Grafana, real models,
vLLM, streaming, prefill/decode disaggregation, dashboard or any UI, database, login,
cloud hosting, more routing policies, more experiments.

## Build order

1. Worker
2. Load test, sending to one worker
3. Router with `round_robin` only
4. `least_loaded`, `cache_aware`, and retry on failure
5. Experiments 1 and 2, run locally without Kubernetes
6. Kubernetes and experiment 3
7. README

## Done

- One command starts it (`up.sh`) and one command runs the experiments (`run_all.sh`).
- The README has results from all three experiments.
- Then stop. The project is finished.