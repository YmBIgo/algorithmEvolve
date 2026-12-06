
import math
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

    Paired FIFO benchmark plan:
      Run this policy and per-server FIFO with identical recorded arrivals,
      sizes, service behavior, worker capacities, placement decisions, and
      observation horizon. Include a continuously backlogged case with both
      lanes populated. Report completion counts and latency distributions by
      workload size, plus the count and age distribution of unfinished
      requests at the horizon. Report started MI per lane as a diagnostic.
      Measure enqueue and dequeue overhead, including empty polls, with the
      same timing instrumentation and reservation-accounting boundaries for
      both policies; report total overhead, call counts, and per-call costs.
      Keep placement and service costs separate and use paired repetitions.
    """

    def __init__(self, servers, placement=None):
        """Initialize with server objects and an optional placement callable."""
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
        # IDs are retained until start, preventing ambiguous reservations.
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
        """Append a request to its server's FIFO lane.

        ``mi`` is the request's known work in million instructions, as a
        finite int or float in (0, 100]. Values at most 55 use the short lane.
        ``request`` must not be None and must be a distinct object until start.
        Concurrent arrivals must be submitted in their desired serial order.
        """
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
        """Reserve the next request for a free worker, or return None.

        The returned request is removed from the waiting queue and charged
        against its lane's deficit exactly once. Completion does not refund
        credit. An open visit continues across successive free-worker calls.
        """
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
        """Confirm a reservation and record its started MI by lane."""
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
        """Completion does not change deficits or queue order."""
        return None

    def started_mi(self, server):
        """Return (short-lane MI, long-lane MI) started on this server."""
        state = self._states[self._server_index(server)]
        return tuple(state["started_mi"])
