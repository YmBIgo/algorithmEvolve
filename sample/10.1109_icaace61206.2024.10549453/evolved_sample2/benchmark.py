"""New approximation-route experiment, not a recovered predictor-route run.

Run normally for the bypass arm in the required result schema. Use
--arm fifo for the FIFO arm and --details-file paired.json for both arms,
class breakdowns, aggregate differences, and paired request differences.
"""

import argparse
import heapq
import json
import math
import random
import time
from collections import deque
from dataclasses import dataclass


HORIZON = 100.0
CUTOFF = 32.5


@dataclass(frozen=True)
class Server:
    index: int
    mips: float


class LoadBalancer:
    """W-RRLC approximation, counting connections from assignment."""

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
    rng = random.Random(seed)
    trace = []
    for begin, end, rate in (
        (0.0, 30.0, 3.0),
        (30.0, 60.0, 100.0),
        (60.0, 100.0, 3.0),
    ):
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
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * p
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def simulate(trace, servers, policy, assignments=None):
    """Record live FIFO routes, or replay fixed routes under a queue policy."""
    if assignments is None and policy != "fifo":
        raise ValueError("assignment recording must use FIFO")
    if assignments is not None and len(assignments) != len(trace):
        raise ValueError("assignment vector must match the trace")

    router = LoadBalancer(servers) if assignments is None else None
    queues = [WaitingQueue(policy) for _ in servers]
    running = [None] * len(servers)
    completions = []
    recorded = [None] * len(trace) if router is not None else None
    starts = [None] * len(trace)
    finishes = [None] * len(trace)
    algorithm_ns = 0
    arrival_index = 0

    def start(server_index, request, now):
        nonlocal algorithm_ns
        if running[server_index] is not None:
            raise RuntimeError("worker is already busy")
        running[server_index] = request
        starts[request["id"]] = now
        if router is not None:
            tick = time.perf_counter_ns()
            router.on_request_start(servers[server_index], request)
            algorithm_ns += time.perf_counter_ns() - tick
        finish = now + request["work_mi"] / servers[server_index].mips
        heapq.heappush(completions, (finish, server_index))

    while arrival_index < len(trace) or completions:
        next_arrival = (
            trace[arrival_index]["arrival"]
            if arrival_index < len(trace) else math.inf
        )
        next_completion = completions[0][0] if completions else math.inf

        if min(next_arrival, next_completion) > HORIZON:
            break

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
                algorithm_ns += time.perf_counter_ns() - tick

            tick = time.perf_counter_ns()
            next_request = queues[server_index].dispatch()
            algorithm_ns += time.perf_counter_ns() - tick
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
            algorithm_ns += time.perf_counter_ns() - tick

            if not isinstance(server_index, int) or not (
                0 <= server_index < len(servers)
            ):
                raise ValueError("invalid recorded server index")
            if recorded is not None:
                recorded[request["id"]] = server_index
            arrival_index += 1

            if running[server_index] is None:
                start(server_index, request, now)
            else:
                tick = time.perf_counter_ns()
                queues[server_index].enqueue(request)
                algorithm_ns += time.perf_counter_ns() - tick

    return {
        "assignments": recorded,
        "starts": starts,
        "finishes": finishes,
        "algorithm_execution_time": algorithm_ns / 1_000_000_000.0,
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
        start = run["starts"][request_id]
        finish = run["finishes"][request_id]
        if start is not None:
            wait = start - request["arrival"]
            waits.append(wait)
            class_waits[size_class].append(wait)
        if finish is not None:
            responses.append(finish - request["arrival"])
            class_completed[size_class] += 1

    completed = len(responses)
    total = len(trace)
    result = {
        "arrivals": total,
        "started": len(waits),
        "completed": completed,
        "incomplete": total - completed,
        "throughput_per_second": completed / HORIZON,
        "completion_rate": completed / total if total else None,
        "mean_wait_seconds": mean(waits),
        "mean_response_seconds": mean(responses),
        "p95_response_seconds": percentile(responses, 0.95),
        "p99_response_seconds": percentile(responses, 0.99),
        "algorithm_execution_seconds": run["algorithm_execution_time"],
    }
    for size_class in ("short", "regular"):
        result[size_class] = {
            "arrivals": class_totals[size_class],
            "started": len(class_waits[size_class]),
            "completed": class_completed[size_class],
            "incomplete": class_totals[size_class] - class_completed[size_class],
            "mean_wait_seconds": mean(class_waits[size_class]),
        }
    return result


def differences(fifo, bypass):
    result = {}
    for key, left in fifo.items():
        right = bypass[key]
        if isinstance(left, dict):
            result[key] = differences(left, right)
        elif left is None or right is None:
            result[key] = None
        else:
            result[key] = right - left
    return result


def paired_request_differences(trace, fifo, bypass):
    groups = {"all": [], "short": [], "regular": []}
    for request in trace:
        groups["all"].append(request["id"])
        name = "short" if request["work_mi"] <= CUTOFF else "regular"
        groups[name].append(request["id"])

    result = {}
    for name, ids in groups.items():
        wait_differences = []
        response_differences = []
        for i in ids:
            if fifo["starts"][i] is not None and bypass["starts"][i] is not None:
                wait_differences.append(bypass["starts"][i] - fifo["starts"][i])
            if (
                fifo["finishes"][i] is not None
                and bypass["finishes"][i] is not None
            ):
                response_differences.append(
                    bypass["finishes"][i] - fifo["finishes"][i]
                )
        result[name] = {
            "common_started": len(wait_differences),
            "mean_wait_difference_seconds": mean(wait_differences),
            "common_completed": len(response_differences),
            "mean_response_difference_seconds": mean(response_differences),
        }
    return result


ASSUMPTIONS = [
    "A fresh exponential interval is drawn at each rate-change boundary.",
    "Priorities are uniformly sampled integers and are unused by both policies.",
    "Workloads are uniformly sampled continuous values in million instructions.",
    "Short requests have workloads at or below 32.5 million instructions.",
    "Completion at 100 seconds counts; the simulation does not drain afterward.",
    "Wait averages use started requests; response metrics use completed requests.",
    "Percentiles use linear interpolation between ordered completed responses.",
    "Both arms replay routes recorded from the live FIFO W-RRLC approximation.",
    "Replay timing covers assignment lookup and queue operations, not route recording.",
]


def schema_result(arm, summary):
    total = summary["arrivals"]
    completed = summary["completed"]
    incomplete = summary["incomplete"]
    counts = {
        "total": total,
        "completed": completed,
        "failed": 0,
        "rejected": 0,
        "dropped": 0,
        "incomplete": incomplete,
    }
    if total != sum(counts[k] for k in (
        "completed", "failed", "rejected", "dropped", "incomplete"
    )):
        raise RuntimeError("request accounting invariant violated")
    return {
        "scenario": "new fixed approximation-route experiment: " + arm,
        "metrics": {
            "average_response_time": summary["mean_response_seconds"],
            "p95_response_time": summary["p95_response_seconds"],
            "p99_response_time": summary["p99_response_seconds"],
            "average_waiting_time": summary["mean_wait_seconds"],
            "throughput": summary["throughput_per_second"],
            "completion_rate": summary["completion_rate"],
            "algorithm_execution_time": summary["algorithm_execution_seconds"],
        },
        "request_counts": counts,
        "assumptions": ASSUMPTIONS,
    }


def main():
    parser = argparse.ArgumentParser(
        description="New fixed approximation-route paired queue benchmark"
    )
    parser.add_argument("--arm", choices=("fifo", "bypass"), default="bypass")
    parser.add_argument(
        "--details-file",
        help="write both arms, class breakdowns, and paired differences as JSON",
    )
    args = parser.parse_args()

    trace = generate_trace(42)
    servers = [Server(i, 1000.0) for i in range(3)]

    recording = simulate(trace, servers, "fifo")
    assignments = recording["assignments"]
    if any(index is None for index in assignments):
        raise RuntimeError("not every generated request received an assignment")

    fifo = simulate(trace, servers, "fifo", assignments)
    bypass = simulate(trace, servers, "bypass", assignments)
    if fifo["starts"] != recording["starts"] or fifo["finishes"] != recording["finishes"]:
        raise RuntimeError("FIFO replay differs from assignment recording")

    fifo_summary = summarize(trace, fifo)
    bypass_summary = summarize(trace, bypass)
    if args.details_file:
        details = {
            "experiment": "new fixed approximation-route experiment",
            "seed": 42,
            "horizon_seconds": HORIZON,
            "short_cutoff_million_instructions": CUTOFF,
            "assumptions": ASSUMPTIONS,
            "fifo": fifo_summary,
            "bypass": bypass_summary,
            "aggregate_difference_bypass_minus_fifo": differences(
                fifo_summary, bypass_summary
            ),
            "paired_request_differences_bypass_minus_fifo": (
                paired_request_differences(trace, fifo, bypass)
            ),
        }
        with open(args.details_file, "w", encoding="utf-8") as handle:
            json.dump(details, handle, indent=2, allow_nan=False)
            handle.write("\n")

    selected = fifo_summary if args.arm == "fifo" else bypass_summary
    print(json.dumps(schema_result(args.arm, selected), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()