import heapq
import json
import math
import random
import time


class LoadBalancer:
    """
    Improved weighted round-robin scheduling for single-PE VMs and tasks.

    Additional constructor inputs:
      capacity_mips(server): return the VM's positive processing capacity in
          million instructions per second.
      get_tasks(server): return an iterable of (request, remaining_mi, state)
          tuples in execution order. States are "running", "waiting", or
          "paused"; remaining_mi is the estimated remaining work in million
          instructions. Include every assigned task, including tasks selected
          but not yet started.
      move_task(request, source, destination): atomically move a waiting task
          and return True on success or False if it could not be moved.

    Each request must expose a numeric length_mi, either as a dictionary key
    or an attribute. Only ready tasks should be submitted for scheduling;
    dependency tracking and task execution remain the caller's responsibility.

    The caller must enqueue each selected request before the next scheduling
    call. Before calling on_request_complete, it must remove the completed
    request from the snapshots returned by get_tasks. Calls and queue changes
    must be serialized.
    """

    def __init__(self, servers, capacity_mips, get_tasks, move_task):
        self.servers = list(servers)
        self._capacity = capacity_mips
        self._get_tasks = get_tasks
        self._move_task = move_task

    @staticmethod
    def _field(obj, name):
        if isinstance(obj, dict):
            return obj[name]
        return getattr(obj, name)

    @staticmethod
    def _number(value, name, positive=False):
        value = float(value)
        if not math.isfinite(value) or value < 0 or (positive and value == 0):
            raise ValueError("Invalid " + name)
        return value

    def _length(self, request):
        return self._number(self._field(request, "length_mi"), "length_mi")

    def _snapshot(self):
        capacities = []
        queues = []
        for server in self.servers:
            capacities.append(
                self._number(self._capacity(server), "capacity_mips", True)
            )
            queue = []
            for request, remaining, state in self._get_tasks(server):
                if state not in ("running", "waiting", "paused"):
                    raise ValueError("Unknown task state")
                queue.append(
                    [request, self._number(remaining, "remaining_mi"), state]
                )
            queues.append(queue)
        return capacities, queues

    @staticmethod
    def _pending_time(queue, capacity):
        return sum(task[1] for task in queue) / capacity

    def _choose(self, length, capacities, queues):
        return min(
            range(len(self.servers)),
            key=lambda i: (
                self._pending_time(queues[i], capacities[i])
                + length / capacities[i],
                self._pending_time(queues[i], capacities[i]),
                i,
            ),
        )

    def select_server(self, request):
        if not self.servers:
            return None
        length = self._length(request)
        capacities, queues = self._snapshot()
        return self.servers[self._choose(length, capacities, queues)]

    def select_batch(self, requests):
        """
        Schedule a batch of ready requests and return (request, server) pairs.

        Requests must additionally expose a numeric priority. Higher values
        are scheduled first; equal-priority requests are ordered by decreasing
        length. The paper does not specify a tie-breaking direction.

        The caller must enqueue the returned assignments before another
        scheduling call. This method accounts for earlier assignments in the
        same batch without requiring them to be enqueued individually.
        """
        requests = list(requests)
        if not requests:
            return []
        if not self.servers:
            return [(request, None) for request in requests]

        ordered = []
        for position, request in enumerate(requests):
            length = self._length(request)
            priority = float(self._field(request, "priority"))
            if not math.isfinite(priority):
                raise ValueError("Invalid priority")
            ordered.append((request, length, priority, position))
        ordered.sort(key=lambda item: (-item[2], -item[1], item[3]))

        capacities, queues = self._snapshot()
        assignments = []
        for request, length, _, _ in ordered:
            index = self._choose(length, capacities, queues)
            queues[index].append([request, length, "waiting"])
            assignments.append((request, self.servers[index]))
        return assignments

    def on_request_start(self, server, request):
        # The environment updates the authoritative task snapshot.
        return None

    def on_request_complete(self, server, request, metrics):
        """
        Probe queues after completion and migrate waiting tasks to idle VMs.

        Returns successful (request, source, destination) migrations. The
        move_task callback performs the actual queue changes. A task is moved
        only if its estimated completion time improves.
        """
        if len(self.servers) < 2:
            return []

        capacities, queues = self._snapshot()
        migrations = []
        rejected = set()

        while True:
            idle = [i for i, queue in enumerate(queues) if not queue]
            sources = [i for i, queue in enumerate(queues) if len(queue) > 1]
            if not idle or not sources:
                break

            sources.sort(
                key=lambda i: (-self._pending_time(queues[i], capacities[i]), i)
            )
            moved = False

            for source in sources:
                elapsed_work = 0.0
                for task_index, task in enumerate(queues[source]):
                    task_request, remaining, state = task
                    elapsed_work += remaining
                    if state != "waiting":
                        continue

                    source_finish = elapsed_work / capacities[source]
                    destinations = sorted(
                        idle,
                        key=lambda i: (remaining / capacities[i], i),
                    )
                    for destination in destinations:
                        if remaining / capacities[destination] >= source_finish:
                            continue
                        attempt = (id(task), source, destination)
                        if attempt in rejected:
                            continue
                        if self._move_task(
                            task_request,
                            self.servers[source],
                            self.servers[destination],
                        ):
                            queues[source].pop(task_index)
                            queues[destination].append(task)
                            migrations.append(
                                (
                                    task_request,
                                    self.servers[source],
                                    self.servers[destination],
                                )
                            )
                            moved = True
                            break
                        rejected.add(attempt)
                    if moved:
                        break
                if moved:
                    break

            if not moved:
                break

        return migrations


class Request:
    __slots__ = (
        "arrival",
        "length_mi",
        "priority",
        "state",
        "started",
        "finished",
        "server",
    )

    def __init__(self, arrival, length_mi, priority):
        self.arrival = arrival
        self.length_mi = length_mi
        self.priority = priority
        self.state = "new"
        self.started = None
        self.finished = None
        self.server = None


class Server:
    __slots__ = ("capacity", "queue")

    def __init__(self, capacity):
        self.capacity = capacity
        self.queue = []


class Simulation:
    def __init__(self):
        self.now = 0.0
        self.horizon = 100.0
        self.servers = [Server(1000.0) for _ in range(3)]
        self.events = []
        self.sequence = 0
        self.algorithm_ns = 0
        self.completed = []
        self.rejected = 0
        self.balancer = LoadBalancer(
            self.servers,
            lambda server: server.capacity,
            self.get_tasks,
            self.move_task,
        )

    def timed_call(self, function, *args):
        start = time.perf_counter_ns()
        try:
            return function(*args)
        finally:
            self.algorithm_ns += time.perf_counter_ns() - start

    def get_tasks(self, server):
        tasks = []
        for request in server.queue:
            if request.state == "running":
                remaining = max(
                    0.0,
                    request.length_mi
                    - (self.now - request.started) * server.capacity,
                )
            else:
                remaining = request.length_mi
            tasks.append((request, remaining, request.state))
        return tasks

    def move_task(self, request, source, destination):
        if request.state != "waiting" or request.server is not source:
            return False
        for index, queued in enumerate(source.queue):
            if queued is request:
                source.queue.pop(index)
                destination.queue.append(request)
                request.server = destination
                return True
        return False

    def push_event(self, when, kind, payload):
        self.sequence += 1
        heapq.heappush(self.events, (when, kind, self.sequence, payload))

    def start_idle_servers(self):
        for server in self.servers:
            if server.queue and server.queue[0].state == "waiting":
                request = server.queue[0]
                request.state = "running"
                request.started = self.now
                self.timed_call(self.balancer.on_request_start, server, request)
                finish = self.now + request.length_mi / server.capacity
                # Completions precede arrivals if timestamps coincide.
                self.push_event(finish, 0, (server, request))

    def run(self, requests):
        for request in requests:
            self.push_event(request.arrival, 1, request)

        while self.events:
            when, kind, _, payload = heapq.heappop(self.events)
            if when > self.horizon:
                break
            self.now = when

            if kind == 1:
                request = payload
                server = self.timed_call(self.balancer.select_server, request)
                if server is None:
                    request.state = "rejected"
                    self.rejected += 1
                else:
                    request.server = server
                    request.state = "waiting"
                    server.queue.append(request)
                    self.start_idle_servers()
            else:
                server, request = payload
                if not server.queue or server.queue[0] is not request:
                    raise RuntimeError("Invalid completion event")
                server.queue.pop(0)
                request.state = "completed"
                request.finished = self.now
                self.completed.append(request)
                metrics = {
                    "response_time": request.finished - request.arrival,
                    "waiting_time": request.started - request.arrival,
                }
                self.timed_call(
                    self.balancer.on_request_complete, server, request, metrics
                )
                self.start_idle_servers()


def percentile(sorted_values, fraction):
    if not sorted_values:
        return None
    position = (len(sorted_values) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = position - lower
    return sorted_values[lower] * (1.0 - weight) + sorted_values[upper] * weight


def make_requests():
    rng = random.Random(42)
    arrival_times = []
    for start, end, rate in ((0.0, 30.0, 3.0), (30.0, 60.0, 100.0),
                             (60.0, 100.0, 3.0)):
        current = start
        while True:
            current += rng.expovariate(rate)
            if current >= end:
                break
            arrival_times.append(current)

    return [
        Request(arrival, rng.uniform(10.0, 100.0), rng.randint(1, 10))
        for arrival in arrival_times
    ]


def main():
    requests = make_requests()
    simulation = Simulation()
    simulation.run(requests)

    completed = simulation.completed
    responses = sorted(request.finished - request.arrival for request in completed)
    waiting = [request.started - request.arrival for request in completed]
    total = len(requests)
    completed_count = len(completed)
    incomplete = total - completed_count - simulation.rejected

    result = {
        "scenario": "bursty_traffic",
        "metrics": {
            "average_response_time": (
                math.fsum(responses) / completed_count if completed_count else None
            ),
            "p95_response_time": percentile(responses, 0.95),
            "p99_response_time": percentile(responses, 0.99),
            "average_waiting_time": (
                math.fsum(waiting) / completed_count if completed_count else None
            ),
            "throughput": completed_count / simulation.horizon,
            "completion_rate": completed_count / total if total else None,
            "algorithm_execution_time": simulation.algorithm_ns / 1_000_000_000,
        },
        "request_counts": {
            "total": total,
            "completed": completed_count,
            "failed": 0,
            "rejected": simulation.rejected,
            "dropped": 0,
            "incomplete": incomplete,
        },
        "assumptions": [
            "A single seeded random generator produces piecewise Poisson arrivals first, then independent uniform work in million instructions and integer priorities from 1 through 10.",
            "Each server has one processing element and executes tasks nonpreemptively in FIFO order at its specified MIPS; queues have unlimited capacity.",
            "Each arrival is immediately scheduled individually using select_server; priority is provided but does not affect individual selection or FIFO execution.",
            "Running work decreases continuously with virtual time; snapshots contain exact remaining work. Waiting-task migration is instantaneous and has no cost.",
            "After a completion is removed, the completion callback runs before idle servers start their next tasks. Completion events precede arrivals at identical times.",
            "All arrivals in [0, 100) are counted; simulation stops at 100 seconds, with completions at the boundary included and unfinished requests counted as incomplete.",
            "Response and waiting times are measured only for completed requests, from arrival to completion and arrival to first start respectively. Percentiles use linear interpolation between sorted observations.",
            "Throughput is completions by the horizon divided by 100 seconds; completion rate is completions divided by total arrivals.",
            "Algorithm execution time is measured wall-clock time in scheduling, start, and completion calls, including their callbacks; it is not added to virtual time.",
            "No failures, timeouts, drops, network delays, or admission limits are modeled.",
        ],
    }
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()