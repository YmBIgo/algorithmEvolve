import heapq
import json
import math
import random
import sys
import time
from collections import deque


class LoadBalancer:
    """Dispatch by load increase above each server's recent minimum.

    Each dispatch is one connection or request assignment and increments U.
    The first completion report for that assignment decrements U. Reports
    must identify the same assignment used at dispatch; duplicates have no
    effect. Missing reports leave their increments in U.

    Additional constructor inputs:
        weights: Positive finite server weights, in servers order. Defaults
            to equal weights.
        horizon: History window H in seconds; defaults to 5 seconds.
        clock: Callable returning nonnegative, nondecreasing time in seconds.
            Defaults to time.monotonic. A benchmark may supply a clock.
        request_key: Optional callable mapping a request to a stable,
            hashable, unique assignment identifier. Without it, the same
            request object must be passed to dispatch and completion.
            Keys must not be reused during this controller's lifetime.

    The environment must map each completion report to exactly one dispatched
    connection or request. A request object representing multiple connections
    therefore needs a distinct assignment identifier for each connection.
    """

    def __init__(
        self, servers, weights=None, horizon=5.0, clock=None, request_key=None
    ):
        self.servers = list(servers)
        if weights is None:
            self.weights = [1.0] * len(self.servers)
        else:
            self.weights = [float(weight) for weight in weights]
            if len(self.weights) != len(self.servers):
                raise ValueError("weights must have one entry per server")
        if any(not math.isfinite(w) or w <= 0 for w in self.weights):
            raise ValueError("weights must be positive and finite")

        self.horizon = float(horizon)
        if not math.isfinite(self.horizon) or self.horizon <= 0:
            raise ValueError("horizon must be positive and finite")

        self._clock = time.monotonic if clock is None else clock
        self._request_key = request_key
        self._last_time = self._read_initial_time()
        self._loads = [0] * len(self.servers)
        self._history = [deque([(0.0, 0)]) for _ in self.servers]
        self._assignments = {}
        self._tie_cursor = 0

    def _read_initial_time(self):
        now = float(self._clock())
        if not math.isfinite(now) or now < 0:
            raise ValueError("clock must return a nonnegative finite time")
        return now

    def _now(self):
        now = float(self._clock())
        if not math.isfinite(now) or now < self._last_time:
            raise ValueError("clock must return nondecreasing finite times")
        self._last_time = now
        return now

    def _key(self, request):
        key = id(request) if self._request_key is None else self._request_key(request)
        hash(key)
        return key

    def _prune(self, index, now):
        history = self._history[index]
        left = max(0.0, now - self.horizon)
        while len(history) > 1 and history[1][0] <= left:
            history.popleft()

    def _baseline(self, index, now):
        self._prune(index, now)
        return min(value for _, value in self._history[index])

    def _record(self, index, now, load):
        self._prune(index, now)
        history = self._history[index]
        if history[-1][0] == now:
            history[-1] = (now, load)
        else:
            history.append((now, load))
        self._loads[index] = load

    def select_server(self, request):
        if not self.servers:
            raise ValueError("cannot select from an empty server list")

        key = self._key(request)
        if key in self._assignments:
            raise ValueError("assignment identifier has already been dispatched")

        now = self._now()
        count = len(self.servers)
        best_index = None
        best_score = None

        for offset in range(count):
            index = (self._tie_cursor + offset) % count
            baseline = self._baseline(index, now)
            score = (self._loads[index] - baseline) / self.weights[index]
            if best_score is None or score < best_score:
                best_index = index
                best_score = score

        self._record(best_index, now, self._loads[best_index] + 1)
        retained = request if self._request_key is None else None
        self._assignments[key] = [best_index, False, retained]
        self._tie_cursor = (best_index + 1) % count
        return self.servers[best_index]

    def on_request_start(self, server, request):
        return None

    def on_request_complete(self, server, request, metrics):
        key = self._key(request)
        assignment = self._assignments.get(key)
        if assignment is None:
            raise ValueError("completion does not match a dispatched assignment")

        index, completed, _ = assignment
        assigned_server = self.servers[index]
        if server is not assigned_server and server != assigned_server:
            raise ValueError("completion server does not match the assignment")
        if completed:
            return None

        now = self._now()
        self._record(index, now, self._loads[index] - 1)
        assignment[1] = True
        return None


class FIFOPredictedAssignment:
    """Existing approximation from the supplied benchmark."""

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

    def on_request_complete(self, server, request, metrics):
        # The supplied approximation does not consume completion reports.
        return None


class WeightedQueue:
    """The supplied benchmark's non-preemptive 3-short-to-1-long queue."""

    def __init__(self):
        self.short = deque()
        self.long = deque()
        self.cursor = 0

    def put(self, request):
        queue = self.short if request["work_mi"] <= 55 else self.long
        queue.append(request)

    def pop(self):
        slots = ("short", "short", "short", "long")
        for offset in range(4):
            slot = (self.cursor + offset) % 4
            queue = self.short if slots[slot] == "short" else self.long
            if queue:
                self.cursor = (slot + 1) % 4
                return queue.popleft()
        return None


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

PHASES = ("pre_burst", "burst_onset", "sustained_burst", "recovery")


def phase_of(arrival):
    if arrival < 30:
        return "pre_burst"
    if arrival < 35:
        return "burst_onset"
    if arrival < 60:
        return "sustained_burst"
    return "recovery"


def generate_trace():
    """Use the supplied generator, including its random draw order."""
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
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def result_for_ids(trace, ids, starts, completions, algorithm_ns, duration):
    completed = [i for i in ids if completions[i] is not None]
    responses = [completions[i] - trace[i]["arrival"] for i in completed]
    waits = [starts[i] - trace[i]["arrival"] for i in completed]
    total = len(ids)
    done = len(completed)
    counts = {
        "total": total,
        "completed": done,
        "failed": 0,
        "rejected": 0,
        "dropped": 0,
        "incomplete": total - done,
    }
    assert total == sum(
        counts[k] for k in ("completed", "failed", "rejected", "dropped", "incomplete")
    )
    metrics = {
        "average_response_time": math.fsum(responses) / done if done else None,
        "p95_response_time": percentile(responses, 0.95),
        "p99_response_time": percentile(responses, 0.99),
        "average_waiting_time": math.fsum(waits) / done if done else None,
        "throughput": done / duration if duration > 0 else None,
        "completion_rate": done / total if total else None,
        "algorithm_execution_time": algorithm_ns / 1_000_000_000,
    }
    return {"metrics": metrics, "request_counts": counts}


def replay(trace, policy, report_mode):
    cutoff = float(SCENARIO["duration_seconds"])
    capacities = SCENARIO["server"]["mips"]
    servers = list(range(SCENARIO["server"]["count"]))
    virtual_time = [0.0]
    if policy == "history":
        controller = LoadBalancer(
            servers,
            weights=[1.0] * len(servers),
            horizon=5.0,
            clock=lambda: virtual_time[0],
            request_key=lambda request: request["id"],
        )
    elif policy == "predicted_fifo":
        controller = FIFOPredictedAssignment(servers, capacities)
    else:
        raise ValueError("unknown controller")
    if report_mode not in ("normal", "delayed", "lost"):
        raise ValueError("unknown report mode")

    count = len(trace)
    starts = [None] * count
    completions = [None] * count
    placements = [None] * count
    queues = [WeightedQueue() for _ in servers]
    active = [None] * len(servers)
    phase_ns = {phase: 0 for phase in PHASES}
    events = [(request["arrival"], 2, request["id"], -1) for request in trace]
    heapq.heapify(events)

    def timed_call(request, method, *args):
        before = time.perf_counter_ns()
        try:
            return method(*args)
        finally:
            phase_ns[phase_of(request["arrival"])] += time.perf_counter_ns() - before

    # Event order at a timestamp: physical completions, reports, arrivals.
    # Service starts after all events at that timestamp have been processed.
    while events and events[0][0] <= cutoff:
        now = events[0][0]
        virtual_time[0] = now
        while events and events[0][0] == now:
            _, kind, job_id, si = heapq.heappop(events)
            request = trace[job_id]
            if kind == 0:
                if active[si] != job_id:
                    raise RuntimeError("physical completion does not match active request")
                completions[job_id] = now
                active[si] = None
                affected = job_id % 4 == 0
                if not (report_mode == "lost" and affected):
                    delay = 5.0 if report_mode == "delayed" and affected else 0.0
                    heapq.heappush(events, (now + delay, 1, job_id, si))
            elif kind == 1:
                timed_call(
                    request,
                    controller.on_request_complete,
                    servers[si],
                    request,
                    {},
                )
            else:
                selected = timed_call(request, controller.select_server, request)
                si = servers.index(selected)
                placements[job_id] = si
                queues[si].put(request)

        if now < cutoff:
            for si in range(len(servers)):
                if active[si] is not None:
                    continue
                request = queues[si].pop()
                if request is None:
                    continue
                job_id = request["id"]
                starts[job_id] = now
                active[si] = job_id
                service_time = request["work_mi"] / capacities[si]
                heapq.heappush(events, (now + service_time, 0, job_id, si))

    if any(placement is None for placement in placements):
        raise ValueError("the workload contains an arrival outside the simulation horizon")

    # Deliver delayed reports for already completed requests even when their
    # report time falls after the cutoff. These calls do not affect the
    # cutoff metrics or the measured in-horizon controller overhead.
    if report_mode == "delayed":
        pending_reports = sorted(event for event in events if event[1] == 1)
        for report_time, _, job_id, si in pending_reports:
            virtual_time[0] = report_time
            controller.on_request_complete(servers[si], trace[job_id], {})

    all_ids = list(range(count))
    aggregate = result_for_ids(
        trace, all_ids, starts, completions, sum(phase_ns.values()), cutoff
    )
    phase_results = {}
    for phase in PHASES:
        ids = [i for i in all_ids if phase_of(trace[i]["arrival"]) == phase]
        phase_results[phase] = result_for_ids(
            trace, ids, starts, completions, phase_ns[phase], cutoff
        )
    return aggregate, phase_results, placements


def main():
    trace = generate_trace()
    comparisons = {}
    primary = None

    for mode in ("normal", "delayed", "lost"):
        history, history_phases, history_placements = replay(trace, "history", mode)
        baseline, baseline_phases, baseline_placements = replay(
            trace, "predicted_fifo", mode
        )
        differences = {
            phase: sum(
                history_placements[i] != baseline_placements[i]
                for i, request in enumerate(trace)
                if phase_of(request["arrival"]) == phase
            )
            for phase in PHASES
        }
        comparisons[mode] = {
            "history": history,
            "predicted_fifo": baseline,
            "history_by_arrival_phase": history_phases,
            "predicted_fifo_by_arrival_phase": baseline_phases,
            "different_placements": sum(differences.values()),
            "different_placements_by_arrival_phase": differences,
        }
        if mode == "normal":
            primary = history

    # Supplementary paired experiments are separate from the required
    # single-object stdout schema.
    supplementary = {
        "description": (
            "Synthetic matched report experiments; telemetry failures are not "
            "claimed to have been observed. Placement differences compare "
            "the two controllers for the same request IDs."
        ),
        "report_modes": {
            "normal": "All physical completions are reported immediately.",
            "delayed": (
                "Reports for IDs divisible by four are delayed five seconds; "
                "other reports are immediate. Reports for jobs completed by "
                "the cutoff are eventually delivered."
            ),
            "lost": (
                "Reports for IDs divisible by four are never delivered; "
                "other reports are immediate."
            ),
        },
        "phases": {
            "pre_burst": "[0,30)",
            "burst_onset": "[30,35)",
            "sustained_burst": "[35,60)",
            "recovery": "[60,100)",
        },
        "phase_metric_note": (
            "Requests are grouped by arrival phase; throughput uses the full "
            "100-second observation window. Controller time is attributed to "
            "the arrival phase of the affected request."
        ),
        "comparisons": comparisons,
    }
    sys.stderr.write(json.dumps(supplementary, allow_nan=False) + "\n")

    output = {
        "scenario": SCENARIO["name"],
        "metrics": primary["metrics"],
        "request_counts": primary["request_counts"],
        "assumptions": [
            "The supplied seed-42 generator restarts exponential arrivals per interval and retains its random draw order.",
            "One unlimited queue and one non-preemptive worker per server; service time is work divided by server MIPS.",
            "The supplied 3-short-to-1-long rotation is used for all controllers; exact MI is available for classification and prediction.",
            "Each request represents one connection assignment, uniquely identified by its request ID.",
            "The history controller uses equal weights and a five-second window; the existing approximation predicts FIFO tails.",
            "Physical completions precede reports and arrivals at equal times; idle workers then start in server order.",
            "The system starts empty and stops at 100 seconds; completions at the cutoff count, but no service starts there.",
            "Latency and waiting use completed requests; percentiles interpolate linearly and throughput uses 100 seconds.",
            "Controller time covers dispatch and delivered-report calls through the cutoff, excluding common scheduling and simulation.",
            "Synthetic delayed and lost report comparisons are written separately to stderr; failures are not assumed observed.",
        ],
    }
    print(json.dumps(output, allow_nan=False))


if __name__ == "__main__":
    main()