# KV-Aware LLM Router

A KV-cache-aware router for simulated LLM servers. It sends each request to the
worker with the shortest estimated wait, based on how busy the worker is and how
much of the prompt it has already processed.

**Read `SCOPE.md` before every task. It is the full and final feature list.**

## Stack

- Router: C++17, cpp-httplib, nlohmann/json, CMake
- Worker, load test, and charts: Python 3.11+, FastAPI, uvicorn, asyncio, httpx, matplotlib
- Cluster: kind with plain Kubernetes YAML

## Scope rules

- Build only what is listed in `SCOPE.md` and only the part I asked for.
- If something is not in `SCOPE.md`, do not build it, stub it, or leave hooks for it.
- Do not suggest extra features or future improvements.
- Do not edit `SCOPE.md` unless I tell you to.
- If a task seems to need something outside the scope, stop and ask me.
- Do not add libraries beyond the stack above without asking.

## How to work with me

- Write one file at a time. Then stop and explain it before moving on.
- I know C and Python. I am new to C++ and Kubernetes, so explain new syntax and
  terms in simple words the first time they appear.
- For every mutex, tell me which data it protects and what breaks without it.
- Leave the body of `pick_cache_aware()` as a TODO. I will write it myself.
- Prefer short, plain code over clever code.

## Honesty rules

- Never invent benchmark numbers. Every number must come from a run I can repeat.
- Always describe the workers as simulated.
- If a result looks bad or surprising, report it. Do not tune settings to hide it.