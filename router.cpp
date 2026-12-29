// Forwards each request to one of 4 simulated LLM workers. The POLICY
// environment variable decides how the worker is picked.

#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <iterator>
#include <list>
#include <mutex>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include <httplib.h>
#include <nlohmann/json.hpp>

const int NUM_WORKERS = 4;
const int ROUTER_PORT = 8000;
const int CONNECT_TIMEOUT_SECONDS = 1;
const int READ_TIMEOUT_SECONDS = 30;
const int WRITE_TIMEOUT_SECONDS = 60;
const int HEALTH_CHECK_SECONDS = 1;

// Each request holds one thread until its worker answers, so this must be larger
// than the load test's concurrency.
const int HTTP_THREADS = 64;

std::string env_or(const char* name, const char* fallback) {
    const char* value = std::getenv(name);
    return value ? value : fallback;
}

std::vector<std::string> split_commas(const std::string& text) {
    std::istringstream stream(text);
    std::vector<std::string> parts;
    std::string part;
    while (std::getline(stream, part, ',')) {
        parts.push_back(part);
    }
    return parts;
}

const std::string POLICY = env_or("POLICY", "round_robin");

// One address per worker, separated by commas. main() checks that there are 4.
const std::vector<std::string> WORKER_URLS = split_commas(env_or(
    "WORKER_URLS",
    "http://127.0.0.1:8001,http://127.0.0.1:8002,http://127.0.0.1:8003,http://127.0.0.1:8004"));

// 127.0.0.1 accepts requests from this machine only. In a container that means only
// from inside the container, so Kubernetes sets this to 0.0.0.0 (accept from anywhere).
const std::string ROUTER_HOST = env_or("ROUTER_HOST", "127.0.0.1");

// Same names and defaults as worker.py. Start the router and the workers with the
// same values, or the router's estimates will be wrong.
const int CHUNK_TOKENS = 64;
const size_t CACHE_CHUNKS = std::stoul(env_or("CACHE_CHUNKS", "256"));
const double PREFILL_MS_PER_TOKEN = std::stod(env_or("PREFILL_MS_PER_TOKEN", "0.5"));
const double DECODE_MS_PER_TOKEN = std::stod(env_or("DECODE_MS_PER_TOKEN", "10"));

// What the router knows about one worker.
struct Worker {
    // Set to false when a request fails, and back to true when /health passes.
    bool up = true;

    int requests_sent = 0;

    // Estimated time for all requests sent but not finished. Whole milliseconds,
    // so adding and then subtracting an estimate always gets back to exactly 0.
    long pending_ms = 0;

    // The chunks we expect in the worker's cache, least recently used first.
    std::list<size_t> chunks;
    // Where each chunk is in `chunks`, so we can find it without a search.
    std::unordered_map<size_t, std::list<size_t>::iterator> chunk_position;
};

// Protects `workers` and `next_worker`, which every HTTP thread shares.
std::mutex state_mutex;
Worker workers[NUM_WORKERS];
int next_worker = 0;

std::vector<std::string> split_words(const std::string& text) {
    std::istringstream stream(text);
    std::vector<std::string> words;
    std::string word;
    while (stream >> word) {
        words.push_back(word);
    }
    return words;
}

// Return one hash per full chunk. Each hash includes the one before it. The values
// differ from worker.py's, but the same chunks match, which is all we need.
std::vector<size_t> hash_chunks(const std::vector<std::string>& tokens) {
    std::vector<size_t> hashes;
    size_t previous = 0;
    size_t full_chunks = tokens.size() / CHUNK_TOKENS;
    for (size_t i = 0; i < full_chunks; i++) {
        std::string text = std::to_string(previous);
        for (size_t j = i * CHUNK_TOKENS; j < (i + 1) * CHUNK_TOKENS; j++) {
            text += " " + tokens[j];
        }
        previous = std::hash<std::string>{}(text);
        hashes.push_back(previous);
    }
    return hashes;
}

// The functions from here to pick_cache_aware() use `workers` or `next_worker`.
// Hold state_mutex before calling them.

// Count matching chunks from the start, stopping at the first miss.
int count_cached(const Worker& worker, const std::vector<size_t>& hashes) {
    int count = 0;
    for (size_t hash : hashes) {
        if (worker.chunk_position.count(hash) == 0) {
            break;
        }
        count++;
    }
    return count;
}

// Mark chunks as just used, then remove the least recently used ones. This must
// do the same thing as save_chunks() in worker.py.
void save_chunks(Worker& worker, const std::vector<size_t>& hashes) {
    // Go backwards so the first chunk ends up newest, as the worker does.
    for (size_t i = hashes.size(); i > 0; i--) {
        size_t hash = hashes[i - 1];
        auto found = worker.chunk_position.find(hash);
        if (found != worker.chunk_position.end()) {
            worker.chunks.erase(found->second);
        }
        worker.chunks.push_back(hash);
        worker.chunk_position[hash] = std::prev(worker.chunks.end());
    }
    while (worker.chunks.size() > CACHE_CHUNKS) {
        worker.chunk_position.erase(worker.chunks.front());
        worker.chunks.pop_front();
    }
}

// Estimated time for this worker to process the tokens it has not cached.
double uncached_ms(const Worker& worker, const std::vector<size_t>& hashes, int prompt_tokens) {
    int cached_tokens = count_cached(worker, hashes) * CHUNK_TOKENS;
    return (prompt_tokens - cached_tokens) * PREFILL_MS_PER_TOKEN;
}

// Each pick function gets `allowed`, which says which workers it may pick.
// choose_worker() makes sure at least one is allowed.

int pick_round_robin(const std::vector<bool>& allowed) {
    while (!allowed[next_worker]) {
        next_worker = (next_worker + 1) % NUM_WORKERS;
    }
    int worker = next_worker;
    next_worker = (next_worker + 1) % NUM_WORKERS;
    return worker;
}

// Pick the worker with the least pending work. The lowest number wins a tie.
int pick_least_loaded(const std::vector<bool>& allowed) {
    int best = -1;
    for (int i = 0; i < NUM_WORKERS; i++) {
        if (!allowed[i]) {
            continue;
        }
        if (best == -1 || workers[i].pending_ms < workers[best].pending_ms) {
            best = i;
        }
    }
    return best;
}

// Pick the worker with the lowest pending work + time for uncached tokens.
// Skip any worker i where allowed[i] is false.
int pick_cache_aware(const std::vector<size_t>& hashes, int prompt_tokens,
                     const std::vector<bool>& allowed) {
    int best = -1;
    double best_ms = 0;
    for (int i = 0; i < NUM_WORKERS; i++) {
        if (!allowed[i]) {
            continue;
        }
        double total_ms = workers[i].pending_ms + uncached_ms(workers[i], hashes, prompt_tokens);
        if (best == -1 || total_ms < best_ms) {
            best = i;
            best_ms = total_ms;
        }
    }
    return best;
}

struct Choice {
    int worker;        // -1 if there is no worker left to try
    long estimate_ms;  // subtract this from pending_ms when the request ends
};

// Pick a worker and record the request as sent to it, all under one lock.
// `tried` marks the workers that already failed this request.
Choice choose_worker(const std::vector<size_t>& hashes, int prompt_tokens, int output_tokens,
                     const std::vector<bool>& tried) {
    std::lock_guard<std::mutex> lock(state_mutex);

    std::vector<bool> allowed(NUM_WORKERS);
    bool any_allowed = false;
    for (int i = 0; i < NUM_WORKERS; i++) {
        allowed[i] = workers[i].up && !tried[i];
        any_allowed = any_allowed || allowed[i];
    }
    if (!any_allowed) {
        return {-1, 0};
    }

    int index;
    if (POLICY == "round_robin") {
        index = pick_round_robin(allowed);
    } else if (POLICY == "least_loaded") {
        index = pick_least_loaded(allowed);
    } else {
        index = pick_cache_aware(hashes, prompt_tokens, allowed);
    }

    // Estimate before saving the chunks, or the whole prompt would look cached.
    Worker& worker = workers[index];
    double prefill_ms = uncached_ms(worker, hashes, prompt_tokens);
    long estimate_ms = std::lround(prefill_ms + output_tokens * DECODE_MS_PER_TOKEN);

    worker.requests_sent++;
    worker.pending_ms += estimate_ms;
    save_chunks(worker, hashes);
    return {index, estimate_ms};
}

// Remove the request from the worker's pending work. If the worker failed, also
// stop using it and forget its chunks, since a restarted worker has an empty cache.
void finish_request(const Choice& choice, bool failed) {
    std::lock_guard<std::mutex> lock(state_mutex);
    Worker& worker = workers[choice.worker];
    worker.pending_ms -= choice.estimate_ms;
    if (failed) {
        worker.up = false;
        worker.chunks.clear();
        worker.chunk_position.clear();
    }
}

// Runs in its own thread. Checks each failed worker about once a second and
// starts using it again when /health passes.
void check_failed_workers() {
    while (true) {
        std::this_thread::sleep_for(std::chrono::seconds(HEALTH_CHECK_SECONDS));
        for (int i = 0; i < NUM_WORKERS; i++) {
            {
                std::lock_guard<std::mutex> lock(state_mutex);
                if (workers[i].up) {
                    continue;
                }
            }

            // The lock is released here, so requests do not wait for this call.
            httplib::Client client(WORKER_URLS[i]);
            client.set_connection_timeout(HEALTH_CHECK_SECONDS);
            client.set_read_timeout(HEALTH_CHECK_SECONDS);
            httplib::Result result = client.Get("/health");
            if (!result || result->status != 200) {
                continue;
            }

            {
                std::lock_guard<std::mutex> lock(state_mutex);
                workers[i].up = true;
            }
            fprintf(stderr, "worker %d is back\n", i);
        }
    }
}

void handle_generate(const httplib::Request& request, httplib::Response& response) {
    std::vector<std::string> tokens;
    int output_tokens;
    try {
        nlohmann::json body = nlohmann::json::parse(request.body);
        tokens = split_words(body.at("prompt").get<std::string>());
        output_tokens = body.at("output_tokens").get<int>();
    } catch (const nlohmann::json::exception& error) {
        nlohmann::json body = {{"error", error.what()}};
        response.status = 400;  // Bad Request
        response.set_content(body.dump(), "application/json");
        return;
    }
    if (output_tokens < 0) {
        response.status = 400;
        response.set_content(R"({"error": "output_tokens must be 0 or more"})", "application/json");
        return;
    }

    // Hash before taking the lock, so other requests do not wait for it.
    std::vector<size_t> hashes = hash_chunks(tokens);

    // Try workers until one answers. Each pass marks one more worker as tried, so
    // this ends after at most NUM_WORKERS passes.
    std::vector<bool> tried(NUM_WORKERS, false);
    while (true) {
        Choice choice = choose_worker(hashes, tokens.size(), output_tokens, tried);
        if (choice.worker == -1) {
            response.status = 502;  // Bad Gateway
            response.set_content(R"({"error": "no worker responded"})", "application/json");
            return;
        }

        // A Client sends one request at a time, so a shared one would make requests
        // wait for each other here. Give each request its own.
        httplib::Client client(WORKER_URLS[choice.worker]);
        client.set_connection_timeout(CONNECT_TIMEOUT_SECONDS);
        client.set_read_timeout(READ_TIMEOUT_SECONDS);
        client.set_write_timeout(WRITE_TIMEOUT_SECONDS);

        httplib::Result result = client.Post("/generate", request.body, "application/json");

        // Post() reports a failure in `result`, so this line runs either way.
        finish_request(choice, !result);

        if (result) {
            response.status = result->status;
            response.set_content(result->body, "application/json");
            return;
        }

        std::string reason = httplib::to_string(result.error());
        fprintf(stderr, "worker %d failed: %s\n", choice.worker, reason.c_str());
        tried[choice.worker] = true;
    }
}

void handle_health(const httplib::Request&, httplib::Response& response) {
    response.set_content(R"({"status": "ok"})", "application/json");
}

void handle_stats(const httplib::Request&, httplib::Response& response) {
    nlohmann::json body;
    {
        std::lock_guard<std::mutex> lock(state_mutex);
        for (const Worker& worker : workers) {
            body["requests_sent"].push_back(worker.requests_sent);
            body["pending_ms"].push_back(worker.pending_ms);
        }
    }
    response.set_content(body.dump(), "application/json");
}

int main() {
    if (POLICY != "round_robin" && POLICY != "least_loaded" && POLICY != "cache_aware") {
        fprintf(stderr, "unknown POLICY: %s\n", POLICY.c_str());
        return 1;
    }
    if (WORKER_URLS.size() != NUM_WORKERS) {
        fprintf(stderr, "WORKER_URLS must have %d addresses, got %zu\n", NUM_WORKERS, WORKER_URLS.size());
        return 1;
    }

    httplib::Server server;
    server.new_task_queue = [] { return new httplib::ThreadPool(HTTP_THREADS); };

    // By default cpp-httplib lets two routers listen on the same port. Allow only
    // one, so a router left over from an earlier run cannot take requests unseen.
    server.set_socket_options([](socket_t sock) {
        int yes = 1;
        setsockopt(sock, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
    });

    server.Post("/generate", handle_generate);
    server.Get("/health", handle_health);
    server.Get("/stats", handle_stats);

    // detach() lets the thread run on its own until the program exits.
    std::thread(check_failed_workers).detach();

    printf("starting router on port %d with policy %s\n", ROUTER_PORT, POLICY.c_str());
    fflush(stdout);
    if (!server.listen(ROUTER_HOST, ROUTER_PORT)) {
        fprintf(stderr, "could not listen on port %d\n", ROUTER_PORT);
        return 1;
    }
}
