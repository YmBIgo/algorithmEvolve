import heapq
import itertools
import json
import math
import random
import time
from collections import deque


class LoadBalancer:
    """
    Best-effort W-RRLC implementation.

    The available description does not specify the exact rule combining
    weights, connection counts, and round robin. This implementation uses
    connections / weight as the load and smooth weighted round robin to break
    equal-load ties; these choices are an approximation, not a verified
    reproduction of the paper.

    weights: positive finite composite server weights, in server order.
        The environment must calculate and update these from server metrics.
    initial_connections: nonnegative integer active-connection counts, in
        server order. Every subsequent connection must be reported through
        the start and completion hooks.

    Each request passed to the hooks must represent one connection. Call
    on_request_start before selecting another connection, and call
    on_request_complete once when that connection ends. Calls must be
    serialized by the environment.
    """

    def __init__(self, servers, weights, initial_connections):
        self.servers = list(servers)
        self.weights = [self._weight(w) for w in weights]
        self.connections = list(initial_connections)

        if len(self.weights) != len(self.servers):
            raise ValueError("weights must match the number of servers")
        if len(self.connections) != len(self.servers):
            raise ValueError("initial_connections must match the number of servers")
        if any(
            isinstance(count, bool) or not isinstance(count, int) or count < 0
            for count in self.connections
        ):
            raise ValueError("connection counts must be nonnegative integers")
        if any(
            self.servers[i] == self.servers[j]
            for i in range(len(self.servers))
            for j in range(i)
        ):
            raise ValueError("servers must be distinct")

        self._available = [True] * len(self.servers)
        self._current_weights = [0.0] * len(self.servers)

    @staticmethod
    def _weight(value):
        value = float(value)
        if not math.isfinite(value) or value <= 0:
            raise ValueError("server weights must be positive and finite")
        return value

    def _server_index(self, server):
        try:
            return self.servers.index(server)
        except ValueError:
            raise ValueError("unknown server") from None

    def update_server(self, server, *, weight=None, available=None):
        index = self._server_index(server)
        if weight is not None:
            self.weights[index] = self._weight(weight)
        if available is not None:
            if not isinstance(available, bool):
                raise ValueError("available must be a boolean")
            self._available[index] = available
            if not available:
                self._current_weights[index] = 0.0

    def select_server(self, request):
        candidates = [i for i, available in enumerate(self._available) if available]
        if not candidates:
            return None

        loads = {i: self.connections[i] / self.weights[i] for i in candidates}
        minimum = min(loads.values())
        tied = [i for i in candidates if loads[i] == minimum]

        total_weight = sum(self.weights[i] for i in tied)
        for i in tied:
            self._current_weights[i] += self.weights[i]
        selected = max(tied, key=lambda i: self._current_weights[i])
        self._current_weights[selected] -= total_weight
        return self.servers[selected]

    def on_request_start(self, server, request):
        index = self._server_index(server)
        self.connections[index] += 1

    def on_request_complete(self, server, request, metrics):
        index = self._server_index(server)
        if self.connections[index] == 0:
            raise ValueError("completion reported with no active connection")
        self.connections[index] -= 1


def percentile_nearest_rank(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[math.ceil(fraction * len(ordered)) - 1]


def main():
    duration = 100.0
    arrival_rate = 100.0
    server_mips = [1000.0, 1000.0, 1000.0]
    servers = list(range(len(server_mips)))
    rng = random.Random(42)

    # Weights are static processing capacities; all servers stay healthy.
    # Each server has one processor and an unlimited nonpreemptive FIFO queue.
    # Work is in millions of instructions, so service time is work / MIPS.
    # A connection remains active from dispatch through queueing and completion.
    algorithm_ns = 0

    def timed_call(function, *args, **kwargs):
        nonlocal algorithm_ns
        start = time.perf_counter_ns()
        try:
            return function(*args, **kwargs)
        finally:
            algorithm_ns += time.perf_counter_ns() - start

    balancer = timed_call(
        LoadBalancer, servers, server_mips, [0] * len(servers)
    )
    queues = [deque() for _ in servers]
    busy = [False] * len(servers)
    events = []
    sequence = itertools.count()

    def schedule(timestamp, kind, data=None):
        # Completion events precede arrivals at the same virtual time.
        order = 0 if kind == "completion" else 1
        heapq.heappush(events, (timestamp, order, next(sequence), kind, data))

    def start_service(server, request, now):
        busy[server] = True
        request["service_start"] = now
        finish = now + request["workload"] / server_mips[server]
        schedule(finish, "completion", (server, request))

    first_arrival = rng.expovariate(arrival_rate)
    if first_arrival <= duration:
        schedule(first_arrival, "arrival")

    total = 0
    completed = 0
    rejected = 0
    response_times = []
    waiting_times = []

    while events and events[0][0] <= duration:
        now, _, _, kind, data = heapq.heappop(events)

        if kind == "arrival":
            total += 1
            # Priority is supplied as an integer attribute, but this algorithm
            # has no priority scheduling rule; servers use FIFO.
            request = {
                "id": total,
                "arrival": now,
                "workload": rng.uniform(10.0, 100.0),
                "priority": rng.randint(1, 10),
            }
            next_arrival = now + rng.expovariate(arrival_rate)
            if next_arrival <= duration:
                schedule(next_arrival, "arrival")

            server = timed_call(balancer.select_server, request)
            if server is None:
                rejected += 1
                continue

            timed_call(balancer.on_request_start, server, request)
            if busy[server]:
                queues[server].append(request)
            else:
                start_service(server, request, now)

        else:
            server, request = data
            response = now - request["arrival"]
            waiting = request["service_start"] - request["arrival"]
            timed_call(
                balancer.on_request_complete,
                server,
                request,
                {"response_time": response, "waiting_time": waiting},
            )
            completed += 1
            response_times.append(response)
            waiting_times.append(waiting)

            if queues[server]:
                start_service(server, queues[server].popleft(), now)
            else:
                busy[server] = False

    incomplete = total - completed - rejected

    result = {
        "scenario": "high_load",
        "metrics": {
            "average_response_time": (
                sum(response_times) / completed if completed else None
            ),
            "p95_response_time": percentile_nearest_rank(response_times, 0.95),
            "p99_response_time": percentile_nearest_rank(response_times, 0.99),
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
            "rejected": rejected,
            "dropped": 0,
            "incomplete": incomplete,
        },
        "assumptions": [
            "Poisson arrivals use exponential interarrival times and seed 42; workloads are independently uniform on 10 to 100 million instructions.",
            "Priorities are independently uniform integers from 1 to 10; they do not affect this algorithm or the FIFO server queues.",
            "Each server is a single nonpreemptive processor with an unlimited FIFO queue; service time is workload divided by server MIPS.",
            "Server weights equal their static MIPS capacities; all servers start idle and remain healthy throughout the simulation.",
            "A connection includes both queued and running work, from dispatch until completion; there are no failures, timeouts, or drops.",
            "The observation window is 0 to 100 seconds; requests not completed by its end are incomplete and are excluded from response and waiting statistics.",
            "Throughput is completions within the observation window divided by 100 seconds; completion rate is completions divided by arrivals.",
            "Response time is arrival to completion; waiting time is arrival to service start; percentiles use the nearest-rank method.",
            "At equal virtual timestamps, completions are processed before arrivals; other ties follow event insertion order.",
            "Algorithm execution time is measured wall-clock time spent in the constructor, selections, and start and completion hooks, including timing-call overhead; it is separate from simulated time.",
            "The supplied W-RRLC implementation is a best-effort approximation rather than a verified reproduction of the original algorithm.",
        ],
    }
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()