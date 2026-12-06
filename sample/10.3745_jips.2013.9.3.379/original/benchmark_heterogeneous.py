import heapq
import itertools
import json
import math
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
        self.busy = False


def percentile_nearest_rank(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[math.ceil(fraction * len(ordered)) - 1]


def main():
    duration = 100.0
    rng = random.Random(42)
    servers = [Server(mips) for mips in (500, 1000, 4000)]
    balancer = LoadBalancer(servers)
    events = []
    sequence = itertools.count()

    # Generate arrivals and attributes independently using one seeded RNG.
    # Future requests are stored in the event queue but never exposed to the
    # load balancer before their arrival.
    arrival = 0.0
    total = 0
    while True:
        arrival += rng.expovariate(50.0)
        if arrival > duration:
            break
        request = {
            "arrival": arrival,
            "workload": rng.uniform(10.0, 100.0),
            "priority": rng.randint(1, 10),
            "userbase_id": rng.randrange(100),
        }
        heapq.heappush(events, (arrival, 1, next(sequence), request, None))
        total += 1

    algorithm_ns = 0
    responses = []
    waits = []
    rejected = 0

    def timed_call(method, *args):
        nonlocal algorithm_ns
        start_ns = time.perf_counter_ns()
        try:
            return method(*args)
        finally:
            algorithm_ns += time.perf_counter_ns() - start_ns

    def start_request(server, request, now):
        server.busy = True
        request["start"] = now
        timed_call(balancer.on_request_start, server, request)
        finish = now + request["workload"] / server.mips
        heapq.heappush(
            events, (finish, 0, next(sequence), request, server)
        )

    # Each server processes one request at a time, nonpreemptively, in FIFO
    # order. Selection reserves the server even while a request is queued.
    # Completion events precede arrivals at the same virtual timestamp.
    while events and events[0][0] <= duration:
        now, event_type, _, request, server = heapq.heappop(events)
        if event_type == 1:
            server = timed_call(balancer.select_server, request)
            if server is None:
                rejected += 1
            elif server.busy:
                server.queue.append(request)
            else:
                start_request(server, request, now)
        else:
            response = now - request["arrival"]
            wait = request["start"] - request["arrival"]
            responses.append(response)
            waits.append(wait)
            timed_call(
                balancer.on_request_complete,
                server,
                request,
                {"response_time": response, "waiting_time": wait},
            )
            server.busy = False
            if server.queue:
                start_request(server, server.queue.popleft(), now)

    completed = len(responses)
    failed = 0
    dropped = 0
    incomplete = total - completed - failed - rejected - dropped

    result = {
        "scenario": "heterogeneous_servers",
        "metrics": {
            "average_response_time": (
                sum(responses) / completed if completed else None
            ),
            "p95_response_time": percentile_nearest_rank(responses, 0.95),
            "p99_response_time": percentile_nearest_rank(responses, 0.99),
            "average_waiting_time": sum(waits) / completed if completed else None,
            "throughput": completed / duration,
            "completion_rate": completed / total if total else None,
            "algorithm_execution_time": algorithm_ns / 1_000_000_000,
        },
        "request_counts": {
            "total": total,
            "completed": completed,
            "failed": failed,
            "rejected": rejected,
            "dropped": dropped,
            "incomplete": incomplete,
        },
        "assumptions": [
            "The observation window is 0 to 100 seconds, with no warmup or drain; arrivals and completions at the endpoint are included.",
            "Arrivals follow a Poisson process at 50 requests per second, generated with random seed 42.",
            "Workload is continuous uniform from 10 to 100 million instructions; service time is workload divided by server MIPS.",
            "Each server has one nonpreemptive processing slot and an unlimited FIFO queue; no service failures, timeouts, migration, or network delays are modeled.",
            "Each request has an independently sampled integer priority from 1 to 10; priority does not affect FIFO scheduling or this algorithm.",
            "Each request independently selects one of 100 uniformly distributed userbase identifiers for affinity.",
            "Server reservations include queued and running requests; the completion callback runs when service finishes.",
            "Completion events precede arrivals at the same virtual time.",
            "Response and waiting times use completed requests only; waiting time excludes service time. Percentiles use the nearest-rank method.",
            "Throughput is completions within the observation window divided by 100 seconds; completion rate is completions divided by arrivals.",
            "Incomplete requests are admitted requests still queued or running at the end of the window.",
            "Algorithm execution time is measured wall-clock time in selection, start, and completion callbacks, excluding simulation overhead; it does not advance virtual time.",
        ],
    }
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()