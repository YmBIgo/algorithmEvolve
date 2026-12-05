import heapq
import json
import math
import random
import time


class LoadBalancer:
    """
    Improved weighted round-robin scheduling for single-PE VMs and tasks.

    The caller enqueues each selected request before the next scheduling call,
    removes completed requests before invoking on_request_complete, and
    serializes calls and queue changes.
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
        return None

    def on_request_complete(self, server, request, metrics):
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
    __slots__ = ("arrival", "length_mi", "priority", "start")

    def __init__(self, arrival, length_mi, priority):
        self.arrival = arrival
        self.length_mi = length_mi
        self.priority = priority
        self.start = None


class Server:
    __slots__ = ("capacity", "queue")

    def __init__(self, capacity):
        self.capacity = capacity
        self.queue = []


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
    servers = [Server(1000.0) for _ in range(3)]

    # Arrivals are generated independently of scheduling and are not exposed
    # to the balancer before their arrival times.
    events = []
    sequence = 0
    arrival_time = 0.0
    total = 0
    while True:
        arrival_time += rng.expovariate(arrival_rate)
        if arrival_time >= duration:
            break
        request = Request(
            arrival_time, rng.uniform(10.0, 100.0), rng.randint(1, 10)
        )
        heapq.heappush(events, (arrival_time, sequence, "arrival", request, None))
        sequence += 1
        total += 1

    now = 0.0
    algorithm_ns = 0
    responses = []
    waits = []
    rejected = 0

    def get_tasks(server):
        snapshot = []
        for request in server.queue:
            if request.start is None:
                snapshot.append((request, request.length_mi, "waiting"))
            else:
                remaining = max(
                    0.0,
                    request.length_mi - (now - request.start) * server.capacity,
                )
                snapshot.append((request, remaining, "running"))
        return snapshot

    def move_task(request, source, destination):
        # Only waiting tasks can move, and the destination must be idle.
        if request.start is not None or destination.queue:
            return False
        try:
            source.queue.remove(request)
        except ValueError:
            return False
        destination.queue.append(request)
        return True

    balancer = LoadBalancer(
        servers, lambda server: server.capacity, get_tasks, move_task
    )

    def timed_call(function, *args):
        nonlocal algorithm_ns
        started = time.perf_counter_ns()
        try:
            return function(*args)
        finally:
            algorithm_ns += time.perf_counter_ns() - started

    def start_idle_servers():
        nonlocal sequence
        for server in servers:
            if server.queue and server.queue[0].start is None:
                request = server.queue[0]
                request.start = now
                timed_call(balancer.on_request_start, server, request)
                finish = now + request.length_mi / server.capacity
                heapq.heappush(
                    events, (finish, sequence, "completion", request, server)
                )
                sequence += 1

    # Each server is a non-preemptive, single-processing-element FCFS queue.
    # Completion callbacks run after removal and before idle servers restart.
    while events:
        event_time, _, kind, request, server = heapq.heappop(events)
        if event_time > duration:
            break
        now = event_time
        if kind == "arrival":
            selected = timed_call(balancer.select_server, request)
            if selected is None:
                rejected += 1
            else:
                selected.queue.append(request)
                start_idle_servers()
        else:
            if not server.queue or server.queue[0] is not request:
                raise RuntimeError("Inconsistent completion event")
            server.queue.pop(0)
            responses.append(now - request.arrival)
            waits.append(request.start - request.arrival)
            timed_call(balancer.on_request_complete, server, request, {})
            start_idle_servers()

    completed = len(responses)
    incomplete = total - completed - rejected
    result = {
        "scenario": "high_load",
        "metrics": {
            "average_response_time": (
                sum(responses) / completed if completed else None
            ),
            "p95_response_time": percentile(responses, 0.95),
            "p99_response_time": percentile(responses, 0.99),
            "average_waiting_time": sum(waits) / completed if completed else None,
            "throughput": completed / duration,
            "completion_rate": completed / total if total else None,
            "algorithm_execution_time": algorithm_ns / 1_000_000_000.0,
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
            "Virtual-time observation covers arrivals in [0, 100) and completions through 100 seconds; unfinished requests are incomplete and the queues are not drained.",
            "Interarrival times are exponential with rate 100 requests per second; a seed-42 Python random generator also produces independent uniform continuous workloads in [10, 100] million instructions and uniform integer priorities from 1 to 10.",
            "Three identical single-processing-element servers each run at 1000 MIPS with unlimited FCFS queues, no failures, and non-preemptive execution.",
            "Individual arrivals are scheduled immediately using select_server; priorities are generated but do not affect individual scheduling or FCFS execution.",
            "Running-task remaining work is calculated from elapsed virtual service time; waiting-task migration is instantaneous and only targets an idle server.",
            "After each completion the task is removed, the completion callback can migrate waiting tasks, and then idle servers start their next tasks.",
            "Response and waiting statistics include completed requests only; waiting is arrival to first service start. Percentiles use linear interpolation at index (n-1)*p.",
            "Throughput is completed requests divided by the 100-second observation window; completion rate is completed divided by arrivals.",
            "Algorithm execution time is measured wall-clock time inside selection, start, and completion calls, including their callbacks; it is not charged to virtual simulation time.",
        ],
    }
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()