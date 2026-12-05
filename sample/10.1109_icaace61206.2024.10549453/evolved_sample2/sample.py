
"""New approximation-route experiment; not a recovered predictor-route run.

Run with Python 3. The benchmark prints the actual seed-42 results as JSON.
This listing was not executed in the response environment.
"""

import heapq
import json
import math
import random
import time
from collections import deque
from dataclasses import dataclass


HORIZON = 100.0
CUTOFF = 32.5  # Million instructions


@dataclass(frozen=True)
class Server:
    index: int
    mips: float  # Million instructions per second


class LoadBalancer:
    """W-RRLC approximation, with connections counted from assignment.

    Each server must expose a positive ``mips`` attribute. Alternatively,
    ``weights`` may be supplied as a sequence of positive MIPS values in
    server order.

    ``select_server`` reserves a connection immediately. The caller must call
    ``on_request_complete`` exactly once for every completed assignment.
    ``on_request_start`` does not change the connection count.
    """

    def __init__(self, servers, weights=None):
        self.servers = list(servers)
        if not self.servers:
            raise ValueError("at least one server is required")
        if weights is None:
            weights = [server.mips for server in self.servers]
        self.weights = list(weights)
        if len(self.weights) != len(self.servers):
            raise ValueError("weights must match the number of servers")
        if any(not math.isfinite(w) or w <= 0 for w in self.weights):
            raise ValueError("weights must be finite and positive")
        if any(
            self.servers[i] == self.servers[j]
            for i in range(len(self.servers))
            for j in range(i)
        ):
            raise ValueError("servers must be distinguishable")
        self.connections = [0] * len(self.servers)
        self.accumulated = [0] * len(self.servers)

    def select_server(self, request):
        best = 0
        tied = [0]
        for i in range(1, len(self.servers)):
            # Cross multiplication compares connections / weight.
            left = self.connections[i] * self.weights[best]
            right = self.connections[best] * self.weights[i]
            if left < right:
                best = i
                tied = [i]
            elif left == right:
                tied.append(i)

        for i in tied:
            self.accumulated[i] += self.weights[i]
        chosen = max(tied, key=lambda i: self.accumulated[i])
        self.accumulated[chosen] -= sum(self.weights[i] for i in tied)
        self.connections[chosen] += 1
        return self.servers[chosen]

    def on_request_start(self, server, request):
        return None

    def on_request_complete(self, server, request, metrics):
        i = self.servers.index(server)
        if self.connections[i] <= 0:
            raise ValueError("completion without an outstanding connection")
        self.connections[i] -= 1


class WaitingQueue:
    """Per-server FIFO or one-short-bypass queue."""

    def __init__(self, policy):
        if policy not in ("fifo", "bypass"):
            raise ValueError("unknown policy")
        self.policy = policy
        self.fifo = deque()
        self.short = deque()
        self.regular = deque()
        self.reserved = False

    def enqueue(self, request):
        if self.policy == "fifo":
            self.fifo.append(request)
        elif request["work_mi"] <= CUTOFF:
            self.short.append(request)
        else:
            self.regular.append(request)

    def dispatch(self):
        if self.policy == "fifo":
            return self.fifo.popleft() if self.fifo else None

        if self.reserved:
            if not self.regular:
                raise RuntimeError("reserved regular head is missing")
            self.reserved = False
            return self.regular.popleft()

        if not self.short:
            return self.regular.popleft() if self.regular else None
        if not self.regular:
            return self.short.popleft()

        if self.regular[0]["id"] < self.short[0]["id"]:
            self.reserved = True
            return self.short.popleft()
        return self.short.popleft()


def generate_trace(seed=42):
    """Generate arrivals in seconds, workloads in MI, and integer priorities.

    A fresh exponential interval is drawn at each rate-change boundary. This
    is equivalent to the piecewise-constant Poisson process by memorylessness.
    Random draws for workload and priority occur immediately after each
    accepted arrival.
    """
    rng = random.Random(seed)
    trace = []
    for begin, end, rate in ((0.0, 30.0, 3.0),
                             (30.0, 60.0, 100.0),
                             (60.0, 100.0, 3.0)):
        now = begin
        while True:
            now += rng.expovariate(rate)
            if now >= end:
                break
            trace.append({
                "id": len(trace),
                "arrival": now,
                "work_mi": rng.uniform(10.0, 100.0),
                "priority": rng.randint(1, 10),
            })
    return trace


def mean(values):
    return sum(values) / len(values) if values else None


def percentile(values, p):
    """Linearly interpolated percentile of the completed-request sample."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * p
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def simulate(trace, servers, policy, assignments=None):
    """Run to the no-drain horizon.

    If assignments is None, route live and return the FIFO assignment vector.
    Otherwise, replay the supplied server indices without live routing.
    Waits are measured for requests that start by the horizon; response times
    are measured for requests that complete by the horizon.
    """
    if assignments is None and policy != "fifo":
        raise ValueError("assignment recording must use FIFO")
    if assignments is not None and len(assignments) != len(trace):
        raise ValueError("assignment vector must match the trace")

    router = LoadBalancer(servers) if assignments is None else None
    queues = [WaitingQueue(policy) for _ in servers]
    running = [None] * len(servers)
    completions = []
    recorded = [None] * len(trace)
    starts = {}
    finishes = {}
    timing = {"enqueue_ns": 0, "dispatch_ns": 0, "routing_hooks_ns": 0}
    arrival_index = 0

    def start(server_index, request, now):
        if running[server_index] is not None:
            raise RuntimeError("worker is already busy")
        running[server_index] = request
        starts[request["id"]] = now
        if router is not None:
            tick = time.perf_counter_ns()
            router.on_request_start(servers[server_index], request)
            timing["routing_hooks_ns"] += time.perf_counter_ns() - tick
        finish = now + request["work_mi"] / servers[server_index].mips
        heapq.heappush(completions, (finish, server_index))

    while arrival_index < len(trace) or completions:
        next_arrival = (
            trace[arrival_index]["arrival"]
            if arrival_index < len(trace) else math.inf
        )
        next_completion = completions[0][0] if completions else math.inf

        # A completion at the horizon is counted; no event after it is run.
        if min(next_arrival, next_completion) > HORIZON:
            break

        # Completions precede arrivals at identical virtual times.
        if next_completion <= next_arrival:
            now, server_index = heapq.heappop(completions)
            request = running[server_index]
            if request is None:
                raise RuntimeError("completion without a running request")
            running[server_index] = None
            finishes[request["id"]] = now

            if router is not None:
                tick = time.perf_counter_ns()
                router.on_request_complete(servers[server_index], request, {})
                timing["routing_hooks_ns"] += time.perf_counter_ns() - tick

            tick = time.perf_counter_ns()
            next_request = queues[server_index].dispatch()
            timing["dispatch_ns"] += time.perf_counter_ns() - tick
            if next_request is not None:
                start(server_index, next_request, now)
        else:
            request = trace[arrival_index]
            now = request["arrival"]
            tick = time.perf_counter_ns()
            if router is None:
                server_index = assignments[request["id"]]
            else:
                server = router.select_server(request)
                server_index = servers.index(server)
            timing["routing_hooks_ns"] += time.perf_counter_ns() - tick

            if not isinstance(server_index, int) or not (
                0 <= server_index < len(servers)
            ):
                raise ValueError("invalid recorded server index")
            recorded[request["id"]] = server_index
            arrival_index += 1

            if running[server_index] is None:
                start(server_index, request, now)
            else:
                tick = time.perf_counter_ns()
                queues[server_index].enqueue(request)
                timing["enqueue_ns"] += time.perf_counter_ns() - tick

    return {
        "assignments": recorded,
        "starts": starts,
        "finishes": finishes,
        "timing": timing,
    }


def summarize(trace, run):
    waits = []
    responses = []
    class_waits = {"short": [], "regular": []}
    class_totals = {"short": 0, "regular": 0}
    class_completed = {"short": 0, "regular": 0}

    for request in trace:
        request_id = request["id"]
        size_class = "short" if request["work_mi"] <= CUTOFF else "regular"
        class_totals[size_class] += 1
        if request_id in run["starts"]:
            wait = run["starts"][request_id] - request["arrival"]
            waits.append(wait)
            class_waits[size_class].append(wait)
        if request_id in run["finishes"]:
            responses.append(run["finishes"][request_id] - request["arrival"])
            class_completed[size_class] += 1

    result = {
        "arrivals": len(trace),
        "started": len(waits),
        "completed": len(responses),
        "incomplete": len(trace) - len(responses),
        "throughput_per_second": len(responses) / HORIZON,
        "mean_wait_seconds": mean(waits),
        "mean_response_seconds": mean(responses),
        "p95_response_seconds": percentile(responses, 0.95),
        "p99_response_seconds": percentile(responses, 0.99),
    }
    for size_class in ("short", "regular"):
        result[size_class] = {
            "arrivals": class_totals[size_class],
            "started": len(class_waits[size_class]),
            "completed": class_completed[size_class],
            "incomplete": class_totals[size_class] - class_completed[size_class],
            "mean_wait_seconds": mean(class_waits[size_class]),
        }
    result["wall_clock_timing_ns"] = run["timing"]
    return result


def differences(left, right):
    """Return bypass minus FIFO for numeric summary fields."""
    result = {}
    for key in left:
        if key == "wall_clock_timing_ns":
            continue
        if isinstance(left[key], dict):
            result[key] = differences(left[key], right[key])
        elif left[key] is None or right[key] is None:
            result[key] = None
        else:
            result[key] = right[key] - left[key]
    return result


def paired_request_differences(trace, fifo, bypass):
    common_started = fifo["starts"].keys() & bypass["starts"].keys()
    common_completed = fifo["finishes"].keys() & bypass["finishes"].keys()
    result = {}
    for name, ids in (
        ("all", range(len(trace))),
        ("short", (r["id"] for r in trace if r["work_mi"] <= CUTOFF)),
        ("regular", (r["id"] for r in trace if r["work_mi"] > CUTOFF)),
    ):
        ids = set(ids)
        started = ids & common_started
        completed = ids & common_completed
        result[name] = {
            "common_started": len(started),
            "mean_wait_difference_seconds": mean([
                bypass["starts"][i] - fifo["starts"][i] for i in started
            ]),
            "common_completed": len(completed),
            "mean_response_difference_seconds": mean([
                bypass["finishes"][i] - fifo["finishes"][i] for i in completed
            ]),
        }
    return result


def run_comparison(seed=42):
    trace = generate_trace(seed)
    servers = [Server(i, 1000.0) for i in range(3)]

    routing_run = simulate(trace, servers, "fifo")
    assignments = routing_run["assignments"]
    fifo = simulate(trace, servers, "fifo", assignments)
    bypass = simulate(trace, servers, "bypass", assignments)

    # FIFO replay must reproduce the assignment-recording run exactly.
    if (fifo["starts"] != routing_run["starts"] or
            fifo["finishes"] != routing_run["finishes"]):
        raise RuntimeError("FIFO replay differs from assignment recording")

    fifo_summary = summarize(trace, fifo)
    bypass_summary = summarize(trace, bypass)
    return {
        "experiment": "new fixed approximation-route experiment",
        "seed": seed,
        "horizon_seconds": HORIZON,
        "short_cutoff_million_instructions": CUTOFF,
        "notes": [
            "Routes are recorded from live FIFO W-RRLC approximation and "
            "replayed unchanged in both arms.",
            "Mean waits include requests started by the horizon; response "
            "statistics include completed requests only.",
            "Percentiles use linear interpolation between ordered values.",
            "Timing is wall-clock instrumentation, not virtual time; replay "
            "routing timing measures fixed-assignment lookup.",
            "Priority is sampled but is not used by either queue policy.",
        ],
        "assignment_recording_timing_ns": routing_run["timing"],
        "fifo": fifo_summary,
        "bypass": bypass_summary,
        "aggregate_difference_bypass_minus_fifo": differences(
            fifo_summary, bypass_summary
        ),
        "paired_request_differences_bypass_minus_fifo": (
            paired_request_differences(trace, fifo, bypass)
        ),
    }


def main():
    print(json.dumps(run_comparison(42), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
