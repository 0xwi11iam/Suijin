"""Tamper-evident PoC evidence store (2026-10-20, ARTEX evidence/ adaption).

Confirmed findings deserve proof that PROVABLY hasn't changed since
verification — for bug bounty submissions and for the operator's own
trust in the catalog. The design (adapted, simplified for our file-
based engagement layout):

- CAPTURE at CONFIRMED time: the verifying output + the POC contract
  (exploit.yaml content + expected marker) are written as
  content-addressed blobs: exploits/<id>/evidence/<h[:2]>/<sha256>.bin
- MANIFEST: evidence.json carries {role, hash, len, captured_at,
  algo} — the manifest's own integrity field is the sha256 of its
  normalized core (id+role+hash+len), so a edited manifest trips
  verification even if the blob is re-hashed consistently.
- VERIFY at report time: re-hash every blob, re-derive every manifest
  self-hash. Any drift returns a per-entry warning that the final
  report renders ("evidence changed after verification").

Best-effort like everything audit-side: never raises into the run.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import time
from pathlib import Path
from suijin.server.platform.lib.swallow import best_effort


def _entry_root(engagement_dir, entry_id: str) -> Path:
    return Path(engagement_dir) / "exploits" / str(entry_id)


def _blobs_root(entry_root: Path) -> Path:
    return entry_root / "evidence"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _adopt_nested(entry_root: Path) -> None:
    """Evidence used to land one level too deep (``exploits/exploits/<EXP>/evidence``): the catalog
    passed the exploits root where the engagement folder was expected. Move it beside its entry."""
    nested = entry_root.parent / "exploits" / entry_root.name / "evidence"
    target = _blobs_root(entry_root)
    with best_effort('evidence_store.py:49 shell.rmdir()'):
        if nested.is_dir() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            nested.replace(target)
            for shell in (nested.parent, nested.parent.parent):  # leave no empty exploits/exploits/<EXP> behind
                if shell.is_dir() and not any(shell.iterdir()):
                    shell.rmdir()


def capture(entry_id: str, role: str, content: str, engagement_dir) -> dict | None:
    """Write one evidence blob + manifest row for ``<engagement_dir>/exploits/<entry_id>``."""
    return capture_into(_entry_root(engagement_dir, entry_id), role, content)


def capture_into(entry_root: Path, role: str, content: str) -> dict | None:
    """Write one evidence blob + manifest row under ``<entry_root>/evidence``. ``entry_root`` is the
    entry's own folder, whatever tree it sits in. role: proof | baseline | verification |
    supporting. Returns the manifest record, or None when nothing was captured.

    Capture never breaks a confirmation, but it never LIES either: a blob written
    without its manifest row (or a manifest that could not be read back) is a
    partial capture the report's verify() would call clean while the proof is
    half-recorded. Those cases are rolled back to no-capture and reported on
    stderr with the reason; unreadable content is no-capture by definition."""
    try:
        body = str(content or "").encode("utf-8", errors="replace")
        if not body:
            return None
        h = _sha(body)
        _adopt_nested(Path(entry_root))
        root = _blobs_root(Path(entry_root))
        blob = root / h[:2] / f"{h}.bin"
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(body)
        record = {
            "role": str(role or "proof")[:24],
            "hash": h,
            "algo": "sha256",
            "len": len(body),
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        record["self"] = _sha(json.dumps({k: record[k] for k in ("role", "hash", "len")}, sort_keys=True).encode())
        # merge into the entry manifest
        mpath = root / "evidence.json"
        manifest = {"records": []}
        if mpath.exists():
            try:
                manifest = json.loads(mpath.read_text(encoding="utf-8")) or {"records": []}
            except Exception as e:  # noqa: BLE001 — an unreadable manifest must not be overwritten blind
                _report_capture_failure(entry_root, role, f"existing manifest unreadable ({e}) — not overwritten")
                return None
        recs = manifest.setdefault("records", [])
        if not any(r.get("hash") == h for r in recs):
            recs.append(record)
            try:
                mpath.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            except Exception as e:  # noqa: BLE001
                recs.remove(record)
                _report_capture_failure(entry_root, role, f"manifest write failed ({e})")
                return None
        return record
    except Exception as e:  # noqa: BLE001
        _report_capture_failure(entry_root, role, str(e))
        return None


def _report_capture_failure(entry_root, role: str, reason: str) -> None:
    """Best-effort stderr line: the confirmation proceeds, the operator can see
    the proof was not stored."""
    import contextlib
    import sys

    with contextlib.suppress(Exception):
        print(f"[evidence] {role} capture skipped for {entry_root}: {reason}", file=sys.stderr)


def verify(engagement_dir, entry_id: str = "") -> dict:
    """Re-hash every blob + re-derive manifest self-hashes. Returns
    {entries: {eid: [problems...]}} — empty lists = clean. Used by the
    report path; drift renders as a staleness warning."""
    out: dict[str, list[str]] = {}
    try:
        base = Path(engagement_dir) / "exploits"
        if not base.exists():
            return {"entries": {}}
        roots = [_entry_root(engagement_dir, entry_id)] if entry_id else sorted(base.iterdir())
        for root in roots:
            _adopt_nested(root)
            eid = root.name
            problems: list[str] = []
            mpath = root / "evidence" / "evidence.json"
            if not mpath.exists():
                continue
            try:
                manifest = json.loads(mpath.read_text(encoding="utf-8"))
            except ValueError:
                out[eid] = ["evidence.json unreadable (corrupt manifest)"]
                continue
            for rec in manifest.get("records", []):
                h = str(rec.get("hash") or "")
                role = str(rec.get("role") or "?")
                blob = root / "evidence" / h[:2] / f"{h}.bin"
                if not blob.exists():
                    problems.append(f"{role}: blob missing ({h[:12]})")
                    continue
                data = blob.read_bytes()
                if _sha(data) != h:
                    problems.append(f"{role}: blob hash DRIFT ({h[:12]} recorded, {_sha(data)[:12]} now)")
                elif len(data) != int(rec.get("len") or -1):
                    problems.append(f"{role}: length drift ({rec.get('len')} recorded, {len(data)} now)")
                expect_self = _sha(
                    json.dumps({k: rec.get(k) for k in ("role", "hash", "len")}, sort_keys=True).encode()
                )
                if str(rec.get("self") or "") != expect_self:
                    problems.append(f"{role}: manifest self-hash mismatch (edited after capture?)")
            if problems:
                out[eid] = problems
        return {"entries": out}
    except Exception as e:  # noqa: BLE001
        return {"entries": {}, "error": str(e)}
