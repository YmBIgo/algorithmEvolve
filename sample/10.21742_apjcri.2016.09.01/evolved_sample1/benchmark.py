"""Benchmark a bounded short-first refinement of guarded first-turn RR.

Design:
* First-turn jobs are FIFO within two queues: demand <= quantum and demand >
  quantum. Repeat-turn jobs form one FIFO queue.
* When both first-turn classes are waiting, at most two short jobs may
  overtake the oldest long job; the next first-turn dispatch is long.
* When first and repeat queues are both nonempty, first and repeat dispatches
  alternate, as in the supplied guarded scheduler. An uncontested dispatch
  resets that guard. Each slice uses the common fixed quantum.
* These are dispatch-count bounds, not wall-clock latency guarantees. Short
  jobs can improve mean latency, but overtaking can increase long-job latency;
  a repeat job's wait also depends on its FIFO position and running slices.

The primary comparison uses the supplied unguarded and guarded policies and
the refinement, all with the same fixed quantum. The supplied batch policy is
also run with both its original batch-mean quantum and the fixed quantum:
that pair isolates quantum policy while retaining batch ordering. The supplied
single-server finish-sensitive scheduler is additionally run as three
independent, round-robin-sharded instances, because it cannot directly accept
three servers. Sharding is an adapter, not a shared-queue equivalent.

The CSV reports completed-only latency, incomplete counts, and paired
completed-job response differences overall and by original demand. A paired
difference uses only jobs completed under both policies and must be interpreted
alongside the completion counts. Standard output is the required JSON object.
"""

import csv
import heapq
import json
import math
import random
import time
from collections import deque
from math import isfinite

DURATION = 100.0
QUANTUM = 0.055
SCHEDULE = ((0.0, 30.0, 3.0), (30.0, 60.0, 100.0),
            (60.0, 100.0, 3.0))


class LoadBalancer:
    """Original single-server finish-sensitive first-turn concession scheduler."""

    def __init__(self, servers, quantum):
        self.servers = list(servers)
        if len(self.servers) != 1:
            raise ValueError("This scheduler requires exactly one server")
        self.quantum = self._positive_number(quantum, "quantum")
        self._first = deque()
        self._repeat = deque()
        self._jobs = {}
        self._state = "OPEN"
        self._running = None
        self.concessions = []

    @staticmethod
    def _positive_number(value, name):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{name} must be a positive finite number") from None
        if not isfinite(number) or number <= 0:
            raise ValueError(f"{name} must be a positive finite number")
        return number

    def admit(self, request, demand):
        key = id(request)
        if key in self._jobs:
            raise ValueError("Request is already admitted")
        entry = {
            "request": request,
            "remaining": self._positive_number(demand, "demand"),
        }
        self._jobs[key] = entry
        self._first.append(entry)

    def _decision(self):
        if self._first and self._repeat:
            if self._state == "F_OWED":
                return self._first[0], "F", "R_OWED", False
            if self._state == "R_OWED":
                return self._repeat[0], "R", "OPEN", False

            first = self._first[0]
            repeat = self._repeat[0]
            if (repeat["remaining"] <= self.quantum
                    and repeat["remaining"] < first["remaining"]):
                return repeat, "R", "F_OWED", True
            return first, "F", "R_OWED", False

        if self._first:
            return self._first[0], "F", "OPEN", False
        if self._repeat:
            return self._repeat[0], "R", "OPEN", False
        return None

    def select_server(self, request):
        if request is not None:
            raise ValueError("Admit jobs separately and select with None")
        if self._running is not None:
            return None
        decision = self._decision()
        if decision is None:
            return None
        return self.servers[0], decision[0]["request"], self.quantum

    def on_request_start(self, server, request):
        if server is not self.servers[0]:
            raise ValueError("Unknown server")
        if self._running is not None:
            raise ValueError("Server is already busy")

        decision = self._decision()
        if decision is None or decision[0]["request"] is not request:
            raise ValueError("Selection is stale or request is not ready")

        entry, lane, next_state, conceded = decision
        queue = self._first if lane == "F" else self._repeat
        queue.popleft()
        self._state = next_state

        concession = None
        if conceded:
            concession = {"request": request, "service": None}
            self.concessions.append(concession)
        self._running = (entry, concession)

    def on_request_complete(self, server, request, metrics):
        if server is not self.servers[0]:
            raise ValueError("Unknown server")
        if self._running is None or self._running[0]["request"] is not request:
            raise ValueError("Request is not running on this server")

        entry, concession = self._running
        try:
            service = self._positive_number(metrics["service"], "service")
        except (KeyError, TypeError):
            raise ValueError('metrics must contain "service"') from None

        expected = min(self.quantum, entry["remaining"])
        if service != expected:
            raise ValueError(
                "Service must equal the quantum or the remaining demand, "
                "whichever is smaller"
            )

        if concession is not None:
            concession["service"] = service
        self._running = None

        if service == entry["remaining"]:
            del self._jobs[id(request)]
        else:
            entry["remaining"] -= service
            self._repeat.append(entry)


class FirstTurnScheduler:
    """Supplied shared-queue RR policies and their bounded-short refinement."""

    def __init__(self, servers, mode):
        if mode not in ("unguarded", "guarded", "refined"):
            raise ValueError("unknown first-turn policy")
        self.servers = servers
        self.mode = mode
        self.first = deque()
        self.short = deque()
        self.long = deque()
        self.repeat = deque()
        self.active = {}
        self.next_server = 0
        self.first_turn_used = False
        self.short_overtakes = 0

    def admit(self, job):
        if self.mode == "refined":
            (self.short if job["burst_time"] <= QUANTUM else self.long).append(job)
        else:
            self.first.append(job)

    def _has_first(self):
        if self.mode == "refined":
            return bool(self.short or self.long)
        return bool(self.first)

    def _pop_first(self):
        if self.mode != "refined":
            return self.first.popleft()
        if self.long and (not self.short or self.short_overtakes >= 2):
            self.short_overtakes = 0
            return self.long.popleft()
        if self.short:
            if self.long:
                self.short_overtakes += 1
            else:
                self.short_overtakes = 0
            return self.short.popleft()
        self.short_overtakes = 0
        return self.long.popleft()

    def select(self):
        has_first = self._has_first()
        if not has_first and not self.repeat:
            return None
        server = None
        n = len(self.servers)
        for offset in range(n):
            index = (self.next_server + offset) % n
            candidate = self.servers[index]
            if candidate not in self.active:
                server = candidate
                self.next_server = (index + 1) % n
                break
        if server is None:
            return None

        both = has_first and bool(self.repeat)
        if both:
            choose_first = self.mode == "unguarded" or not self.first_turn_used
        else:
            choose_first = has_first
        job = self._pop_first() if choose_first else self.repeat.popleft()
        self.first_turn_used = bool(both and choose_first)
        self.active[server] = job
        return server, job, QUANTUM

    def start(self, server, job):
        if self.active.get(server) is not job:
            raise ValueError("invalid start")

    def end(self, server, job, service, finished):
        if self.active.get(server) is not job:
            raise ValueError("invalid turn end")
        del self.active[server]
        if not finished:
            self.repeat.append(job)


class ShardedOriginal:
    """Adapt the original one-server scheduler without changing its decisions."""

    def __init__(self, servers):
        self.servers = servers
        self.schedulers = [LoadBalancer([s], QUANTUM) for s in servers]
        self.owner = {}
        self.active = {}
        self.next_admission = 0
        self.next_selection = 0

    def admit(self, job):
        index = self.next_admission
        self.next_admission = (index + 1) % len(self.servers)
        self.owner[id(job)] = index
        self.schedulers[index].admit(job, job["burst_time"])

    def select(self):
        n = len(self.servers)
        for offset in range(n):
            index = (self.next_selection + offset) % n
            server = self.servers[index]
            if server in self.active:
                continue
            result = self.schedulers[index].select_server(None)
            if result is not None:
                self.next_selection = (index + 1) % n
                self.active[server] = result[1]
                return result
        return None

    def start(self, server, job):
        self.schedulers[self.owner[id(job)]].on_request_start(server, job)

    def end(self, server, job, service, finished):
        index = self.owner[id(job)]
        self.schedulers[index].on_request_complete(
            server, job, {"service": service}
        )
        del self.active[server]
        if finished:
            del self.owner[id(job)]


class BatchControl:
    """Supplied batch ordering, with original or fixed quantum policy."""

    def __init__(self, servers, fixed):
        self.servers = servers
        self.fixed = fixed
        self.ready = []
        self.round = deque()
        self.running = {}
        self.sequence = 0

    def admit(self, job):
        self.ready.append((job["burst_time"], self.sequence, job))
        self.sequence += 1

    def select(self):
        server = next((s for s in self.servers if s not in self.running), None)
        if server is None:
            return None
        if not self.round:
            if self.running or not self.ready:
                return None
            ordered = sorted(self.ready, key=lambda item: (item[0], item[1]))
            self.ready = []
            q = (QUANTUM if self.fixed else
                 math.fsum(item[0] for item in ordered) / len(ordered))
            self.round = deque((item, q) for item in ordered)
        item, q = self.round.popleft()
        self.running[server] = (item, q)
        return server, item[2], q

    def start(self, server, job):
        if server not in self.running or self.running[server][0][2] is not job:
            raise ValueError("invalid batch start")

    def end(self, server, job, service, finished):
        item, q = self.running.pop(server)
        if item[2] is not job:
            raise ValueError("invalid batch completion")
        if not finished:
            self.round.append((item, q))


def verify_rules():
    servers = [object()]
    s = FirstTurnScheduler(servers, "refined")
    long_job = {"burst_time": 0.08}
    shorts = [{"burst_time": 0.02} for _ in range(3)]
    s.admit(long_job)
    for job in shorts:
        s.admit(job)
    for expected in (shorts[0], shorts[1], long_job, shorts[2]):
        server, job, _ = s.select()
        assert job is expected
        s.start(server, job)
        s.end(server, job, min(QUANTUM, job["burst_time"]), True)

    s = FirstTurnScheduler(servers, "refined")
    repeat = {"burst_time": 0.08}
    first_a = {"burst_time": 0.02}
    first_b = {"burst_time": 0.03}
    s.admit(repeat)
    server, job, _ = s.select()
    s.start(server, job)
    s.end(server, job, QUANTUM, False)
    s.admit(first_a)
    s.admit(first_b)
    for expected in (first_a, repeat, first_b):
        server, job, _ = s.select()
        assert job is expected
        s.start(server, job)
        s.end(server, job, 0.01, True)


def make_trace():
    rng = random.Random(42)
    trace = []
    for start, end, rate in SCHEDULE:
        arrival = start
        while True:
            arrival += rng.expovariate(rate)
            if arrival >= end:
                break
            workload = rng.uniform(10.0, 100.0)
            priority = rng.randint(1, 10)
            trace.append((arrival, workload / 1000.0, priority))
    return trace


def mean(values):
    return math.fsum(values) / len(values) if values else None


def percentile(values, probability):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + fraction * (ordered[upper] - ordered[lower])


def size_group(burst):
    return "small" if burst < 0.04 else "medium" if burst < 0.07 else "large"


def simulate(trace, kind):
    servers = [object() for _ in range(3)]
    if kind in ("unguarded", "guarded", "refined"):
        scheduler = FirstTurnScheduler(servers, kind)
    elif kind == "finish_sensitive_sharded":
        scheduler = ShardedOriginal(servers)
    elif kind in ("batch_mean", "batch_fixed"):
        scheduler = BatchControl(servers, fixed=(kind == "batch_fixed"))
    else:
        raise ValueError("unknown scheduler")

    jobs = []
    events = []
    sequence = 0
    for arrival, burst, priority in trace:
        job = {
            "arrival": arrival,
            "burst_time": burst,
            "priority": priority,
            "remaining": burst,
            "service": 0.0,
            "active_start": None,
            "completion": None,
        }
        jobs.append(job)
        heapq.heappush(events, (arrival, sequence, "arrival", job))
        sequence += 1

    algorithm_ns = 0

    def timed(method, *args):
        nonlocal algorithm_ns
        started = time.perf_counter_ns()
        try:
            return method(*args)
        finally:
            algorithm_ns += time.perf_counter_ns() - started

    while events and events[0][0] <= DURATION:
        now = events[0][0]
        while events and events[0][0] == now:
            _, _, event_kind, payload = heapq.heappop(events)
            if event_kind == "arrival":
                timed(scheduler.admit, payload)
            else:
                server, job, service, finished = payload
                timed(scheduler.end, server, job, service, finished)
                job["remaining"] = max(0.0, job["remaining"] - service)
                job["service"] += service
                job["active_start"] = None
                if finished:
                    job["completion"] = now

        while True:
            dispatch = timed(scheduler.select)
            if dispatch is None:
                break
            server, job, quantum = dispatch
            timed(scheduler.start, server, job)
            job["active_start"] = now
            service = min(quantum, job["remaining"])
            # The original scheduler requires exact quantum-or-remainder service.
            finished = service == job["remaining"]
            heapq.heappush(
                events,
                (now + service, sequence, "slice_end",
                 (server, job, service, finished)),
            )
            sequence += 1

    for job in jobs:
        if job["active_start"] is not None:
            job["service"] += DURATION - job["active_start"]
        end = job["completion"] if job["completion"] is not None else DURATION
        job["observed_response"] = end - job["arrival"]
        job["observed_wait"] = max(0.0, job["observed_response"] - job["service"])
        job["size_group"] = size_group(job["burst_time"])
    return jobs, algorithm_ns / 1_000_000_000


def schema_result(jobs, scheduler_time):
    completed = [j for j in jobs if j["completion"] is not None]
    responses = [j["observed_response"] for j in completed]
    waits = [j["observed_wait"] for j in completed]
    total = len(jobs)
    count = len(completed)
    counts = {
        "total": total,
        "completed": count,
        "failed": 0,
        "rejected": 0,
        "dropped": 0,
        "incomplete": total - count,
    }
    assert total == sum(counts[k] for k in (
        "completed", "failed", "rejected", "dropped", "incomplete"
    ))
    return {
        "scenario": "bursty_traffic",
        "metrics": {
            "average_response_time": mean(responses),
            "p95_response_time": percentile(responses, 0.95),
            "p99_response_time": percentile(responses, 0.99),
            "average_waiting_time": mean(waits),
            "throughput": count / DURATION,
            "completion_rate": count / total if total else None,
            "algorithm_execution_time": scheduler_time,
        },
        "request_counts": counts,
        "assumptions": [
            "Three unit-capacity servers; service demand is known at admission.",
            "The refined policy allows two short-first overtakes per waiting long-first dispatch.",
            "Shared-queue RR policies use a fixed 0.055-second quantum.",
            "The original single-server policy is run as three round-robin-sharded instances.",
            "Batch ordering is tested with both its original batch-mean quantum and the fixed quantum.",
            "Equal-time arrivals precede slice endings; all events at a time precede dispatch.",
            "Size groups use 0.04 and 0.07 seconds as boundaries; boundary values enter the higher group.",
            "Latency and waiting metrics use completed jobs; percentiles use linear interpolation.",
            "The observation horizon is 100 seconds; unfinished jobs remain incomplete.",
            "Scheduler wall time covers admission, selection, start and turn-end calls, including unsuccessful selections.",
        ],
    }


def comparison_rows(results):
    rows = []
    groups = ("all", "small", "medium", "large")
    refined_jobs = results["refined"][0]
    for kind, (jobs, scheduler_time) in results.items():
        for group in groups:
            indices = [
                i for i, job in enumerate(jobs)
                if group == "all" or job["size_group"] == group
            ]
            members = [jobs[i] for i in indices]
            done = [j for j in members if j["completion"] is not None]
            responses = [j["observed_response"] for j in done]
            paired = [
                refined_jobs[i]["observed_response"] - jobs[i]["observed_response"]
                for i in indices
                if refined_jobs[i]["completion"] is not None
                and jobs[i]["completion"] is not None
            ]
            rows.append({
                "scheduler": kind,
                "size_group": group,
                "total": len(members),
                "completed": len(done),
                "incomplete": len(members) - len(done),
                "completion_rate": len(done) / len(members) if members else None,
                "throughput_per_second": len(done) / DURATION,
                "mean_response_seconds": mean(responses),
                "p95_response_seconds": percentile(responses, 0.95),
                "p99_response_seconds": percentile(responses, 0.99),
                "mean_wait_seconds": mean([j["observed_wait"] for j in done]),
                "observed_mean_response_lower_bound_seconds": mean(
                    [j["observed_response"] for j in members]
                ),
                "observed_p95_response_lower_bound_seconds": percentile(
                    [j["observed_response"] for j in members], 0.95
                ),
                "observed_p99_response_lower_bound_seconds": percentile(
                    [j["observed_response"] for j in members], 0.99
                ),
                "paired_completed_with_refined": len(paired),
                "paired_mean_refined_minus_scheduler_seconds": mean(paired),
                "scheduler_wall_seconds": scheduler_time if group == "all" else None,
            })

    # Direct quantum-policy comparison on the same batch scheduler and trace.
    batch_mean = results["batch_mean"][0]
    batch_fixed = results["batch_fixed"][0]
    for group in groups:
        indices = [
            i for i, job in enumerate(batch_mean)
            if group == "all" or job["size_group"] == group
        ]
        paired = [
            batch_mean[i]["observed_response"] - batch_fixed[i]["observed_response"]
            for i in indices
            if batch_mean[i]["completion"] is not None
            and batch_fixed[i]["completion"] is not None
        ]
        rows.append({
            "scheduler": "paired_batch_mean_minus_batch_fixed",
            "size_group": group,
            "total": len(indices),
            "completed": sum(batch_mean[i]["completion"] is not None for i in indices),
            "incomplete": sum(batch_mean[i]["completion"] is None for i in indices),
            "completion_rate": None,
            "throughput_per_second": None,
            "mean_response_seconds": None,
            "p95_response_seconds": None,
            "p99_response_seconds": None,
            "mean_wait_seconds": None,
            "observed_mean_response_lower_bound_seconds": None,
            "observed_p95_response_lower_bound_seconds": None,
            "observed_p99_response_lower_bound_seconds": None,
            "paired_completed_with_refined": len(paired),
            "paired_mean_refined_minus_scheduler_seconds": mean(paired),
            "scheduler_wall_seconds": None,
        })
    return rows


def main():
    verify_rules()
    trace = make_trace()
    results = {}
    for kind in (
        "unguarded", "guarded", "refined", "finish_sensitive_sharded",
        "batch_mean", "batch_fixed",
    ):
        results[kind] = simulate(trace, kind)

    rows = comparison_rows(results)
    with open("comparison.csv", "w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    jobs, scheduler_time = results["refined"]
    print(json.dumps(schema_result(jobs, scheduler_time), allow_nan=False))


if __name__ == "__main__":
    main()