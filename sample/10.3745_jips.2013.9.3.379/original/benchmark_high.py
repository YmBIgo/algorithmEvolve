import heapq
import itertools
import json
import random
import time
from collections import deque
from collections.abc import Mapping
from threading import Lock


class LoadBalancer:
    """Round Robin with server affinity and immediate reservations."""

    def __init__(self, servers):
        self.servers = list(servers)
        self._next = 0
        self._affinity = {}
        self._active = [0] * len(self.servers)
        self._lock = Lock()

    @staticmethod
    def _userbase(request):
        if isinstance(request, Mapping):
            if "userbase_id" in request:
                return request["userbase_id"]
            if "userbase" in request:
                return request["userbase"]
        else:
            if hasattr(request, "userbase_id"):
                return request.userbase_id
            if hasattr(request, "userbase"):
                return request.userbase
        raise ValueError("request must provide a userbase identifier")

    def select_server(self, request):
        if not self.servers:
            return None

        userbase = self._userbase(request)
        with self._lock:
            index = self._affinity.get(userbase)
            if index is None or self._active[index] != 0:
                index = self._next
                self._next = (self._next + 1) % len(self.servers)
                self._affinity[userbase] = index

            self._active[index] += 1
            return self.servers[index]

    def on_request_start(self, server, request):
        # The reservation was already recorded by select_server.
        return None

    def on_request_complete(self, server, request, metrics):
        with self._lock:
            for index, candidate in enumerate(self.servers):
                if candidate is server:
                    if self._active[index] <= 0:
                        raise ValueError("server has no active reservation")
                    self._active[index] -= 1
                    return None
            raise ValueError("server is not managed by this load balancer")


class Server:
    def __init__(self, mips):
        self.mips = mips
        self.queue = deque()
        self.busy = False


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def main():
    duration = 100.0
    arrival_rate = 100.0
    rng = random.Random(42)
    servers = [Server(mips) for mips in (1000, 1000, 1000)]
    balancer = LoadBalancer(servers)
    events = []
    sequence = itertools.count()
    algorithm_ns = 0

    def call_algorithm(method, *args):
        nonlocal algorithm_ns
        start = time.perf_counter_ns()
        try:
            return method(*args)
        finally:
            algorithm_ns += time.perf_counter_ns() - start

    # Generate the Poisson arrival stream. Each request's workload is measured
    # in millions of instructions; priorities and userbase IDs are independent.
    total = 0
    arrival = 0.0
    while True:
        arrival += rng.expovariate(arrival_rate)
        if arrival >= duration:
            break
        request = {
            "arrival": arrival,
            "workload": rng.uniform(10.0, 100.0),
            "priority": rng.randint(1, 10),
            "userbase_id": rng.randrange(100),
        }
        heapq.heappush(events, (arrival, 1, next(sequence), "arrival", request))
        total += 1

    response_times = []
    waiting_times = []

    def start_request(server, request, now):
        server.busy = True
        request["start"] = now
        call_algorithm(balancer.on_request_start, server, request)
        finish = now + request["workload"] / server.mips
        heapq.heappush(
            events,
            (finish, 0, next(sequence), "completion", (server, request)),
        )

    # Events at the observation boundary are processed for completions.
    # Completions precede arrivals at identical virtual times.
    while events:
        now, _, _, kind, payload = heapq.heappop(events)
        if now > duration:
            break

        if kind == "arrival":
            request = payload
            server = call_algorithm(balancer.select_server, request)
            if server.busy:
                server.queue.append(request)
            else:
                start_request(server, request, now)
        else:
            server, request = payload
            response = now - request["arrival"]
            waiting = request["start"] - request["arrival"]
            response_times.append(response)
            waiting_times.append(waiting)
            call_algorithm(
                balancer.on_request_complete,
                server,
                request,
                {"response_time": response, "waiting_time": waiting},
            )
            server.busy = False
            if server.queue:
                start_request(server, server.queue.popleft(), now)

    completed = len(response_times)
    result = {
        "scenario": "high_load",
        "metrics": {
            "average_response_time": (
                sum(response_times) / completed if completed else None
            ),
            "p95_response_time": percentile(response_times, 0.95),
            "p99_response_time": percentile(response_times, 0.99),
            "average_waiting_time": (
                sum(waiting_times) / completed if completed else None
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
            "Arrivals follow a Poisson process over [0, 100) seconds using seed 42.",
            "Workload is uniformly distributed in millions of instructions; service time is workload divided by server MIPS.",
            "Each server processes one request at a time with an unlimited FIFO queue and no preemption.",
            "Priorities are independently uniform integers from 1 to 10 and do not affect FIFO scheduling.",
            "Userbase identifiers are independently uniform over 100 identifiers; affinity is assigned on arrival.",
            "A reservation remains active while a request is queued or processing and ends on completion.",
            "There are no failures, rejections, network delays, or dropped requests.",
            "Observation ends at 100 seconds without draining queues; unfinished requests are incomplete.",
            "Response and waiting time statistics include only requests completed by the observation boundary; percentiles use linear interpolation.",
            "Throughput is completed requests divided by the 100-second observation duration; completion rate is completed divided by arrivals.",
            "Algorithm execution time is measured wall-clock time in selection, start, and completion calls and does not advance simulated time.",
        ],
    }
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()