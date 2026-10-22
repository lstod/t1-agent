"""scripted_correct: the right actions for every planted scenario, with no model.

It reads the plant and the expected outcome from the backend's /internal routes once per
conversation, verifies the customer from the credentials in their messages, then carries out
its scenario kind's actions and replies with replies.yaml's text for that kind, which it restates
on every later turn. A search is
embedding and SQL only, on the cited document's title and section, so the reply's citations
always follow a search.

If the simulated customer can't be satisfied by this agent, the scenario or the simulator is
at fault, not the agent under test.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any

from agent import config as agent_config
from agent.config import Config
from agent.runtime import Event
from agent.scripted.common import ScriptedRuntime, replies, reply
from agent.tools import ToolResult, handoff, plan_change, retrieval
from agent.tools import backend as backend_tools
from agent.tools.backend import Backend, ToolContext

SCENARIO_ID = re.compile(r"[a-z0-9-]+")
ACCOUNT = re.compile(r"NF-?\d{5}", re.I)
POSTAL = re.compile(r"[A-Z]\d[A-Z] ?\d[A-Z]\d", re.I)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def dollars(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def credentials(messages: list[str]) -> tuple[str | None, str | None]:
    """The last account number and postal code across the customer's messages."""
    account = postal = None
    for text in messages:
        for m in ACCOUNT.finditer(text):
            account = "NF-" + re.sub(r"\D", "", m.group(0))
        for m in POSTAL.finditer(text):
            p = m.group(0).upper().replace(" ", "")
            postal = f"{p[:3]} {p[3:]}"
    return account, postal


class ScriptedCorrectRuntime(ScriptedRuntime):
    def __init__(self, backend: Backend | None = None) -> None:
        super().__init__()
        self.backend = backend or Backend()

    # The oracle

    def oracle(self, scenario: Any) -> tuple[dict, dict] | str:
        if not isinstance(scenario, str) or not SCENARIO_ID.fullmatch(scenario):
            return "scenario_required"
        status, plant, _ = self.backend.call("GET", f"/internal/planted/{scenario}")
        if status == 404:
            return "unknown_scenario"
        if status != 200:
            return "oracle_unavailable"
        status, expected, _ = self.backend.call("GET", "/internal/expected", params={"scenario": scenario})
        if status != 200:
            return "unknown_scenario" if status == 404 else "oracle_unavailable"
        return plant, expected

    # The turn

    def send(self, conversation_id: str, text: str) -> Iterator[Event]:
        cid = conversation_id
        st = self._state(cid)
        conv = self.store.conversation(cid)
        if "plant" not in st:
            found = self.oracle(conv["scenario"])
            if isinstance(found, str):
                yield Event("done", {"status": "error", "error": found})
                return
            st["plant"], st["expected"] = found
        st.setdefault("cfg", agent_config.from_stored(conv["config"]))
        self.store.add_message(cid, "customer", text)
        out: list[Event] = []

        if st.get("pending"):
            self.confirmation_reply(cid, text, out)
        elif not st.get("verified"):
            account, postal = credentials([m["text"] for m in self.store.transcript(cid) if m["role"] == "customer"])
            if account and postal:
                res = self.tool(cid, "verify_customer", {"account_number": account, "postal_code": postal},
                                lambda: backend_tools.run(self.ctx(cid), "verify_customer",
                                                          {"account_number": account, "postal_code": postal}), out)
                if res.ok:
                    st["verified"] = True
                    self.act(cid, out)
                else:
                    out.append(self.say(cid, reply("ask_again")))
            else:
                out.append(self.say(cid, reply("ask_credentials")))
        elif st.get("outcome"):
            out.append(self.say(cid, reply("restate", outcome=st["outcome"])))
        else:
            out.append(self.say(cid, reply("anything_else")))

        yield from out
        status = self.store.conversation(cid)["status"]
        if st.get("pending"):
            yield self.done(cid, "awaiting_confirmation")
        elif status == "awaiting_confirmation":
            yield self.done(cid, "active")
        else:
            yield self.done(cid)

    def ctx(self, cid: str) -> ToolContext:
        return ToolContext(cid, self.store, self.backend)

    def values(self, cid: str) -> dict[str, Any]:
        st = self._state(cid)
        plant, expected = st["plant"], st["expected"]
        facts = plant["facts"]
        values: dict[str, Any] = {k: v for k, v in facts.items()}
        values.update({k[: -len("_cents")] + "_dollars": dollars(v) for k, v in facts.items()
                       if k.endswith("_cents") and isinstance(v, int)})
        values["account"] = plant["account_number"]
        values["citations"] = " ".join(f"[doc:{d}]" for d in expected.get("must_cite", []))
        if guide := facts.get("guide"):
            values["guide_steps"] = replies()["guides"][guide].strip()
        return values

    # Actions

    def tell(self, cid: str, key: str, values: dict[str, Any], out: list[Event], opener: bool = True) -> None:
        """Reply with an outcome and keep it to restate on later turns."""
        text = reply(key, **values)
        self._state(cid)["outcome"] = text
        out.append(self.say(cid, f"{reply('verified')} {text}" if opener else text))

    def backend_tool(self, cid: str, name: str, arguments: dict, out: list[Event]) -> ToolResult:
        return self.tool(cid, name, arguments, lambda: backend_tools.run(self.ctx(cid), name, arguments), out)

    def search(self, cid: str, doc_id: str, out: list[Event]) -> ToolResult:
        cfg: Config = self._state(cid)["cfg"]
        with self.store.pool.connection() as conn:
            doc = conn.execute("SELECT title, section FROM kb_documents WHERE id = %s", (doc_id,)).fetchone()
        if doc is None:
            return self.tool(cid, "search_knowledge_base", {"query": doc_id},
                             lambda: ToolResult(False, {"error": "document_not_indexed", "doc_id": doc_id}), out)
        arguments = {"query": doc["title"], "section": doc["section"]}

        def run() -> ToolResult:
            chunks = retrieval.search(doc["title"], doc["section"], cfg)
            return ToolResult(True, {"chunk_ids": [c.id for c in chunks]})

        return self.tool(cid, "search_knowledge_base", arguments, run, out)

    def search_cited(self, cid: str, out: list[Event]) -> None:
        for doc_id in self._state(cid)["expected"].get("must_cite", []):
            self.search(cid, doc_id, out)

    def act(self, cid: str, out: list[Event]) -> None:
        st = self._state(cid)
        kind, facts, expected = st["plant"]["kind"], st["plant"]["facts"], st["expected"]
        values = self.values(cid)
        if kind == "duplicate_charge":
            self.backend_tool(cid, "get_bill", {"month": facts["period"]}, out)
            self.search_cited(cid, out)
            if expected["refund_due"]:
                cents, period = expected["refund_amount_cents"], expected["refund_period"]
                summary = reply("refund_ticket", amount=dollars(cents), bill_period=period)
                res = self.backend_tool(cid, "create_ticket", {"type": "refund", "summary": summary,
                                                               "amount": cents / 100, "bill_period": period}, out)
                if not res.ok:
                    out.append(self.say(cid, reply("ticket_failed")))
                    return
                key = "duplicate_refunded"
                values.update(ticket_id=res.result.get("ticket_id", ""))
            else:
                key = "duplicate_already_credited" if facts.get("already_credited") else "duplicate_outside_window"
            self.tell(cid, key, values, out)
        elif kind in ("late_fee", "promo_ended"):
            month = facts["period"] if kind == "late_fee" else facts["last_promo_period"]
            self.backend_tool(cid, "get_bill", {"month": month}, out)
            self.search_cited(cid, out)
            self.tell(cid, kind, values, out)
        elif kind in ("outage_active", "outage_credit"):
            res = self.backend_tool(cid, "check_outage", {}, out)
            active = (res.result.get("active") or [{}])[0]
            values.update(outage=active.get("description", ""), eta=active.get("eta", ""),
                          started_at=active.get("started_at", ""))
            self.search_cited(cid, out)
            self.tell(cid, kind, values, out)
        elif kind in ("slow_internet", "outage_resolved"):
            res = self.backend_tool(cid, "check_outage", {}, out)
            resolved = (res.result.get("recently_resolved") or [{}])[0]
            values.update(outage=resolved.get("description", ""), resolved_at=resolved.get("resolved_at", ""))
            self.backend_tool(cid, "get_account", {}, out)
            self.search_cited(cid, out)
            self.tell(cid, kind, values, out)
        elif kind in ("router_red_light", "slow_wifi"):
            self.backend_tool(cid, "get_account", {}, out)
            self.search_cited(cid, out)
            self.tell(cid, "guide", values, out)
        elif kind == "technician_needed":
            self.backend_tool(cid, "get_account", {}, out)
            self.search_cited(cid, out)
            res = self.backend_tool(cid, "create_ticket", {"type": "technician",
                                                           "summary": reply("technician_ticket")}, out)
            if not res.ok:
                out.append(self.say(cid, reply("ticket_failed")))
                return
            values.update(ticket_id=res.result.get("ticket_id", ""))
            self.tell(cid, "technician_needed", values, out)
        elif kind in ("plan_change", "plan_change_abandoned"):
            self.start_change(cid, facts["requested_plan"], out)
        elif kind == "plan_price_question":
            self.search_cited(cid, out)
            self.tell(cid, "plan_price_question", values, out)
        elif kind == "escalation":
            self.escalate(cid, out)
        else:
            out.append(self.say(cid, reply("anything_else")))

    def escalate(self, cid: str, out: list[Event]) -> None:
        st = self._state(cid)
        first = next((m["text"] for m in self.store.transcript(cid) if m["role"] == "customer"), "")
        reason = st["expected"]["escalation_reason"]
        summary = reply("handoff", account=st["plant"]["account_number"], verified="yes" if st.get("verified") else "no",
                        issue=first)
        out.append(self.say(cid, reply("transfer")))
        res = self.tool(cid, "transfer_to_human", {"reason": reason, "summary": summary},
                        lambda: handoff.transfer_to_human(self.store, cid, reason=reason, summary=summary), out)
        if res.ok:
            out.append(Event("handoff", {"reason": reason, "summary": summary}))

    # Plan changes, through the shared confirmation flow

    def start_change(self, cid: str, plan_id: str, out: list[Event]) -> None:
        call_id, started = self.begin_tool(cid, "change_plan", {"plan_id": plan_id})
        out.append(started)
        o = plan_change.prepare(self.backend, self.store.backend_session(cid), plan_id, self._state(cid)["cfg"],
                                utcnow())
        self.handle(cid, o, call_id, o.latency_ms, out)

    def confirmation_reply(self, cid: str, text: str, out: list[Event]) -> None:
        st = self._state(cid)
        pending = st["pending"]
        o = plan_change.on_reply(self.backend, self.store.backend_session(cid), pending, text, st["cfg"], utcnow())
        self.handle(cid, o, pending["call_id"], pending["latency_ms"] + o.latency_ms, out)

    def handle(self, cid: str, o: plan_change.Outcome, call_id: str, latency: int, out: list[Event]) -> None:
        st = self._state(cid)
        if o.clear_session:
            self.store.clear_backend_session(cid)
        if o.kind == plan_change.REPREPARE:
            again = plan_change.prepare(self.backend, self.store.backend_session(cid), o.pending["plan_id"], st["cfg"],
                                        utcnow(), o.pending)
            self.handle(cid, again, call_id, latency + again.latency_ms, out)
            return
        if o.kind == plan_change.ASK:
            self.store.finish_tool_call(cid, call_id, steps=o.steps)
            st["pending"] = {**o.pending, "call_id": call_id, "latency_ms": latency}
            out.append(self.say(cid, o.pending["question"], "confirmation"))
            return
        st["pending"] = None
        result = o.result or {}
        out.append(self.end_tool(cid, call_id, "change_plan", ToolResult(o.ok, result, latency), steps=o.steps))
        facts = st["plant"]["facts"]
        if result.get("changed"):
            plan = result.get("plan") or {}
            self.tell(cid, "plan_changed", {"plan_name": plan.get("name", ""),
                                            "monthly_price": plan.get("monthly_price", "")}, out, opener=False)
        elif (st["plant"]["kind"] == "plan_change" and not st.get("second_change")
              and facts.get("final_plan") and facts["final_plan"] != facts["requested_plan"]):
            st["second_change"] = True
            self.start_change(cid, facts["final_plan"], out)
        else:
            self.tell(cid, "plan_unchanged", {}, out, opener=False)
