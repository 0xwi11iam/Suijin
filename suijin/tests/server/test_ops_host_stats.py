"""GET /api/ops/host-stats: the Create Swarm preview's live RAM / Disk / CPU block.

Real numbers only (the operator's rule): psutil values, no fabrication, a machine
where psutil cannot read something says so by omission, never by inventing.
"""

from __future__ import annotations

from suijin.server.web import ops_api


def test_host_stats_answers_real_numbers(monkeypatch):
    class FakeVM:
        percent = 61.5

    class FakeIO:
        read_bytes = 100
        write_bytes = 50

    counter = {"n": 0}

    def fake_disk_io():
        counter["n"] += 1
        return FakeIO() if counter["n"] == 1 else type("IO", (), {"read_bytes": 2_000_100, "write_bytes": 1_000_050})()

    fake_psutil = type(
        "P",
        (),
        {
            "virtual_memory": staticmethod(lambda: FakeVM()),
            "cpu_percent": staticmethod(lambda interval=0: 42.0),
            "disk_io_counters": staticmethod(fake_disk_io),
            "disk_usage": staticmethod(lambda _p: type("U", (), {"percent": 71.0})()),
        },
    )
    monkeypatch.setattr(ops_api, "_psutil_for_stats", lambda: fake_psutil)
    monkeypatch.setattr(ops_api.time, "sleep", lambda _s: None)
    stats = ops_api.host_stats()
    assert stats["ramPercent"] == 61.5
    assert stats["cpuPercent"] == 42.0
    assert stats["diskPercent"] == 71.0
    # (2,000,000 bytes + 1,000,000 bytes) over 0.5s → ~6 MB/s
    assert stats["diskMbs"] == 6.0


def test_host_stats_omits_what_it_cannot_read(monkeypatch):
    def broken():
        raise ImportError("no psutil")

    monkeypatch.setattr(ops_api, "_psutil_for_stats", broken)
    assert ops_api.host_stats() == {}
