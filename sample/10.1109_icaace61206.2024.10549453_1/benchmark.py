import heapq
import json
import math
import random
import subprocess
import sys
import time
from collections import deque
from functools import wraps


def _timed(method):
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        started = time.perf_counter_ns()
        try:
            return method(self, *args, **kwargs)
        finally:
            self._overhead_ns += time.perf_counter_ns() - started
    return wrapper


class LoadBalancer:
    """Round-robin dispatch with FIFO or reserved-turn worker queues."""

    _CLASSES = ("short", "medium", "large")
    _SLOTS = (0, 1, 0, 2, 0, 1, 0)

    def __init__(self, servers, short_limit_mi, medium_limit_mi,
                 service_policy="reserved"):
        short_limit_mi = float(short_limit_mi)
        medium_limit_mi = float(medium_limit_mi)
        if (not math.isfinite(short_limit_mi)
                or not math.isfinite(medium_limit_mi)
                or short_limit_mi <= 0
                or medium_limit_mi <= short_limit_mi):
            raise ValueError("MI boundaries must be finite, positive and increasing")
        if service_policy not in ("reserved", "fifo"):
            raise ValueError("service_policy must be 'reserved' or 'fifo'")

        self.servers = list(servers)
        if len({id(server) for server in self.servers}) != len(self.servers):
            raise ValueError("each server must be a distinct object")
        self.short_limit_mi = short_limit_mi
        self.medium_limit_mi = medium_limit_mi
        self.service_policy = service_policy
        self._dispatch_cursor = 0
        self._overhead_ns = 0
        self._live = {}
        self._states = {}
        for server in self.servers:
            self._states[id(server)] = {
                "server": server,
                "queues": [deque(), deque(), deque()],
                "fifo": deque(),
                "queued": [0, 0, 0],
                "cursor": 0,
                "reserved": None,
                "active": None,
                "last_order": None,
                "skips": [0, 0, 0],
            }
        self._stats = [
            {
                "enqueued": 0,
                "starts": 0,
                "completed": 0,
                "mi_served": 0.0,
                "latencies": [],
                "max_backlogged_starts_without_service": 0,
            }
            for _ in self._CLASSES
        ]

    def _state(self, server):
        state = self._states.get(id(server))
        if state is None or state["server"] is not server:
            raise ValueError("server is not one of the available servers")
        return state

    def _classify(self, mi):
        if mi < self.short_limit_mi:
            return 0
        if mi < self.medium_limit_mi:
            return 1
        return 2

    @_timed
    def select_server(self, request):
        if not self.servers:
            return None
        server = self.servers[self._dispatch_cursor]
        self._dispatch_cursor = (self._dispatch_cursor + 1) % len(self.servers)
        return server

    @_timed
    def enqueue_request(self, server, request):
        state = self._state(server)
        if id(request) in self._live:
            raise ValueError("request is already outstanding")
        mi = float(request["mi"])
        arrival = float(request["arrival_time"])
        request_id = request["id"]
        if not math.isfinite(mi) or mi < 0 or not math.isfinite(arrival):
            raise ValueError("MI and arrival time must be finite; MI must be nonnegative")
        order = (arrival, request_id)
        previous = state["last_order"]
        if previous is not None and order < previous:
            raise ValueError("requests must be enqueued in (arrival_time, id) order")

        class_index = self._classify(mi)
        entry = {
            "request": request,
            "class": class_index,
            "mi": mi,
            "arrival": arrival,
            "progress": 0.0,
        }
        if self.service_policy == "reserved":
            state["queues"][class_index].append(entry)
        else:
            state["fifo"].append(entry)
        state["queued"][class_index] += 1
        state["last_order"] = order
        self._live[id(request)] = entry
        self._stats[class_index]["enqueued"] += 1

    @_timed
    def dequeue_next(self, server):
        state = self._state(server)
        if state["active"] is not None or state["reserved"] is not None:
            raise RuntimeError("worker is active or already has a reserved request")
        if not any(state["queued"]):
            return None

        if self.service_policy == "fifo":
            entry = state["fifo"].popleft()
            selected = entry["class"]
        else:
            cursor = state["cursor"]
            for offset in range(len(self._SLOTS)):
                slot = (cursor + offset) % len(self._SLOTS)
                selected = self._SLOTS[slot]
                if state["queues"][selected]:
                    entry = state["queues"][selected].popleft()
                    state["cursor"] = (slot + 1) % len(self._SLOTS)
                    break
            else:
                raise RuntimeError("inconsistent worker queue state")

        for class_index, count in enumerate(state["queued"]):
            if not count or class_index == selected:
                state["skips"][class_index] = 0
            else:
                state["skips"][class_index] += 1
                stat = self._stats[class_index]
                stat["max_backlogged_starts_without_service"] = max(
                    stat["max_backlogged_starts_without_service"],
                    state["skips"][class_index],
                )
        state["queued"][selected] -= 1
        state["reserved"] = entry
        return entry["request"]

    @_timed
    def on_request_start(self, server, request):
        state = self._state(server)
        entry = state["reserved"]
        if entry is None or entry["request"] is not request:
            raise ValueError("request is not reserved for this worker")
        state["reserved"] = None
        state["active"] = entry
        self._stats[entry["class"]]["starts"] += 1

    @_timed
    def report_progress(self, server, request, cumulative_mi):
        state = self._state(server)
        entry = state["active"]
        if entry is None or entry["request"] is not request:
            raise ValueError("request is not active on this worker")
        cumulative_mi = float(cumulative_mi)
        if (not math.isfinite(cumulative_mi)
                or cumulative_mi < entry["progress"]
                or cumulative_mi > entry["mi"]):
            raise ValueError("progress must be finite, nondecreasing and at most request MI")
        self._stats[entry["class"]]["mi_served"] += cumulative_mi - entry["progress"]
        entry["progress"] = cumulative_mi

    @_timed
    def on_request_complete(self, server, request, metrics):
        state = self._state(server)
        entry = state["active"]
        if entry is None or entry["request"] is not request:
            raise ValueError("request is not active on this worker")

        completion_time = None
        if metrics is not None and "completion_time" in metrics:
            completion_time = float(metrics["completion_time"])
            if not math.isfinite(completion_time) or completion_time < entry["arrival"]:
                raise ValueError("completion_time must be finite and not precede arrival")

        stat = self._stats[entry["class"]]
        stat["mi_served"] += entry["mi"] - entry["progress"]
        stat["completed"] += 1
        if completion_time is not None:
            stat["latencies"].append(completion_time - entry["arrival"])
        state["active"] = None
        del self._live[id(request)]

    @staticmethod
    def _latency_summary(values):
        if not values:
            return {"count": 0, "mean": None, "p95": None, "p99": None}
        ordered = sorted(values)
        n = len(ordered)
        return {
            "count": n,
            "mean": math.fsum(ordered) / n,
            "p95": ordered[math.ceil(0.95 * n) - 1],
            "p99": ordered[math.ceil(0.99 * n) - 1],
        }

    def snapshot(self):
        classes = {}
        all_latencies = []
        for name, stat in zip(self._CLASSES, self._stats):
            all_latencies.extend(stat["latencies"])
            classes[name] = {
                "enqueued": stat["enqueued"],
                "starts": stat["starts"],
                "completed": stat["completed"],
                "incomplete": stat["enqueued"] - stat["completed"],
                "mi_served": stat["mi_served"],
                "latency": self._latency_summary(stat["latencies"]),
                "max_backlogged_starts_without_service": (
                    stat["max_backlogged_starts_without_service"]
                ),
            }
        return {
            "service_policy": self.service_policy,
            "boundaries_mi": (self.short_limit_mi, self.medium_limit_mi),
            "completed": sum(stat["completed"] for stat in self._stats),
            "incomplete": sum(
                stat["enqueued"] - stat["completed"] for stat in self._stats
            ),
            "latency": self._latency_summary(all_latencies),
            "classes": classes,
            "scheduler_overhead_ns": self._overhead_ns,
        }


SCENARIO = {
    "name": "bursty_traffic",
    "duration_seconds": 100,
    "request": {
        "arrival_distribution": "poisson",
        "arrival_rate_schedule": [
            {"start": 0, "end": 30, "rate": 3},
            {"start": 30, "end": 60, "rate": 100},
            {"start": 60, "end": 100, "rate": 3},
        ],
        "workload_distribution": "uniform",
        "workload_min": 10,
        "workload_max": 100,
        "priority_min": 1,
        "priority_max": 10,
    },
    "server": {"count": 3, "mips": [1000, 1000, 1000]},
    "seed": 42,
}

SHORT_LIMIT_MI = 40.0
MEDIUM_LIMIT_MI = 70.0


def generate_trace():
    rng = random.Random(SCENARIO["seed"])
    duration = SCENARIO["duration_seconds"]
    config = SCENARIO["request"]
    requests = []
    for interval in config["arrival_rate_schedule"]:
        now = float(interval["start"])
        end = min(float(interval["end"]), float(duration))
        rate = interval["rate"]
        if rate <= 0:
            continue
        while True:
            now += rng.expovariate(rate)
            if now >= end:
                break
            requests.append({
                "id": len(requests),
                "arrival_time": now,
                "mi": rng.uniform(config["workload_min"], config["workload_max"]),
                "priority": rng.randint(config["priority_min"], config["priority_max"]),
            })
    return requests


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def latency_summary(values):
    return {
        "count": len(values),
        "mean": math.fsum(values) / len(values) if values else None,
        "p95": percentile(values, 0.95),
        "p99": percentile(values, 0.99),
    }


def simulate(trace, policy):
    duration = float(SCENARIO["duration_seconds"])
    capacities = SCENARIO["server"]["mips"]
    count = SCENARIO["server"]["count"]
    if len(capacities) != count or count <= 0:
        raise ValueError("Server count and capacity list do not match")
    if any(not math.isfinite(c) or c <= 0 for c in capacities):
        raise ValueError("Server capacities must be finite and positive")

    servers = [object() for _ in range(count)]
    balancer = LoadBalancer(servers, SHORT_LIMIT_MI, MEDIUM_LIMIT_MI, policy)
    active = [None] * count
    completions = []
    arrival_index = 0
    responses = []
    waits = []
    class_responses = [[], [], []]
    sequence = 0

    while True:
        next_arrival = (
            trace[arrival_index]["arrival_time"]
            if arrival_index < len(trace) else math.inf
        )
        next_completion = completions[0][0] if completions else math.inf
        now = min(next_arrival, next_completion)
        if now > duration or not math.isfinite(now):
            break

        while completions and completions[0][0] == now:
            _, _, index = heapq.heappop(completions)
            request, started = active[index]
            response = now - request["arrival_time"]
            responses.append(response)
            waits.append(started - request["arrival_time"])
            class_responses[balancer._classify(request["mi"])].append(response)
            balancer.on_request_complete(
                servers[index], request, {"completion_time": now}
            )
            active[index] = None

        while arrival_index < len(trace) and trace[arrival_index]["arrival_time"] == now:
            request = trace[arrival_index]
            server = balancer.select_server(request)
            if server is None:
                raise RuntimeError("The configured dispatcher has no server")
            balancer.enqueue_request(server, request)
            arrival_index += 1

        for index, server in enumerate(servers):
            if active[index] is not None:
                continue
            request = balancer.dequeue_next(server)
            if request is None:
                continue
            balancer.on_request_start(server, request)
            active[index] = (request, now)
            finish = now + request["mi"] / capacities[index]
            heapq.heappush(completions, (finish, sequence, index))
            sequence += 1

    if arrival_index != len(trace):
        raise RuntimeError("Trace contains arrivals outside the observation window")

    for index, item in enumerate(active):
        if item is not None:
            request, started = item
            progress = min(
                request["mi"], max(0.0, duration - started) * capacities[index]
            )
            balancer.report_progress(servers[index], request, progress)

    snapshot = balancer.snapshot()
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
    if (total != sum(counts[k] for k in (
            "completed", "failed", "rejected", "dropped", "incomplete"))
            or snapshot["completed"] != completed
            or snapshot["incomplete"] != counts["incomplete"]):
        raise RuntimeError("Request accounting invariant violated")

    metrics = {
        "average_response_time": math.fsum(responses) / completed if completed else None,
        "p95_response_time": percentile(responses, 0.95),
        "p99_response_time": percentile(responses, 0.99),
        "average_waiting_time": math.fsum(waits) / completed if completed else None,
        "throughput": completed / duration if duration > 0 else None,
        "completion_rate": completed / total if total else None,
        "algorithm_execution_time": snapshot["scheduler_overhead_ns"] / 1_000_000_000,
    }

    classes = {}
    for index, name in enumerate(LoadBalancer._CLASSES):
        stat = snapshot["classes"][name]
        classes[name] = {
            "enqueued": stat["enqueued"],
            "starts": stat["starts"],
            "completed": stat["completed"],
            "incomplete": stat["incomplete"],
            "mi_served": stat["mi_served"],
            "latency_seconds": latency_summary(class_responses[index]),
            "max_backlogged_starts_without_service": (
                stat["max_backlogged_starts_without_service"]
            ),
        }
    return {"metrics": metrics, "request_counts": counts, "classes": classes}


def benchmark():
    trace = generate_trace()
    reserved = simulate(trace, "reserved")
    fifo = simulate(trace, "fifo")
    observed_max = max(
        data["max_backlogged_starts_without_service"]
        for data in reserved["classes"].values()
    )
    comparison = {
        "scenario": SCENARIO["name"],
        "boundaries_mi": {
            "short": "[0, 40)",
            "medium": "[40, 70)",
            "large": "[70, infinity)",
        },
        "reserved": reserved,
        "fifo": fifo,
        "turn_guarantee_assessment": {
            "claimed_maximum_other_starts_while_continuously_queued": 6,
            "observed_maximum": observed_max,
            "observed_violation": observed_max > 6,
            "interpretation": (
                "This is an observed start-count check, not a proof or a wall-clock "
                "latency guarantee; non-preemptive large jobs can delay all classes."
            ),
        },
        "fairness_interpretation": (
            "Compare large-class starts, completions, incomplete requests, MI served "
            "and completed-request latency against the matched FIFO baseline. "
            "These aggregate statistics do not establish request-level changes."
        ),
        "measurement_notes": (
            "Aggregate and class response percentiles use linear interpolation at "
            "(n-1)*p over completed requests. The internal snapshot uses nearest-rank "
            "percentiles; those snapshot percentiles are not reported here. MI served "
            "includes partial active work at the horizon. Scheduler overhead includes "
            "timed API calls, including empty dequeues and progress reports; it "
            "excludes construction, snapshots and simulation."
        ),
    }
    result = {
        "scenario": SCENARIO["name"],
        "metrics": reserved["metrics"],
        "request_counts": reserved["request_counts"],
        "assumptions": [
            "The supplied generator and seed define one paired trace; sampled priorities do not affect service.",
            "Fixed MI classes are [0,40), [40,70), and [70,infinity), chosen before trace generation.",
            "Requested MI is known at arrival; service time is MI divided by server MIPS.",
            "Servers have one non-preemptive worker, unlimited queues, and no failures.",
            "All tied arrivals are enqueued in ID order before service starts; completions precede arrivals.",
            "The observation window is 0 through 100 seconds, inclusive, with no drain.",
            "Latency and waiting use completed requests; reported percentiles use linear interpolation at (n-1)*p.",
            "Throughput is completions per observation second; partial active MI is measured at the horizon.",
            "Execution time sums timed dispatcher and queue API calls, not simulated time or snapshot sorting.",
        ],
    }
    print(json.dumps(comparison, allow_nan=False), file=sys.stderr)
    print(json.dumps(result, allow_nan=False))


def main():
    if len(sys.argv) == 2 and sys.argv[1] == "--benchmark-worker":
        benchmark()
        return

    process = subprocess.run(
        [sys.executable, __file__, "--benchmark-worker"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if process.returncode != 0:
        raise RuntimeError(
            "Benchmark worker failed with exit code {}: {}".format(
                process.returncode, process.stderr.strip()
            )
        )
    result = json.loads(process.stdout)
    comparison = json.loads(process.stderr)
    if result["metrics"] != comparison["reserved"]["metrics"]:
        raise RuntimeError("Captured primary and comparison metrics differ")
    if result["request_counts"] != comparison["reserved"]["request_counts"]:
        raise RuntimeError("Captured primary and comparison counts differ")

    # The mandatory stdout schema has no fields for paired diagnostics.
    # Forward the captured comparison as a separate JSON object on stderr.
    sys.stderr.write(json.dumps(comparison, allow_nan=False) + "\n")
    sys.stdout.write(json.dumps(result, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()