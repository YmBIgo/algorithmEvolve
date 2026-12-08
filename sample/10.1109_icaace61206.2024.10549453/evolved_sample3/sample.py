
from collections import deque
from math import isfinite


class LoadBalancer:
    """Round-robin placement with selectable, non-preemptive server scheduling.

    Server scheduling is applicable only when the environment permits changing
    the server's FIFO discipline. Placement and scheduling are separate:
    select_server chooses a server, while enqueue and next_request control its
    local queue.

    mode is "weighted" (the proposed policy), "fifo", or "short_first"
    (unrestricted short-class priority with FIFO ties). For a paired comparison,
    replay the same requests, arrival times, sizes, and per-server assignments
    under all three modes, using the same cutoff and completion conditions.
    report supplies class-specific latency, overtakes, waits, and incomplete
    ages; the caller must perform the paired replay.

    size_mi must be available at enqueue. It is the request's work size in
    millions of instructions, not a measured latency. Using hidden exact work
    sizes is an oracle. Times supplied to the event methods must be finite
    values in one common unit and nondecreasing per server.

    Weighted fairness concerns starts, not processing time: while a long
    request waits, at most three short requests start before each long start.
    A long request with a older queued long requests can be overtaken by at
    most 3*(a+1) later short requests; the corresponding bound for a short
    request is a+1 later long requests. Same-class requests remain FIFO.
    """

    def __init__(self, servers, mode="weighted"):
        if mode not in ("weighted", "fifo", "short_first"):
            raise ValueError("unknown scheduling mode")
        self.servers = list(servers)
        self.mode = mode
        self.index = 0
        self._states = []
        self._requests = {}

        for i, server in enumerate(self.servers):
            if any(server is other or server == other
                   for other in self.servers[:i]):
                raise ValueError("servers must be distinct")
            self._states.append({
                "short": deque(),
                "long": deque(),
                "cursor": 0,
                "current": None,
                "running": False,
                "clock": None,
                "jobs": [],
                "starts": 0,
            })

    def _state(self, server):
        for candidate, state in zip(self.servers, self._states):
            if candidate is server:
                return state
        for candidate, state in zip(self.servers, self._states):
            if candidate == server:
                return state
        raise ValueError("unknown server")

    @staticmethod
    def _time(value, name):
        try:
            valid = isfinite(value)
        except (TypeError, ValueError):
            valid = False
        if not valid:
            raise ValueError(name + " must be a finite number")
        return value

    @staticmethod
    def _advance_clock(state, time):
        if state["clock"] is not None and time < state["clock"]:
            raise ValueError("server event times must be nondecreasing")
        state["clock"] = time

    def select_server(self, request):
        """Choose a server by round robin; does not enqueue the request."""
        if not self.servers:
            return None
        server = self.servers[self.index]
        self.index = (self.index + 1) % len(self.servers)
        return server

    def enqueue(self, server, request, size_mi, arrival_time, enqueue_time):
        """Enqueue a request on its assigned server.

        arrival_time is the original request arrival time; enqueue_time is
        its local queue arrival time. The request must be a distinct object
        for each submission and cannot be None. size_mi must be nonnegative.
        """
        if request is None:
            raise ValueError("None cannot identify a request")
        if id(request) in self._requests:
            raise ValueError("request object was already submitted")
        size_mi = self._time(size_mi, "size_mi")
        arrival_time = self._time(arrival_time, "arrival_time")
        enqueue_time = self._time(enqueue_time, "enqueue_time")
        if size_mi < 0 or arrival_time > enqueue_time:
            raise ValueError("invalid size or arrival time")

        state = self._state(server)
        self._advance_clock(state, enqueue_time)
        kind = "short" if size_mi <= 55 else "long"
        job = {
            "request": request,
            "kind": kind,
            "ordinal": len(state["jobs"]),
            "arrival": arrival_time,
            "enqueue": enqueue_time,
            "start": None,
            "start_order": None,
            "complete": None,
        }
        state["jobs"].append(job)
        state[kind].append(job)
        self._requests[id(request)] = job

    def next_request(self, server):
        """Reserve and return the next request, or None if the queue is empty.

        Call only when the server is idle. After a non-None result, call
        on_request_start, then on_request_complete, before selecting another
        request on that server. Service is non-preemptive.
        """
        state = self._state(server)
        if state["current"] is not None:
            raise RuntimeError("server already has a reserved or running request")

        short = state["short"]
        long = state["long"]
        if not short and not long:
            return None

        if self.mode == "fifo":
            if not long or (short and short[0]["ordinal"] < long[0]["ordinal"]):
                job = short.popleft()
            else:
                job = long.popleft()
        elif self.mode == "short_first":
            job = short.popleft() if short else long.popleft()
        else:
            slots = ("short", "short", "short", "long")
            for offset in range(4):
                position = (state["cursor"] + offset) % 4
                queue = state[slots[position]]
                if queue:
                    job = queue.popleft()
                    state["cursor"] = (position + 1) % 4
                    break

        state["current"] = job
        return job["request"]

    def on_request_start(self, server, request, start_time):
        """Record the actual start time of the request reserved by next_request."""
        state = self._state(server)
        job = state["current"]
        if job is None or job["request"] is not request or state["running"]:
            raise ValueError("request is not the server's reserved request")
        start_time = self._time(start_time, "start_time")
        if start_time < job["enqueue"]:
            raise ValueError("start precedes enqueue")
        self._advance_clock(state, start_time)
        job["start"] = start_time
        job["start_order"] = state["starts"]
        state["starts"] += 1
        state["running"] = True

    def on_request_complete(self, server, request, metrics):
        """Finish service; metrics must contain numeric 'completion_time'."""
        state = self._state(server)
        job = state["current"]
        if job is None or job["request"] is not request or not state["running"]:
            raise ValueError("request is not running on this server")
        completion = self._time(metrics["completion_time"], "completion_time")
        if completion < job["start"]:
            raise ValueError("completion precedes start")
        self._advance_clock(state, completion)
        job["complete"] = completion
        state["current"] = None
        state["running"] = False

    def report(self, cutoff_time):
        """Return observations through the common replay cutoff.

        Invoke after processing all events through cutoff_time, without
        processing later events. Latencies are arrival-to-completion for
        completed requests only. Waits are enqueue-to-start, or
        enqueue-to-cutoff for requests not yet started. Incomplete ages are
        arrival-to-cutoff, including both queued and running requests.

        An overtake is a later-enqueued request on the same server starting
        before the victim starts. Counts include overtakes of requests still
        waiting at cutoff. The diagnostic calculation is separate from the
        O(1) queue operations and may take quadratic time.
        """
        cutoff_time = self._time(cutoff_time, "cutoff_time")
        result = {}
        for kind in ("short", "long"):
            result[kind] = {
                "submitted": 0,
                "completed": 0,
                "mean_latency": None,
                "max_latency": None,
                "overtakes": 0,
                "max_overtakes_per_request": 0,
                "worst_wait": None,
                "incomplete_ages": [],
                "max_incomplete_age": None,
            }
        latencies = {"short": [], "long": []}

        for state in self._states:
            if state["clock"] is not None and cutoff_time < state["clock"]:
                raise ValueError("cutoff precedes a processed event")
            jobs = state["jobs"]
            for job in jobs:
                stats = result[job["kind"]]
                stats["submitted"] += 1
                if job["complete"] is not None:
                    stats["completed"] += 1
                    latencies[job["kind"]].append(
                        job["complete"] - job["arrival"]
                    )
                else:
                    stats["incomplete_ages"].append(cutoff_time - job["arrival"])

                wait_end = job["start"] if job["start"] is not None else cutoff_time
                wait = wait_end - job["enqueue"]
                if stats["worst_wait"] is None or wait > stats["worst_wait"]:
                    stats["worst_wait"] = wait

                overtakes = sum(
                    1 for later in jobs[job["ordinal"] + 1:]
                    if later["start_order"] is not None
                    and (job["start_order"] is None
                         or later["start_order"] < job["start_order"])
                )
                stats["overtakes"] += overtakes
                stats["max_overtakes_per_request"] = max(
                    stats["max_overtakes_per_request"], overtakes
                )

        for kind, stats in result.items():
            values = latencies[kind]
            if values:
                stats["mean_latency"] = sum(values) / len(values)
                stats["max_latency"] = max(values)
            if stats["incomplete_ages"]:
                stats["max_incomplete_age"] = max(stats["incomplete_ages"])
        return result
