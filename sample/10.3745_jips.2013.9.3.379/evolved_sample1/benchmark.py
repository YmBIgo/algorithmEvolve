import heapq
import itertools
import json
import math
import random
import sys
import time
from collections import deque


class LoadBalancer:
    """two_lane_drr100mi_v1: nonpreemptive, per-server two-lane DRR.

    Placement is independent of scheduling. Pass the existing placement policy
    as ``placement(request)`` to preserve it; it must return an actual object
    from ``servers``. If omitted, placement uses ordinary round robin.

    Execution protocol:
      1. Call select_server(request), then enqueue(server, request, mi).
      2. Whenever a worker on that server is free, call dequeue(server).
         A returned request is reserved for that worker and its MI is charged
         immediately. Start it nonpreemptively and call on_request_start.
      3. Call on_request_complete when execution finishes.

    A reservation must not be cancelled or returned to the queue, and dequeue
    must only be called for a free worker. The caller owns worker-capacity
    accounting. Request objects must be distinct while waiting or reserved.
    These methods must be serialized with respect to one another.
    """

    def __init__(self, servers, placement=None):
        self.servers = list(servers)
        if len({id(server) for server in self.servers}) != len(self.servers):
            raise ValueError("servers must not contain the same object twice")
        if placement is not None and not callable(placement):
            raise TypeError("placement must be callable")

        self._placement = placement
        self._placement_index = 0
        self._server_indices = {
            id(server): index for index, server in enumerate(self.servers)
        }
        self._states = [
            {
                "queues": (deque(), deque()),
                "deficits": [0.0, 0.0],
                "cursor": 0,
                "open": False,
                "started_mi": [0.0, 0.0],
            }
            for _ in self.servers
        ]
        self._waiting_or_reserved = set()
        self._reservations = {}

    def _server_index(self, server):
        index = self._server_indices.get(id(server))
        if index is None or self.servers[index] is not server:
            raise ValueError("server is not an available server object")
        return index

    def select_server(self, request):
        if not self.servers:
            return None
        if self._placement is not None:
            server = self._placement(request)
            self._server_index(server)
            return server
        server = self.servers[self._placement_index]
        self._placement_index = (self._placement_index + 1) % len(self.servers)
        return server

    def enqueue(self, server, request, mi):
        index = self._server_index(server)
        if request is None:
            raise ValueError("None is reserved for an empty dequeue")
        if isinstance(mi, bool) or not isinstance(mi, (int, float)):
            raise TypeError("mi must be an int or float")
        if not math.isfinite(mi) or not 0 < mi <= 100:
            raise ValueError("mi must be finite and in (0, 100]")
        request_id = id(request)
        if request_id in self._waiting_or_reserved:
            raise ValueError("request is already waiting or reserved")

        lane = 0 if mi <= 55 else 1
        self._states[index]["queues"][lane].append((request, mi))
        self._waiting_or_reserved.add(request_id)

    def dequeue(self, server):
        index = self._server_index(server)
        state = self._states[index]
        queues = state["queues"]
        deficits = state["deficits"]

        if not queues[0] and not queues[1]:
            deficits[0] = deficits[1] = 0.0
            state["open"] = False
            return None

        while True:
            lane = state["cursor"]
            queue = queues[lane]

            if not queue:
                deficits[lane] = 0.0
                state["open"] = False
                state["cursor"] = 1 - lane
                continue

            if not state["open"]:
                deficits[lane] += 100.0
                state["open"] = True

            request, mi = queue[0]
            if mi > deficits[lane]:
                state["open"] = False
                state["cursor"] = 1 - lane
                continue

            queue.popleft()
            deficits[lane] -= mi
            self._reservations[id(request)] = (index, request, lane, mi)

            if not queue:
                deficits[lane] = 0.0
                state["open"] = False
                state["cursor"] = 1 - lane

            return request

    def on_request_start(self, server, request):
        index = self._server_index(server)
        reservation = self._reservations.get(id(request))
        if (reservation is None or reservation[0] != index
                or reservation[1] is not request):
            raise ValueError("request has no reservation on this server")

        _, _, lane, mi = reservation
        self._states[index]["started_mi"][lane] += mi
        del self._reservations[id(request)]
        self._waiting_or_reserved.remove(id(request))

    def on_request_complete(self, server, request, metrics):
        return None

    def started_mi(self, server):
        state = self._states[self._server_index(server)]
        return tuple(state["started_mi"])


class FIFOControl:
    """Per-server FIFO with the same enqueue/reserve/start protocol."""

    def __init__(self, servers, placement=None):
        self.servers = list(servers)
        self._indices = {id(server): i for i, server in enumerate(self.servers)}
        if len(self._indices) != len(self.servers):
            raise ValueError("servers must be distinct objects")
        self._placement = placement
        self._cursor = 0
        self._queues = [deque() for _ in self.servers]
        self._waiting_or_reserved = set()
        self._reservations = {}
        self._started = [[0.0, 0.0] for _ in self.servers]

    def _index(self, server):
        index = self._indices.get(id(server))
        if index is None or self.servers[index] is not server:
            raise ValueError("unknown server")
        return index

    def select_server(self, request):
        if not self.servers:
            return None
        if self._placement is not None:
            server = self._placement(request)
            self._index(server)
            return server
        server = self.servers[self._cursor]
        self._cursor = (self._cursor + 1) % len(self.servers)
        return server

    def enqueue(self, server, request, mi):
        index = self._index(server)
        if request is None:
            raise ValueError("None is reserved for an empty dequeue")
        if isinstance(mi, bool) or not isinstance(mi, (int, float)):
            raise TypeError("mi must be an int or float")
        if not math.isfinite(mi) or not 0 < mi <= 100:
            raise ValueError("mi must be finite and in (0, 100]")
        request_id = id(request)
        if request_id in self._waiting_or_reserved:
            raise ValueError("request is already waiting or reserved")
        self._queues[index].append((request, mi))
        self._waiting_or_reserved.add(request_id)

    def dequeue(self, server):
        index = self._index(server)
        if not self._queues[index]:
            return None
        request, mi = self._queues[index].popleft()
        self._reservations[id(request)] = (index, request, mi)
        return request

    def on_request_start(self, server, request):
        index = self._index(server)
        reservation = self._reservations.get(id(request))
        if (reservation is None or reservation[0] != index
                or reservation[1] is not request):
            raise ValueError("request has no reservation on this server")
        mi = reservation[2]
        self._started[index][0 if mi <= 55 else 1] += mi
        del self._reservations[id(request)]
        self._waiting_or_reserved.remove(id(request))

    def on_request_complete(self, server, request, metrics):
        return None

    def started_mi(self, server):
        return tuple(self._started[self._index(server)])


class OriginalAffinityRoundRobin:
    """Baseline placement: idle home if available, otherwise round robin."""

    def __init__(self, servers):
        self.servers = list(servers)
        self.indices = {id(server): i for i, server in enumerate(self.servers)}
        self.cursor = 0
        self.homes = {}
        self.outstanding = [0] * len(self.servers)

    def select_server(self, request):
        home = self.homes.get(request["userbase"])
        if home is not None and self.outstanding[home] == 0:
            index = home
        else:
            index = self.cursor
            self.cursor = (self.cursor + 1) % len(self.servers)
        self.homes[request["userbase"]] = index
        self.outstanding[index] += 1
        return self.servers[index]

    def on_request_complete(self, server):
        index = self.indices[id(server)]
        if self.outstanding[index] <= 0:
            raise RuntimeError("baseline placement reservation underflow")
        self.outstanding[index] -= 1


class Server:
    def __init__(self, mips):
        self.mips = mips
        self.current = None


def generate_workload():
    rng = random.Random(42)
    schedule = ((0.0, 30.0, 3.0), (30.0, 60.0, 100.0),
                (60.0, 100.0, 3.0))
    workload = []
    for start, end, rate in schedule:
        arrival = start
        while True:
            arrival += rng.expovariate(rate)
            if arrival >= end:
                break
            workload.append((
                arrival,
                rng.randrange(100),
                rng.uniform(10.0, 100.0),
                rng.randint(1, 10),
            ))
    return workload


def mean(values):
    return sum(values) / len(values) if values else None


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def size_band(mi):
    return 0 if mi <= 40.0 else 1 if mi <= 70.0 else 2


def simulate(policy_class, workload, horizon, recorded_placement=None):
    servers = [Server(1000.0) for _ in range(3)]
    indices = {id(server): i for i, server in enumerate(servers)}
    discovered = [None] * len(workload)

    if recorded_placement is None:
        baseline = OriginalAffinityRoundRobin(servers)
        placement = baseline.select_server
    else:
        baseline = None

        def placement(request):
            index = recorded_placement[request["id"]]
            if index is None or not 0 <= index < len(servers):
                raise RuntimeError("invalid recorded placement")
            return servers[index]

    policy = policy_class(servers, placement=placement)
    events = []
    sequence = itertools.count()
    requests = []
    for request_id, (arrival, userbase, mi, priority) in enumerate(workload):
        if not 0 <= arrival < horizon:
            raise ValueError("workload arrival outside observation window")
        request = {
            "id": request_id,
            "arrival": arrival,
            "userbase": userbase,
            "mi": mi,
            "priority": priority,
            "status": "pending",
            "start": None,
        }
        requests.append(request)
        heapq.heappush(events, (arrival, 1, next(sequence), None, request))

    operations = ("select_server", "enqueue", "dequeue",
                  "on_request_start", "on_request_complete")
    elapsed_ns = {name: 0 for name in operations}
    calls = {name: 0 for name in operations}
    empty_polls = 0
    responses = []
    waits = []
    band_responses = [[], [], []]
    band_waits = [[], [], []]

    def timed(name, *args):
        before = time.perf_counter_ns()
        try:
            return getattr(policy, name)(*args)
        finally:
            elapsed_ns[name] += time.perf_counter_ns() - before
            calls[name] += 1

    def start_next(server, now):
        nonlocal empty_polls
        if server.current is not None:
            return
        request = timed("dequeue", server)
        if request is None:
            empty_polls += 1
            return
        if request["status"] != "waiting":
            raise RuntimeError("dequeued request is not waiting")
        timed("on_request_start", server, request)
        request["status"] = "running"
        request["start"] = now
        server.current = request
        finish = now + request["mi"] / server.mips
        heapq.heappush(events, (finish, 0, next(sequence), server, request))

    while events:
        now, event_type, _, server, request = heapq.heappop(events)
        if now > horizon:
            break
        if event_type == 1:
            server = timed("select_server", request)
            if server is None or id(server) not in indices:
                raise RuntimeError("placement did not return a managed server")
            discovered[request["id"]] = indices[id(server)]
            timed("enqueue", server, request, request["mi"])
            request["status"] = "waiting"
            start_next(server, now)
        else:
            if server.current is not request or request["status"] != "running":
                raise RuntimeError("completion does not match running request")
            response = now - request["arrival"]
            waiting = request["start"] - request["arrival"]
            timed("on_request_complete", server, request, {
                "response_time": response, "waiting_time": waiting
            })
            if baseline is not None:
                baseline.on_request_complete(server)
            request["status"] = "completed"
            responses.append(response)
            waits.append(waiting)
            band = size_band(request["mi"])
            band_responses[band].append(response)
            band_waits[band].append(waiting)
            server.current = None
            start_next(server, now)

    if any(index is None for index in discovered):
        raise RuntimeError("not all workload arrivals were processed")

    incomplete_requests = [
        request for request in requests
        if request["status"] in ("waiting", "running")
    ]
    if any(request["status"] == "pending" for request in requests):
        raise RuntimeError("unprocessed arrival at horizon")
    completed = len(responses)
    incomplete = len(incomplete_requests)
    total = len(requests)
    if total != completed + incomplete:
        raise RuntimeError("request accounting invariant violated")

    if baseline is not None and sum(baseline.outstanding) != incomplete:
        raise RuntimeError("baseline placement reservation accounting failed")
    waiting_count = sum(r["status"] == "waiting" for r in requests)
    if len(policy._waiting_or_reserved) != waiting_count:
        raise RuntimeError("queue reservation accounting failed")
    if policy._reservations:
        raise RuntimeError("unconfirmed dequeue reservation")
    if sum(server.current is not None for server in servers) != sum(
        r["status"] == "running" for r in requests
    ):
        raise RuntimeError("worker accounting failed")

    metrics = {
        "average_response_time": mean(responses),
        "p95_response_time": percentile(responses, 0.95),
        "p99_response_time": percentile(responses, 0.99),
        "average_waiting_time": mean(waits),
        "throughput": completed / horizon,
        "completion_rate": completed / total if total else None,
        "algorithm_execution_time": sum(elapsed_ns.values()) / 1e9,
    }
    counts = {
        "total": total,
        "completed": completed,
        "failed": 0,
        "rejected": 0,
        "dropped": 0,
        "incomplete": incomplete,
    }

    fairness = {}
    labels = ("at_most_40_mi", "over_40_to_70_mi", "over_70_mi")
    for band, label in enumerate(labels):
        members = [r for r in requests if size_band(r["mi"]) == band]
        unfinished = [r for r in members if r["status"] != "completed"]
        ages = [horizon - r["arrival"] for r in unfinished]
        n_completed = len(band_responses[band])
        if len(members) != n_completed + len(unfinished):
            raise RuntimeError("size-band accounting failed")
        fairness[label] = {
            "total": len(members),
            "completed": n_completed,
            "incomplete": len(unfinished),
            "completion_rate": n_completed / len(members) if members else None,
            "average_response_time": mean(band_responses[band]),
            "p95_response_time": percentile(band_responses[band], 0.95),
            "p99_response_time": percentile(band_responses[band], 0.99),
            "average_waiting_time": mean(band_waits[band]),
            "unfinished_average_age": mean(ages),
            "unfinished_p95_age": percentile(ages, 0.95),
            "unfinished_maximum_age": max(ages) if ages else None,
        }

    ages = [horizon - r["arrival"] for r in incomplete_requests]
    scheduling_names = ("enqueue", "dequeue", "on_request_start",
                        "on_request_complete")
    scheduling_ns = sum(elapsed_ns[name] for name in scheduling_names)
    scheduling_calls = sum(calls[name] for name in scheduling_names)
    overhead = {
        "scheduling_seconds": scheduling_ns / 1e9,
        "scheduling_calls": scheduling_calls,
        "scheduling_seconds_per_call": (
            scheduling_ns / 1e9 / scheduling_calls if scheduling_calls else None
        ),
        "empty_dequeue_polls": empty_polls,
        "placement_seconds": elapsed_ns["select_server"] / 1e9,
        "placement_calls": calls["select_server"],
        "operations": {
            name: {
                "calls": calls[name],
                "seconds": elapsed_ns[name] / 1e9,
                "seconds_per_call": (
                    elapsed_ns[name] / 1e9 / calls[name] if calls[name] else None
                ),
            }
            for name in operations
        },
    }
    started = [0.0, 0.0]
    for server in servers:
        lane_mi = policy.started_mi(server)
        started[0] += lane_mi[0]
        started[1] += lane_mi[1]

    additional = {
        "workload_size_fairness": fairness,
        "unfinished_request_ages": {
            "count": len(ages),
            "average": mean(ages),
            "p95": percentile(ages, 0.95),
            "maximum": max(ages) if ages else None,
        },
        "started_mi_by_lane": {
            "at_most_55_mi": started[0],
            "over_55_mi": started[1],
        },
        "overhead": overhead,
    }
    return metrics, counts, additional, discovered


def paired_experiment(workload, horizon):
    # The discovery run records baseline FIFO placement without exposing
    # future requests or future decisions to either measured scheduler.
    _, _, _, placement = simulate(FIFOControl, workload, horizon)
    fifo_metrics, fifo_counts, fifo_extra, fifo_placement = simulate(
        FIFOControl, workload, horizon, placement
    )
    drr_metrics, drr_counts, drr_extra, drr_placement = simulate(
        LoadBalancer, workload, horizon, placement
    )
    if fifo_placement != placement or drr_placement != placement:
        raise RuntimeError("paired placement replay mismatch")
    return {
        "fifo": {
            "metrics": fifo_metrics,
            "request_counts": fifo_counts,
            "additional_metrics": fifo_extra,
        },
        "two_lane_drr100mi_v1": {
            "metrics": drr_metrics,
            "request_counts": drr_counts,
            "additional_metrics": drr_extra,
        },
    }


def test_scheduler():
    server = object()
    policy = LoadBalancer([server])
    short1, short2, long1 = object(), object(), object()
    policy.enqueue(server, long1, 90.0)
    policy.enqueue(server, short1, 50.0)
    policy.enqueue(server, short2, 50.0)
    for expected in (short1, short2, long1):
        selected = policy.dequeue(server)
        if selected is not expected:
            raise RuntimeError("DRR lane ordering or credit accounting failed")
        policy.on_request_start(server, selected)
        policy.on_request_complete(server, selected, {})
    if policy.dequeue(server) is not None:
        raise RuntimeError("empty DRR queue returned work")
    if policy.started_mi(server) != (100.0, 90.0):
        raise RuntimeError("DRR started MI accounting failed")

    policy = LoadBalancer([server])
    shorts = [object() for _ in range(6)]
    long_request = object()
    for request in shorts:
        policy.enqueue(server, request, 50.0)
    policy.enqueue(server, long_request, 90.0)
    for expected in (shorts[0], shorts[1], long_request):
        selected = policy.dequeue(server)
        if selected is not expected:
            raise RuntimeError("DRR starvation-protection rotation failed")
        policy.on_request_start(server, selected)


def main():
    test_scheduler()
    workload = generate_workload()
    paired = paired_experiment(workload, 100.0)

    # Additional, separate backlogged experiment: both lanes begin populated
    # on every server and remain populated throughout this short horizon.
    backlogged = [
        (0.0, i, 20.0 if (i // 3) % 2 == 0 else 90.0, 1)
        for i in range(600)
    ]
    backlogged_pair = paired_experiment(backlogged, 3.0)
    for policy_result in backlogged_pair.values():
        for label in ("at_most_40_mi", "over_70_mi"):
            if policy_result["additional_metrics"]["workload_size_fairness"][
                label
            ]["incomplete"] <= 0:
                raise RuntimeError("backlogged test did not retain both lanes")

    treatment = paired["two_lane_drr100mi_v1"]
    result = {
        "scenario": "bursty_traffic",
        "metrics": treatment["metrics"],
        "request_counts": treatment["request_counts"],
        "assumptions": [
            "The observation window is 0 to 100 seconds; completions at 100 count, with no post-window drain.",
            "Seed 42 generates independent Poisson arrivals in the specified rate intervals.",
            "Userbase is uniform over 0 to 99, workload is uniform over 10 to 100 MI, and priority is uniform over 1 to 10.",
            "Three 1000-MIPS servers each have one nonpreemptive worker and an unlimited queue; priority is unused.",
            "Service time is workload divided by MIPS; there are no failures, drops, network delays, or migration.",
            "Baseline FIFO affinity-then-RR placement is recorded and replayed identically; completions precede equal-time arrivals.",
            "Latency and waiting use completed requests only; percentiles use linear interpolation.",
            "Throughput is completions per 100 seconds; completion rate uses all generated requests.",
            "Algorithm timing covers placement and queue operations and callbacks, excluding simulation and service time.",
            "The paired FIFO comparison and separate backlogged experiment are reported on standard error.",
        ],
    }
    report = {
        "policy_identity": (
            "two_lane_drr100mi_v1; not two-miss remapping or three-band aging"
        ),
        "primary_paired_comparison": paired,
        "additional_backlogged_experiment": {
            "description": (
                "600 simultaneous arrivals, 20 or 90 MI, three 1000-MIPS "
                "workers, three-second horizon; both lanes initially "
                "backlogged on each server."
            ),
            "paired_comparison": backlogged_pair,
        },
        "measurement_notes": (
            "One paired repetition per experiment. Scheduling timing includes "
            "enqueue, dequeue including empty polls, start and completion "
            "callbacks; placement is timed separately. Timing does not advance "
            "virtual time. Unfinished ages include waiting and running work."
        ),
    }
    sys.stderr.write(json.dumps(report, allow_nan=False) + "\n")
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()