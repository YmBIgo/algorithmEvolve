
from collections import deque
from math import isfinite


class LoadBalancer:
    """Finish-sensitive first-turn concession scheduler for one server.

    Interface extensions:
    - quantum: positive, finite service time shared by all jobs.
    - admit(request, demand): immediately enqueue a job with known, positive,
      finite total service demand, in the same units as quantum.
    - select_server(None): return (server, request, quantum), or None if the
      server is busy or no job is ready. The caller must start the selected
      job with on_request_start before selecting again.
    - on_request_complete(..., metrics): report the end of a slice using
      metrics["service"], the service actually delivered in the same units.
      A slice must run until its quantum expires or the job finishes.

    The server must be the only execution resource. Arrivals may be admitted
    while it is busy. If an arrival changes a decision between selection and
    start, select again. Requests are identified by object identity and cannot
    be admitted twice concurrently.

    concessions records each conceded turn and its delivered service. Only
    queue heads are examined; the dispatch bounds do not guarantee a
    time-based tail-latency bound.
    """

    def __init__(self, servers, quantum):
        self.servers = list(servers)
        if len(self.servers) != 1:
            raise ValueError("This scheduler requires exactly one server")
        self.quantum = self._positive_number(quantum, "quantum")
        self._first = deque()
        self._repeat = deque()
        self._jobs = {}
        self._state = "OPEN"
        self._running = None
        self.concessions = []

    @staticmethod
    def _positive_number(value, name):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{name} must be a positive finite number") from None
        if not isfinite(number) or number <= 0:
            raise ValueError(f"{name} must be a positive finite number")
        return number

    def admit(self, request, demand):
        """Admit request immediately to the FIFO first-turn queue."""
        key = id(request)
        if key in self._jobs:
            raise ValueError("Request is already admitted")
        entry = {
            "request": request,
            "remaining": self._positive_number(demand, "demand"),
        }
        self._jobs[key] = entry
        self._first.append(entry)

    def _decision(self):
        if self._first and self._repeat:
            if self._state == "F_OWED":
                return self._first[0], "F", "R_OWED", False
            if self._state == "R_OWED":
                return self._repeat[0], "R", "OPEN", False

            first = self._first[0]
            repeat = self._repeat[0]
            if (repeat["remaining"] <= self.quantum
                    and repeat["remaining"] < first["remaining"]):
                return repeat, "R", "F_OWED", True
            return first, "F", "R_OWED", False

        if self._first:
            return self._first[0], "F", "OPEN", False
        if self._repeat:
            return self._repeat[0], "R", "OPEN", False
        return None

    def select_server(self, request):
        """Select the next slice; request must be None."""
        if request is not None:
            raise ValueError("Admit jobs separately and select with None")
        if self._running is not None:
            return None
        decision = self._decision()
        if decision is None:
            return None
        return self.servers[0], decision[0]["request"], self.quantum

    def on_request_start(self, server, request):
        if server is not self.servers[0]:
            raise ValueError("Unknown server")
        if self._running is not None:
            raise ValueError("Server is already busy")

        decision = self._decision()
        if decision is None or decision[0]["request"] is not request:
            raise ValueError("Selection is stale or request is not ready")

        entry, lane, next_state, conceded = decision
        queue = self._first if lane == "F" else self._repeat
        queue.popleft()
        self._state = next_state

        concession = None
        if conceded:
            concession = {"request": request, "service": None}
            self.concessions.append(concession)
        self._running = (entry, concession)

    def on_request_complete(self, server, request, metrics):
        """Complete a slice and report its actual service in metrics["service"]."""
        if server is not self.servers[0]:
            raise ValueError("Unknown server")
        if self._running is None or self._running[0]["request"] is not request:
            raise ValueError("Request is not running on this server")

        entry, concession = self._running
        try:
            service = self._positive_number(metrics["service"], "service")
        except (KeyError, TypeError):
            raise ValueError('metrics must contain "service"') from None

        expected = min(self.quantum, entry["remaining"])
        if service != expected:
            raise ValueError(
                "Service must equal the quantum or the remaining demand, "
                "whichever is smaller"
            )

        if concession is not None:
            concession["service"] = service
        self._running = None

        if service == entry["remaining"]:
            del self._jobs[id(request)]
        else:
            entry["remaining"] -= service
            self._repeat.append(entry)
