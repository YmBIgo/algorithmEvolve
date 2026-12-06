import heapq
import json
import math
import random
import time
from collections import deque


class LoadBalancer:
    """Batch interpretation of Youm and Yadav (2016), section 2.6.

    Sort the initial ready batch by burst time, use its arithmetic mean
    as a fixed quantum, and append unfinished slices to the batch tail.
    Online arrivals wait for the next batch; this is an explicit adaptation.
    First-idle dispatch on multiple identical servers is also an adaptation.
    No per-round barrier; a batch boundary remains. Continuous time is used
    without integer rounding. Concurrent requeue order is completion order.
    """

    def __init__(self, servers):
        self.servers = list(servers)
        if len({id(server) for server in self.servers}) != len(self.servers):
            raise ValueError("servers must not contain the same object twice")
        self._ready = []
        self._round = deque()
        self._running = {}
        self._requests = {}
        self._sequence = 0

    def submit_request(self, request):
        """Add a request to the ready queue without immediately dispatching it."""
        if not isinstance(request, dict) or "burst_time" not in request:
            raise ValueError("request must be a dictionary with burst_time")
        key = id(request)
        if key in self._requests:
            raise ValueError("request is already scheduled")

        burst = request["burst_time"]
        if isinstance(burst, bool) or not isinstance(burst, (int, float)):
            raise ValueError("burst_time must be a positive finite number")
        burst = float(burst)
        if not math.isfinite(burst) or burst <= 0:
            raise ValueError("burst_time must be a positive finite number")

        job = {
            "request": request,
            "remaining": burst,
            "burst": burst,
            "sequence": self._sequence,
            "dispatched": False,
        }
        self._sequence += 1
        self._requests[key] = job
        self._ready.append(job)

    def _begin_round(self):
        # Start a new batch only after the previous batch finishes.
        if not self._ready or self._running:
            return
        jobs = sorted(self._ready, key=lambda j: (j["burst"], j["sequence"]))
        self._ready = []
        quantum = math.fsum(j["burst"] for j in jobs) / len(jobs)
        self._round = deque((job, quantum) for job in jobs)

    def select_server(self, request):
        if request is not None:
            self.submit_request(request)

        server = next(
            (s for s in self.servers if id(s) not in self._running),
            None,
        )
        if server is None:
            return None

        if not self._round:
            self._begin_round()
        if not self._round:
            return None

        job, quantum = self._round.popleft()
        job["dispatched"] = True
        self._running[id(server)] = {
            "server": server,
            "job": job,
            "quantum": quantum,
            "started": False,
        }
        return server, job["request"], quantum

    def on_request_start(self, server, request):
        execution = self._running.get(id(server))
        if (
            execution is None
            or execution["server"] is not server
            or execution["job"]["request"] is not request
        ):
            raise ValueError("server and request do not match a dispatch")
        if execution["started"]:
            raise ValueError("dispatch has already started")
        execution["started"] = True

    def on_request_complete(self, server, request, metrics):
        execution = self._running.get(id(server))
        if (
            execution is None
            or execution["server"] is not server
            or execution["job"]["request"] is not request
        ):
            raise ValueError("server and request do not match a dispatch")
        if not execution["started"]:
            raise ValueError("dispatch has not started")
        if not isinstance(metrics, dict) or "elapsed" not in metrics:
            raise ValueError("metrics must contain elapsed")

        elapsed = metrics["elapsed"]
        if isinstance(elapsed, bool) or not isinstance(elapsed, (int, float)):
            raise ValueError("elapsed must be a positive finite number")
        elapsed = float(elapsed)
        if not math.isfinite(elapsed) or elapsed <= 0:
            raise ValueError("elapsed must be a positive finite number")

        completed = metrics.get("completed", False)
        if not isinstance(completed, bool):
            raise ValueError("completed must be a bool")

        job = execution["job"]
        quantum = execution["quantum"]
        tolerance = 1e-9 * max(1.0, quantum, job["remaining"])
        if elapsed > quantum + tolerance:
            raise ValueError("elapsed exceeds the assigned quantum")
        if elapsed > job["remaining"] + tolerance:
            raise ValueError("elapsed exceeds the remaining burst")

        remaining = max(0.0, job["remaining"] - elapsed)
        finished = completed or remaining <= tolerance
        if not finished and elapsed < quantum - tolerance:
            raise ValueError("an unfinished slice must consume its quantum")

        del self._running[id(server)]
        if finished:
            del self._requests[id(request)]
        else:
            job["remaining"] = remaining
            self._round.append((job, quantum))


def percentile(values, probability):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + fraction * (ordered[upper] - ordered[lower])


def main():
    duration = 100.0
    schedule = [(0.0, 30.0, 3.0), (30.0, 60.0, 100.0),
                (60.0, 100.0, 3.0)]
    rng = random.Random(42)
    events = []
    event_sequence = 0
    total = 0

    def add_event(timestamp, kind, payload):
        nonlocal event_sequence
        heapq.heappush(events, (timestamp, event_sequence, kind, payload))
        event_sequence += 1

    # Workload is interpreted as millions of instructions. All servers have
    # 1000 MIPS, so each request's service demand is workload / 1000 seconds.
    # Priority is generated uniformly as an integer but this algorithm ignores it.
    for start, end, rate in schedule:
        arrival = start
        while True:
            arrival += rng.expovariate(rate)
            if arrival >= end:
                break
            workload = rng.uniform(10.0, 100.0)
            request = {
                "burst_time": workload / 1000.0,
                "priority": rng.randint(1, 10),
                "arrival": arrival,
                "remaining": workload / 1000.0,
                "service": 0.0,
            }
            add_event(arrival, "arrival", request)
            total += 1

    servers = [object() for _ in range(3)]
    balancer = LoadBalancer(servers)
    algorithm_ns = 0
    response_times = []
    waiting_times = []

    def timed_call(method, *args):
        nonlocal algorithm_ns
        started = time.perf_counter_ns()
        try:
            return method(*args)
        finally:
            algorithm_ns += time.perf_counter_ns() - started

    while events and events[0][0] <= duration:
        now = events[0][0]

        # Handle all events at this timestamp before making new dispatches.
        while events and events[0][0] == now:
            _, _, kind, payload = heapq.heappop(events)
            if kind == "arrival":
                timed_call(balancer.submit_request, payload)
            else:
                server, request, elapsed, finished = payload
                timed_call(
                    balancer.on_request_complete,
                    server,
                    request,
                    {"elapsed": elapsed, "completed": finished},
                )
                request["remaining"] = max(0.0, request["remaining"] - elapsed)
                request["service"] += elapsed
                if finished:
                    response = now - request["arrival"]
                    response_times.append(response)
                    waiting_times.append(max(0.0, response - request["service"]))

        while True:
            dispatch = timed_call(balancer.select_server, None)
            if dispatch is None:
                break
            server, request, quantum = dispatch
            timed_call(balancer.on_request_start, server, request)
            elapsed = min(quantum, request["remaining"])
            tolerance = 1e-9 * max(1.0, quantum, request["remaining"])
            finished = request["remaining"] - elapsed <= tolerance
            add_event(now + elapsed, "slice_end",
                      (server, request, elapsed, finished))

    completed = len(response_times)
    result = {
        "scenario": "bursty_traffic",
        "metrics": {
            "average_response_time": (
                math.fsum(response_times) / completed if completed else None
            ),
            "p95_response_time": percentile(response_times, 0.95),
            "p99_response_time": percentile(response_times, 0.99),
            "average_waiting_time": (
                math.fsum(waiting_times) / completed if completed else None
            ),
            "throughput": completed / duration,
            "completion_rate": completed / total if total else None,
            "algorithm_execution_time": algorithm_ns / 1_000_000_000,
        },
        "request_counts": {
            "total": total,
            "completed": completed,
            "failed": 0,
            "rejected": 0,
            "dropped": 0,
            "incomplete": total - completed,
        },
        "assumptions": [
            "Workload is uniformly distributed in millions of instructions; "
            "each 1000 MIPS server executes workload / 1000 seconds of service.",
            "Poisson arrivals are generated independently within each rate "
            "interval using seed 42; workload and integer priority are generated "
            "with the same seeded random stream.",
            "Priority is uniformly distributed from 1 through 10 inclusive; "
            "the supplied algorithm does not use priority.",
            "Servers are identical, process one request at a time, and have "
            "unlimited queues; context switches and dispatch have zero "
            "simulated duration.",
            "All arrivals and slice completions at the same virtual timestamp "
            "are processed before dispatch; the batch boundary "
            "and preemption behavior are preserved.",
            "Initial batch SJF, fixed mean quantum, FIFO requeue; online arrivals wait for the next batch. Multiple-server dispatch and continuous quantum are adaptations, not specified by the paper.",
            "The observation window is 0 through 100 seconds, with arrivals "
            "strictly before 100 seconds and completions at 100 included. "
            "Unfinished requests are incomplete; there are no failures, "
            "rejections, drops, or post-window draining.",
            "Response and waiting-time statistics use completed requests only; "
            "waiting time is response time minus total service time. "
            "Percentiles use linear interpolation between sorted observations.",
            "Throughput is completions divided by the 100-second observation "
            "window; completion rate is completions divided by arrivals.",
            "Algorithm execution time is measured wall-clock time spent in "
            "submit, select, start, and completion calls, including calls "
            "that cannot dispatch; it is not added to simulated time.",
            "The scheduler's numerical completion tolerance is also applied "
            "by the simulation when deciding whether a slice completes a request.",
        ],
    }
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()