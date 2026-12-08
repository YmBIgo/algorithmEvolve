import heapq
import json
import math
import random
import sys
import time
from collections import deque
from collections.abc import Mapping
from threading import RLock


class LoadBalancer:
    """Certified-idle dispatch with smooth weighted rotation."""

    def __init__(self, servers, weights=None):
        self.servers = tuple(servers)
        if not self.servers:
            raise ValueError("at least one server is required")
        if len({id(server) for server in self.servers}) != len(self.servers):
            raise ValueError("each server must be a distinct object")

        if weights is None:
            weights = [1] * len(self.servers)
        else:
            weights = list(weights)
        if len(weights) != len(self.servers):
            raise ValueError("weights must have one entry per server")
        if any(type(weight) is not int or weight <= 0 for weight in weights):
            raise ValueError("weights must be positive integers")

        self._weights = tuple(weights)
        self._available = [True] * len(self.servers)
        self._outstanding = [0] * len(self.servers)
        self._credit = [0] * len(self.servers)
        self._attempts = {}
        self._lock = RLock()
        self.dispatch_count = 0
        self.no_certified_idle_count = 0
        self.reported_completion_count = 0

    @staticmethod
    def _attempt_id(request):
        if isinstance(request, Mapping):
            try:
                attempt_id = request["attempt_id"]
            except KeyError:
                raise ValueError("request must contain attempt_id") from None
        else:
            try:
                attempt_id = request.attempt_id
            except AttributeError:
                raise ValueError("request must have an attempt_id attribute") from None
        if attempt_id is None:
            raise ValueError("attempt_id must not be None")
        try:
            hash(attempt_id)
        except TypeError:
            raise ValueError("attempt_id must be hashable") from None
        return attempt_id

    def _server_index(self, server):
        for index, candidate in enumerate(self.servers):
            if candidate is server:
                return index
        matches = [
            index for index, candidate in enumerate(self.servers)
            if candidate == server
        ]
        if len(matches) != 1:
            raise ValueError("server is unknown or ambiguous")
        return matches[0]

    def set_server_available(self, server, available):
        if type(available) is not bool:
            raise ValueError("available must be a bool")
        with self._lock:
            self._available[self._server_index(server)] = available

    def select_server(self, request):
        attempt_id = self._attempt_id(request)
        with self._lock:
            if attempt_id in self._attempts:
                raise ValueError("attempt_id has already been dispatched")

            available = [
                i for i, is_available in enumerate(self._available)
                if is_available
            ]
            if not available:
                raise RuntimeError("no server is available")

            idle = [i for i in available if self._outstanding[i] == 0]
            eligible = idle if idle else available

            total_weight = 0
            for i in eligible:
                self._credit[i] += self._weights[i]
                total_weight += self._weights[i]
            chosen = max(eligible, key=lambda i: self._credit[i])
            self._credit[chosen] -= total_weight

            self._outstanding[chosen] += 1
            self._attempts[attempt_id] = [chosen, False, False]
            self.dispatch_count += 1
            if not idle:
                self.no_certified_idle_count += 1
            return self.servers[chosen]

    def on_request_start(self, server, request):
        attempt_id = self._attempt_id(request)
        with self._lock:
            record = self._attempts.get(attempt_id)
            if record is None:
                raise ValueError("unknown attempt_id")
            if record[0] != self._server_index(server):
                raise ValueError("attempt was assigned to a different server")
            if record[1]:
                raise ValueError("attempt has already completed")
            record[2] = True

    def on_request_complete(self, server, request, metrics):
        attempt_id = self._attempt_id(request)
        with self._lock:
            record = self._attempts.get(attempt_id)
            if record is None:
                raise ValueError("unknown attempt_id")
            index = self._server_index(server)
            if record[0] != index:
                raise ValueError("attempt was assigned to a different server")
            if not record[1]:
                record[1] = True
                self._outstanding[index] -= 1
                self.reported_completion_count += 1


class FIFOPredictedAssignment:
    """The supplied previous benchmark's assignment approximation."""

    def __init__(self, servers, capacities_mips):
        self.servers = list(servers)
        self.capacities = list(capacities_mips)
        if len(self.servers) != len(self.capacities):
            raise ValueError("server and capacity counts differ")
        if any(not math.isfinite(c) or c <= 0 for c in self.capacities):
            raise ValueError("server capacities must be finite and positive")
        self.tails = [0.0] * len(self.servers)
        self.cursor = 0

    def select_server(self, request):
        if not self.servers:
            raise ValueError("no servers are available")
        arrival = request["arrival_time"]
        work = request["work_mi"]
        winner = None
        best_completion = None
        count = len(self.servers)
        for offset in range(count):
            i = (self.cursor + offset) % count
            completion = max(arrival, self.tails[i]) + work / self.capacities[i]
            if winner is None or completion < best_completion:
                winner = i
                best_completion = completion
        self.tails[winner] = best_completion
        self.cursor = (winner + 1) % count
        return self.servers[winner]

    def on_request_start(self, server, request):
        pass

    def on_request_complete(self, server, request, metrics):
        pass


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


def generate_trace():
    rng = random.Random(SCENARIO["seed"])
    config = SCENARIO["request"]
    duration = SCENARIO["duration_seconds"]
    trace = []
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
            work = rng.uniform(config["workload_min"], config["workload_max"])
            priority = rng.randint(config["priority_min"], config["priority_max"])
            trace.append({
                "attempt_id": len(trace),
                "arrival_time": now,
                "work_mi": work,
                "priority": priority,
            })
    return trace


class WeightedQueue:
    """The previous benchmark's non-preemptive short/long scheduler."""

    def __init__(self):
        self.short = deque()
        self.long = deque()
        self.cursor = 0

    def put(self, request):
        if request["work_mi"] <= 55:
            self.short.append(request)
        else:
            self.long.append(request)

    def pop(self):
        slots = ("short", "short", "short", "long")
        for offset in range(4):
            slot = (self.cursor + offset) % 4
            queue = self.short if slots[slot] == "short" else self.long
            if queue:
                self.cursor = (slot + 1) % 4
                return queue.popleft()
        return None


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def replay(trace, servers, capacities, controller_kind, report_delay):
    cutoff = float(SCENARIO["duration_seconds"])
    if controller_kind == "certified_idle":
        controller = LoadBalancer(servers)
    elif controller_kind == "predicted_fifo":
        controller = FIFOPredictedAssignment(servers, capacities)
    else:
        raise ValueError("unknown controller")

    count = len(trace)
    queues = [WeightedQueue() for _ in servers]
    active = [None] * len(servers)
    starts = [None] * count
    completions = [None] * count
    placements = [None] * count
    server_index = {server: i for i, server in enumerate(servers)}
    events = []
    event_sequence = 0
    position = 0
    reported = 0
    algorithm_ns = 0

    def call(method, *args):
        nonlocal algorithm_ns
        before = time.perf_counter_ns()
        try:
            return method(*args)
        finally:
            algorithm_ns += time.perf_counter_ns() - before

    def schedule(when, kind, si, attempt_id):
        nonlocal event_sequence
        heapq.heappush(events, (when, kind, event_sequence, si, attempt_id))
        event_sequence += 1

    while True:
        next_arrival = (
            trace[position]["arrival_time"] if position < count else math.inf
        )
        next_event = events[0][0] if events else math.inf
        now = min(next_arrival, next_event)
        if now > cutoff:
            break

        # Completion events precede reports, and both precede arrivals.
        while events and events[0][0] == now:
            _, kind, _, si, attempt_id = heapq.heappop(events)
            request = trace[attempt_id]
            if kind == 0:
                if active[si] != attempt_id:
                    raise RuntimeError("completion does not match active request")
                completions[attempt_id] = now
                active[si] = None
                if report_delay is not None:
                    schedule(now + report_delay, 1, si, attempt_id)
            else:
                call(controller.on_request_complete, servers[si], request, {})
                reported += 1

        while position < count and trace[position]["arrival_time"] == now:
            request = trace[position]
            attempt_id = request["attempt_id"]
            server = call(controller.select_server, request)
            si = server_index[server]
            placements[attempt_id] = si
            queues[si].put(request)
            position += 1

        if now < cutoff:
            for si, server in enumerate(servers):
                if active[si] is not None:
                    continue
                request = queues[si].pop()
                if request is None:
                    continue
                attempt_id = request["attempt_id"]
                starts[attempt_id] = now
                active[si] = attempt_id
                call(controller.on_request_start, server, request)
                schedule(now + request["work_mi"] / capacities[si], 0, si, attempt_id)

    if position != count:
        raise ValueError("generated trace contains requests after the cutoff")
    if controller_kind == "certified_idle":
        if controller.reported_completion_count != reported:
            raise RuntimeError("controller report count does not match delivered reports")
        no_idle_fraction = (
            controller.no_certified_idle_count / controller.dispatch_count
            if controller.dispatch_count else None
        )
    else:
        no_idle_fraction = None

    completed_ids = [i for i, completion in enumerate(completions) if completion is not None]
    responses = [
        completions[i] - trace[i]["arrival_time"] for i in completed_ids
    ]
    waits = [starts[i] - trace[i]["arrival_time"] for i in completed_ids]
    completed_count = len(completed_ids)
    counts = {
        "total": count,
        "completed": completed_count,
        "failed": 0,
        "rejected": 0,
        "dropped": 0,
        "incomplete": count - completed_count,
    }
    if counts["total"] != sum(
        counts[key] for key in
        ("completed", "failed", "rejected", "dropped", "incomplete")
    ):
        raise RuntimeError("request accounting invariant violated")

    metrics = {
        "average_response_time": (
            math.fsum(responses) / completed_count if completed_count else None
        ),
        "p95_response_time": percentile(responses, 0.95),
        "p99_response_time": percentile(responses, 0.99),
        "average_waiting_time": (
            math.fsum(waits) / completed_count if completed_count else None
        ),
        "throughput": completed_count / cutoff if cutoff > 0 else None,
        "completion_rate": completed_count / count if count else None,
        "algorithm_execution_time": algorithm_ns / 1_000_000_000,
    }
    return {
        "metrics": metrics,
        "request_counts": counts,
        "reported_completions": reported,
        "no_certified_idle_fraction": no_idle_fraction,
        "placements": placements,
    }


def main():
    servers = list(range(SCENARIO["server"]["count"]))
    capacities = SCENARIO["server"]["mips"]
    trace = generate_trace()

    # These are controlled counterfactual experiments, not observed failures.
    report_cases = (
        ("timely", 0.0),
        ("delayed_5_seconds", 5.0),
        ("permanently_lost", None),
    )
    results = {}
    for case, delay in report_cases:
        pair = {}
        for kind in ("certified_idle", "predicted_fifo"):
            pair[kind] = replay(trace, servers, capacities, kind, delay)
        differences = sum(
            a != b for a, b in zip(
                pair["certified_idle"]["placements"],
                pair["predicted_fifo"]["placements"],
            )
        )
        for result in pair.values():
            del result["placements"]
        results[case] = {
            "placement_differences": differences,
            "placement_difference_fraction": differences / len(trace) if trace else None,
            "policies": pair,
        }

    # The required stdout schema has no comparison fields. The paired
    # experimental results are provided separately on stderr.
    comparison = {
        "scenario": SCENARIO["name"],
        "policy": (
            "Each dispatch charges its chosen server. Prefer available servers "
            "with zero charges; otherwise use all available servers. Add weights "
            "to eligible credits, choose the maximum with server-order ties, and "
            "subtract the eligible weight sum. Start records observation only. "
            "A matching completion report clears one charge once; missing reports "
            "never expire. Availability changes do not clear charges."
        ),
        "mapping": (
            "Each attempt has a unique ID; a connection-level report must identify "
            "the individual attempt it acknowledges. A close alone acknowledges none."
        ),
        "report_experiment": (
            "Timely, five-second delayed, and permanently lost reports are "
            "hypothetical controlled cases. Both policies use the same per-attempt "
            "report rule; report time is actual completion plus delay, so absolute "
            "report timestamps can differ when placements change."
        ),
        "baseline": (
            "The supplied predicted-FIFO assignment uses exact request MI and "
            "predicted tails, with rotating ties. It ignores completion reports."
        ),
        "cases": results,
    }
    sys.stderr.write(json.dumps(comparison, allow_nan=False) + "\n")

    primary = results["timely"]["policies"]["certified_idle"]
    output = {
        "scenario": SCENARIO["name"],
        "metrics": primary["metrics"],
        "request_counts": primary["request_counts"],
        "assumptions": [
            "The supplied seed-42 generator restarts exponential arrivals at each rate interval and retains its random draw order.",
            "One non-preemptive worker per server; service time is work divided by server MIPS; queues are unlimited.",
            "Both controllers use the previous benchmark's per-server three-short-to-one-long weighted scheduler.",
            "Exact MI is available at dispatch and enqueue for both controllers; it determines predicted tails and size classes.",
            "Equal dispatch weights and server-order credit ties are used; all servers remain available.",
            "Completions and reports precede arrivals at equal times; idle servers then start in server-list order.",
            "The system starts empty and stops at 100 seconds; completions and reports at cutoff count, but no service starts there.",
            "Response and waiting metrics use completed requests; percentiles use linear interpolation and throughput uses 100 seconds.",
            "Execution time sums controller selection, start, and delivered-report calls; initialization and common scheduling are excluded.",
            "Primary reports are timely; separate five-second-delay and loss experiments are hypothetical, not observed failures.",
        ],
    }
    print(json.dumps(output, allow_nan=False))


if __name__ == "__main__":
    main()