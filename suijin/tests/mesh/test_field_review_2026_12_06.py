"""Field review 2026-12-06 — bus broker fixes.

The review found three broker/client defects: (1) sendall ran UNDER the
broker lock, so one slow subscriber froze every route and subscribe for
up to the socket timeout; (2) the drop counter was dead code —
deque(maxlen).append never raises, overflow silently evicted the oldest
frame while the docstring claimed "never lost silently"; (3)
BusClient.request() leaked one subscription per call — on the client's
pattern list AND as a live key in the broker's routing dict, forever.
"""

import socket
import time
from collections import deque

from suijin.server.mesh.bus import BusBroker, BusClient

import pytest


@pytest.fixture()
def broker():
    b = BusBroker()
    b.start()
    yield b
    b.stop()


class TestOverflowIsCounted:
    def test_silent_eviction_counts_as_dropped(self, broker):
        """A queue at its maxlen counts the evicted frame as dropped —
        the old code's `except: dropped += 1` could never fire because a
        bounded deque's append never raises."""
        a, _b = socket.socketpair()
        broker._queues[a] = deque(maxlen=2)
        with broker._lock:
            broker._subscriptions["/engagement/*/findings"] = {a}
        broker._flush = lambda sock: None  # frames accumulate: no reader drains them

        broker._route("/engagement/x/findings", {"i": 1})
        broker._route("/engagement/x/findings", {"i": 2})
        assert broker.stats["dropped"] == 0
        assert broker.stats["delivered"] == 2

        broker._route("/engagement/x/findings", {"i": 3})  # evicts {"i": 1}
        assert broker.stats["dropped"] == 1
        assert broker.stats["delivered"] == 3

        q = broker._queues[a]
        assert len(q) == 2  # the cap holds

    def test_route_delivers_outside_the_lock(self, broker):
        """The restructured route still delivers; a real client on a real
        socketpair receives the frame even though sends happen after the
        broker lock is released."""
        a, b = socket.socketpair()
        a.settimeout(2)
        broker._queues[a] = deque(maxlen=10)
        with broker._lock:
            broker._subscriptions["/engagement/*/facts"] = {a}
        broker._route("/engagement/x/facts", {"fact": True})
        broker._flush(a)
        head = b.recv(4)
        assert len(head) == 4  # a length-prefixed frame landed


class TestPatternLifecycle:
    def test_disconnect_drops_empty_pattern_keys(self, broker):
        """A client's UNSUB/disconnect must not leave an empty pattern set
        in the routing dict — one dead key per request() used to
        accumulate forever."""
        client = BusClient()
        assert client.connect("127.0.0.1", broker.port, "leak-probe")
        client.subscribe("/engagement/probe/**")
        time.sleep(0.2)
        client.close()
        deadline = time.time() + 2
        while time.time() < deadline:
            with broker._lock:
                if not broker._subscriptions:
                    break
            time.sleep(0.05)
        with broker._lock:
            assert broker._subscriptions == {}

    def test_request_leaves_no_subscription_residue(self, broker):
        """request()'s reply topic is one-shot: gone from the client's
        pattern list and the broker's dict whether it answers or not."""
        client = BusClient()
        assert client.connect("127.0.0.1", broker.port, "requester")
        client.subscribe("/svc/**")
        result = client.request("/svc/query", {"q": 1}, timeout=0.3)  # nobody answers
        assert result is None
        assert not client._one_shot
        assert not [p for p in client._patterns if "/reply/" in p]
        client.close()
        deadline = time.time() + 2
        while time.time() < deadline:
            with broker._lock:
                if not broker._subscriptions:
                    break
            time.sleep(0.05)
        with broker._lock:
            assert not [p for p in broker._subscriptions if "/reply/" in p]
