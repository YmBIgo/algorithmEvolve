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
    def __init__(self, arrival, length_mi, priority):
        self.arrival = arrival
        self.length_mi = length_mi
        self.priority = priority
        self.state = "waiting"
        self.start = None


class Server:
    def __init__(self, capacity):
        self.capacity = capacity
        self.queue = []


def percentile(values, probability):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


class Simulation:
    def __init__(self):
        self.duration = 100.0
        self.now = 0.0
        self.servers = [Server(capacity) for capacity in (500, 1000, 4000)]
        self.events = []
        self.event_sequence = 0
        self.algorithm_ns = 0
        self.total = 0
        self.completed = 0
        self.rejected = 0
        self.response_times = []
        self.waiting_times = []
        self.balancer = LoadBalancer(
            self.servers,
            lambda server: server.capacity,
            self.get_tasks,
            self.move_task,
        )

    def timed_call(self, method, *args):
        start = time.perf_counter_ns()
        try:
            return method(*args)
        finally:
            self.algorithm_ns += time.perf_counter_ns() - start

    def get_tasks(self, server):
        tasks = []
        for request in server.queue:
            if request.state == "running":
                remaining = max(
                    0.0,
                    request.length_mi
                    - (self.now - request.start) * server.capacity,
                )
            else:
                remaining = request.length_mi
            tasks.append((request, remaining, request.state))
        return tasks

    def move_task(self, request, source, destination):
        if request.state != "waiting" or request not in source.queue:
            return False
        source.queue.remove(request)
        destination.queue.append(request)
        return True

    def push_event(self, when, kind, payload):
        self.event_sequence += 1
        heapq.heappush(
            self.events, (when, self.event_sequence, kind, payload)
        )

    def start_if_possible(self, server):
        if not server.queue or server.queue[0].state == "running":
            return
        request = server.queue[0]
        request.state = "running"
        request.start = self.now
        self.timed_call(self.balancer.on_request_start, server, request)
        self.push_event(
            self.now + request.length_mi / server.capacity,
            "completion",
            (server, request),
        )

    def generate_arrivals(self):
        # Generate the independent Poisson process and request attributes
        # before simulation; only the current arrival is exposed to the
        # load balancer. Workloads are in million instructions.
        rng = random.Random(42)
        arrival = 0.0
        while True:
            arrival += rng.expovariate(50.0)
            if arrival >= self.duration:
                break
            request = Request(
                arrival,
                rng.uniform(10.0, 100.0),
                rng.randint(1, 10),
            )
            self.push_event(arrival, "arrival", request)

    def run(self):
        self.generate_arrivals()
        while self.events:
            when, _, kind, payload = heapq.heappop(self.events)
            if when > self.duration:
                break
            self.now = when

            if kind == "arrival":
                request = payload
                self.total += 1
                server = self.timed_call(self.balancer.select_server, request)
                if server is None:
                    self.rejected += 1
                    continue
                server.queue.append(request)
                self.start_if_possible(server)
            else:
                server, request = payload
                assert server.queue and server.queue[0] is request
                server.queue.pop(0)
                request.state = "completed"
                self.completed += 1
                self.response_times.append(self.now - request.arrival)
                self.waiting_times.append(request.start - request.arrival)
                # Remove the completed request before the completion callback.
                self.timed_call(
                    self.balancer.on_request_complete, server, request, {}
                )
                # Migrations are atomic and take no simulated time. Start
                # waiting work only after the completion callback finishes.
                for candidate in self.servers:
                    self.start_if_possible(candidate)

        incomplete = self.total - self.completed - self.rejected
        return {
            "scenario": "heterogeneous_servers",
            "metrics": {
                "average_response_time": (
                    sum(self.response_times) / len(self.response_times)
                    if self.response_times else None
                ),
                "p95_response_time": percentile(self.response_times, 0.95),
                "p99_response_time": percentile(self.response_times, 0.99),
                "average_waiting_time": (
                    sum(self.waiting_times) / len(self.waiting_times)
                    if self.waiting_times else None
                ),
                "throughput": self.completed / self.duration,
                "completion_rate": (
                    self.completed / self.total if self.total else None
                ),
                "algorithm_execution_time": self.algorithm_ns / 1_000_000_000,
            },
            "request_counts": {
                "total": self.total,
                "completed": self.completed,
                "failed": 0,
                "rejected": self.rejected,
                "dropped": 0,
                "incomplete": incomplete,
            },
            "assumptions": [
                "The observation window is 100 seconds; arrivals occur before its end and completions at or before its end are counted. No post-window drain is performed.",
                "Interarrival times are exponential with rate 50 requests per second; workload is independently uniform from 10 to 100 million instructions and priority is independently uniform over integers 1 through 10, using seed 42.",
                "Each server has one processing element, its specified constant MIPS capacity, an unlimited FIFO queue, and non-preemptive execution. All requests are ready on arrival.",
                "Individual arrivals use select_server; priority-based batch scheduling is not invoked. Waiting tasks may be migrated by the algorithm's completion callback, without simulated migration cost.",
                "Processing time is remaining million instructions divided by server MIPS. Queue snapshots expose current remaining work, not future arrivals.",
                "Response and waiting statistics include completed requests only; waiting time is arrival to first execution. Percentiles use linear interpolation between adjacent sorted observations.",
                "Throughput is completions during the observation window divided by 100 seconds; completion rate is completions divided by arrivals. Unfinished accepted requests are incomplete.",
                "There are no simulated failures, drops, network delays, or admission limits. Algorithm execution time is measured wall-clock time for scheduling, start, and completion calls, including their callbacks but excluding construction and other simulation work; it does not advance virtual time.",
            ],
        }


if __name__ == "__main__":
    print(json.dumps(Simulation().run(), allow_nan=False))