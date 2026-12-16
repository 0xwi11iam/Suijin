"""console_api · knowledge — moved out of misc_routes, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

import suijin.server.web.console_api as _facade  # the shared core + state

from fastapi import APIRouter, Body, HTTPException  # noqa: F401
from fastapi.responses import JSONResponse  # noqa: F401

router = APIRouter()  # this domain's routes; assembled into the console router

def _kg_path() -> _facade.Path:
    with _facade.contextlib.suppress(Exception):
        from suijin.server.platform.lib.workspace import WORKSPACE_DIR

        base = _facade.Path(WORKSPACE_DIR)
        root = base.parent if base.name == "config" else base
        return root / "intel" / "knowledge_graph.json"
    return _facade.Path.home() / ".suijin" / "intel" / "knowledge_graph.json"

def _kg_graph_data() -> dict:
    """The live knowledge graph from whichever backend is configured.

    Every backend implements get_all_targets/get_constraints, so the
    mindmap works on JSON, LadybugDB and Neo4j without knowing which one
    answered. `methodology` is operator-owned and stays in the JSON file;
    merge it in so the map keeps its playbook branch.
    """
    data: dict = {}
    with _facade.contextlib.suppress(Exception):
        from suijin.modules.redteam.lib.intel.kg_backend import get_backend

        backend = get_backend(lambda: _facade._kg_path())
        for target in backend.get_all_targets():
            constraints = backend.get_constraints(target)
            if isinstance(constraints, dict):
                data[str(target)] = constraints
    with _facade.contextlib.suppress(Exception):
        path = _facade._kg_path()
        if path.is_file():
            raw = _facade.json.loads(path.read_text(errors="replace"))
            if isinstance(raw, dict) and isinstance(raw.get("methodology"), dict) and "methodology" not in data:
                data["methodology"] = raw["methodology"]
    return data

@router.get("/api/console/memory-graph")
def memory_graph():
    """The fullscreen mindmap: MEMORY → External/Internal TARGETS → each
    target carries Info / Endpoints / Vulnerabilities branches populated with
    its real intel entries, plus cross-links where evidence mentions other
    targets. Per-target housekeeping — the AI cleans up per target during an
    engagement. Local-only: reads the operator workspace, never leaves it."""
    data = _facade._kg_graph_data()
    if not isinstance(data, dict) or not data:
        return {"nodes": [], "edges": [], "stats": {"nodes": 0, "edges": 0, "entries": 0}, "missing": True}

    ENDPOINT_HINT = _facade.re.compile(r"/|:\d|\.", _facade.re.I)
    _NEGATIVE_VERDICT_RX = _facade.re.compile(
        r"not exploitable|validated and (filtered|rejected|dropped)|properly (validated|escaped|filtered)"
        r"|correct(ly)? (xml )?escap|signature is cryptographically bound|no dangling"
        r"|allowlist is host-parsed|context-bound|half-decommissioned|resolves? cleanly"
        r"|(is|are) (not|never) ( exploitable|vulnerable|abusable)", _facade.re.I)

    # Categories are the agent's own free text (write_note category=…) — "csrf"
    # never made the vuln set, so confirmed findings filed under Info/Endpoints
    # while Vulnerabilities read 0 (operator screenshot 2026-11-29). A finding is
    # a finding by shape too: severity, an EXP id, a POC verdict, or vuln wording.
    _VULN_RULE_RX = _facade.re.compile(
        r"\b(csrf|xss|ssrf|idor|sqli|sql injection|rce|lfi|rfi|xxe|open redirect|"
        r"privilege escalation|auth bypass|access control|takeover|exposed|"
        r"unauthenticated|missing authorization|decorative|presence-only|"
        r"completely absent|poc verified|exploit)\b",
        _facade.re.I,
    )

    # HONEST SORT v3 (operator screenshot 2026-11-29: "loads of things that aren't
    # even vulnerabilities and things that say not exploitable"). The agent ALREADY
    # sorts at ingest — record_finding's finding_type IS the AI's judgement:
    #   demonstrated → verified_cve / bypass / verified (claim-time verified, POC ran)
    #   observed     → behavior / blocks / rate_limit / waf / false_positive
    # The graph now TRUSTS that sort. Text-pattern guessing is gone: a rule that
    # says "open redirect … NOT exploitable" was swept into vulns by the old regex
    # because the words matched — that was the bug.
    def _entry_is_vuln(entry: dict) -> bool:
        cat = str(entry.get("category") or "").lower()
        if cat in {"verified_cve", "bypass", "verified", "exploit"}:
            return True
        if cat in {"behavior", "blocks", "rate_limit", "waf", "false_positive", "info"}:
            return False
        # unknown category — judge by markers only, and NEVER by vulnerable WORDS:
        # a negative verdict ("validated", "not exploitable") settles it as info.
        if str(entry.get("severity") or "").lower() in {"critical", "high", "medium", "low"}:
            return True
        text = f"{entry.get('rule', '')} {entry.get('evidence', '')}"
        if _facade.re.search(r"\bEXP-\d+", text) or "catalog_exploit" in text:
            return True
        if _NEGATIVE_VERDICT_RX.search(text):
            return False
        return bool(_VULN_RULE_RX.search(text))

    def _norm(s: str) -> str:
        return _facade.re.sub(r"[^a-z0-9.:/_\-* ]+", "", s.lower()).strip()

    def _host_of(key: str) -> str:
        if _facade.re.match(r"^[a-z]+://", key, _facade.re.I):
            m = _facade.re.match(r"^[a-z]+://([^/?#]+)", key, _facade.re.I)
            return (m.group(1) if m else "").lower()
        if "://" not in key and "/" not in key and ENDPOINT_HINT.search(key):
            return key.lower()
        return ""

    nodes: dict[str, dict] = {}
    total_entries = 0
    for raw_id, payload in data.items():
        key = str(raw_id).strip()
        if not key:
            continue
        kind = _facade._node_kind(key)
        host = _host_of(key) if kind == "url" else ""
        cats: dict[str, int] = {}
        entries_flat: list[dict] = []
        entry_count = 0
        if isinstance(payload, dict):
            for cat, entries in payload.items():
                if isinstance(entries, list):
                    cats[str(cat)] = len(entries)
                    entry_count += len(entries)
                    for e in entries[:60]:
                        if isinstance(e, dict):
                            entries_flat.append({
                                "category": str(cat),
                                "rule": str(e.get("rule") or "")[:400],
                                "evidence": str(e.get("evidence") or "")[:500],
                                "confidence": e.get("confidence"),
                                "severity": str(e.get("severity") or ""),
                                "verified": bool(e.get("verified")),
                            })
        total_entries += entry_count
        label = key
        if kind == "url":
            label = _facade.re.sub(r"^[a-z]+://", "", key, flags=_facade.re.I).rstrip("/")
            if len(label) > 64:
                label = label[:61] + "…"
        nodes[key] = {
            "id": key, "label": label, "kind": kind, "host": host,
            "internal": kind == "internal" or (host != "" and bool(_facade._PRIVATE_IP.match(host))),
            "entryCount": entry_count, "categories": cats, "entries": entries_flat,
        }

    # ── pass A: the TARGET set — registrable domains + internal bases ──
    targets: set[str] = set()
    internal_targets: set[str] = set()
    for key, meta in nodes.items():
        k = _norm(key)
        if meta["kind"] == "external":
            reg = _facade._registrable(k)
            if reg:
                targets.add(reg)
        elif meta["kind"] == "url":
            h = meta["host"]
            if h:
                if _facade._PRIVATE_IP.match(h) or any(h == n or h.endswith(n) for n in _facade._INTERNAL_NAMES):
                    internal_targets.add(h)
                else:
                    reg = _facade._registrable(h)
                    if reg:
                        targets.add(reg)
        elif meta["kind"] == "internal":
            internal_targets.add(k)
    targets.discard("")

    # ── pass B: resolve every node to ONE target (layered, first hit wins) ──
    def resolve_target(key: str, meta: dict) -> str | None:
        kind = meta["kind"]
        k = _norm(key)
        if kind == "internal":
            # an internal node always resolves to its own host/base
            return meta["host"] or k
        if kind == "url":
            h = meta["host"]
            if h:
                if h in internal_targets:
                    return h
                reg = _facade._registrable(h)
                if reg in targets:
                    return reg
                return reg or None
            return None
        if kind == "external":
            reg = _facade._registrable(k)
            if reg in targets:
                return reg
            m = _facade.re.match(r"github\.com/([^/]+)", k)
            if m:
                org = m.group(1).lower()
                if len(org) >= 4:
                    for t in sorted(targets, key=len, reverse=True):
                        if org == t.split(".")[0] or org in k:
                            return t
            if "npm:" in k:
                stem = _facade.re.sub(r"npm:|@.*|\(.*\)", "", k).lower()
                for t in sorted(targets, key=len, reverse=True):
                    base = t.split(".")[0]
                    if len(base) >= 5 and base in stem:
                        return t
            for t in sorted(targets, key=len, reverse=True):
                base = t.split(".")[0]
                if len(base) >= 5 and base in k:
                    return t
            return "__unsorted__"
        return None  # methodology / agents live on their own branches

    assignment: dict[str, str | None] = {}
    for key, meta in nodes.items():
        assignment[key] = resolve_target(key, meta)

    # ── pass C: classify entries into the three branches per target ──
    # target → branch → synthesized leaves (deduped by rule text)
    branch_leaves: dict[str, dict[str, list[dict]]] = {}
    def add_leaf(target: str, branch: str, entry: dict, ref: str = "") -> None:
        slot = branch_leaves.setdefault(target, {}).setdefault(branch, [])
        # GROUP by rule prefix — 98 identical "GET /admin returns 20…" entries
        # are ONE node ("GET /admin · ×98"), never a wall of repeated text.
        toks = entry["rule"][:60].split()
        group_key = " ".join(toks[:2]) if toks else entry["rule"][:40]
        for leaf in slot:
            if leaf["group"] == group_key:
                leaf["count"] += 1
                if not leaf["severity"] and entry.get("severity"):
                    leaf["severity"] = entry["severity"]
                if entry.get("verified"):
                    leaf["verified"] = True
                return
        cap = 24 if branch == "vulns" else 12
        if len(slot) >= cap:
            # over cap: merge into the nearest existing group instead
            if slot:
                slot[-1]["count"] += 1
            return
        slot.append({**entry, "ref": ref, "group": group_key, "count": 1,
                     "rule": " ".join(toks[:4])[:60] or entry["rule"][:60],
                     "full": entry})

    for key, meta in nodes.items():
        t = assignment.get(key)
        if not t:
            continue
        is_endpoint = meta["kind"] in ("url",) or (meta["kind"] == "external" and key.lower() != t)
        for entry in meta["entries"]:
            branch = "vulns" if _entry_is_vuln(entry) else "info"
            add_leaf(t, branch, entry, ref=key)
        _ = is_endpoint  # endpoints render as real nodes below

    # ── assemble the tree ──
    nodes_out: dict[str, dict] = {}
    edge_set: set[tuple[str, str]] = set()

    def add_node(nid: str, label: str, kind: str, color: str, size: int, entries: list[dict] | None = None, raw: dict | None = None) -> None:
        if nid in nodes_out:
            return
        nodes_out[nid] = {"id": nid, "label": label[:64], "kind": kind, "color": color,
                          "size": size, "entryCount": len(entries or []), "entries": entries or []}

    directed_children: dict[str, set[str]] = {}

    def add_edge(s: str, t: str, ekind: str = "tree") -> None:
        if s != t and s in nodes_out and t in nodes_out:
            edge_set.add((s, t, ekind) if s < t else (t, s, ekind))
            # tree edges keep their direction: the honest branch counts read this
            if ekind == "tree":
                directed_children.setdefault(s, set()).add(t)

    add_node("__root__", "MEMORY", "hub", "#64748b", 46)
    add_node("__ext__", "External targets", "branch", "#14b8a6", 34)
    add_node("__int__", "Internal targets", "branch", "#fb923c", 34)
    add_node("__unsorted__", "Unsorted", "branch", "#94a3b8", 22)
    add_edge("__root__", "__ext__")
    add_edge("__root__", "__int__")
    add_edge("__root__", "__unsorted__")

    BRANCH_COLOR = {"info": "#60a5fa", "endpoints": "#2dd4bf", "vulns": "#ef4444"}
    SEVERITY_COLOR = {"critical": "#ef4444", "high": "#f97316", "medium": "#eab308",
                      "low": "#84cc16", "info": "#94a3b8"}

    def add_target(target: str, internal: bool) -> str:
        nid = f"target:{target}"
        if nid in nodes_out:
            return nid
        hub = "__int__" if internal else "__ext__"
        tot = sum(len(v) for v in branch_leaves.get(target, {}).values())
        label = f"{target} · {tot}" if tot > 0 else target
        add_node(nid, label, "target" + (":internal" if internal else ":external"),
                 "#fb923c" if internal else "#14b8a6", min(64, 22 + tot * 1.4))
        add_edge(hub, nid)
        for bname, blabel in (("info", "Info"), ("endpoints", "Endpoints"), ("vulns", "Vulnerabilities")):
            bid = f"{nid}/{bname}"
            leaves = branch_leaves.get(target, {}).get(bname, [])
            add_node(bid, blabel, f"branch:{bname}", BRANCH_COLOR[bname], 22)
            add_edge(nid, bid)
            for i, leaf in enumerate(leaves[:40]):
                lid = f"{bid}/leaf:{i}"
                count = leaf.get("count", 1)
                count_tag = f" · ×{count}" if count > 1 else ""
                if bname == "vulns":
                    color = SEVERITY_COLOR.get((leaf.get("severity") or "info").lower(), "#94a3b8")
                    lbl = ((leaf["rule"][:46] + "…") if len(leaf["rule"]) > 47 else leaf["rule"]) + count_tag
                else:
                    color = "#38bdf8" if bname == "info" else "#5eead4"
                    lbl = ((leaf["rule"][:46] + "…") if len(leaf["rule"]) > 47 else leaf["rule"]) + count_tag
                add_node(lid, lbl, bname + ":leaf", color, 10 + (3 if leaf.get("verified") else 0) + (2 if count > 1 else 0),
                         [{**leaf.get("full", leaf), "count": count}])
                add_edge(bid, lid)
        return nid

    # endpoints: real url / subdomain nodes under their target's Endpoints branch
    endpoint_parent: dict[str, str] = {}
    for key, meta in nodes.items():
        t = assignment.get(key)
        if not t:
            continue
        internal = meta["kind"] == "internal" or (meta["kind"] == "url" and meta["host"] in internal_targets)
        tid = add_target(t, internal)
        if meta["kind"] == "url" or (meta["kind"] == "external" and key.lower() != t):
            bid = f"{tid}/endpoints"
            color = "#fb923c" if meta["internal"] else "#5eead4"
            add_node(key, meta["label"], "endpoint", color,
                     min(30, 10 + meta["entryCount"] * 2), meta["entries"], meta)
            add_edge(bid, key)
            endpoint_parent[key] = tid

    # non-endpoint nodes (repos, packages, architecture notes) → Info children
    for key, meta in nodes.items():
        t = assignment.get(key)
        if not t or meta["kind"] in ("url", "internal"):
            continue
        is_target_self = key.lower() == t
        if meta["kind"] == "external" and is_target_self:
            continue
        tid = add_target(t, internal=False)
        bid = f"{tid}/info"
        add_node(key, meta["label"], "info", "#60a5fa",
                 min(24, 10 + meta["entryCount"] * 2), meta["entries"], meta)
        add_edge(bid, key)

    # internal targets' own urls already route via endpoint pass ✓
    # ── HONEST COUNTS v2 (operator screenshot 2026-11-29: "it says 9 but there's
    # actually 20 or 30 in there"): ONE meaning for every number on the map —
    # how much content sits underneath, counted deep. Branches no longer count
    # direct children (a branch holding 9 targets reads 9 while carrying 52
    # entries); hubs, targets and branches all show the deep content weight.
    # Leaves weigh 1; endpoint nodes weigh their own entry count.
    DEEP: dict[str, int] = {}

    def deep_weight(nid: str) -> int:
        if nid in DEEP:
            return DEEP[nid]
        kids = directed_children.get(nid, set())
        if not kids:
            node = nodes_out.get(nid)
            # a leaf that carries entries counts as its entries; a bare leaf is 1
            weight = int(node.get("entryCount") or 1) if node else 1
            DEEP[nid] = weight
            return weight
        total = 0
        for kid in kids:
            total += deep_weight(kid)
        DEEP[nid] = total
        return total

    for nid, node in nodes_out.items():
        kind = node["kind"]
        if (
            kind.startswith("branch:") or kind == "branch"
            or kind in ("external_targets", "internal_targets", "unsorted")
            or nid in ("__ext__", "__int__", "__unsorted__")
        ):
            n = deep_weight(nid)
            base_label = node["label"].split(" · ")[0]
            node["label"] = (f"{base_label} · {n}" if n > 0 else base_label)[:64]
            node["entryCount"] = n
    # targets too: their label was pass-order totals; trust the same deep count
    for nid, node in nodes_out.items():
        if node["kind"].startswith("target"):
            n = deep_weight(nid)
            base_label = node["label"].split(" · ")[0]
            node["label"] = (f"{base_label} · {n}" if n > 0 else base_label)[:64]
            node["entryCount"] = n

    # ── cross-links: evidence mentioning another known node or target ──
    id_list = sorted(nodes.keys())
    cross = 0
    for key, meta in nodes.items():
        if cross >= 300:
            break
        mentioned: set[str] = set()
        text = " ".join(e["rule"] + " " + e["evidence"] for e in meta["entries"]).lower()
        if not text:
            continue
        for other in id_list:
            if other == key or len(other) < 6:
                continue
            o = _norm(other)
            if len(o) >= 6 and o in text:
                mentioned.add(other)
        for other in list(mentioned)[:4]:
            if (other in nodes_out and key in nodes_out) or other.startswith("target:"):
                add_edge(key, other, "cross")
                cross += 1

    edges = [{"source": s, "target": t, "ekind": k} for (s, t, k) in edge_set]
    return {"nodes": list(nodes_out.values()), "edges": edges,
            "stats": {"nodes": len(nodes_out), "edges": len(edges), "entries": total_entries},
            "targets": sorted({nid for nid in nodes_out if nid.startswith("target:")})}

__all__ = ['_kg_graph_data', '_kg_path', 'memory_graph']
