
import heapq
import math
import time
from collections import deque
from collections.abc import Mapping


class LoadBalancer:
    """Smooth weighted routing with per-server deficit-rotation queues.

    servers must have unique, mutually orderable IDs. A server's ID is its
    ``id`` mapping entry or attribute, or the server itself if neither exists.

    speeds, when supplied, is a sequence of positive MIPS values corresponding
    to servers. Otherwise each server must provide ``speed_mips`` as a mapping
    entry or attribute. No speed is inferred from the server ID.

    policy may be "deficit" (the proposed policy) or "fifo" (the matched
    comparator). select_server both routes and enqueues a request. Requests must
    provide positive finite ``work_mi`` as a mapping entry or attribute.

    The caller controls simulated time: process all completions, then all
    same-time arrivals in input order, then call dispatch for idle servers.
    dispatch returns the next request and marks it running. Completion must be
    reported through on_request_complete before that server can dispatch again.
    """

    def __init__(self, servers, speeds=None, policy="deficit", measure=False):
        self.servers = list(servers)
        if policy not in ("deficit", "fifo"):
            raise ValueError("policy must be 'deficit' or 'fifo'")
        self.policy = policy
        self.measure = bool(measure)
        self.overhead_ns = {"routing": 0, "insertion": 0, "dispatch": 0}

        self._ids = [self._server_id(server) for server in self.servers]
        try:
            self._index = {server_id: i for i, server_id in enumerate(self._ids)}
            ordered = sorted(self._ids)
        except TypeError as exc:
            raise ValueError("server IDs must be hashable and mutually orderable") from exc
        if len(self._index) != len(self._ids):
            raise ValueError("server IDs must be unique")
        ranks = {server_id: rank for rank, server_id in enumerate(ordered)}
        self._ranks = [ranks[server_id] for server_id in self._ids]

        if speeds is None:
            speeds = [self._field(server, "speed_mips") for server in self.servers]
        self.speeds = [float(speed) for speed in speeds]
        if len(self.speeds) != len(self.servers):
            raise ValueError("speeds must correspond one-to-one with servers")
        if any(not math.isfinite(speed) or speed <= 0 for speed in self.speeds):
            raise ValueError("server speeds must be positive and finite")
        self._total_speed = sum(self.speeds)
        if not math.isfinite(self._total_speed):
            raise ValueError("total speed must be finite")

        self._credits = [0.0] * len(self.servers)
        self._queues = [[deque(), deque()] for _ in self.servers]
        self._deficits = [[0.0, 0.0] for _ in self.servers]
        self._cursor = [0] * len(self.servers)
        self._visit_open = [False] * len(self.servers)
        self._running = [None] * len(self.servers)

    @staticmethod
    def _field(obj, name):
        if isinstance(obj, Mapping):
            return obj[name]
        return getattr(obj, name)

    @staticmethod
    def _server_id(server):
        if isinstance(server, Mapping) and "id" in server:
            return server["id"]
        return getattr(server, "id", server)

    @classmethod
    def _work(cls, request):
        work = float(cls._field(request, "work_mi"))
        if not math.isfinite(work) or work <= 0:
            raise ValueError("request work_mi must be positive and finite")
        return work

    def _server_index(self, server):
        try:
            return self._index[self._server_id(server)]
        except (KeyError, TypeError) as exc:
            raise ValueError("unknown server") from exc

    def select_server(self, request):
        """Route and enqueue request; return its server, or None if unavailable."""
        if not self.servers:
            return None

        started = time.perf_counter_ns() if self.measure else 0
        work = self._work(request)
        for i, speed in enumerate(self.speeds):
            self._credits[i] += speed
        winner = max(
            range(len(self.servers)),
            key=lambda i: (self._credits[i], -self._ranks[i]),
        )
        self._credits[winner] -= self._total_speed
        if self.measure:
            now = time.perf_counter_ns()
            self.overhead_ns["routing"] += now - started
            started = now

        lane = 0 if self.policy == "fifo" or work < 40.0 else 1
        self._queues[winner][lane].append((request, work))
        if self.measure:
            self.overhead_ns["insertion"] += time.perf_counter_ns() - started
        return self.servers[winner]

    def dispatch(self, server):
        """Start and return the next queued request on an idle server, or None."""
        started = time.perf_counter_ns() if self.measure else 0
        try:
            i = self._server_index(server)
            if self._running[i] is not None:
                raise ValueError("server already has a running request")

            queues = self._queues[i]
            if self.policy == "fifo":
                if not queues[0]:
                    return None
                entry = queues[0].popleft()
                self._running[i] = entry
                return entry[0]

            if not queues[0] and not queues[1]:
                return None

            while True:
                lane = self._cursor[i]
                queue = queues[lane]
                if not queue:
                    self._deficits[i][lane] = 0.0
                    self._visit_open[i] = False
                    self._cursor[i] = 1 - lane
                    continue

                if not self._visit_open[i]:
                    self._deficits[i][lane] += 55.0
                    self._visit_open[i] = True

                if queue[0][1] <= self._deficits[i][lane]:
                    entry = queue.popleft()
                    self._deficits[i][lane] -= entry[1]
                    self._running[i] = entry
                    if not queue:
                        self._deficits[i][lane] = 0.0
                        self._visit_open[i] = False
                        self._cursor[i] = 1 - lane
                    return entry[0]

                self._visit_open[i] = False
                self._cursor[i] = 1 - lane
        finally:
            if self.measure:
                self.overhead_ns["dispatch"] += time.perf_counter_ns() - started

    def on_request_start(self, server, request):
        """Confirm a start already performed by dispatch."""
        i = self._server_index(server)
        if self._running[i] is None or self._running[i][0] is not request:
            raise ValueError("request was not dispatched on this server")

    def on_request_complete(self, server, request, metrics):
        """Release the worker; metrics do not alter routing or scheduling."""
        i = self._server_index(server)
        if self._running[i] is None or self._running[i][0] is not request:
            raise ValueError("request is not running on this server")
        self._running[i] = None

    @classmethod
    def benchmark(cls, servers, speeds, trace, horizon_s=100.0):
        """Run both policies on the supplied identical trace.

        trace is an iterable of mappings with ``time_s`` and ``work_mi``.
        Times are seconds and work is MI. Input order breaks arrival-time ties.
        Arrivals at the horizon are excluded; completions at it are included.
        Percentiles use the nearest-rank definition. Scheduler wall times are
        measured in nanoseconds and are not charged to simulated time.
        """
        servers = list(servers)
        speeds = None if speeds is None else list(speeds)
        horizon = float(horizon_s)
        if not math.isfinite(horizon) or horizon <= 0:
            raise ValueError("horizon_s must be positive and finite")

        arrivals = []
        for order, item in enumerate(trace):
            arrival = float(item["time_s"])
            work = float(item["work_mi"])
            if not math.isfinite(arrival) or arrival < 0:
                raise ValueError("arrival times must be finite and nonnegative")
            if not math.isfinite(work) or work <= 0:
                raise ValueError("work_mi must be positive and finite")
            if arrival < horizon:
                arrivals.append((arrival, order, work))
        arrivals.sort(key=lambda entry: (entry[0], entry[1]))

        def band(work):
            if work < 40.0:
                return "[10,40)" if work >= 10.0 else "[0,10)"
            return "[40,70)" if work < 70.0 else "[70,infinity)"

        def summary(values):
            if not values:
                return {"mean": None, "p95": None, "p99": None}
            values = sorted(values)
            n = len(values)
            return {
                "mean": sum(values) / n,
                "p95": values[math.ceil(0.95 * n) - 1],
                "p99": values[math.ceil(0.99 * n) - 1],
            }

        results = {}
        for policy in ("deficit", "fifo"):
            balancer = cls(servers, speeds, policy=policy, measure=True)
            if arrivals and not servers:
                raise ValueError("at least one server is required for arrivals")

            records = []
            events = []
            next_arrival = 0
            served = {"short": 0.0, "long": 0.0}

            while True:
                next_time = (
                    arrivals[next_arrival][0]
                    if next_arrival < len(arrivals)
                    else math.inf
                )
                completion_time = events[0][0] if events else math.inf
                now = min(next_time, completion_time)
                if now > horizon or now == math.inf:
                    break

                while events and events[0][0] == now:
                    _, i, record = heapq.heappop(events)
                    balancer.on_request_complete(servers[i], record, None)
                    record["completion_s"] = now
                    served["short" if record["work_mi"] < 40 else "long"] += (
                        record["work_mi"]
                    )

                while next_arrival < len(arrivals) and arrivals[next_arrival][0] == now:
                    arrival, _, work = arrivals[next_arrival]
                    record = {
                        "time_s": arrival,
                        "work_mi": work,
                        "start_s": None,
                        "completion_s": None,
                        "server_index": None,
                    }
                    server = balancer.select_server(record)
                    record["server_index"] = balancer._server_index(server)
                    records.append(record)
                    next_arrival += 1

                for i, server in enumerate(servers):
                    if balancer._running[i] is None:
                        record = balancer.dispatch(server)
                        if record is not None:
                            record["start_s"] = now
                            balancer.on_request_start(server, record)
                            finish = now + record["work_mi"] / balancer.speeds[i]
                            heapq.heappush(events, (finish, i, record))

            for i, entry in enumerate(balancer._running):
                if entry is not None:
                    record, work = entry
                    processed = min(
                        work, max(0.0, (horizon - record["start_s"]) * balancer.speeds[i])
                    )
                    served["short" if work < 40 else "long"] += processed

            def report(group):
                completed = [r for r in group if r["completion_s"] is not None]
                unfinished = [r for r in group if r["completion_s"] is None]
                queued = [r for r in unfinished if r["start_s"] is None]
                running = [r for r in unfinished if r["start_s"] is not None]
                remaining = sum(r["work_mi"] for r in queued)
                for r in running:
                    speed = balancer.speeds[r["server_index"]]
                    remaining += max(
                        0.0, r["work_mi"] - (horizon - r["start_s"]) * speed
                    )
                ages = [horizon - r["time_s"] for r in unfinished]
                return {
                    "arrivals": len(group),
                    "completed": len(completed),
                    "queued": len(queued),
                    "running": len(running),
                    "unfinished": len(unfinished),
                    "remaining_mi": remaining,
                    "oldest_unfinished_age_s": max(ages) if ages else None,
                    "mean_unfinished_age_s": sum(ages) / len(ages) if ages else None,
                    "wait_s": summary(
                        [r["start_s"] - r["time_s"] for r in completed]
                    ),
                    "response_s": summary(
                        [r["completion_s"] - r["time_s"] for r in completed]
                    ),
                }

            labels = ["[10,40)", "[40,70)", "[70,infinity)"]
            if any(r["work_mi"] < 10.0 for r in records):
                labels.insert(0, "[0,10)")
            results[policy] = {
                "overall": report(records),
                "work_bands": {
                    label: report([r for r in records if band(r["work_mi"]) == label])
                    for label in labels
                },
                "served_mi_by_lane": served,
                "scheduler_overhead_ns": dict(balancer.overhead_ns),
            }
        return results
