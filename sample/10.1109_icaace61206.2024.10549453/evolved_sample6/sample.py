
from collections import deque
from math import ceil, isfinite


class LoadBalancer:
    """Per-server FIFO, 3:1 rotation, or short-wave switching scheduler.

    Servers must be unique and hashable. Requests are tracked by object identity;
    the same object cannot represent two unfinished requests.

    Queueing and service are controlled explicitly:
      * enqueue(server, request, request_class, timestamp) records an arrival.
      * start_next(server, timestamp) makes one idle-worker decision and starts
        the returned request, or returns None if the server's queues are empty.
      * on_request_complete receives metrics["completion_time"], in seconds.

    At each server, all arrivals at a timestamp must be enqueued before any
    start_next decision at that timestamp. Timestamps are in seconds and must
    be nondecreasing per server. The caller controls worker availability.

    The article does not specify routing between servers. select_server supplies
    a round-robin routing default; callers may instead enqueue at any server.

    Rotation uses S, S, S, L, starting at phase zero. The phase advances only
    on a rotation-policy start, including a fallback start if its preferred
    class is empty. FIFO starts leave the phase unchanged.

    For matched comparisons, run separate instances with policies "fifo",
    "rotation", and "switching", using the same arrivals, service requirements,
    worker availability, and observation horizon.
    """

    def __init__(self, servers, policy="switching"):
        """Create a scheduler.

        policy is "switching" (default), "fifo", or "rotation".
        """
        self.servers = list(servers)
        if not self.servers:
            raise ValueError("at least one server is required")
        if len(set(self.servers)) != len(self.servers):
            raise ValueError("servers must be unique")
        if policy not in ("switching", "fifo", "rotation"):
            raise ValueError("unknown policy")

        self.policy = policy
        self.index = 0
        self._sequence = 0
        self._jobs = {}
        self._arrivals = []
        self._latencies = {"S": [], "L": []}
        self._states = {
            server: {
                "S": deque(),
                "L": deque(),
                "recent_s": deque(maxlen=4),
                "mode": "fifo",
                "phase": 0,
                "last_time": None,
                "decision_time": None,
                "decisions": [],
            }
            for server in self.servers
        }

    @staticmethod
    def _time(value):
        value = float(value)
        if not isfinite(value):
            raise ValueError("timestamp must be finite")
        return value

    def _advance_time(self, state, timestamp):
        timestamp = self._time(timestamp)
        if state["last_time"] is not None and timestamp < state["last_time"]:
            raise ValueError("events must be nondecreasing per server")
        state["last_time"] = timestamp
        return timestamp

    def select_server(self, request):
        """Choose a routing destination; this does not enqueue the request."""
        server = self.servers[self.index]
        self.index = (self.index + 1) % len(self.servers)
        return server

    def enqueue(self, server, request, request_class, timestamp):
        """Enqueue an S or L request at server at timestamp, in seconds.

        Enqueue all same-time arrivals before calling start_next at that server.
        """
        state = self._states[server]
        timestamp = self._time(timestamp)
        if request_class not in ("S", "L"):
            raise ValueError("request_class must be 'S' or 'L'")
        if id(request) in self._jobs:
            raise ValueError("request object is already unfinished")
        if state["decision_time"] == timestamp:
            raise ValueError("same-time arrivals must precede start decisions")
        timestamp = self._advance_time(state, timestamp)

        key = (timestamp, self._sequence)
        self._sequence += 1
        job = {
            "request": request,
            "server": server,
            "class": request_class,
            "key": key,
            "start": None,
        }
        self._jobs[id(request)] = job
        state[request_class].append(job)
        if request_class == "S":
            state["recent_s"].append(key)
        self._arrivals.append((self.servers.index(server), request_class, timestamp))

    def start_next(self, server, timestamp):
        """Decide for one idle worker and start its next request.

        Returns the request object, or None when both queues are empty.
        Each call records the short-wave count and pre-start queue depths.
        """
        state = self._states[server]
        timestamp = self._advance_time(state, timestamp)
        state["decision_time"] = timestamp
        short = state["S"]
        long = state["L"]

        if short:
            head_key = short[0]["key"]
            r = sum(
                key[0] >= timestamp - 0.40 and key >= head_key
                for key in state["recent_s"]
            )
        else:
            r = 0

        if self.policy == "switching":
            if not short or not long or r <= 1:
                state["mode"] = "fifo"
            elif r == 4:
                state["mode"] = "rotation"
            mode = state["mode"]
        else:
            mode = self.policy

        state["decisions"].append({
            "time": timestamp,
            "r": r,
            "S_depth": len(short),
            "L_depth": len(long),
            "mode": mode,
        })

        if not short and not long:
            return None

        if mode == "fifo":
            if not long or (short and short[0]["key"] < long[0]["key"]):
                job = short.popleft()
            else:
                job = long.popleft()
        else:
            preferred = "S" if state["phase"] < 3 else "L"
            other = "L" if preferred == "S" else "S"
            queue = state[preferred] if state[preferred] else state[other]
            job = queue.popleft()
            state["phase"] = (state["phase"] + 1) % 4

        job["start"] = timestamp
        return job["request"]

    def on_request_start(self, server, request):
        """Validate a start already performed by start_next; do not start twice."""
        job = self._jobs.get(id(request))
        if (
            job is None
            or job["request"] is not request
            or job["server"] != server
            or job["start"] is None
        ):
            raise ValueError("request was not started by start_next at this server")

    def on_request_complete(self, server, request, metrics):
        """Complete a started request.

        metrics must contain "completion_time": a timestamp in seconds on the
        same clock as enqueue and start_next timestamps.
        """
        job = self._jobs.get(id(request))
        if (
            job is None
            or job["request"] is not request
            or job["server"] != server
            or job["start"] is None
        ):
            raise ValueError("request is not running at this server")
        state = self._states[server]
        timestamp = self._advance_time(state, metrics["completion_time"])
        self._latencies[job["class"]].append(timestamp - job["key"][0])
        del self._jobs[id(request)]

    def decision_log(self, server):
        """Return recorded decisions, including r and both pre-start depths."""
        return [dict(record) for record in self._states[server]["decisions"]]

    @staticmethod
    def _percentile(values, percentile):
        if not values:
            return None
        ordered = sorted(values)
        return ordered[ceil(percentile * len(ordered)) - 1]

    def summary(self):
        """Return per-class response-time tails and unfinished request counts.

        Response time is completion time minus enqueue time, in seconds.
        Percentiles use the nearest-rank rule and are None without completions.
        Unfinished counts include both queued and running requests.
        """
        result = {}
        for request_class in ("S", "L"):
            latencies = self._latencies[request_class]
            unfinished = [
                job for job in self._jobs.values()
                if job["class"] == request_class
            ]
            result[request_class] = {
                "completed": len(latencies),
                "p95_response_time": self._percentile(latencies, 0.95),
                "p99_response_time": self._percentile(latencies, 0.99),
                "max_response_time": max(latencies) if latencies else None,
                "unfinished": len(unfinished),
                "queued": sum(job["start"] is None for job in unfinished),
                "running": sum(job["start"] is not None for job in unfinished),
            }
        return result

    @staticmethod
    def compare(fifo, rotation, switching, horizon):
        """Return matched policy summaries at a common horizon in seconds.

        The instances must contain the same ordered server/class/timestamp
        arrival trace and no event after horizon. The caller must also replay
        the same service requirements and worker resources for each policy;
        those inputs cannot be verified from the scheduler's event interface.
        """
        instances = (fifo, rotation, switching)
        if tuple(instance.policy for instance in instances) != (
            "fifo", "rotation", "switching"
        ):
            raise ValueError("provide FIFO, rotation, and switching instances")
        horizon = LoadBalancer._time(horizon)
        if any(instance._arrivals != fifo._arrivals for instance in instances[1:]):
            raise ValueError("arrival traces do not match")
        if any(
            state["last_time"] is not None and state["last_time"] > horizon
            for instance in instances
            for state in instance._states.values()
        ):
            raise ValueError("an event occurs after the comparison horizon")
        return {
            instance.policy: instance.summary()
            for instance in instances
        }
