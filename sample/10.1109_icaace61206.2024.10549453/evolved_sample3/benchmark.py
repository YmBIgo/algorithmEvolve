import heapq
import json
import random
import sys
import time
from collections import deque
from math import isfinite


class LoadBalancer:
    """Round-robin placement with selectable non-preemptive scheduling."""

    def __init__(self, servers, mode="weighted"):
        if mode not in ("weighted", "fifo", "short_first"):
            raise ValueError("unknown scheduling mode")
        self.servers = list(servers)
        self.mode = mode
        self.index = 0
        self._states = []
        self._requests = {}

        for i, server in enumerate(self.servers):
            if any(server is other or server == other
                   for other in self.servers[:i]):
                raise ValueError("servers must be distinct")
            self._states.append({
                "short": deque(),
                "long": deque(),
                "cursor": 0,
                "current": None,
                "running": False,
                "clock": None,
                "jobs": [],
                "starts": 0,
            })

    def _state(self, server):
        for candidate, state in zip(self.servers, self._states):
            if candidate is server:
                return state
        for candidate, state in zip(self.servers, self._states):
            if candidate == server:
                return state
        raise ValueError("unknown server")

    @staticmethod
    def _time(value, name):
        try:
            valid = isfinite(value)
        except (TypeError, ValueError):
            valid = False
        if not valid:
            raise ValueError(name + " must be a finite number")
        return value

    @staticmethod
    def _advance_clock(state, time_value):
        if state["clock"] is not None and time_value < state["clock"]:
            raise ValueError("server event times must be nondecreasing")
        state["clock"] = time_value

    def select_server(self, request):
        if not self.servers:
            return None
        server = self.servers[self.index]
        self.index = (self.index + 1) % len(self.servers)
        return server

    def enqueue(self, server, request, size_mi, arrival_time, enqueue_time):
        if request is None:
            raise ValueError("None cannot identify a request")
        if id(request) in self._requests:
            raise ValueError("request object was already submitted")
        size_mi = self._time(size_mi, "size_mi")
        arrival_time = self._time(arrival_time, "arrival_time")
        enqueue_time = self._time(enqueue_time, "enqueue_time")
        if size_mi < 0 or arrival_time > enqueue_time:
            raise ValueError("invalid size or arrival time")

        state = self._state(server)
        self._advance_clock(state, enqueue_time)
        kind = "short" if size_mi <= 55 else "long"
        job = {
            "request": request,
            "kind": kind,
            "ordinal": len(state["jobs"]),
            "arrival": arrival_time,
            "enqueue": enqueue_time,
            "start": None,
            "start_order": None,
            "complete": None,
        }
        state["jobs"].append(job)
        state[kind].append(job)
        self._requests[id(request)] = job

    def next_request(self, server):
        state = self._state(server)
        if state["current"] is not None:
            raise RuntimeError("server already has a reserved or running request")

        short = state["short"]
        long = state["long"]
        if not short and not long:
            return None

        if self.mode == "fifo":
            if not long or (short and short[0]["ordinal"] < long[0]["ordinal"]):
                job = short.popleft()
            else:
                job = long.popleft()
        elif self.mode == "short_first":
            job = short.popleft() if short else long.popleft()
        else:
            slots = ("short", "short", "short", "long")
            for offset in range(4):
                position = (state["cursor"] + offset) % 4
                queue = state[slots[position]]
                if queue:
                    job = queue.popleft()
                    state["cursor"] = (position + 1) % 4
                    break

        state["current"] = job
        return job["request"]

    def on_request_start(self, server, request, start_time):
        state = self._state(server)
        job = state["current"]
        if job is None or job["request"] is not request or state["running"]:
            raise ValueError("request is not the server's reserved request")
        start_time = self._time(start_time, "start_time")
        if start_time < job["enqueue"]:
            raise ValueError("start precedes enqueue")
        self._advance_clock(state, start_time)
        job["start"] = start_time
        job["start_order"] = state["starts"]
        state["starts"] += 1
        state["running"] = True

    def on_request_complete(self, server, request, metrics):
        state = self._state(server)
        job = state["current"]
        if job is None or job["request"] is not request or not state["running"]:
            raise ValueError("request is not running on this server")
        completion = self._time(metrics["completion_time"], "completion_time")
        if completion < job["start"]:
            raise ValueError("completion precedes start")
        self._advance_clock(state, completion)
        job["complete"] = completion
        state["current"] = None
        state["running"] = False

    def report(self, cutoff_time):
        cutoff_time = self._time(cutoff_time, "cutoff_time")
        result = {}
        for kind in ("short", "long"):
            result[kind] = {
                "submitted": 0,
                "completed": 0,
                "mean_latency": None,
                "max_latency": None,
                "overtakes": 0,
                "max_overtakes_per_request": 0,
                "worst_wait": None,
                "incomplete_ages": [],
                "max_incomplete_age": None,
            }
        latencies = {"short": [], "long": []}

        for state in self._states:
            if state["clock"] is not None and cutoff_time < state["clock"]:
                raise ValueError("cutoff precedes a processed event")
            jobs = state["jobs"]
            for job in jobs:
                stats = result[job["kind"]]
                stats["submitted"] += 1
                if job["complete"] is not None:
                    stats["completed"] += 1
                    latencies[job["kind"]].append(
                        job["complete"] - job["arrival"]
                    )
                else:
                    stats["incomplete_ages"].append(
                        cutoff_time - job["arrival"]
                    )

                wait_end = (
                    job["start"] if job["start"] is not None else cutoff_time
                )
                wait = wait_end - job["enqueue"]
                if stats["worst_wait"] is None or wait > stats["worst_wait"]:
                    stats["worst_wait"] = wait

                overtakes = sum(
                    1 for later in jobs[job["ordinal"] + 1:]
                    if later["start_order"] is not None
                    and (job["start_order"] is None
                         or later["start_order"] < job["start_order"])
                )
                stats["overtakes"] += overtakes
                stats["max_overtakes_per_request"] = max(
                    stats["max_overtakes_per_request"], overtakes
                )

        for kind, stats in result.items():
            values = latencies[kind]
            if values:
                stats["mean_latency"] = sum(values) / len(values)
                stats["max_latency"] = max(values)
            if stats["incomplete_ages"]:
                stats["max_incomplete_age"] = max(stats["incomplete_ages"])
        return result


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
    duration = SCENARIO["duration_seconds"]
    config = SCENARIO["request"]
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
            work = rng.uniform(
                config["workload_min"], config["workload_max"]
            )
            priority = rng.randint(
                config["priority_min"], config["priority_max"]
            )
            trace.append({
                "id": len(trace),
                "arrival": now,
                "workload": work,
                "priority": priority,
                "arrival_time": now,
                "work_mi": work,
            })
    return trace


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (
        ordered[upper] - ordered[lower]
    ) * (position - lower)


def simulate(trace, mode):
    duration = float(SCENARIO["duration_seconds"])
    capacities = SCENARIO["server"]["mips"]
    servers = list(range(SCENARIO["server"]["count"]))
    if len(capacities) != len(servers) or any(c <= 0 for c in capacities):
        raise ValueError("server capacities must match servers and be positive")

    balancer = LoadBalancer(servers, mode)
    busy = [False] * len(servers)
    events = [
        (request["arrival"], 1, request["id"], request)
        for request in trace
    ]
    heapq.heapify(events)
    sequence = len(trace)
    algorithm_ns = 0
    assignments = [None] * len(trace)
    completion_times = [None] * len(trace)
    responses = []
    waits = []
    rejected = 0

    def call(method, *args):
        nonlocal algorithm_ns
        started = time.perf_counter_ns()
        try:
            return method(*args)
        finally:
            algorithm_ns += time.perf_counter_ns() - started

    def start_next(server, now):
        nonlocal sequence
        request = call(balancer.next_request, server)
        if request is None:
            busy[server] = False
            return
        call(balancer.on_request_start, server, request, now)
        busy[server] = True
        completion = now + request["workload"] / capacities[server]
        heapq.heappush(
            events, (completion, 0, sequence, (server, request, now))
        )
        sequence += 1

    while events:
        now, event_type, _, payload = heapq.heappop(events)
        if now > duration:
            break
        if event_type == 1:
            request = payload
            server = call(balancer.select_server, request)
            if server is None:
                rejected += 1
                continue
            assignments[request["id"]] = server
            call(
                balancer.enqueue, server, request, request["workload"],
                request["arrival"], now
            )
            if not busy[server]:
                start_next(server, now)
        else:
            server, request, start_time = payload
            call(
                balancer.on_request_complete, server, request,
                {"completion_time": now}
            )
            completion_times[request["id"]] = now
            responses.append(now - request["arrival"])
            waits.append(start_time - request["arrival"])
            busy[server] = False
            start_next(server, now)

    total = len(trace)
    completed = len(responses)
    counts = {
        "total": total,
        "completed": completed,
        "failed": 0,
        "rejected": rejected,
        "dropped": 0,
        "incomplete": total - completed - rejected,
    }
    assert total == sum(
        counts[key] for key in
        ("completed", "failed", "rejected", "dropped", "incomplete")
    )
    metrics = {
        "average_response_time": (
            sum(responses) / completed if completed else None
        ),
        "p95_response_time": percentile(responses, 0.95),
        "p99_response_time": percentile(responses, 0.99),
        "average_waiting_time": sum(waits) / completed if completed else None,
        "throughput": completed / duration if duration > 0 else None,
        "completion_rate": completed / total if total else None,
        "algorithm_execution_time": algorithm_ns / 1_000_000_000,
    }
    class_report = balancer.report(duration)
    assert sum(class_report[k]["completed"] for k in class_report) == completed
    assert sum(class_report[k]["submitted"] for k in class_report) == (
        total - rejected
    )
    assert sum(
        len(class_report[k]["incomplete_ages"]) for k in class_report
    ) == counts["incomplete"]
    return {
        "metrics": metrics,
        "request_counts": counts,
        "class_report": class_report,
        "assignments": assignments,
        "completion_times": completion_times,
    }


def paired_differences(trace, proposed, baseline):
    result = {}
    for kind in ("short", "long"):
        differences = []
        both_incomplete = 0
        proposed_only_completed = 0
        baseline_only_completed = 0
        for request in trace:
            request_kind = "short" if request["workload"] <= 55 else "long"
            if request_kind != kind:
                continue
            i = request["id"]
            p = proposed["completion_times"][i]
            b = baseline["completion_times"][i]
            if p is not None and b is not None:
                differences.append(p - b)
            elif p is None and b is None:
                both_incomplete += 1
            elif p is not None:
                proposed_only_completed += 1
            else:
                baseline_only_completed += 1
        result[kind] = {
            "both_completed": len(differences),
            "mean_paired_latency_difference_seconds": (
                sum(differences) / len(differences) if differences else None
            ),
            "proposed_only_completed": proposed_only_completed,
            "baseline_only_completed": baseline_only_completed,
            "both_incomplete": both_incomplete,
        }
    return result


def main():
    trace = generate_trace()
    weighted = simulate(trace, "weighted")
    fifo = simulate(trace, "fifo")
    short_first = simulate(trace, "short_first")

    if not (
        weighted["assignments"] == fifo["assignments"]
        == short_first["assignments"]
    ):
        raise RuntimeError("paired replays did not preserve server assignments")

    # Detailed paired results are separate from the mandatory stdout schema.
    comparison = {
        "scenario": SCENARIO["name"],
        "cutoff_seconds": SCENARIO["duration_seconds"],
        "policy": {
            "weighted": "Cyclic short, short, short, long slots; skip empty classes.",
            "fifo": "FIFO by server enqueue order.",
            "short_first": "Unrestricted short-class priority; FIFO within class.",
            "fairness": (
                "While a long request waits, at most three short requests start "
                "before the next long start. Same-class order is FIFO."
            ),
            "overtake_bound": (
                "A long request with a older queued long requests has at most "
                "3*(a+1) later short starts before its start; the analogous "
                "bound for a short request is a+1 later long starts."
            ),
            "size_information": (
                "Class requires size at enqueue; exact hidden size is an oracle."
            ),
            "applicability": (
                "These policies change server scheduling and cannot be used "
                "when server FIFO is fixed."
            ),
            "measurement": (
                "Latency uses completed requests. Worst wait includes elapsed "
                "queue wait for unstarted requests. Incomplete ages include "
                "queued and running requests at cutoff."
            ),
            "paired_difference": (
                "Weighted minus comparator latency for the same requests "
                "completed in both replays; completion mismatches are counted."
            ),
        },
        "weighted": {
            "metrics": weighted["metrics"],
            "request_counts": weighted["request_counts"],
            "by_workload_class": weighted["class_report"],
        },
        "fifo": {
            "metrics": fifo["metrics"],
            "request_counts": fifo["request_counts"],
            "by_workload_class": fifo["class_report"],
        },
        "short_first": {
            "metrics": short_first["metrics"],
            "request_counts": short_first["request_counts"],
            "by_workload_class": short_first["class_report"],
        },
        "weighted_minus_fifo_paired": paired_differences(
            trace, weighted, fifo
        ),
        "weighted_minus_short_first_paired": paired_differences(
            trace, weighted, short_first
        ),
    }
    sys.stderr.write(json.dumps(comparison, allow_nan=False) + "\n")

    result = {
        "scenario": SCENARIO["name"],
        "metrics": weighted["metrics"],
        "request_counts": weighted["request_counts"],
        "assumptions": [
            "Seed 42; exponential interarrival draws restart at each rate interval, as in the supplied benchmark.",
            "Work is continuous uniform MI; priorities are uniform integers and do not affect scheduling.",
            "One non-preemptive worker per server; queues are unlimited and service time is work divided by MIPS.",
            "All servers remain healthy; round-robin assignments are identical across the three replayed policies.",
            "The simulation ends at 100 seconds without draining; completions precede arrivals at equal times.",
            "Classes use work <= 55 MI for short and > 55 MI for long; class must be known at enqueue.",
            "Exact work is assumed known for classification; if hidden at enqueue, this is an oracle result.",
            "While a long waits, at most three shorts start before the next long start; each class remains FIFO.",
            "Scheduling changes are inapplicable if server FIFO is fixed. Detailed paired results are on stderr.",
            "Latency and waiting use completions; percentiles interpolate. Timed calls exclude initialization and reporting.",
        ],
    }
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()