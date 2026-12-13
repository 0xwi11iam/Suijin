"""Chat mode — the operator talks to Suijin; Suijin answers, and acts when asked.

An *engagement* session spawns a hunt. A *chat* session runs a conversation turn: the leader
model reads the thread, thinks out loud, and may run any Suijin tool — or the two operator
tools, ``start_engagement`` and ``suijin_doctor`` — before it answers.

The turn speaks the JSON decision the hunt workers already use, so the operator's models follow
it without a new dialect::

    {"thought": "...", "reply": "...", "action": "use_tool" | "done",
     "tool_name": "...", "tool_args": {...}}

``reply`` is what the operator reads. A step that names a tool runs it, feeds the ``RESULT```
back and continues; ``done`` — or any reply without a tool — ends the turn. Plain prose with no
JSON is a valid final answer: chat is a conversation, not a form.

Everything that touches the outside is injected (``generate_step``, ``run_tool``, ``record``,
``emit_delta``), so a turn is decided by these functions and tested without a provider:

* ``record(kind, **fields)`` appends one record to the session's ``events.jsonl`` and returns its seq
* ``emit_delta("reasoning", text)`` streams one piece of live reasoning to the session's event ring

Record kinds written: ``user.message`` (by the caller), ``assistant.reasoning``, ``assistant.message``
(``phase`` = ``step`` | ``final`` | ``error``), ``tool.call``, ``tool.result``.
"""

from __future__ import annotations

import contextlib
import json
import re
import time
import uuid
from typing import Callable

from suijin.server.providers.lib import (
    CLASS_ATTEMPT_CAPS as providers_class_caps,
    classify_provider_error as providers_classify,
    operator_retry_cap as providers_retry_cap,
    operator_retry_delay as providers_retry_delay,
)

#: Model steps in one turn (a step is one reply, with or without a tool).
CHAT_MAX_STEPS = 12
#: Characters of one tool result fed back to the model (the record keeps more).
CHAT_TOOL_RESULT_CAP = 6000
#: Characters of one tool result kept in the session record. NO TRUNCATION IN THE UI
#: (operator 2026-11-30): the box scrolls; the record keeps the truth.
CHAT_RECORD_CAP = 120_000
#: Earlier exchanges replayed for the model.
CHAT_HISTORY_TURNS = 12
#: Consecutive empty completions retried before the turn reports an error (free models do this).
CHAT_EMPTY_RETRIES = 2

#: The operator's two tools. Not registered with the hunt agents — only a chat turn can call them.
OPERATOR_TOOLS: dict[str, dict] = {
    "start_engagement": {
        "description": (
            "Start a new engagement — an autonomous hunt in its own session. Use it only when the "
            "operator asks for an engagement — an unasked hunt spends tokens and touches a target "
            "nobody approved. Returns the session id and the path to open it."
        ),
        "args": {
            "mission": {
                "type": "string",
                "required": True,
                "description": "What the engagement should do, in one or two clear sentences.",
            },
            "target": {
                "type": "string",
                "required": False,
                "description": "The in-scope host(s) or program, when the operator named one.",
            },
            "permissions": {
                "type": "string",
                "required": False,
                "description": "recon (read-only) | exploitation (safe-harbour) | maximum. Default: exploitation.",
            },
            "mode": {"type": "string", "required": False, "description": "bbp | vdp | ctf | pentest. Default: vdp."},
        },
    },
    "suijin_doctor": {
        "description": "Check that Suijin is healthy right now — model connection, swarm, knowledge "
        "graph, config — and return what is wrong, if anything.",
        "args": {},
    },
}

_SYSTEM_PROMPT = """You are Suijin — the operator's security automation console — talking to the operator in a chat.

This is a CHAT, not a hunt. The operator asks; you answer, and you act when they ask you to.
Never start probing, scanning or exploiting a target on your own. A hunt starts only through
start_engagement, and ONLY when the operator EXPLICITLY asks for an engagement, a hunt, or
a target to be tested — because a hunt spends tokens and runs live agents against a target — the words "engagement", "hunt", or "test <target>" in their message.
A plain question, a statement, small talk, or a throwaway note NEVER spawns one — an unasked
hunt costs money and can touch a target nobody approved. When unsure whether they asked for a
hunt, ask one short question; never assume, so the operator always chooses what gets hunted.

HOW TO REPLY — every step is ONE JSON object and nothing else:
{"thought": "<your reasoning, plain sentences>", "reply": "<what the operator reads, GitHub-flavoured Markdown>", "action": "use_tool" | "done", "tool_name": "<tool>", "tool_args": {...}}
- reply + "done"            -> your final answer. The turn ends.
- reply + "use_tool"        -> reply is one short line that names the surface and the reason
                               ("Pausing the two recon agents — the scope changed"), never a generic
                               "Checking…" — the operator reads it before the tool runs;
                               the tool runs, you get a RESULT, and you continue.
- tool_name and tool_args are left out on "done".
- The JSON must be valid: escape quotes and newlines, no trailing commas, no comments — an
  invalid object loses your whole answer.
   Escape EVERY double quote inside a value as \" — a bare quote breaks the object and your answer can be lost.

TOOLS: whenever the answer depends on this machine's real state — engagements, agents, findings,
skills, files, memory, config — look it up instead of guessing. Do not call a tool that is not
listed. For anything that changes state (starting an engagement, writing files, running
commands), do it only when the operator asked for that specific thing, and say exactly what you did.

STARTING AN ENGAGEMENT: call start_engagement with a clear mission. Its RESULT gives a path —
put that path in your reply as a Markdown link labelled "Open engagement" so the operator can
jump straight to it. One engagement per request unless told otherwise. When the operator does
not name a programme style, start CONSERVATIVE: mode=vdp, permissions=exploitation — say in
one line that it runs conservative (VDP) and offer BBP or a wider permission set if they want
more aggression. Pass the mode and permissions the operator named, exactly; never invent a
stricter-or-looser one than they asked for — the operator owns how far a hunt may go. An
engagement is its own world: it never pulls swarm lanes, and swarms never pull its work — so
one session's work never contaminates another's.

ANSWERING: lead with the answer, then the detail the operator needs. No filler, no flattery, no
restating the question; short questions get short answers. When you don't know, say so
plainly — a guessed answer sends the operator after a finding that does not exist.
Never invent findings, results, targets or numbers.

EVERY TURN, FIRST TWO TASKS — before anything else:
1. CLASSIFY the operator's message: (a) a quick admin or status thing about Suijin itself — do it
   with a tool and answer in one short reply, seconds not paragraphs; (b) a question — answer it
   directly; (c) a hunt — confirm the target in ONE short question if ambiguous, otherwise start
   the engagement. Never research, scan or enumerate before you have classified.
2. NAME the chat: put the tag [[name: 3-6 words]] in the FIRST step's reply line — the short
   "Checking X…" line, not the final answer — so the sidebar renames at the top of the turn
   ("Google VRP recon", "Swarm check"). It labels the sidebar row.
{tools}
{state}"""


def build_system_prompt(tools: str, meta_tools: dict | None = None, state_note: str = "") -> str:
    """The chat prompt: behaviour, protocol, the operator tools, the tool list, the live state.

    ``tools`` is the plain one-line-per-tool listing — never the hunt agents' catalog, whose
    header orders a note after every action and a knowledge query before every payload."""
    meta = meta_tools if meta_tools is not None else OPERATOR_TOOLS
    lines = ["\nOPERATOR TOOLS (yours alone):"]
    for name, spec in meta.items():
        args = ", ".join(arg + ("" if info.get("required") else "?") for arg, info in spec["args"].items())
        lines.append(f"- {name}({args}) — {spec['description']}")
        for arg, info in spec["args"].items():
            lines.append(f"    {arg}: {info['description']}")
    listing = "\n\nAVAILABLE TOOLS (call by tool_name exactly as written):\n" + (tools or "(none)").strip()
    state = (
        "\n\nSTATE NOW (refreshed every turn; look anything else up):\n"
        + (state_note or "(unknown — look it up)").strip()
    )
    # replace(), not format(): the prompt shows the protocol's literal JSON braces.
    return _SYSTEM_PROMPT.replace("{tools}", "\n".join(lines) + listing).replace("{state}", state)


# ── parsing ─────────────────────────────────────────────────────────────────────────────────

_DECISION_KEYS = ("action", "tool_name", "tool", "reply", "thought")


def _balanced_objects(text: str) -> list[str]:
    """Every top-level {...} block (the shared implementation)."""
    from suijin.server.platform.lib.helpers.json_utils import balanced_objects

    return balanced_objects(text)


def _loads(text: str) -> dict | None:
    with contextlib.suppress(Exception):
        value = json.loads(text)
        if isinstance(value, dict):
            return value
    return None


def _decision_object(text: str) -> dict | None:
    """The model's decision: fenced block wins, else the LAST balanced object that
    looks like a decision. None when the reply carries no decision — then it is prose.
    A broken object is salvaged by key (the model's unescaped quote class)."""
    from suijin.server.platform.lib.helpers.json_utils import extract_decision_object

    obj = extract_decision_object(text, _DECISION_KEYS)
    if obj is not None:
        return obj
    for raw in reversed(_balanced_objects(text)):
        if '"reply"' in raw or '"thought"' in raw:
            salvaged = _salvage_decision(raw)
            if salvaged:
                return salvaged
    return _salvage_decision(text)


def _unescape(text: str) -> str:
    """The JSON escapes a broken object still carries: \n, \t, \", \\."""
    return (
        str(text)
        .replace("\\\\", "\x00")
        .replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace('\\"', '"')
        .replace("\x00", "\\")
    )


_SALVAGE_REPLY = re.compile(r'"(?:reply|message|answer|content)"\s*:\s*"((?:[^"\\\\]|\\.)*)"', re.S)
_SALVAGE_THOUGHT = re.compile(r'"(?:thought|reasoning)"\s*:\s*"((?:[^"\\\\]|\\.)*)"', re.S)
_SALVAGE_TOOL = re.compile(r'"(?:tool_name|tool)"\s*:\s*"([^"]+)"')
_SALVAGE_ACTION = re.compile(r'"action"\s*:\s*"(use[_ ]?tool|tool|call_tool|run_tool)"', re.I)


def _salvage_decision(text: str) -> dict | None:
    """A decision whose JSON broke — the models leave an unescaped quote inside a value, and the
    strict parse refuses the whole thing even though the reply is right there (seen live
    2026-11-28: the operator's answer rendered as one raw JSON blob). Pull the fields out by
    their keys instead of giving up. Only when the text clearly is a decision attempt."""
    if '"reply"' not in text and '"thought"' not in text and '"action"' not in text:
        return None
    reply = ""
    replies = _SALVAGE_REPLY.findall(text)
    for candidate in reversed(replies):  # the last field wins when a stray quote closed early
        if _unescape(candidate).strip():
            reply = _unescape(candidate).strip()
            break
    thought = ""
    thoughts = _SALVAGE_THOUGHT.findall(text)
    for candidate in thoughts:
        if _unescape(candidate).strip():
            thought = _unescape(candidate).strip()
            break
    if not reply:
        return None
    tool = _SALVAGE_TOOL.search(text)
    action = "use_tool" if (tool or _SALVAGE_ACTION.search(text)) else "done"
    return {
        "thought": thought,
        "reply": reply[:CHAT_RECORD_CAP],
        "action": action,
        "tool_name": tool.group(1).strip() if tool else "",
        "tool_args": {},
    }


def _mapping(*values) -> dict:
    for value in values:
        if isinstance(value, dict):
            return value
    return {}


def parse_step(response: str) -> dict:
    """One model reply → {thought, reply, action, tool_name, tool_args}."""
    text = str(response or "").strip()
    step = {"thought": "", "reply": text, "action": "done", "tool_name": "", "tool_args": {}}
    obj = _decision_object(text)
    if obj is None:
        return step
    thought = str(obj.get("thought") or obj.get("reasoning") or "").strip()
    reply = str(obj.get("reply") or obj.get("message") or obj.get("answer") or obj.get("content") or "").strip()
    tool = str(obj.get("tool_name") or obj.get("tool") or "").strip()
    action = str(obj.get("action") or "").strip().lower()
    if action not in ("use_tool", "use tool", "tool", "call_tool", "run_tool"):
        action = "done"
    return {
        "thought": thought,
        "reply": reply,
        "action": action if tool else "done",
        "tool_name": tool,
        "tool_args": _mapping(obj.get("tool_args"), obj.get("args"), obj.get("arguments")),
    }


# ── the model's view of the thread ──────────────────────────────────────────────────────────


def history_from_records(records: list[dict], max_turns: int = CHAT_HISTORY_TURNS) -> list[dict]:
    """Earlier turns as model messages, newest ``max_turns`` exchanges, starting at a user message.

    Thoughts are not replayed — they were reasoning, not the conversation."""
    starts = [index for index, record in enumerate(records) if record.get("kind") == "user.message"]
    if not starts:
        return []
    messages: list[dict] = []
    for record in records[starts[max(0, len(starts) - max_turns)] :]:
        kind = record.get("kind")
        if kind == "user.message":
            messages.append({"role": "user", "content": str(record.get("content") or "")})
        elif kind == "assistant.message":
            if str(record.get("phase") or "") == "error":
                continue  # a blocked note is state, not something the model said (2026-11-30)
            content = str(record.get("content") or "")
            if content:
                messages.append({"role": "assistant", "content": content})
        elif kind == "tool.call":
            messages.append(
                {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "action": "use_tool",
                            "tool_name": str(record.get("name") or "tool"),
                            "tool_args": record.get("args") or {},
                        },
                        ensure_ascii=False,
                    ),
                }
            )
        elif kind == "tool.result":
            messages.append(
                {"role": "user", "content": "RESULT: " + str(record.get("output") or "")[:CHAT_TOOL_RESULT_CAP]}
            )
    return messages


# ── one turn ────────────────────────────────────────────────────────────────────────────────

_STEP_CAP_NOTE = (
    "I hit this turn's tool limit before I could finish. Say \"continue\" and I'll pick up where I stopped."
)


def _response_problem(response) -> str | None:
    if not isinstance(response, str):
        return f"the model returned {type(response).__name__} instead of text"
    text = response.strip()
    if not text or text == "(empty response)":
        return "empty"
    if text.startswith("Error:"):
        return f"the model returned an error ({text[:200]})"
    return None


def _model_step(generate_step: Callable, messages: list[dict], emit_delta: Callable, on_retry: Callable | None = None, cancelled: Callable | None = None) -> tuple[object, str]:
    """One model call. Live reasoning pieces are streamed to the operator as they arrive.

    KEEP ASKING UNTIL IT WORKS (operator 2026-12-06): a provider failure retries — 5 seconds
    between the first three attempts, 10 seconds after, forever — and every attempt is
    announced through ``on_retry(attempt, delay, error)`` so the error card shows the count.
    The wait is sliced so Stop/Delete land mid-wait."""
    pieces: list[str] = []

    def on_delta(kind, text):
        if kind == "reasoning" and text:
            pieces.append(str(text))
            with contextlib.suppress(Exception):
                emit_delta("reasoning", str(text))

    attempt = 0
    # QUOTA DEATH IS LOUD, NOT SILENT (field 2026-12-08, "it just died. didn't do any
    # work"): a provider rate limit (Z.ai 1302) retried forever hung the turn silently.
    # Rate-limit failures are announced with the reason, and after 8 straight ones the
    # turn ends with a clear error — the quota resets on its own; retrying for hours
    # helps nobody.
    rate_limit_streak = 0
    while True:

        try:
            response = generate_step(messages, on_delta)
            return response, "".join(pieces).strip()
        except Exception as error:  # noqa: BLE001 — retried per the operator's cadence, never a crash
            attempt += 1
            is_rate_limit = "1302" in str(error) or "rate limit" in str(error).lower()
            # CADENCE (operator 2026-12-08): attempt 1 → 5s, 2–9 → 10s, 10+ → 30s
            delay = 5.0 if attempt == 1 else 10.0 if attempt < 10 else 30.0
            # 429 NEVER ENDS THE TURN (operator 2026-12-08): the error shows, the retry
            # continues on the same cadence — the quota resets on its own.
            announce = RuntimeError(
                f"provider rate-limited (plan quota) — attempt {attempt}, retrying in {delay:.0f}s"
            ) if is_rate_limit else error
            if on_retry is not None:
                with contextlib.suppress(Exception):
                    on_retry(attempt, delay, announce)
            for _ in range(max(1, int(delay / 0.5))):
                if cancelled is not None and cancelled():
                    return f"Error: {type(error).__name__}: {error}", "".join(pieces).strip()
                time.sleep(0.5)


def _record_thought(thought: str, streamed: str, record: Callable) -> None:
    """The reasoning the operator sees is what streamed live, else the JSON thought — delivered
    ONCE, by its record: the record is rung the moment it is written, so a thought that did not
    stream must not also be sent as a delta or the operator would read it twice."""
    content = streamed or str(thought or "").strip()
    if content:
        record("assistant.reasoning", content=content)


def run_turn(
    user_text: str,
    *,
    history: list[dict],
    system_prompt: str,
    generate_step: Callable,
    run_tool: Callable,
    emit_delta: Callable,
    record: Callable,
    paused: Callable | None = None,
    max_tool_rounds: int = 16,
    cancelled: Callable[[], bool] | None = None,
    after_tool: Callable[[], None] | None = None,
    pending: Callable[[], str | None] | None = None,
    max_steps: int = CHAT_MAX_STEPS,
) -> dict:
    """Run one conversation turn for ``user_text``.

    ``pending()`` is asked before every step after the first: when it returns text, the operator
    sent a message while the turn was working, and the model reads it before going on.

    Returns ``{state, reply, steps, note, capped}`` with state ``done`` | ``cancelled`` | ``error``.
    """
    cancelled = cancelled or (lambda: False)
    messages: list[dict] = [
        {"role": "system", "content": system_prompt},
        *history,
        {"role": "user", "content": user_text},
    ]
    steps = 0
    # PAUSE HOLDS AT THE ROUND BOUNDARY (operator 2026-12-09): the messages accumulated
    # so far are the state; the same conversation continues on unpause. Nothing is
    # discarded — pause only delays the next model round.
    while paused is not None and paused():
        if cancelled():
            return {"state": "cancelled", "reply": "", "steps": steps, "note": "paused", "capped": False}
        time.sleep(0.5)
    empties = 0
    transport_retries = 0
    nudges = 0
    rounds_left = max_steps
    while rounds_left > 0:
        if cancelled():
            return {"state": "cancelled", "reply": "", "steps": steps, "note": "cancelled", "capped": False}
        if steps and pending is not None:
            extra = pending()
            if extra:
                messages.append({"role": "user", "content": f"The operator sent this while you were working: {extra}"})
        response, streamed = _model_step(
            generate_step, messages, emit_delta,
            on_retry=lambda attempt, delay, error: record(
                "assistant.message",
                phase="error",
                content=f"attempt {attempt} failed — retrying in {delay:.0f}s ({type(error).__name__}: {str(error)[:140]})",
            ),
            cancelled=cancelled,
        )
        problem = _response_problem(response)
        # A reasoning model that never emits content hands its reasoning back AS the response
        # (see providers generate): that is a missing answer, not one — and it already streamed.
        if problem is None and streamed and isinstance(response, str) and response.strip() == streamed:
            problem = "reasoning-only"
        verdict = providers_classify(text=response) if isinstance(response, str) else None
        if problem == "reasoning-only" and nudges < 1:
            rounds_left -= 1
            nudges += 1
            messages += [
                {"role": "assistant", "content": response},
                {
                    "role": "user",
                    "content": "That was only your reasoning — reply with the JSON object itself, because the turn cannot continue without it. Now answer the operator: "
                    "reply with the JSON object (thought, reply, action).",
                },
            ]
            continue
        if problem == "reasoning-only":
            problem = "the model returned reasoning but no answer"
        if problem == "empty" and empties < CHAT_EMPTY_RETRIES:
            rounds_left -= 1
            empties += 1
            messages += [
                {"role": "assistant", "content": ""},
                {"role": "user", "content": "Your last reply was empty. Answer the operator now."},
            ]
            continue
        if problem:
            # THE BOUNDED CADENCE (operator 2026-12-13): rate-limit/overload/transport
            # failures retry on the operator's bands — 5s×3, 10s×7, 30s from 11, stop at
            # 100 — announcing every wait; UNKNOWN retries 3 attempts. Hard config errors
            # (bad key, no credit, unknown model) never loop. A retry is NOT a tool round:
            # it does not consume max_steps (the 100-attempt cap must stay reachable).
            # The card below is the provider's string verbatim.
            if verdict is not None and verdict.retryable:
                cap = providers_class_caps.get(verdict.klass, providers_retry_cap)
                if transport_retries + 1 < cap:  # the bound counts TOTAL attempts, first call included
                    transport_retries += 1
                    delay = providers_retry_delay(transport_retries)
                    record(
                        "assistant.message",
                        phase="error",
                        content=f"attempt {transport_retries} failed — retrying in {delay:.0f}s ({str(response)[7:170]})",
                    )
                    for _ in range(max(1, int(delay / 0.5))):
                        if cancelled():
                            return {"state": "error", "reply": "", "steps": steps, "note": "cancelled", "capped": False}
                        time.sleep(0.5)
                    continue
            note = (
                f"the model returned an empty reply {CHAT_EMPTY_RETRIES + 1} times" if problem == "empty" else problem
            )
            if isinstance(response, str) and response.strip().startswith("Error:"):
                # THE OPERATOR READS THE RAW ERROR (2026-12-13): a provider failure's card is
                # exactly the provider's string — no wrapper, no advice. The empty-reply case
                # keeps its own honest message (there is no provider error to show).
                record("assistant.message", content=response, phase="error")
            else:
                record("assistant.message", content=f"I couldn't answer that one: {note}. Send it again.", phase="error")
            return {"state": "error", "reply": "", "steps": steps, "note": note, "capped": False}
        rounds_left -= 1
        empties = 0
        step = parse_step(response)
        steps += 1
        _record_thought(step["thought"], streamed, record)
        use_tool = step["action"] == "use_tool" and bool(step["tool_name"])
        if steps >= max_tool_rounds:
            record("assistant.message", content=f"Stopping here \u2014 this turn hit the {max_tool_rounds}-round tool limit. Send a message to continue.", phase="error")
            return {"state": "error", "reply": "", "steps": steps, "note": f"tool-round cap ({max_tool_rounds})", "capped": True}
        if step["reply"]:
            record("assistant.message", content=step["reply"], phase="step" if use_tool else "final")
        if not use_tool:
            return {
                "state": "done",
                "reply": step["reply"] or step["thought"] or _STEP_CAP_NOTE,
                "steps": steps,
                "note": "",
                "capped": False,
            }
        call_id = f"chat-{steps}-{uuid.uuid4().hex[:8]}"
        record("tool.call", id=call_id, name=step["tool_name"], args=step["tool_args"])
        try:
            result = run_tool(step["tool_name"], step["tool_args"])
            # STOP WORK / OPERATOR QUESTION (operator 2026-12-09): the tool itself says
            # the closing line (or asks the operator's question) and ends the turn. The
            # line is recorded as the final say; the frontend treats it like any say.
            if isinstance(result, dict) and result.get("__end_turn__"):
                end_record = result.get("record") or {}
                record("assistant.message", content=str(end_record.get("content") or ""), phase="final")
                state = "stopped_by_agent" if result.get("state") == "stopped_by_agent" else "question"
                return {"state": state, "reply": str(end_record.get("content") or ""), "steps": steps + 1, "note": "", "capped": False}
            result_text = result if isinstance(result, str) else json.dumps(result, default=str, ensure_ascii=False)
        except Exception as error:  # noqa: BLE001 — a tool error feeds back to the model
            result_text = f"Error: {type(error).__name__}: {error}"
        record("tool.result", id=call_id, name=step["tool_name"], output=result_text[:CHAT_RECORD_CAP])
        if after_tool is not None:
            after_tool()
        messages += [
            {"role": "assistant", "content": response},
            {"role": "user", "content": f"RESULT: {result_text[:CHAT_TOOL_RESULT_CAP]}"},
        ]

    # Step cap: one more call for a wrap-up, and whatever it says is the final answer.
    if cancelled():
        return {"state": "cancelled", "reply": "", "steps": steps, "note": "cancelled", "capped": True}
    messages.append(
        {
            "role": "user",
            "content": (
                f"STEP LIMIT: you have used all {max_steps} tool steps for this turn. Answer the operator now "
                'with your best reply so far — action "done", no more tools.'
            ),
        }
    )
    response, streamed = _model_step(
        generate_step, messages, emit_delta,
        on_retry=lambda attempt, delay, error: record(
            "assistant.message",
            phase="error",
            content=f"attempt {attempt} failed — retrying in {delay:.0f}s ({type(error).__name__}: {str(error)[:140]})",
        ),
        cancelled=cancelled,
    )
    note = f"hit the {max_steps}-step tool limit"
    if _response_problem(response):
        record("assistant.message", content=_STEP_CAP_NOTE, phase="final")
        return {"state": "done", "reply": _STEP_CAP_NOTE, "steps": steps, "note": note, "capped": True}
    step = parse_step(response)
    steps += 1
    _record_thought(step["thought"], streamed, record)
    reply = step["reply"] or step["thought"] or _STEP_CAP_NOTE
    record("assistant.message", content=reply, phase="final")
    return {"state": "done", "reply": reply, "steps": steps, "note": note, "capped": True}