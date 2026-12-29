// Forwards each request to one of 4 simulated LLM workers, taking turns.

#include <cstdio>
#include <mutex>
#include <string>

#include <httplib.h>
#include <nlohmann/json.hpp>

const int NUM_WORKERS = 4;
const std::string WORKER_URLS[NUM_WORKERS] = {
    "http://127.0.0.1:8001",
    "http://127.0.0.1:8002",
    "http://127.0.0.1:8003",
    "http://127.0.0.1:8004",
};
const int ROUTER_PORT = 8000;
const int WORKER_TIMEOUT_SECONDS = 60;

// Each request holds one thread until its worker answers, so this must be larger
// than the load test's concurrency.
const int HTTP_THREADS = 64;

// Protects `next_worker` and `requests_sent`, which every HTTP thread shares.
std::mutex state_mutex;
int next_worker = 0;
int requests_sent[NUM_WORKERS] = {};

// Choose the next worker in turn and count the request as sent to it.
int pick_round_robin() {
    std::lock_guard<std::mutex> lock(state_mutex);
    int worker = next_worker;
    next_worker = (next_worker + 1) % NUM_WORKERS;
    requests_sent[worker]++;
    return worker;
}

void handle_generate(const httplib::Request& request, httplib::Response& response) {
    int worker = pick_round_robin();

    // A Client sends one request at a time, so a shared one would make requests
    // wait for each other here. Give each request its own.
    httplib::Client client(WORKER_URLS[worker]);
    client.set_connection_timeout(WORKER_TIMEOUT_SECONDS);
    client.set_read_timeout(WORKER_TIMEOUT_SECONDS);
    client.set_write_timeout(WORKER_TIMEOUT_SECONDS);

    httplib::Result result = client.Post("/generate", request.body, "application/json");
    if (!result) {
        std::string reason = httplib::to_string(result.error());
        fprintf(stderr, "worker %d failed: %s\n", worker, reason.c_str());
        nlohmann::json body = {{"error", "worker did not respond: " + reason}};
        response.status = 502;  // Bad Gateway
        response.set_content(body.dump(), "application/json");
        return;
    }

    response.status = result->status;
    response.set_content(result->body, "application/json");
}

void handle_health(const httplib::Request&, httplib::Response& response) {
    response.set_content(R"({"status": "ok"})", "application/json");
}

void handle_stats(const httplib::Request&, httplib::Response& response) {
    nlohmann::json body;
    {
        std::lock_guard<std::mutex> lock(state_mutex);
        body["requests_sent"] = requests_sent;
    }
    response.set_content(body.dump(), "application/json");
}

int main() {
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

    printf("starting router on port %d\n", ROUTER_PORT);
    fflush(stdout);
    if (!server.listen("127.0.0.1", ROUTER_PORT)) {
        fprintf(stderr, "could not listen on port %d\n", ROUTER_PORT);
        return 1;
    }
}
