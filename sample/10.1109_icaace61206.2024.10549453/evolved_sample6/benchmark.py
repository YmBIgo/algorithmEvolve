import heapq
import json
import math
import random
import sys
import time
from collections import deque
from math import ceil, isfinite


class LoadBalancer:
    """Per-server FIFO, 3:1 rotation, or short-wave switching scheduler.

    Servers must be unique and hashable. Requests are tracked by object identity;
    the same object cannot represent two unfinished requests.

    Queueing and service are controlled explicitly:
      * enqueue(server, request, request_class, timestamp) records an arrival.
      * start_next(server, timestamp) makes one idle-worker decision and starts
        the returned request, or returns None if the server's queues are empty.
      * on_request_complete receives metrics["completion_time"], in seconds.

    At each server, all arrivals at a timestamp must be enqueued before any
    start_next decision at that timestamp. Timestamps are in seconds and must
    be nondecreasing per server. The caller controls worker availability.

    The article does not specify routing between servers. select_server supplies
    a round-robin routing default; callers may instead enqueue at any server.

    Rotation uses S, S, S, L, starting at phase zero. The phase advances only
    on a rotation-policy start, including a fallback start if its preferred
    class is empty. FIFO starts leave the phase unchanged.

    For matched comparisons, run separate instances with policies "fifo",
    "rotation", and "switching", using the same arrivals, service requirements,
    worker availability, and observation horizon.
    """

    def __init__(self, servers, policy="switching"):
        if not servers:
            raise ValueError("at least one server is required")
        self.servers = list(servers)
        if not self.servers:
            raise ValueError("at least one server is required")
        if len(set(self.servers)) != len(self.servers):
            raise ValueError("servers must be unique")
        if policy not in ("switching", "fifo", "rotation"):
            raise ValueError("unknown policy")

        self.policy = policy
        self.index = 0
        self._sequence = 0
        self._jobs = {}
        self._arrivals = []
        self._latencies = {"S": [], "L": []}
        self._states = {
            server: {
                "S": deque(),
                "L": deque(),
                "recent_s": deque(maxlen=4),
                "mode": "fifo",
                "phase": 0,
                "last_time": None,
                "decision_time": None,
                "decisions": [],
            }
            for server in self.servers
        }

    @staticmethod
    def _time(value):
        value = float(value)
        if not isfinite(value):
            raise ValueError("timestamp must be finite")
        return value

    def _advance_time(self, state, timestamp):
        timestamp = self._time(timestamp)
        if state["last_time"] is not None and timestamp < state["last_time"]:
            raise ValueError("events must be nondecreasing per server")
        state["last_time"] = timestamp
        return timestamp

    def select_server(self, request):
        server = self.servers[self.index]
        self.index = (self.index + 1) % len(self.servers)
        return server

    def enqueue(self, server, request, request_class, timestamp):
        state = self._states[server]
        timestamp = self._time(timestamp)
        if request_class not in ("S", "L"):
            raise ValueError("request_class must be 'S' or 'L'")
        if id(request) in self._jobs:
            raise ValueError("request object is already unfinished")
        if state["decision_time"] == timestamp:
            raise ValueError("same-time arrivals must precede start decisions")
        timestamp = self._advance_time(state, timestamp)

        key = (timestamp, self._sequence)
        self._sequence += 1
        job = {
            "request": request,
            "server": server,
            "class": request_class,
            "key": key,
            "start": None,
        }
        self._jobs[id(request)] = job
        state[request_class].append(job)
        if request_class == "S":
            state["recent_s"].append(key)
        self._arrivals.append((self.servers.index(server), request_class, timestamp))

    def start_next(self, server, timestamp):
        """Select at a service start using only observed arrivals and queues.

        Initially mode is FIFO and rotation phase is zero. If both queues are
        nonempty, count up to four recent short arrivals at or after the
        waiting short head and within the last 0.40 seconds. A count of four
        switches to rotation; a count of at most one switches to FIFO.
        Counts two and three retain the previous mode. An empty class also
        switches to FIFO. These thresholds are fixed, not workload-tuned.
        """
        state = self._states[server]
        timestamp = self._advance_time(state, timestamp)
        state["decision_time"] = timestamp
        short = state["S"]
        long = state["L"]

        if short:
            head_key = short[0]["key"]
            r = sum(
                key[0] >= timestamp - 0.40 and key >= head_key
                for key in state["recent_s"]
            )
        else:
            r = 0

        if self.policy == "switching":
            if not short or not long or r <= 1:
                state["mode"] = "fifo"
            elif r == 4:
                state["mode"] = "rotation"
            mode = state["mode"]
        else:
            mode = self.policy

        state["decisions"].append({
            "time": timestamp,
            "r": r,
            "S_depth": len(short),
            "L_depth": len(long),
            "mode": mode,
        })

        if not short and not long:
            return None

        if mode == "fifo":
            if not long or (short and short[0]["key"] < long[0]["key"]):
                job = short.popleft()
            else:
                job = long.popleft()
        else:
            preferred = "S" if state["phase"] < 3 else "L"
            other = "L" if preferred == "S" else "S"
            queue = state[preferred] if state[preferred] else state[other]
            job = queue.popleft()
            state["phase"] = (state["phase"] + 1) % 4

        job["start"] = timestamp
        return job["request"]

    def on_request_start(self, server, request):
        job = self._jobs.get(id(request))
        if (
            job is None
            or job["request"] is not request
            or job["server"] != server
            or job["start"] is None
        ):
            raise ValueError("request was not started by start_next at this server")

    def on_request_complete(self, server, request, metrics):
        job = self._jobs.get(id(request))
        if (
            job is None
            or job["request"] is not request
            or job["server"] != server
            or job["start"] is None
        ):
            raise ValueError("request is not running at this server")
        state = self._states[server]
        timestamp = self._advance_time(state, metrics["completion_time"])
        self._latencies[job["class"]].append(timestamp - job["key"][0])
        del self._jobs[id(request)]

    def decision_log(self, server):
        return [dict(record) for record in self._states[server]["decisions"]]

    @staticmethod
    def _percentile(values, percentile):
        if not values:
            return None
        ordered = sorted(values)
        return ordered[ceil(percentile * len(ordered)) - 1]

    def summary(self):
        """Return nearest-rank class tails and queued/running counts."""
        result = {}
        for request_class in ("S", "L"):
            latencies = self._latencies[request_class]
            unfinished = [
                job for job in self._jobs.values()
                if job["class"] == request_class
            ]
            result[request_class] = {
                "completed": len(latencies),
                "p95_response_time": self._percentile(latencies, 0.95),
                "p99_response_time": self._percentile(latencies, 0.99),
                "max_response_time": max(latencies) if latencies else None,
                "unfinished": len(unfinished),
                "queued": sum(job["start"] is None for job in unfinished),
                "running": sum(job["start"] is not None for job in unfinished),
            }
        return result

    @staticmethod
    def compare(fifo, rotation, switching, horizon):
        instances = (fifo, rotation, switching)
        if tuple(instance.policy for instance in instances) != (
            "fifo", "rotation", "switching"
        ):
            raise ValueError("provide FIFO, rotation, and switching instances")
        horizon = LoadBalancer._time(horizon)
        if any(instance._arrivals != fifo._arrivals for instance in instances[1:]):
            raise ValueError("arrival traces do not match")
        if any(
            state["last_time"] is not None and state["last_time"] > horizon
            for instance in instances
            for state in instance._states.values()
        ):
            raise ValueError("an event occurs after the comparison horizon")
        return {instance.policy: instance.summary() for instance in instances}


class FIFOPredictedAssignment:
    """The common online assignment controller supplied with the scenario."""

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
        arrival = request["arrival"]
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
    """Reproduce the supplied generator's interval and random draw order."""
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
                "work_mi": work,
                "priority": priority,
            })
    return trace


def assign_trace(trace, servers, capacities):
    controller = FIFOPredictedAssignment(servers, capacities)
    for request in trace:
        request["server"] = controller.select_server(request)
        request["class"] = "S" if request["work_mi"] <= 55 else "L"


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def replay(trace, servers, capacities, policy):
    cutoff = float(SCENARIO["duration_seconds"])
    scheduler = LoadBalancer(servers, policy)
    count = len(trace)
    server_index = {server: i for i, server in enumerate(servers)}
    waiting_counts = [0] * len(servers)
    active = [None] * len(servers)
    starts = [None] * count
    completions = [None] * count
    completion_events = []
    position = 0
    algorithm_ns = 0

    def call(method, *args):
        nonlocal algorithm_ns
        before = time.perf_counter_ns()
        try:
            return method(*args)
        finally:
            algorithm_ns += time.perf_counter_ns() - before

    while True:
        next_arrival = trace[position]["arrival"] if position < count else math.inf
        next_completion = completion_events[0][0] if completion_events else math.inf
        now = min(next_arrival, next_completion)
        if now > cutoff:
            break

        while completion_events and completion_events[0][0] == now:
            _, si, job_id = heapq.heappop(completion_events)
            request = trace[job_id]
            if active[si] != job_id:
                raise RuntimeError("completion does not match active request")
            completions[job_id] = now
            call(
                scheduler.on_request_complete,
                servers[si],
                request,
                {"completion_time": now},
            )
            active[si] = None

        while position < count and trace[position]["arrival"] == now:
            request = trace[position]
            if request["id"] != position:
                raise ValueError("trace IDs must match input order")
            position += 1
            si = server_index[request["server"]]
            call(
                scheduler.enqueue,
                servers[si],
                request,
                request["class"],
                now,
            )
            waiting_counts[si] += 1

        if now < cutoff:
            for si, server in enumerate(servers):
                if active[si] is not None or not waiting_counts[si]:
                    continue
                request = call(scheduler.start_next, server, now)
                if request is None:
                    raise RuntimeError("nonempty queue returned no request")
                job_id = request["id"]
                waiting_counts[si] -= 1
                starts[job_id] = now
                active[si] = job_id
                call(scheduler.on_request_start, server, request)
                service_time = request["work_mi"] / capacities[si]
                heapq.heappush(
                    completion_events, (now + service_time, si, job_id)
                )

    if position != count:
        raise ValueError("trace contains requests after the observation horizon")

    responses = []
    waits = []
    groups = {
        "short": {
            "arrived": 0,
            "completed": 0,
            "unfinished": 0,
            "queued": 0,
            "running": 0,
            "responses": [],
        },
        "long": {
            "arrived": 0,
            "completed": 0,
            "unfinished": 0,
            "queued": 0,
            "running": 0,
            "responses": [],
        },
    }

    for i, request in enumerate(trace):
        group = groups["short" if request["class"] == "S" else "long"]
        group["arrived"] += 1
        if completions[i] is not None:
            if starts[i] is None:
                raise RuntimeError("completed request was never started")
            response = completions[i] - request["arrival"]
            responses.append(response)
            waits.append(starts[i] - request["arrival"])
            group["responses"].append(response)
            group["completed"] += 1
        else:
            group["unfinished"] += 1
            if starts[i] is None:
                group["queued"] += 1
            else:
                group["running"] += 1

    class_results = {}
    for label, group in groups.items():
        values = group["responses"]
        class_results[label] = {
            "arrived": group["arrived"],
            "completed": group["completed"],
            "unfinished": group["unfinished"],
            "queued": group["queued"],
            "running": group["running"],
            "p95_response_time": percentile(values, 0.95),
            "p99_response_time": percentile(values, 0.99),
            "max_response_time": max(values) if values else None,
        }

    completed = len(responses)
    counts = {
        "total": count,
        "completed": completed,
        "failed": 0,
        "rejected": 0,
        "dropped": 0,
        "incomplete": count - completed,
    }
    if counts["total"] != sum(
        counts[key]
        for key in ("completed", "failed", "rejected", "dropped", "incomplete")
    ):
        raise RuntimeError("request accounting invariant violated")
    if counts["incomplete"] != sum(g["unfinished"] for g in groups.values()):
        raise RuntimeError("class and aggregate unfinished counts disagree")
    if len(scheduler._jobs) != counts["incomplete"]:
        raise RuntimeError("scheduler and simulator unfinished counts disagree")

    metrics = {
        "average_response_time": (
            math.fsum(responses) / completed if completed else None
        ),
        "p95_response_time": percentile(responses, 0.95),
        "p99_response_time": percentile(responses, 0.99),
        "average_waiting_time": math.fsum(waits) / completed if completed else None,
        "throughput": completed / cutoff if cutoff > 0 else None,
        "completion_rate": completed / count if count else None,
        "algorithm_execution_time": algorithm_ns / 1_000_000_000,
    }
    return scheduler, {
        "metrics": metrics,
        "request_counts": counts,
        "classes": class_results,
    }


def main():
    servers = list(range(SCENARIO["server"]["count"]))
    capacities = SCENARIO["server"]["mips"]
    trace = generate_trace()
    assign_trace(trace, servers, capacities)

    schedulers = {}
    results = {}
    for policy in ("fifo", "rotation", "switching"):
        schedulers[policy], results[policy] = replay(
            trace, servers, capacities, policy
        )

    # Validate the common arrivals and horizon. The benchmark's class-tail
    # results below use the scenario's linear interpolation, not summary()'s
    # nearest-rank convention.
    LoadBalancer.compare(
        schedulers["fifo"],
        schedulers["rotation"],
        schedulers["switching"],
        SCENARIO["duration_seconds"],
    )

    # The mandatory stdout schema has room for only one policy. Emit the
    # requested matched comparison separately on stderr.
    comparison = {
        "scenario": SCENARIO["name"],
        "horizon_seconds": SCENARIO["duration_seconds"],
        "policies": results,
    }
    sys.stderr.write(json.dumps(comparison, allow_nan=False) + "\n")

    primary = results["switching"]
    output = {
        "scenario": SCENARIO["name"],
        "metrics": primary["metrics"],
        "request_counts": primary["request_counts"],
        "assumptions": [
            "The supplied seed-42 generator restarts exponential arrivals at each rate interval and retains its random draw order.",
            "One non-preemptive worker per server; service time is work divided by server MIPS; queues are unlimited.",
            "Assignments are generated online by the supplied predicted-FIFO controller and replayed unchanged across policies.",
            "Exact MI is available for assignment and class labels as specified; using unknown actual size would be an oracle.",
            "At equal times, completions precede arrivals in input order; idle servers then start in server-list order.",
            "The system starts empty and stops at 100 seconds; completions at the cutoff count, but no service starts there.",
            "Response and waiting metrics use completed requests; percentiles use linear interpolation and throughput uses 100 seconds.",
            "Execution time sums measured scheduler calls, excluding common assignment, initialization and simulation overhead.",
            "Switching starts in FIFO; four recent short arrivals enable rotation, at most one or an empty class enables FIFO.",
            "The historical baseline environment is unverified; the FIFO replay does not reproduce W-RRLC assignments.",
        ],
    }
    print(json.dumps(output, allow_nan=False))


if __name__ == "__main__":
    main()