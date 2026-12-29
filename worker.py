"""A simulated LLM server. It sleeps instead of running a model."""

import asyncio
import hashlib
import os
import time
from collections import OrderedDict

from fastapi import FastAPI
from pydantic import BaseModel, Field

CHUNK_TOKENS = 64

# These defaults are made-up round numbers, not measurements of a real model.
CACHE_CHUNKS = int(os.environ.get("CACHE_CHUNKS", "256"))
PREFILL_MS_PER_TOKEN = float(os.environ.get("PREFILL_MS_PER_TOKEN", "0.5"))
DECODE_MS_PER_TOKEN = float(os.environ.get("DECODE_MS_PER_TOKEN", "10"))

app = FastAPI()

# Protects `cache` and `chunks_processed`, and stands in for the one GPU:
# whoever holds it is the one request being processed.
busy = asyncio.Lock()

cache = OrderedDict()  # chunk hash -> None, least recently used first
chunks_processed = 0  # full chunks computed, not counting cache hits
waiting = 0  # requests in the queue, not counting the running one


class GenerateRequest(BaseModel):
    prompt: str
    output_tokens: int = Field(ge=0)


def hash_chunks(tokens):
    """Return one hash per full chunk. Each hash includes the one before it."""
    hashes = []
    previous = b""
    full_chunks = len(tokens) // CHUNK_TOKENS
    for i in range(full_chunks):
        chunk = tokens[i * CHUNK_TOKENS : (i + 1) * CHUNK_TOKENS]
        previous = hashlib.sha256(previous + " ".join(chunk).encode()).digest()
        hashes.append(previous)
    return hashes


def count_cached(hashes):
    """Count matching chunks from the start, stopping at the first miss."""
    count = 0
    for h in hashes:
        if h not in cache:
            break
        count += 1
    return count


def save_chunks(hashes):
    """Mark chunks as just used, then remove the least recently used ones."""
    # Go backwards so the first chunk ends up newest. Later chunks are useless
    # without the first one, so the end of a prompt should be removed first.
    for h in reversed(hashes):
        cache[h] = None
        cache.move_to_end(h)
    while len(cache) > CACHE_CHUNKS:
        cache.popitem(last=False)


@app.post("/generate")
async def generate(request: GenerateRequest):
    global waiting, chunks_processed

    tokens = request.prompt.split()
    hashes = hash_chunks(tokens)

    arrived = time.perf_counter()
    waiting += 1
    try:
        await busy.acquire()
    finally:
        waiting -= 1

    try:
        started = time.perf_counter()

        cached_chunks = count_cached(hashes)
        cached_tokens = cached_chunks * CHUNK_TOKENS
        uncached_tokens = len(tokens) - cached_tokens
        await asyncio.sleep(uncached_tokens * PREFILL_MS_PER_TOKEN / 1000)
        save_chunks(hashes)
        chunks_processed += len(hashes) - cached_chunks
        prefilled = time.perf_counter()

        await asyncio.sleep(request.output_tokens * DECODE_MS_PER_TOKEN / 1000)
        finished = time.perf_counter()
    finally:
        busy.release()

    return {
        "queue_ms": (started - arrived) * 1000,
        "prefill_ms": (prefilled - started) * 1000,
        "decode_ms": (finished - prefilled) * 1000,
        "cached_tokens": cached_tokens,
    }


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/stats")
async def stats():
    return {
        "queue_length": waiting,
        "cached_chunks": len(cache),
        "chunks_processed": chunks_processed,
    }
