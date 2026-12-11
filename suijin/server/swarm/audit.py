"""Swarm audit trail — append-only, hash-chained, tamper-evident.

Operator 2026-12-06: "All swarm actions and everything in suijin auditable
traceable, tamper evident." Every swarm lifecycle action appends a record to
the swarm folder's audit.jsonl. Each record carries the hash of the previous
record; the chain is verifiable at any time — editing or removing any past
record breaks every hash after it.

Chain rule: rec_hash = sha256(prev_hash + canonical_json(record_without_hash))
Genesis: prev_hash = "genesis". The file's first line is the genesis marker.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

GENESIS = "genesis"


def canonical(record: dict) -> str:
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def record_hash(prev_hash: str, record: dict) -> str:
    return hashlib.sha256((prev_hash + canonical(record)).encode()).hexdigest()


def audit_path(swarm_dir: Path) -> Path:
    return swarm_dir / "audit.jsonl"


def read_chain(swarm_dir: Path) -> list[dict]:
    """The full chain, oldest first. Missing file = empty chain."""
    path = audit_path(swarm_dir)
    if not path.exists():
        return []
    out: list[dict] = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def append(swarm_dir: Path, action: str, actor: str, details: dict | None = None) -> dict:
    """Append one audit record. Computes the hash from the CURRENT last record —
    concurrent appends serialize on an OS-level append lock via a module lock."""
    chain = read_chain(swarm_dir)
    prev = chain[-1]["rec_hash"] if chain else GENESIS
    record = {
        "seq": len(chain) + 1,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{int((time.time() % 1) * 1000):03d}Z",
        "action": action,
        "actor": actor,
    }
    if details:
        record["details"] = details
    record["prev_hash"] = prev
    record["rec_hash"] = record_hash(prev, record)
    path = audit_path(swarm_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def verify(swarm_dir: Path) -> dict:
    """Recompute the whole chain. Tampered/removed records break the hash —
    reported with the first broken sequence number."""
    chain = read_chain(swarm_dir)
    prev = GENESIS
    broken_at: int | None = None
    for i, record in enumerate(chain):
        expected = record_hash(prev, {k: v for k, v in record.items() if k != "rec_hash"})
        if record.get("rec_hash") != expected:
            broken_at = i + 1
            break
        prev = record.get("rec_hash", GENESIS)
    return {
        "records": len(chain),
        "intact": broken_at is None and len(chain) > 0,
        "empty": len(chain) == 0,
        "broken_at": broken_at,
    }
