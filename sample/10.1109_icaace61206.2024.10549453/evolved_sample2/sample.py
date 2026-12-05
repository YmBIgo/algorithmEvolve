
from collections import deque


class _ServerState:
    def __init__(self):
        self.short = deque()
        self.regular = deque()
        self.next_sequence = 0
        self.credits = 4
        self.drain_mark = None
        self.active = None


class LoadBalancer:
    """Non-preemptive shared-credit scheduling on externally chosen routes.

    Interface extensions:
      * Servers must be unique and hashable. `route`, if supplied, is a
        callable taking a request and returning its assigned server. With
        multiple servers it is required: this queue policy does not specify
        a routing algorithm.
      * `enqueue(server, request, is_short)` adds a request to its assigned
        server. `is_short` must be a bool determined at arrival. Requests
        must not be None. If the server is idle, enqueue returns the request
        to start immediately; otherwise it returns None.
      * `dispatch(server)` returns the next request to start, or None if the
        server is busy or has no waiters. Selection reserves the server
        immediately. The caller must start a returned request without delay
        and call `on_request_start` with the same request object.
      * `on_request_complete` releases the server and returns the next request
        to start, or None. The caller must act on this return value in the
        same way as the return value of `enqueue`.

    Process arrivals and completions in a consistent total order, including
    simultaneous events. Do not cancel queued or running requests. Completion
    must refer to the identical request object that was dispatched.

    Each regular waiter can be passed by at most four later short requests
    after it enqueues. This does not bound absolute waiting time. Relative to
    work-conserving FIFO on the same fixed routes and arrivals, with identical
    initial state and deterministic, order-independent service times, the
    regular request's excess response is at most four times the maximum short
    service time. In particular, 0.130 seconds requires a maximum short
    service time of 0.0325 seconds on every relevant server; it is not an
    unconditional bound.

    Provisional evaluation objectives, not validated results: against FIFO,
    aim for mean paired regular-response penalty at most 0.050 seconds and
    paired regular p95 penalty at most 0.130 seconds. When the assumptions
    above and the 0.0325-second service cap hold, also require maximum paired
    regular penalty at most 0.130 seconds, allowing numerical tolerance.
    Replay FIFO, the existing bypass policy, and this policy on the same saved
    arrivals, service requirements, and routes. Report paired regular penalty
    distributions, improvement/worsening counts and maxima, class latency
    tails, mean latency, and incomplete requests; do not treat a benefit as
    established without that comparison.
    """

    def __init__(self, servers, route=None):
        self.servers = list(servers)
        self._states = {}
        for server in self.servers:
            if server in self._states:
                raise ValueError("servers must be unique")
            self._states[server] = _ServerState()
        if route is not None and not callable(route):
            raise TypeError("route must be callable")
        self._route = route

    def select_server(self, request):
        if not self.servers:
            raise ValueError("no servers are available")
        if self._route is None:
            if len(self.servers) != 1:
                raise ValueError("a route callback is required for multiple servers")
            return self.servers[0]
        selected = self._route(request)
        if selected not in self._states:
            raise ValueError("route returned an unavailable server")
        return selected

    def enqueue(self, server, request, is_short):
        if request is None:
            raise ValueError("request must not be None")
        if not isinstance(is_short, bool):
            raise TypeError("is_short must be a bool")
        state = self._states[server]
        entry = (state.next_sequence, request)
        state.next_sequence += 1
        if is_short:
            state.short.append(entry)
        else:
            state.regular.append(entry)
        return self.dispatch(server)

    def dispatch(self, server):
        state = self._states[server]
        if state.active is not None:
            return None

        if not state.regular:
            state.credits = 4
            state.drain_mark = None

        if not state.short and not state.regular:
            return None

        if state.drain_mark is not None:
            if not state.short:
                sequence, request = state.regular.popleft()
                is_regular = True
            elif not state.regular:
                sequence, request = state.short.popleft()
                is_regular = False
            elif state.short[0][0] < state.regular[0][0]:
                sequence, request = state.short.popleft()
                is_regular = False
            else:
                sequence, request = state.regular.popleft()
                is_regular = True

            if is_regular and sequence == state.drain_mark:
                state.drain_mark = None
                state.credits = 4
        elif state.short:
            sequence, request = state.short.popleft()
            if state.regular and state.regular[0][0] < sequence:
                state.credits -= 1
                if state.credits == 0:
                    state.drain_mark = state.regular[-1][0]
        else:
            sequence, request = state.regular.popleft()

        if not state.regular:
            state.credits = 4
            state.drain_mark = None

        state.active = request
        return request

    def on_request_start(self, server, request):
        if self._states[server].active is not request:
            raise ValueError("request was not dispatched on this server")
        return None

    def on_request_complete(self, server, request, metrics):
        state = self._states[server]
        if state.active is not request:
            raise ValueError("request is not active on this server")
        state.active = None
        return self.dispatch(server)
