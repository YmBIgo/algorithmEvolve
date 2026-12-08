
import math
import time
from collections import deque


class LoadBalancer:
    """Dispatch by load increase above each server's recent minimum.

    Each dispatch is one connection or request assignment and increments U.
    The first completion report for that assignment decrements U. Reports
    must identify the same assignment used at dispatch; duplicates have no
    effect. Missing reports leave their increments in U.

    Additional constructor inputs:
        weights: Positive finite server weights, in servers order. Defaults
            to equal weights.
        horizon: History window H in seconds; defaults to 5 seconds.
        clock: Callable returning nonnegative, nondecreasing time in seconds.
            Defaults to time.monotonic. A benchmark may supply a clock.
        request_key: Optional callable mapping a request to a stable,
            hashable, unique assignment identifier. Without it, the same
            request object must be passed to dispatch and completion.
            Keys must not be reused during this controller's lifetime.

    The environment must map each completion report to exactly one dispatched
    connection or request. A request object representing multiple connections
    therefore needs a distinct assignment identifier for each connection.

    Suggested matched benchmark: replay identical arrivals, server behavior,
    weights, and tie rules against this policy and the existing approximation.
    Separately inject delayed reports, eventually delivering them, and lost
    reports, never delivering them. Compare placements, latency, completion
    counts, and controller overhead, stratified by burst onset, sustained
    burst, and recovery. This is a proposed test, not an observation that
    telemetry failures occurred.
    """

    def __init__(
        self, servers, weights=None, horizon=5.0, clock=None, request_key=None
    ):
        self.servers = list(servers)
        if weights is None:
            self.weights = [1.0] * len(self.servers)
        else:
            self.weights = [float(weight) for weight in weights]
            if len(self.weights) != len(self.servers):
                raise ValueError("weights must have one entry per server")
        if any(not math.isfinite(w) or w <= 0 for w in self.weights):
            raise ValueError("weights must be positive and finite")

        self.horizon = float(horizon)
        if not math.isfinite(self.horizon) or self.horizon <= 0:
            raise ValueError("horizon must be positive and finite")

        self._clock = time.monotonic if clock is None else clock
        self._request_key = request_key
        self._last_time = self._read_initial_time()
        self._loads = [0] * len(self.servers)

        # The initial zero is also the carried-in value before the first
        # recorded event. Same-timestamp updates replace the previous value,
        # preserving a right-continuous step function.
        self._history = [deque([(0.0, 0)]) for _ in self.servers]
        self._assignments = {}
        self._tie_cursor = 0

    def _read_initial_time(self):
        now = float(self._clock())
        if not math.isfinite(now) or now < 0:
            raise ValueError("clock must return a nonnegative finite time")
        return now

    def _now(self):
        now = float(self._clock())
        if not math.isfinite(now) or now < self._last_time:
            raise ValueError("clock must return nondecreasing finite times")
        self._last_time = now
        return now

    def _key(self, request):
        key = id(request) if self._request_key is None else self._request_key(request)
        hash(key)
        return key

    def _prune(self, index, now):
        history = self._history[index]
        left = max(0.0, now - self.horizon)
        # Retain the last value at or before the left endpoint.
        while len(history) > 1 and history[1][0] <= left:
            history.popleft()

    def _baseline(self, index, now):
        self._prune(index, now)
        return min(value for _, value in self._history[index])

    def _record(self, index, now, load):
        self._prune(index, now)
        history = self._history[index]
        if history[-1][0] == now:
            history[-1] = (now, load)
        else:
            history.append ( (now, load) )
        self._loads[index] = load

    def select_server(self, request):
        if not self.servers:
            raise ValueError("cannot select from an empty server list")

        key = self._key(request)
        if key in self._assignments:
            raise ValueError("assignment identifier has already been dispatched")

        now = self._now()
        count = len(self.servers)
        best_index = None
        best_score = None

        # Round-robin among exactly equal scores, starting after the previous
        # selection. The same tie rule should be used by a matched benchmark.
        for offset in range(count):
            index = (self._tie_cursor + offset) % count
            baseline = self._baseline(index, now)
            score = (self._loads[index] - baseline) / self.weights[index]
            if best_score is None or score < best_score:
                best_index = index
                best_score = score

        self._record(best_index, now, self._loads[best_index] + 1)
        # Retain the request when object identity is the key, preventing id
        # reuse and permitting duplicate reports to be recognized.
        retained = request if self._request_key is None else None
        self._assignments[key] = [best_index, False, retained]
        self._tie_cursor = (best_index + 1) % count
        return self.servers[best_index]

    def on_request_start(self, server, request):
        # The increment occurs at dispatch, not at processing start.
        return None

    def on_request_complete(self, server, request, metrics):
        key = self._key(request)
        assignment = self._assignments.get(key)
        if assignment is None:
            raise ValueError("completion does not match a dispatched assignment")

        index, completed, _ = assignment
        assigned_server = self.servers[index]
        if server is not assigned_server and server != assigned_server:
            raise ValueError("completion server does not match the assignment")
        if completed:
            return None

        now = self._now()
        self._record(index, now, self._loads[index] - 1)
        assignment[1] = True
        return None
