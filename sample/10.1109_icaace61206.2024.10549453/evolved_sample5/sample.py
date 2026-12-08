
from collections.abc import Mapping
from threading import RLock


class LoadBalancer:
    """Certified-idle dispatch with smooth weighted rotation.

    Additional inputs:
      weights: Optional positive integer dispatch weights, in server order.
        If omitted, all servers have equal weight.
      request: A mapping containing ``attempt_id``, or an object with an
        ``attempt_id`` attribute. The ID must be hashable and unique for every
        dispatched attempt, including retries. Connection-level reports must
        be mapped to the individual attempt IDs they acknowledge; a connection
        close alone is not assumed to acknowledge every request.

    A selection immediately creates one outstanding charge. Completion hooks
    represent controller receipt of a report, not necessarily the time at
    which execution actually finished. Missing reports leave charges in place.
    Duplicate matching reports have no further effect. Attempt IDs are retained
    to detect duplicates and prevent reuse.

    For a matched benchmark, replay the same arrivals, capacities, execution
    times, and report trace against this policy and the existing approximation.
    Run separate timely, delayed, and permanently lost-report cases; do not
    infer telemetry failures from ordinary execution. Compare placements,
    request latency, actual and reported completion counts, controller
    overhead, and the fraction of dispatches with no certified-idle server.
    """

    def __init__(self, servers, weights=None):
        self.servers = tuple(servers)
        if not self.servers:
            raise ValueError("at least one server is required")
        if len({id(server) for server in self.servers}) != len(self.servers):
            raise ValueError("each server must be a distinct object")

        if weights is None:
            weights = [1] * len(self.servers)
        else:
            weights = list(weights)
        if len(weights) != len(self.servers):
            raise ValueError("weights must have one entry per server")
        if any(type(weight) is not int or weight <= 0 for weight in weights):
            raise ValueError("weights must be positive integers")

        self._weights = tuple(weights)
        self._available = [True] * len(self.servers)
        self._outstanding = [0] * len(self.servers)
        self._credit = [0] * len(self.servers)
        # attempt_id -> [server index, completion received, start observed]
        self._attempts = {}
        self._lock = RLock()
        self.dispatch_count = 0
        self.no_certified_idle_count = 0
        self.reported_completion_count = 0

    @staticmethod
    def _attempt_id(request):
        if isinstance(request, Mapping):
            try:
                attempt_id = request["attempt_id"]
            except KeyError:
                raise ValueError("request must contain attempt_id") from None
        else:
            try:
                attempt_id = request.attempt_id
            except AttributeError:
                raise ValueError("request must have an attempt_id attribute") from None
        if attempt_id is None:
            raise ValueError("attempt_id must not be None")
        try:
            hash(attempt_id)
        except TypeError:
            raise ValueError("attempt_id must be hashable") from None
        return attempt_id

    def _server_index(self, server):
        for index, candidate in enumerate(self.servers):
            if candidate is server:
                return index
        matches = [
            index for index, candidate in enumerate(self.servers)
            if candidate == server
        ]
        if len(matches) != 1:
            raise ValueError("server is unknown or ambiguous")
        return matches[0]

    def set_server_available(self, server, available):
        """Set eligibility for future dispatches without altering charges.

        ``available`` must be a bool. Reports for unavailable servers are
        still accepted and can clear their outstanding charges.
        """
        if type(available) is not bool:
            raise ValueError("available must be a bool")
        with self._lock:
            self._available[self._server_index(server)] = available

    def select_server(self, request):
        attempt_id = self._attempt_id(request)
        with self._lock:
            if attempt_id in self._attempts:
                raise ValueError("attempt_id has already been dispatched")

            available = [
                i for i, is_available in enumerate(self._available)
                if is_available
            ]
            if not available:
                raise RuntimeError("no server is available")

            idle = [i for i in available if self._outstanding[i] == 0]
            eligible = idle if idle else available

            # Smooth weighted rotation over the eligible set. Credits are
            # shared across both branches and retained when a server is absent.
            total_weight = 0
            for i in eligible:
                self._credit[i] += self._weights[i]
                total_weight += self._weights[i]
            # Server order resolves equal credits deterministically.
            chosen = max(eligible, key=lambda i: self._credit[i])
            self._credit[chosen] -= total_weight

            self._outstanding[chosen] += 1
            self._attempts[attempt_id] = [chosen, False, False]
            self.dispatch_count += 1
            if not idle:
                self.no_certified_idle_count += 1
            return self.servers[chosen]

    def on_request_start(self, server, request):
        attempt_id = self._attempt_id(request)
        with self._lock:
            record = self._attempts.get(attempt_id)
            if record is None:
                raise ValueError("unknown attempt_id")
            if record[0] != self._server_index(server):
                raise ValueError("attempt was assigned to a different server")
            if record[1]:
                raise ValueError("attempt has already completed")
            record[2] = True

    def on_request_complete(self, server, request, metrics):
        attempt_id = self._attempt_id(request)
        with self._lock:
            record = self._attempts.get(attempt_id)
            if record is None:
                raise ValueError("unknown attempt_id")
            index = self._server_index(server)
            if record[0] != index:
                raise ValueError("attempt was assigned to a different server")
            if not record[1]:
                record[1] = True
                self._outstanding[index] -= 1
                self.reported_completion_count += 1
