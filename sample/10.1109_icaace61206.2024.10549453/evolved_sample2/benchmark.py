"""Benchmark the supplied shared-credit algorithm on the specified fixed-route trace.

Proposed follow-up policy, not implemented here:
Assign each arrival a per-server sequence number. Keep FIFO queues for short and
regular requests and a bypass count for every waiting regular request, initialized
to zero. At each non-preemptive dispatch, consider the oldest short request. If
any earlier regular waiter already has four bypasses, dispatch the oldest regular
instead. Otherwise dispatch that short and increment the count of every earlier
regular waiter. If there is no short, dispatch the oldest regular. An idle server
starts an arrival immediately. Use a consistent total order for simultaneous
events, and do not cancel requests.

Thus no regular waiter is passed by more than four later short requests from
enqueue onward. This does not bound absolute waiting under overload or long
earlier jobs. For a work-conserving single worker with identical fixed routes,
arrivals, initial state, and deterministic order-independent service times, the
excess response relative to FIFO is at most four times the maximum short service
time. A 0.130-second maximum therefore requires a 0.0325-second short-service
cap; it is not an unconditional guarantee. Reordering must be permitted and the
short label must be available at arrival.

Provisional objectives against FIFO are mean paired regular-response penalty
at most 0.050 seconds and the p95 of individual paired penalties at most 0.130
seconds. Under the service-cap assumptions, also require maximum paired regular
penalty at most 0.130 seconds, allowing numerical tolerance. These are objectives,
not validated results.

A future evaluation should replay the proposed policy, FIFO, and the existing
head-reservation bypass policy on the same saved arrivals, workloads, and FIFO
routes. Report paired regular penalty distributions, improvement and worsening
counts and maxima, class latency tails, overall mean latency, and incomplete
populations. Distinguish percentiles of paired differences from differences of
arm percentiles. Do not claim a benefit before this comparison.
"""

import heapq
import json
import random
import time
from collections import deque


class _ServerState:
    def __init__(self):
        self.short = deque()
        self.regular = deque()
        self.next_sequence = 0
        self.credits = 4
        self.drain_mark = None
        self.active = None


class LoadBalancer:
    """Non-preemptive shared-credit scheduling on externally chosen routes.

    Interface extensions:
      * Servers must be unique and hashable. `route`, if supplied, is a
        callable taking a request and returning its assigned server. With
        multiple servers it is required: this queue policy does not specify
        a routing algorithm.
      * `enqueue(server, request, is_short)` adds a request to its assigned
        server. `is_short` must be a bool determined at arrival. Requests
        must not be None. If the server is idle, enqueue returns the request
        to start immediately; otherwise it returns None.
      * `dispatch(server)` returns the next request to start, or None if the
        server is busy or has no waiters. Selection reserves the server
        immediately. The caller must start a returned request without delay
        and call `on_request_start` with the same request object.
      * `on_request_complete` releases the server and returns the next request
        to start, or None. The caller must act on this return value in the
        same way as the return value of `enqueue`.

    Process arrivals and completions in a consistent total order, including
    simultaneous events. Do not cancel queued or running requests. Completion
    must refer to the identical request object that was dispatched.

    Each regular waiter can be passed by at most four later short requests
    after it enqueues. This does not bound absolute waiting time. Relative to
    work-conserving FIFO on the same fixed routes and arrivals, with identical
    initial state and deterministic, order-independent service times, the
    regular request's excess response is at most four times the maximum short
    service time. In particular, 0.130 seconds requires a maximum short
    service time of 0.0325 seconds on every relevant server; it is not an
    unconditional bound.

    Provisional evaluation objectives, not validated results: against FIFO,
    aim for mean paired regular-response penalty at most 0.050 seconds and
    paired regular p95 penalty at most 0.130 seconds. When the assumptions
    above and the 0.0325-second service cap hold, also require maximum paired
    regular penalty at most 0.130 seconds, allowing numerical tolerance.
    Replay FIFO, the existing bypass policy, and this policy on the same saved
    arrivals, service requirements, and routes. Report paired regular penalty
    distributions, improvement/worsening counts and maxima, class latency
    tails, mean latency, and incomplete requests; do not treat a benefit as
    established without that comparison.
    """

    def __init__(self, servers, route=None):
        self.servers = list(servers)
        self._states = {}
        for server in self.servers:
            if server in self._states:
                raise ValueError("servers must be unique")
            self._states[server] = _ServerState()
        if route is not None and not callable(route):
            raise TypeError("route must be callable")
        self._route = route

    def select_server(self, request):
        if not self.servers:
            raise ValueError("no servers are available")
        if self._route is None:
            if len(self.servers) != 1:
                raise ValueError("a route callback is required for multiple servers")
            return self.servers[0]
        selected = self._route(request)
        if selected not in self._states:
            raise ValueError("route returned an unavailable server")
        return selected

    def enqueue(self, server, request, is_short):
        if request is None:
            raise ValueError("request must not be None")
        if not isinstance(is_short, bool):
            raise TypeError("is_short must be a bool")
        state = self._states[server]
        entry = (state.next_sequence, request)
        state.next_sequence += 1
        if is_short:
            state.short.append(entry)
        else:
            state.regular.append(entry)
        return self.dispatch(server)

    def dispatch(self, server):
        state = self._states[server]
        if state.active is not None:
            return None

        if not state.regular:
            state.credits = 4
            state.drain_mark = None

        if not state.short and not state.regular:
            return None

        if state.drain_mark is not None:
            if not state.short:
                sequence, request = state.regular.popleft()
                is_regular = True
            elif not state.regular:
                sequence, request = state.short.popleft()
                is_regular = False
            elif state.short[0][0] < state.regular[0][0]:
                sequence, request = state.short.popleft()
                is_regular = False
            else:
                sequence, request = state.regular.popleft()
                is_regular = True

            if is_regular and sequence == state.drain_mark:
                state.drain_mark = None
                state.credits = 4
        elif state.short:
            sequence, request = state.short.popleft()
            if state.regular and state.regular[0][0] < sequence:
                state.credits -= 1
                if state.credits == 0:
                    state.drain_mark = state.regular[-1][0]
        else:
            sequence, request = state.regular.popleft()

        if not state.regular:
            state.credits = 4
            state.drain_mark = None

        state.active = request
        return request

    def on_request_start(self, server, request):
        if self._states[server].active is not request:
            raise ValueError("request was not dispatched on this server")
        return None

    def on_request_complete(self, server, request, metrics):
        state = self._states[server]
        if state.active is not request:
            raise ValueError("request is not active on this server")
        state.active = None
        return self.dispatch(server)


class FIFO:
    """Single-worker FIFO used to record and verify the common routes."""

    def __init__(self, servers, route):
        self.servers = list(servers)
        self.route = route
        self.running = {server: None for server in self.servers}
        self.waiting = {server: deque() for server in self.servers}

    def select_server(self, request):
        server = self.route(request)
        if server not in self.running:
            raise ValueError("route returned an unavailable server")
        return server

    def enqueue(self, server, request, is_short):
        if self.running[server] is None:
            self.running[server] = request
            return request
        self.waiting[server].append(request)
        return None

    def on_request_start(self, server, request):
        if self.running[server] is not request:
            raise ValueError("request was not dispatched")

    def on_request_complete(self, server, request, metrics):
        if self.running[server] is not request:
            raise ValueError("request is not active")
        next_request = (
            self.waiting[server].popleft() if self.waiting[server] else None
        )
        self.running[server] = next_request
        return next_request


SERVERS = (0, 1, 2)
SEGMENTS = ((0.0, 30.0, 3.0), (30.0, 60.0, 100.0), (60.0, 100.0, 3.0))
HORIZON = 100.0
MIPS = 1000.0
CUTOFF = 32.5


def generate_trace():
    rng = random.Random(42)
    requests = []
    for begin, end, rate in SEGMENTS:
        arrival = begin
        while True:
            arrival += rng.expovariate(rate)
            if arrival >= end:
                break
            requests.append({
                "id": len(requests),
                "arrival": arrival,
                "workload_mi": rng.uniform(10.0, 100.0),
            })
    return requests


def simulate(trace, policy_class, record_routes=False):
    policy = policy_class(SERVERS, route=lambda request: request["assigned_server"])
    outstanding = [0] * len(SERVERS)
    next_tie = 0
    starts = [None] * len(trace)
    finishes = [None] * len(trace)
    routes = [None] * len(trace)
    events = []
    event_sequence = 0
    algorithm_ns = 0

    def call(method, *args):
        nonlocal algorithm_ns
        before = time.perf_counter_ns()
        result = method(*args)
        algorithm_ns += time.perf_counter_ns() - before
        return result

    def start(server, request, now):
        nonlocal event_sequence
        call(policy.on_request_start, server, request)
        request_id = request["id"]
        if starts[request_id] is not None:
            raise RuntimeError("request started more than once")
        starts[request_id] = now
        finish = now + request["workload_mi"] / MIPS
        heapq.heappush(events, (finish, event_sequence, server, request))
        event_sequence += 1

    def finish_through(limit):
        while events and events[0][0] <= limit:
            now, _, server, request = heapq.heappop(events)
            request_id = request["id"]
            if finishes[request_id] is not None:
                raise RuntimeError("request completed more than once")
            finishes[request_id] = now
            outstanding[server] -= 1
            if outstanding[server] < 0:
                raise RuntimeError("negative outstanding request count")
            next_request = call(policy.on_request_complete, server, request, None)
            if next_request is not None:
                start(server, next_request, now)

    for request in trace:
        now = request["arrival"]
        finish_through(now)
        if record_routes:
            minimum = min(outstanding)
            for offset in range(len(SERVERS)):
                index = (next_tie + offset) % len(SERVERS)
                if outstanding[index] == minimum:
                    request["assigned_server"] = SERVERS[index]
                    next_tie = (index + 1) % len(SERVERS)
                    break
        server = call(policy.select_server, request)
        routes[request["id"]] = server
        outstanding[server] += 1
        ready = call(
            policy.enqueue, server, request, request["workload_mi"] <= CUTOFF
        )
        if ready is not None:
            start(server, ready, now)

    finish_through(HORIZON)
    return {
        "routes": routes,
        "starts": starts,
        "finishes": finishes,
        "algorithm_seconds": algorithm_ns / 1_000_000_000.0,
    }


def mean(values):
    return sum(values) / len(values) if values else None


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def main():
    trace = generate_trace()
    recording = simulate(trace, FIFO, record_routes=True)
    fifo = simulate(trace, FIFO)
    run = simulate(trace, LoadBalancer)

    for field in ("routes", "starts", "finishes"):
        if recording[field] != fifo[field]:
            raise RuntimeError("FIFO route recording and replay differ: " + field)
    if run["routes"] != fifo["routes"]:
        raise RuntimeError("algorithm did not use the recorded FIFO routes")

    responses = []
    waits = []
    for request in trace:
        request_id = request["id"]
        finish = run["finishes"][request_id]
        if finish is not None:
            start = run["starts"][request_id]
            if start is None:
                raise RuntimeError("completed request has no start")
            waits.append(start - request["arrival"])
            responses.append(finish - request["arrival"])

    total = len(trace)
    completed = len(responses)
    counts = {
        "total": total,
        "completed": completed,
        "failed": 0,
        "rejected": 0,
        "dropped": 0,
        "incomplete": total - completed,
    }
    if total != sum(counts[key] for key in (
        "completed", "failed", "rejected", "dropped", "incomplete"
    )):
        raise RuntimeError("request accounting invariant violated")

    result = {
        "scenario": (
            "New approximation-route experiment: supplied shared-credit queue "
            "policy replayed on FIFO-recorded fixed routes."
        ),
        "metrics": {
            "average_response_time": mean(responses),
            "p95_response_time": percentile(responses, 0.95),
            "p99_response_time": percentile(responses, 0.99),
            "average_waiting_time": mean(waits),
            "throughput": completed / HORIZON,
            "completion_rate": completed / total if total else None,
            "algorithm_execution_time": run["algorithm_seconds"],
        },
        "request_counts": counts,
        "assumptions": [
            "Seed 42; piecewise Poisson arrivals and uniform workloads use the supplied generator.",
            "Three nonpreemptive single-worker servers run at 1000 MIPS; short means at most 32.5 million instructions.",
            "FIFO records least-outstanding routes, including running and waiting requests, with circular tie-breaking.",
            "The supplied policy replays those routes; the experiment isolates scheduling rather than live routing.",
            "The 100-second horizon has no drain; completions at the horizon count and precede tied arrivals.",
            "Wait and response statistics use completed requests only; percentiles use linear interpolation.",
            "Throughput is completions per 100 seconds; completion rate uses all generated requests.",
            "Execution time sums wall-clock select, enqueue, start and completion callbacks; simulation and route recording are excluded.",
            "The per-waiter-counter policy described in the script is a proposal, not part of this benchmark.",
        ],
    }
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()