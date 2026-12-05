import argparse
import heapq
import json
import math
import random
import time
from collections import deque
from collections.abc import Mapping


class LoadBalancer:
    """Smooth weighted routing with per-server deficit-rotation queues."""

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
            raise ValueError(
                "server IDs must be hashable and mutually orderable"
            ) from exc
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
        i = self._server_index(server)
        if self._running[i] is None or self._running[i][0] is not request:
            raise ValueError("request was not dispatched on this server")

    def on_request_complete(self, server, request, metrics):
        i = self._server_index(server)
        if self._running[i] is None or self._running[i][0] is not request:
            raise ValueError("request is not running on this server")
        self._running[i] = None


def make_trace():
    rng = random.Random(42)
    arrival_times = []
    for start, end, rate in (
        (0.0, 30.0, 3.0),
        (30.0, 60.0, 100.0),
        (60.0, 100.0, 3.0),
    ):
        current = start
        while True:
            current += rng.expovariate(rate)
            if current >= end:
                break
            arrival_times.append(current)

    trace = []
    for index, arrival in enumerate(arrival_times):
        work = rng.uniform(10.0, 100.0)
        priority = rng.randint(1, 10)
        trace.append((arrival, work, index, priority))
    return trace


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def in_band(work, band):
    if band == "all":
        return True
    if band == "0-10":
        return 0.0 <= work < 10.0
    if band == "10-40":
        return 10.0 <= work < 40.0
    if band == "40-70":
        return 40.0 <= work < 70.0
    if band == "70+":
        return work >= 70.0
    raise ValueError("unknown work band")


def simulate(trace, policy, horizon=100.0):
    servers = [0, 1, 2]
    speeds = [1000.0, 1000.0, 1000.0]
    balancer = LoadBalancer(servers, speeds, policy=policy)
    records = []
    completions = []
    next_arrival = 0
    sequence = 0
    scheduler_ns = 0

    while True:
        arrival_time = (
            trace[next_arrival][0]
            if next_arrival < len(trace) and trace[next_arrival][0] < horizon
            else math.inf
        )
        completion_time = completions[0][0] if completions else math.inf
        now = min(arrival_time, completion_time)
        if now > horizon or now == math.inf:
            break

        while completions and completions[0][0] == now:
            _, _, server_index, request = heapq.heappop(completions)
            request["completed"] = now
            balancer.on_request_complete(servers[server_index], request, None)

        while (
            next_arrival < len(trace)
            and trace[next_arrival][0] == now
            and now < horizon
        ):
            arrival, work, ordinal, priority = trace[next_arrival]
            request = {
                "arrival": arrival,
                "work_mi": work,
                "ordinal": ordinal,
                "priority": priority,
                "start": None,
                "completed": None,
                "server_index": None,
            }
            before = time.perf_counter_ns()
            server = balancer.select_server(request)
            scheduler_ns += time.perf_counter_ns() - before
            if server is None:
                raise RuntimeError("no server available for an arrival")
            request["server_index"] = balancer._server_index(server)
            records.append(request)
            next_arrival += 1

        for server_index, server in enumerate(servers):
            if balancer._running[server_index] is not None:
                continue
            before = time.perf_counter_ns()
            request = balancer.dispatch(server)
            scheduler_ns += time.perf_counter_ns() - before
            if request is None:
                continue
            request["start"] = now
            balancer.on_request_start(server, request)
            finish = now + request["work_mi"] / speeds[server_index]
            sequence += 1
            heapq.heappush(
                completions, (finish, sequence, server_index, request)
            )

    if any(item[0] < horizon for item in trace[next_arrival:]):
        raise RuntimeError("an arrival before the horizon was not processed")
    return records, scheduler_ns


def benchmark(policy, band):
    horizon = 100.0
    trace = make_trace()
    results = {
        name: simulate(trace, name, horizon)
        for name in ("deficit", "fifo")
    }

    deficit_records = results["deficit"][0]
    fifo_records = results["fifo"][0]
    if len(deficit_records) != len(fifo_records) or any(
        left["ordinal"] != right["ordinal"]
        or left["server_index"] != right["server_index"]
        for left, right in zip(deficit_records, fifo_records)
    ):
        raise RuntimeError("matched policies did not receive identical routing")

    records, scheduler_ns = results[policy]
    completed = [r for r in records if r["completed"] is not None]
    selected = [r for r in completed if in_band(r["work_mi"], band)]
    responses = [r["completed"] - r["arrival"] for r in selected]
    waits = [r["start"] - r["arrival"] for r in selected]

    total = len(records)
    completed_count = len(completed)
    failed = rejected = dropped = 0
    incomplete = total - completed_count
    if total != completed_count + failed + rejected + dropped + incomplete:
        raise RuntimeError("request accounting invariant violated")

    return {
        "scenario": "bursty_traffic",
        "metrics": {
            "average_response_time": (
                math.fsum(responses) / len(responses) if responses else None
            ),
            "p95_response_time": percentile(responses, 0.95),
            "p99_response_time": percentile(responses, 0.99),
            "average_waiting_time": (
                math.fsum(waits) / len(waits) if waits else None
            ),
            "throughput": completed_count / horizon,
            "completion_rate": completed_count / total if total else None,
            "algorithm_execution_time": scheduler_ns / 1_000_000_000.0,
        },
        "request_counts": {
            "total": total,
            "completed": completed_count,
            "failed": failed,
            "rejected": rejected,
            "dropped": dropped,
            "incomplete": incomplete,
        },
        "assumptions": [
            "The supplied seed-42 generator and its random draw order generate one trace shared by both policies.",
            "Three 1000-MIPS servers use unlimited nonpreemptive queues; generated priorities do not affect scheduling.",
            "Both policies use speed-weighted smooth round robin; ties follow server order.",
            "Deficit lanes split at 40 MI and receive 55 MI per visit; FIFO uses one queue per server.",
            "Completions precede equal-time arrivals, then idle servers dispatch in server order.",
            "Arrivals at 100 seconds are excluded; completions at 100 seconds are included.",
            "Selected policy: " + policy + "; use --policy to select the matched comparator.",
            "Latency covers completed requests in band " + band + " MI; use --band to select another band.",
            "Counts and throughput cover all arrivals; percentiles use linear interpolation.",
            "Scheduler wall time covers routing, insertion and idle-server dispatch; it does not advance simulation time.",
        ],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", choices=("deficit", "fifo"), default="deficit")
    parser.add_argument(
        "--band",
        choices=("all", "0-10", "10-40", "40-70", "70+"),
        default="all",
    )
    args = parser.parse_args()
    print(json.dumps(benchmark(args.policy, args.band), allow_nan=False))


if __name__ == "__main__":
    main()