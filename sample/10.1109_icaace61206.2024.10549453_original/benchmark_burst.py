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
SCENARIO["request"]["arrival_rate_schedule"][2]["start"] = (
    SCENARIO["request"]["arrival_rate_schedule"][2].pop("start")
)


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def main():
    rng = random.Random(SCENARIO["seed"])
    duration = SCENARIO["duration_seconds"]
    request_config = SCENARIO["request"]
    mips = SCENARIO["server"]["mips"]
    servers = list(range(SCENARIO["server"]["count"]))

    # Static capacity weights are used because no composite-weight formula
    # or environmental health changes are specified.
    balancer = LoadBalancer(servers, mips, [0] * len(servers))
    queues = [deque() for _ in servers]
    busy = [False] * len(servers)
    events = []
    event_sequence = 0
    total = 0

    # Generate the specified piecewise Poisson process. Workloads are
    # continuous uniform million-instruction quantities; priorities are
    # uniformly sampled integers and do not alter FIFO scheduling.
    for interval in request_config["arrival_rate_schedule"]:
        now = float(interval["start"])
        end = min(float(interval["end"]), float(duration))
        rate = interval["rate"]
        if rate <= 0:
            continue
        while True:
            now += rng.expovariate(rate)
            if now >= end:
                break
            request = {
                "id": total,
                "arrival": now,
                "workload": rng.uniform(
                    request_config["workload_min"],
                    request_config["workload_max"],
                ),
                "priority": rng.randint(
                    request_config["priority_min"],
                    request_config["priority_max"],
                ),
            }
            heapq.heappush(events, (now, 1, event_sequence, request))
            event_sequence += 1
            total += 1

    algorithm_ns = 0

    def call_algorithm(method, *args):
        nonlocal algorithm_ns
        start_ns = time.perf_counter_ns()
        try:
            return method(*args)
        finally:
            algorithm_ns += time.perf_counter_ns() - start_ns

    def begin_service(server, request, now):
        nonlocal event_sequence
        busy[server] = True
        service_time = request["workload"] / mips[server]
        heapq.heappush(
            events,
            (now + service_time, 0, event_sequence, (server, request, now)),
        )
        event_sequence += 1

    response_times = []
    waiting_times = []
    rejected = 0

    # One non-preemptive FIFO worker per server, with an unlimited queue.
    # A connection starts on assignment and ends on completion, so queued
    # requests contribute to the load balancer's connection counts.
    while events:
        now, kind, _, payload = heapq.heappop(events)
        if now > duration:
            break
        if kind == 1:
            request = payload
            server = call_algorithm(balancer.select_server, request)
            if server is None:
                rejected += 1
                continue
            call_algorithm(balancer.on_request_start, server, request)
            if busy[server]:
                queues[server].append(request)
            else:
                begin_service(server, request, now)
        else:
            server, request, service_start = payload
            response = now - request["arrival"]
            waiting = service_start - request["arrival"]
            response_times.append(response)
            waiting_times.append(waiting)
            call_algorithm(
                balancer.on_request_complete,
                server,
                request,
                {"response_time": response, "waiting_time": waiting},
            )
            if queues[server]:
                begin_service(server, queues[server].popleft(), now)
            else:
                busy[server] = False

    completed = len(response_times)
    failed = 0
    dropped = 0
    incomplete = total - completed - failed - rejected - dropped

    result = {
        "scenario": SCENARIO["name"],
        "metrics": {
            "average_response_time": (
                sum(response_times) / completed if completed else None
            ),
            "p95_response_time": percentile(response_times, 0.95),
            "p99_response_time": percentile(response_times, 0.99),
            "average_waiting_time": (
                sum(waiting_times) / completed if completed else None
            ),
            "throughput": completed / duration if duration > 0 else None,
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
            "Random seed 42; independent exponential interarrival times are generated within each specified rate interval.",
            "Workload is continuous uniform in million instructions; service time is workload divided by server MIPS.",
            "Each server has one non-preemptive FIFO worker and an unlimited waiting queue; request priorities are uniform integers from 1 to 10 but do not affect scheduling.",
            "All servers remain healthy; static composite weights equal their MIPS and initial connection counts are zero.",
            "A connection starts at assignment and includes queueing and service; it ends at completion.",
            "Simulation runs from 0 through 100 seconds without a drain period; arrivals occur before 100 seconds and unfinished requests are incomplete.",
            "Completions take precedence over arrivals at equal virtual times; no failures or drops are modeled, and a request is rejected if no server is available.",
            "Response and waiting-time statistics include completed requests only; waiting time is from arrival to service start.",
            "Percentiles use linear interpolation between adjacent sorted observations; throughput is completions divided by the 100-second observation period.",
            "Algorithm execution time is the measured wall-clock sum of select and start/complete hook calls; it excludes initialization and does not advance virtual time.",
            "The supplied W-RRLC implementation is an approximation, not a verified reproduction of the referenced algorithm.",
        ],
    }
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()