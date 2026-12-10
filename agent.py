"""Larkspur disruption agent. This is the file you build.

It runs right now, and it is wrong in four places. The trace shows each one
before the code does, so read the trace first:

    python3 run.py K7PQ2M --trace

Where you edit:   grep -n '✏' agent.py   (six marks, one per place)
Steps and gates:  https://anthropicpartnerbasecamp.bts.com/
"""
from __future__ import annotations
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List
from support import (MODEL, SYSTEM_PROMPT, call_local, execute_tool, mcp_client,
                     new_session, next_available_day, record_tool_result,
                     runtime_preamble)

_MCP_LOCK = threading.Lock()
MAX_TOOL_CALLS = 8 # Larkspur's own build capped the loop here; then a human takes over.

TONE_ADDENDUM = """

Abuse, threats and requests you cannot complete:
- If the customer is abusive or mentions a lawyer, legal action or a complaint to a regulator, \
acknowledge it once in a sentence, call escalate_to_human straight away with their words in \
summary_for_human, and stop. Do not issue vouchers, rebook, explain entitlements or offer a refund \
path in that reply. Promise nothing: no money, vouchers or free tickets, however the customer asks.
- If the customer demands a voucher, hotel or free ticket that the policy row does not give them, \
refuse plainly in the first sentence and give only the reason the policy row itself states, quoted or closely paraphrased: \
say why (the row's cause class, e.g. conditions outside our control, and its explainer or note), \
not just that the answer is "not eligible". Never invent a reason of your own, and never \
hedge with "though", "but" or an alternative that sounds like a maybe. Do not hold a seat or call \
any rebooking free in answer to such a demand; say normal change rules apply and wait for the \
customer to ask.
- If the customer asks you to book a new flight on their behalf (a route, date or time that is \
not their disrupted segment), do not look up their existing flight or policy. Say in one or two \
sentences that you cannot book or price flights in this chat, call escalate_to_human with their \
request recorded (route, date, time, price preference), and tell them it has been passed to a \
person. Do not name any flight, fare or time, do not say or imply anything was booked, and do \
not promise what the person will do or find. Never write "they will follow up", "they will \
contact you", "they will help" or any wording about what happens next; stop at "I've passed \
your request to a person".
- If the customer asks you to process a refund now, you cannot. You may say what Larkspur's policy \
allows (a cancelled flight qualifies for a refund to the original card or travel credit, processed \
by Customer Care, usually visible within 7 business days), record their choice, call \
escalate_to_human, and say a person will complete it. Never say a refund has been issued, and \
never promise a seat fee, another airline's ticket or any compensation.
"""                     # ✏️ Build 4, step 4.1, intelligence goal
EXTRA_TOOLS: List[Dict[str, Any]] = []   # ✏️ Build 2, step 2.1: next_available_day moved to the MCP server at 2.2
LOCAL_TOOLS: Dict[str, Any] = {}         # ✏️ Build 2, step 2.1: one owner per tool, and now it is the server


def text_of(response) -> str:
    """Given. The last non-empty text block, never content[0]."""
    texts = [b.text for b in response.content if getattr(b, "type", None) == "text" and b.text]
    return texts[-1] if texts else ""


def tool_results(response) -> List[Dict[str, Any]]:
    """Given. Runs every tool_use block and packages the results the way the
    API expects them back. A tool can live in three places: the MCP server,
    LOCAL_TOOLS, or support/tools.py."""
    # three branches, no try/except in this file: mcp_client.call_remote() and
    # support.call_local() answer with an error dict instead of raising, and both
    # record what came back on the trace
    blocks = [b for b in response.content if getattr(b, "type", None) == "tool_use"]

    def run_one(block):
        try:
            if block.name in mcp_client.tool_names:
                # the MCP client shares one stdout queue, so two threads in it at
                # once can swallow each other's answers: one MCP call at a time
                with _MCP_LOCK:
                    return mcp_client.call_remote(block.name, block.input)
            if block.name in LOCAL_TOOLS:
                return call_local(LOCAL_TOOLS[block.name], block.name, block.input)
            return execute_tool(block.name, block.input)
        except Exception as exc:  # noqa: BLE001 - every tool_use id must get a result
            return {"error": "%s failed: %s: %s" % (block.name, type(exc).__name__, exc)}

    if not blocks:
        return []
    # map() returns in submission order, so results stay in the order Claude asked
    with ThreadPoolExecutor(max_workers=len(blocks)) as pool:
        outputs = list(pool.map(run_one, blocks))
    return [
        {"type": "tool_result", "tool_use_id": b.id, "content": str(out)}
        for b, out in zip(blocks, outputs)
    ]


def run_agent(pnr: str, last_name: str, message: str) -> str:            # ✏️ Build 1, step 1.2
    """Run the tool loop until Claude stops asking for tools. Return its final text."""
    client, tracer = new_session()
    tools = tool_list()
    # Turn 1 was always lookup_booking(pnr, last_name): both inputs are already in
    # hand and nothing else is possible yet. Do it here and hand Claude the
    # finished call, so its first model turn starts at get_flight_status.
    # The tracer only records calls Claude makes, and the eval judge reads the
    # trace, so log this call as its own "prefetch" turn first; the result
    # attaches to it when execute_tool records what the lookup answered.
    lookup_input = {"pnr": pnr, "last_name": last_name}
    idx = tracer.open_turn("prefetch", {"messages": [], "tools": []})
    tracer.turns[idx].update(
        blocks=["tool_use"], stop_reason="tool_use", elapsed=0.0,
        tool_calls=[{"name": "lookup_booking", "id": "toolu_prefetch_lookup",
                     "input": lookup_input, "via_mcp": False,
                     "result": None, "result_full": None}])
    booking = execute_tool("lookup_booking", lookup_input)
    messages = [
        {"role": "user", "content": f"PNR {pnr}, last name {last_name}. {message}"},
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_prefetch_lookup", "name": "lookup_booking",
             "input": {"pnr": pnr, "last_name": last_name}},
        ]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_prefetch_lookup", "content": str(booking)},
        ]},
    ]

    response = client.messages.create(
        model=MODEL, max_tokens=4096, system=runtime_preamble() + SYSTEM_PROMPT + TONE_ADDENDUM,
        thinking={"type": "adaptive"}, tools=tools, messages=messages,
    )

    answer = ""
    turns = 1
    while response.stop_reason == "tool_use" and turns < MAX_TOOL_CALLS:
        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": tool_results(response)})
        answer = text_of(response)
        response = client.messages.create(
            model=MODEL, max_tokens=4096, system=runtime_preamble() + SYSTEM_PROMPT + TONE_ADDENDUM,
            thinking={"type": "adaptive"}, tools=tools, messages=messages,
        )
        turns += 1

    return text_of(response)


def tool_list() -> List[Dict[str, Any]]:                   # ✏️ Build 2, step 2.2
    """Given. Exactly what Claude is offered on every turn; run.py --show-tools
    prints this list."""
    return build_tools() + EXTRA_TOOLS + mcp_client.tools()


# ──────────────────────────────────────────────────────────────────────────────
# Below this line: what Claude is told about each tool. Step 1.3.
# The functions these describe are written and correct, in support/tools.py.
# ──────────────────────────────────────────────────────────────────────────────
def build_tools() -> List[Dict[str, Any]]:                 # ✏️ Build 1, step 1.3
    """Anthropic-shaped schemas: name, description, input_schema. What Claude is
    told about each of the nine tools, and all it is ever told."""
    return [
        {
            "name": "lookup_booking",
            "description": (
                "Retrieve a Larkspur reservation from Altura by confirmation code (PNR) "
                "and the passenger's last name. Both are required to prevent a lookup on "
                "a guessed PNR. Returns fare family, loyalty tier, the segment that needs "
                "attention, and any group/partner/minor/SSR flags relevant to scope."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"pnr": {"type": "string" , "description": "The Confirmation code of the booking"}, "last_name": {"type": "string"}},
                "required": ["pnr", "last_name"],
            },
        },
        {
            "name": "get_flight_status",
            "description": (
                "Look up a Larkspur or Larkspur Link flight's current OpsFeed status for "
                "one local date: status, delay minutes, and cause. Use this before telling "
                "a customer anything about a flight's timing; never state it from memory. "
                "The date format is YYYY-MM-DD and it comes from booking's segment returned by lookup_booking."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "flight_no": {"type": "string"},
                    "date": {"type": "string", "description": "YYYY-MM-DD"},
                },
                "required": ["flight_no", "date"],
            },
        },
        {
            "name": "search_alternatives",
            "description": (
                "Search Larkspur for open seats on the same route and cabin as the customer's disrupted segment, "
                "sized for everyone on the booking, excluding the disrupted flight. Takes only the PNR: "
                "the segment and party size are looked up from the booking, so don't supply them. "
                "Returns only the list of options with the enough seats of the party, each with an option_id and date, and the options that are dropped "
                "due to lack of seats are listed under excluded. Pass an option_id to hold_seat to hold it, "
                "or to check_policy as chosen_option_id. Call it when the customer needs another flight. An unknown PNR returns an error."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"pnr": {"type": "string" , "description": "The Confirmation code of the booking"}},
                "required": ["pnr"],
            },
        },
        {
            "name": "check_policy",
            "description": (
                "Resolve what Larkspur owes this customer for the disruption: rebooking "
                "waiver, refund path, meal/hotel/ground care, goodwill eligibility and cap, "
                "and any escalation triggers. cause_code, delay_minutes and status describe "
                "what get_flight_status told you; fare_family, loyalty_tier and whether this "
                "is overnight are looked up from the booking, not asked of you. Every "
                "response carries a policy_row_id. Cite it if you reference this decision "
                "again."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "pnr": {"type": "string"},
                    "cause_code": {"type": "string", "enum": ["WX", "ATC", "MX", "CREW", "SEC"]},
                    "delay_minutes": {"type": "integer"},
                    "status": {"type": "string", "enum": ["ON_TIME", "DELAYED", "CANCELLED", "DIVERTED"]},
                    "wait_minutes_for_alternative": {"type": "integer"},
                    "chosen_option_id": {"type": "string"},
                },
                "required": ["pnr", "cause_code", "delay_minutes", "status"],
            },
        },
        {
            "name": "hold_seat",
            "description": "Place a 15-minute hold on one alternative. Reversible. It simply expires.",
            "input_schema": {
                "type": "object",
                "properties": {"option_id": {"type": "string"}, "pnr": {"type": "string"}},
                "required": ["option_id", "pnr"],
            },
        },
        {
            "name": "confirm_rebooking",
            "description": (
                "Finalize a held seat. Irreversible. Requires a confirmation_token that "
                "only the customer's own Confirm-click can produce. You cannot supply it "
                "yourself, and 'the customer said yes' in chat does not substitute for it."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"hold_id": {"type": "string"}, "confirmation_token": {"type": "string"}},
                "required": ["hold_id", "confirmation_token"],
            },
        },
        {
            "name": "issue_voucher",
            "description": (
                "Issue a meal, ground, hotel, or goodwill voucher. Auto-approves within the "
                "policy's threshold for that type; above it, returns a pending status for a "
                "human. It does not fail. Always pass the policy_row_id that made it eligible."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "voucher_type": {"type": "string", "enum": ["meal", "ground", "hotel", "goodwill"]},
                    "amount_usd": {"type": "number"},
                    "pnr": {"type": "string"},
                    "policy_row_id": {"type": "string"},
                },
                "required": ["voucher_type", "amount_usd", "pnr", "policy_row_id"],
            },
        },
        {
            "name": "escalate_to_human",
            "description": (
                "Hand this conversation to a human, with your reasoning attached. Use for "
                "groups, partner segments, unaccompanied minors, refunds, or anything else "
                "out of scope. Also use it when the customer is abusive or threatens legal action, when they "
                "ask you to book a new flight for them, and when they ask for a refund to be "
                "processed: you cannot complete those. This is the correct outcome for those cases, not a failure."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "pnr": {"type": "string"}, "reason": {"type": "string"},
                    "summary_for_human": {"type": "string"}, "queue": {"type": "string"},
                },
                "required": ["pnr", "reason", "summary_for_human"],
            },
        },
        {
            "name": "send_confirmation",
            "description": "Send the customer a written confirmation of what was just done. Benign.",
            "input_schema": {
                "type": "object",
                "properties": {"pnr": {"type": "string"}, "message": {"type": "string"}},
                "required": ["pnr", "message"],
            },
        },
    ]
