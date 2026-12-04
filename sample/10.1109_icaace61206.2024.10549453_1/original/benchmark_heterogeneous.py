import heapq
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
        """
        Update a server's externally measured composite weight or health.

        weight is a positive finite number. available is a boolean supplied
        by the environment's health monitoring. Omitted fields are unchanged.
        """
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


def percentile(values, quantile):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * quantile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def benchmark():
    duration = 100.0
    arrival_rate = 50.0
    mips = [500, 1000, 4000]
    rng = random.Random(42)
    servers = list(range(len(mips)))
    balancer = LoadBalancer(servers, mips, [0] * len(servers))

    # Each server has one non-preemptive FIFO worker and an unlimited queue.
    queues = [deque() for _ in servers]
    busy = [False] * len(servers)
    completion_events = []
    event_sequence = 0
    next_arrival = rng.expovariate(arrival_rate)
    total = 0
    completed = 0
    rejected = 0
    responses = []
    waits = []
    algorithm_ns = 0

    def begin_service(server, request, now):
        nonlocal event_sequence
        request["service_start"] = now
        busy[server] = True
        # Workload is measured in millions of instructions.
        finish = now + request["workload"] / mips[server]
        event_sequence += 1
        heapq.heappush(
            completion_events, (finish, event_sequence, server, request)
        )

    while True:
        next_completion = (
            completion_events[0][0] if completion_events else float("inf")
        )

        # Completions at the horizon count; arrivals at the horizon do not.
        if next_completion <= next_arrival and next_completion <= duration:
            now, _, server, request = heapq.heappop(completion_events)
            response = now - request["arrival"]
            waiting = request["service_start"] - request["arrival"]
            metrics = {"response_time": response, "waiting_time": waiting}

            start_ns = time.perf_counter_ns()
            balancer.on_request_complete(server, request, metrics)
            algorithm_ns += time.perf_counter_ns() - start_ns

            completed += 1
            responses.append(response)
            waits.append(waiting)
            if queues[server]:
                begin_service(server, queues[server].popleft(), now)
            else:
                busy[server] = False
        elif next_arrival < duration:
            now = next_arrival
            total += 1
            request = {
                "arrival": now,
                "workload": rng.uniform(10.0, 100.0),
                "priority": rng.randint(1, 10),
            }

            start_ns = time.perf_counter_ns()
            server = balancer.select_server(request)
            algorithm_ns += time.perf_counter_ns() - start_ns

            if server is None:
                rejected += 1
            else:
                start_ns = time.perf_counter_ns()
                balancer.on_request_start(server, request)
                algorithm_ns += time.perf_counter_ns() - start_ns

                if busy[server]:
                    queues[server].append(request)
                else:
                    begin_service(server, request, now)

            next_arrival = now + rng.expovariate(arrival_rate)
        else:
            break

    incomplete = total - completed - rejected
    return {
        "scenario": "heterogeneous_servers",
        "metrics": {
            "average_response_time": (
                sum(responses) / completed if completed else None
            ),
            "p95_response_time": percentile(responses, 0.95),
            "p99_response_time": percentile(responses, 0.99),
            "average_waiting_time": sum(waits) / completed if completed else None,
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
            "Arrivals follow exponential interarrival times at 50 requests per second; a single Python random generator uses seed 42.",
            "Workloads are independent continuous uniform samples from 10 to 100 million instructions; service time is workload divided by server MIPS.",
            "Priorities are independent uniform integers from 1 through 10; they do not affect this algorithm or FIFO service.",
            "Each server has one non-preemptive FIFO worker and an unlimited queue; a connection remains active from assignment through completion, including queueing.",
            "Server weights are fixed at their MIPS values, all servers remain available, and initial connection counts are zero.",
            "The virtual observation window starts empty at time zero and ends at 100 seconds; arrivals at 100 seconds are excluded and completions at 100 seconds are included. Completions precede simultaneous arrivals.",
            "Response and waiting time statistics include only requests completed within the observation window; waiting time excludes service time.",
            "Percentiles use linear interpolation at index (completed count minus one) times the quantile.",
            "Throughput is completed requests divided by the full 100-second observation window; completion rate is completed requests divided by all arrivals in that window.",
            "Unfinished accepted requests at the horizon are incomplete; no failures or drops are modeled, and a request is rejected if no server is available.",
            "Algorithm execution time is measured wall-clock time summed over select_server, on_request_start, and on_request_complete calls; it excludes initialization and simulation overhead and is not added to virtual time.",
            "The supplied W-RRLC implementation is an approximation using connections divided by weight and smooth weighted round robin for equal-load ties.",
        ],
    }


if __name__ == "__main__":
    print(json.dumps(benchmark(), allow_nan=False))