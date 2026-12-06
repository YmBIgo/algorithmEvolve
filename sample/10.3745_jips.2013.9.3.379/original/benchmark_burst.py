import heapq
import itertools
import json
import random
import time
from collections import deque
from collections.abc import Mapping
from threading import Lock


class LoadBalancer:
    """Round Robin with server affinity.

    Each request must provide a hashable userbase identifier, either as the
    ``userbase_id`` or ``userbase`` key of a mapping, or as an attribute of
    the same name on an object.

    Selection reserves the returned server immediately. The caller must invoke
    ``on_request_complete`` once for each selected request when it finishes.
    A server is available for affinity reuse when it has no active reservations.
    The Round Robin fallback can select a busy server, as in ordinary Round
    Robin; active reservations are counted to determine its availability.
    """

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
        self.current = None


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def mean(values):
    return sum(values) / len(values) if values else None


def main():
    duration = 100.0
    schedule = [(0.0, 30.0, 3.0), (30.0, 60.0, 100.0),
                (60.0, 100.0, 3.0)]
    rng = random.Random(42)
    servers = [Server(mips) for mips in (1000, 1000, 1000)]
    balancer = LoadBalancer(servers)
    events = []
    sequence = itertools.count()
    total = 0

    # Each interval is an independent segment of the specified
    # piecewise-homogeneous Poisson arrival process.
    for start, end, rate in schedule:
        arrival = start
        while True:
            arrival += rng.expovariate(rate)
            if arrival >= end:
                break
            request = {
                "userbase_id": rng.randrange(100),
                "workload": rng.uniform(10.0, 100.0),
                "priority": rng.randint(1, 10),
                "arrival": arrival,
            }
            heapq.heappush(
                events, (arrival, 1, next(sequence), None, request)
            )
            total += 1

    execution_ns = 0
    responses = []
    waits = []

    def call_algorithm(method, *args):
        nonlocal execution_ns
        before = time.perf_counter_ns()
        try:
            return method(*args)
        finally:
            execution_ns += time.perf_counter_ns() - before

    def start_next(server, now):
        if server.current is not None or not server.queue:
            return
        request = server.queue.popleft()
        server.current = request
        request["start"] = now
        call_algorithm(balancer.on_request_start, server, request)
        finish = now + request["workload"] / server.mips
        # Completions precede arrivals at identical virtual times.
        heapq.heappush(
            events, (finish, 0, next(sequence), server, request)
        )

    while events:
        now, event_type, _, server, request = heapq.heappop(events)
        if now > duration:
            break

        if event_type == 1:
            server = call_algorithm(balancer.select_server, request)
            server.queue.append(request)
            start_next(server, now)
        else:
            response = now - request["arrival"]
            waiting = request["start"] - request["arrival"]
            call_algorithm(
                balancer.on_request_complete,
                server,
                request,
                {"response_time": response, "waiting_time": waiting},
            )
            responses.append(response)
            waits.append(waiting)
            server.current = None
            start_next(server, now)

    completed = len(responses)
    result = {
        "scenario": "bursty_traffic",
        "metrics": {
            "average_response_time": mean(responses),
            "p95_response_time": percentile(responses, 0.95),
            "p99_response_time": percentile(responses, 0.99),
            "average_waiting_time": mean(waits),
            "throughput": completed / duration,
            "completion_rate": completed / total if total else None,
            "algorithm_execution_time": execution_ns / 1_000_000_000,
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
            "The observation window is 0 to 100 seconds; arrivals occur before 100 and completions at 100 are counted. No post-window drain is simulated.",
            "Poisson arrivals are generated independently within each rate interval using seed 42.",
            "Each request has a uniformly selected integer userbase ID from 0 through 99, a continuous uniform workload from 10 to 100 million instructions, and a uniformly selected integer priority from 1 through 10.",
            "Each server processes one request at a time, nonpreemptively, with an unlimited FIFO queue. Priority is generated but does not affect FIFO scheduling.",
            "Service time equals workload divided by server MIPS. There are no failures, rejections, drops, network delays, or migration.",
            "A selection reserves its server while the request is queued or executing; the start callback runs when service begins and the completion callback runs when service finishes.",
            "Completions precede arrivals at identical virtual times; other ties use insertion order.",
            "Response and waiting times are calculated for completed requests only; waiting ends when service starts. Percentiles use linear interpolation between ordered observations.",
            "Throughput is completions within the observation window divided by 100 seconds; completion rate is completions divided by all arrivals.",
            "Algorithm execution time is actual wall-clock time spent in selection, start, and completion method calls, excluding construction and simulation bookkeeping; it does not advance virtual time.",
        ],
    }
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()