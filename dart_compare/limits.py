from collections import OrderedDict, deque
from ipaddress import ip_address
from math import ceil
from time import monotonic


def client_ip(request):
    first = request.headers.get("x-forwarded-for", "").split(",", 1)[0].strip()
    try:
        return str(ip_address(first))
    except ValueError:
        return request.client.host if request.client else "unknown"


class RequestLimit:
    """Rolling window used by the single Render web worker."""

    def __init__(self, limit=30, window=60, clock=monotonic):
        self.limit = limit
        self.window = window
        self.clock = clock
        self.clients = OrderedDict()

    def retry_after(self, ip):
        now = self.clock()
        cutoff = now - self.window
        while self.clients and next(iter(self.clients.values()))[-1] <= cutoff:
            self.clients.popitem(last=False)
        requests = self.clients.setdefault(ip, deque())
        while requests and requests[0] <= cutoff:
            requests.popleft()
        if len(requests) >= self.limit:
            return max(1, ceil(requests[0] + self.window - now))
        requests.append(now)
        self.clients.move_to_end(ip)
        return 0
