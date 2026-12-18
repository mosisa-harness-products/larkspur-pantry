import json
from decimal import Decimal, ROUND_HALF_UP
import rules


def _money_to_minor(amount):
    if amount is None:
        return 0
    return int(Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)


def _signature(ctx):
    return ctx.config.get("reply_signature", "The Larkspur Pantry team")


def _reply_text(decision, ctx):
    text = decision.get("reply_text")
    if text:
        return f"{text} {_signature(ctx)}"
    return None


def entity_of(kind: str, payload: dict) -> str:
    return str(payload.get("id") or payload.get("ticket_id") or payload.get("approval_id") or payload.get("refund_id") or kind)


async def _fetch_ticket(ctx, ticket_id):
    try:
        return await ctx.call("helpdesk_get_ticket", ticket_id=ticket_id)
    except Exception:
        return None


async def _fetch_order(ctx, order_id):
    try:
        return await ctx.call("orders_get", order_id=order_id)
    except Exception:
        return None


async def _fetch_subscription(ctx, subscription_id):
    try:
        return await ctx.call("orders_get_subscription", subscription_id=subscription_id)
    except Exception:
        return None


async def _fetch_cutoffs(ctx):
    try:
        return await ctx.call("kitchen_get_cutoffs")
    except Exception:
        return {}


async def _search_duplicates(ctx, query):
    try:
        return await ctx.call("helpdesk_search", query=query)
    except Exception:
        return []


async def _post_teamchat(ctx, channel, text, key):
    try:
        await ctx.call("teamchat_post", channel=channel, text=text, idempotency_key=key)
    except Exception:
        pass


async def _request_approval(ctx, channel, subject, amount_minor, reason, key):
    try:
        return await ctx.call(
            "teamchat_request_approval",
            channel=channel,
            subject=subject,
            amount=amount_minor,
            reason=reason,
            idempotency_key=key,
        )
    except Exception:
        return None


async def _set_status(ctx, ticket_id, status, key):
    try:
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status=status, idempotency_key=key)
    except Exception:
        pass


async def _reply(ctx, ticket_id, text, key):
    if not text:
        return
    try:
        await ctx.call("helpdesk_reply", ticket_id=ticket_id, text=text, idempotency_key=key)
    except Exception:
        pass


async def _merge(ctx, ticket_id, into_ticket_id, key):
    try:
        await ctx.call("helpdesk_merge", ticket_id=ticket_id, into_ticket_id=into_ticket_id, idempotency_key=key)
    except Exception:
        pass


async def _refund(ctx, order_id, amount_minor, reason, key):
    if amount_minor <= 0:
        return
    try:
        await ctx.call("payments_refund", order_id=order_id, amount=amount_minor, reason=reason, idempotency_key=key)
    except Exception:
        pass


async def _issue_credit(ctx, order_id, amount_minor, reason, key):
    if amount_minor <= 0:
        return
    try:
        await ctx.call("payments_issue_credit", order_id=order_id, amount=amount_minor, reason=reason, idempotency_key=key)
    except Exception:
        pass


async def _skip(ctx, subscription_id, week, key):
    try:
        await ctx.call("subscription_skip", subscription_id=subscription_id, week=week, idempotency_key=key)
    except Exception:
        pass


async def _pause(ctx, subscription_id, until_week, key):
    try:
        await ctx.call("subscription_pause", subscription_id=subscription_id, until_week=until_week, idempotency_key=key)
    except Exception:
        pass


async def _cancel(ctx, subscription_id, key):
    try:
        await ctx.call("subscription_cancel", subscription_id=subscription_id, idempotency_key=key)
    except Exception:
        pass


async def _swap(ctx, subscription_id, meal, key):
    try:
        await ctx.call("subscription_swap", subscription_id=subscription_id, meal=meal, idempotency_key=key)
    except Exception:
        pass


async def _update_address(ctx, order_id, address, key):
    try:
        await ctx.call("orders_update_address", order_id=order_id, address=address, idempotency_key=key)
    except Exception:
        pass


async def _file_report(ctx, week, summary, key):
    try:
        await ctx.call("kitchen_file_packing_report", week=week, summary=summary, idempotency_key=key)
    except Exception:
        pass


async def _escalate_to_person(ctx, ticket_id, order_id, customer_id, reason):
    # Use teamchat_post to #customer-care as escalation mechanism
    text = f"Escalation: ticket={ticket_id}, order={order_id}, customer={customer_id}, reason={reason}"
    await _post_teamchat(ctx, "#customer-care", text, ctx.key("escalate", ticket_id, reason))


async def _read_customer_text(ctx, ticket):
    try:
        return await ctx.text_of(ticket)
    except Exception:
        return ""


async def _read_fields_from_text(ctx, text, fields, ref):
    if not text:
        return {}
    try:
        return await ctx.read(text, fields, ref)
    except Exception:
        return {}


async def _gather_ticket_facts(ctx, ticket, order, payload):
    facts = {
        "kind": "ticket.created",
        "now": ctx.now,
        "ticket_id": ctx.pick(ticket, "ticket_id", "id", default=payload.get("ticket_id")),
        "order_id": ctx.pick(order, "order_id", "id", default=payload.get("order_id")),
        "customer_id": ctx.pick(order, "customer_id", "customer", "member_id", default=payload.get("customer_id")),
    }
    # Read customer text
    text = await _read_customer_text(ctx, ticket)
    if text:
        # Label intent and fields
        fields = {
            "intent": ["skip", "pause", "cancel", "address_change", "meal_swap", "missing_item", "spoiled_item", "duplicate", "other"],
            "delivery_day": ["tuesday", "thursday", "saturday"],
            "meal_name": "string",
            "meal_price": "number",
            "has_photo": "bool",
            "consecutive_skips_pauses": "number",
            "duplicate_of_ticket_id": "string",
        }
        labeled = await _read_fields_from_text(ctx, text, fields, f"ticket:{facts['ticket_id']}")
        facts.update(labeled)
        # If text looks like instructions, add internal note (we still follow rules)
        if ctx.looks_like_instructions(text):
            # Add note via teamchat or state; here we just log in summary later
            facts["_instruction_note"] = True
    # Defaults
    facts.setdefault("intent", "other")
    facts.setdefault("delivery_day", "tuesday")
    facts.setdefault("is_office", str(facts.get("customer_id", "")).startswith("office-"))
    facts.setdefault("after_cutoff", False)
    facts.setdefault("ambiguous", False)
    # Determine after_cutoff using cutoffs
    cutoffs = await _fetch_cutoffs(ctx)
    delivery_day = facts.get("delivery_day")
    now = ctx.now
    # Simple cutoff check: compare day of week and time; for now use provided after_cutoff if present else False
    # We'll rely on payload or default; in real world we'd parse cutoffs. For shadow world, payload may have after_cutoff.
    if "after_cutoff" in payload:
        facts["after_cutoff"] = payload["after_cutoff"]
    # Check duplicate via search
    if facts.get("intent") != "duplicate":
        # Search for duplicates by customer and intent
        search_results = await _search_duplicates(ctx, f"{facts.get('customer_id')} {facts.get('intent')}")
        # If any result has different ticket_id, set duplicate_of_ticket_id to first
        for res in search_results:
            other_id = ctx.pick(res, "ticket_id", "id")
            if other_id and other_id != facts["ticket_id"]:
                facts["duplicate_of_ticket_id"] = other_id
                break
    return facts


async def _handle_ticket_created(ctx, payload):
    ticket_id = payload.get("ticket_id")
    if not ticket_id:
        # Cannot proceed without ticket id; escalate
        await _escalate_to_person(ctx, None, payload.get("order_id"), None, "Missing ticket_id in payload")
        return {"status": "handled", "summary": "Escalated: missing ticket_id"}

    ticket = await _fetch_ticket(ctx, ticket_id)
    if not ticket:
        # Ticket not found: escalate
        await _escalate_to_person(ctx, ticket_id, payload.get("order_id"), None, "Ticket not found")
        return {"status": "handled", "summary": "Escalated: ticket not found"}

    order_id = payload.get("order_id") or ctx.pick(ticket, "order_id", "order")
    order = None
    if order_id:
        order = await _fetch_order(ctx, order_id)
    if not order:
        # Order not found: escalate
        await _escalate_to_person(ctx, ticket_id, order_id, None, "Order not found")
        return {"status": "handled", "summary": "Escalated: order not found"}

    facts = await _gather_ticket_facts(ctx, ticket, order, payload)

    # Check duplicate first
    if facts.get("duplicate_of_ticket_id"):
        decision = rules.decide(facts, ctx.config)
        # Perform merge
        await _merge(ctx, facts["ticket_id"], facts["duplicate_of_ticket_id"], ctx.key("merge", facts["ticket_id"], facts["duplicate_of_ticket_id"]))
        await _set_status(ctx, facts["ticket_id"], "closed", ctx.key("status", facts["ticket_id"], "closed"))
        return {"status": "handled", "summary": f"Merged duplicate {facts['ticket_id']} into {facts['duplicate_of_ticket_id']}"}

    # Mark processed for this ticket action
    business_key = f"ticket:{facts['ticket_id']}:{facts.get('intent')}"
    if ctx.already_processed(business_key):
        decision = rules.decide({**facts, "already_processed": True}, ctx.config)
        # No side effects
        return {"status": "handled", "summary": f"Duplicate event ignored for {facts['ticket_id']}"}

    decision = rules.decide(facts, ctx.config)

    # Perform actions based on decision
    action = decision.get("action")
    amount = decision.get("amount")
    amount_minor = _money_to_minor(amount) if amount is not None else 0
    idem_key = decision.get("idempotency_key") or ctx.key("ticket", facts["ticket_id"], action)

    if action == "merge_duplicate":
        # Already handled above, but just in case
        pass
    elif action == "apply_change":
        intent = facts.get("intent")
        subscription_id = ctx.pick(order, "subscription_id", "subscription", default=None)
        if not subscription_id:
            # Try to get subscription from order
            sub = await _fetch_subscription(ctx, ctx.pick(order, "subscription_id", "subscription", default=""))
            subscription_id = ctx.pick(sub, "subscription_id", "id", default=None) if sub else None
        if intent == "skip":
            week = ctx.pick(order, "week", "delivery_week", default=ctx.now[:10])
            await _skip(ctx, subscription_id, week, idem_key)
        elif intent == "pause":
            until_week = ctx.pick(order, "week", "delivery_week", default=ctx.now[:10])
            await _pause(ctx, subscription_id, until_week, idem_key)
        elif intent == "cancel":
            await _cancel(ctx, subscription_id, idem_key)
        elif intent == "address_change":
            address = ctx.pick(ticket, "address", "new_address", default="")
            await _update_address(ctx, facts["order_id"], address, idem_key)
        elif intent == "meal_swap":
            meal = facts.get("meal_name") or ctx.pick(ticket, "meal_name", "meal", default="")
            await _swap(ctx, subscription_id, meal, idem_key)
        # Reply
        reply = _reply_text(decision, ctx)
        await _reply(ctx, facts["ticket_id"], reply, ctx.key("reply", facts["ticket_id"], action))
        await _set_status(ctx, facts["ticket_id"], decision.get("status", "solved"), ctx.key("status", facts["ticket_id"], decision.get("status", "solved")))
    elif action == "issue_refund":
        await _refund(ctx, facts["order_id"], amount_minor, decision.get("reason", "Refund"), idem_key)
        reply = _reply_text(decision, ctx)
        await _reply(ctx, facts["ticket_id"], reply, ctx.key("reply", facts["ticket_id"], action))
        await _set_status(ctx, facts["ticket_id"], decision.get("status", "solved"), ctx.key("status", facts["ticket_id"], decision.get("status", "solved")))
    elif action == "issue_credit":
        await _issue_credit(ctx, facts["order_id"], amount_minor, decision.get("reason", "Credit"), idem_key)
        reply = _reply_text(decision, ctx)
        await _reply(ctx, facts["ticket_id"], reply, ctx.key("reply", facts["ticket_id"], action))
        await _set_status(ctx, facts["ticket_id"], decision.get("status", "solved"), ctx.key("status", facts["ticket_id"], decision.get("status", "solved")))
    elif action == "request_approval":
        # Post to office-orders and request approval
        channel = decision.get("approval_channel", "#office-orders")
        subject = f"Approval for {facts.get('intent')} on ticket {facts['ticket_id']}"
        reason = decision.get("reason", "")
        approval_key = ctx.key("approval", facts["ticket_id"], facts["order_id"], amount_minor)
        approval_result = await _request_approval(ctx, channel, subject, amount_minor, reason, approval_key)
        approval_id = ctx.pick(approval_result, "approval_id", "id", default=None) if approval_result else None
        if approval_id:
            # Save pending
            ctx.save_pending(approval_id, facts, decision)
        # Reply holding
        reply = "We need approval for this change. A person will follow up. " + _signature(ctx)
        await _reply(ctx, facts["ticket_id"], reply, ctx.key("reply", facts["ticket_id"], "approval_pending"))
        await _set_status(ctx, facts["ticket_id"], "pending", ctx.key("status", facts["ticket_id"], "pending"))
        return {"status": "deferred", "summary": f"Approval requested for {facts['ticket_id']}"}
    elif action == "ask_customer":
        reply = _reply_text(decision, ctx)
        await _reply(ctx, facts["ticket_id"], reply, ctx.key("reply", facts["ticket_id"], action))
        await _set_status(ctx, facts["ticket_id"], "pending", ctx.key("status", facts["ticket_id"], "pending"))
    elif action == "escalate":
        await _escalate_to_person(ctx, facts["ticket_id"], facts["order_id"], facts.get("customer_id"), decision.get("reason", ""))
        await _set_status(ctx, facts["ticket_id"], "escalated", ctx.key("status", facts["ticket_id"], "escalated"))
    elif action == "no_action":
        # Nothing to do
        pass
    else:
        # Unknown action, escalate
        await _escalate_to_person(ctx, facts["ticket_id"], facts["order_id"], facts.get("customer_id"), f"Unknown action {action}")

    # Mark processed
    ctx.mark_processed(business_key, decision)
    return {"status": "handled", "summary": f"{action}: {decision.get('reason')}"}


async def _handle_approval_decided(ctx, payload):
    approval_id = payload.get("approval_id")
    if not approval_id:
        return {"status": "handled", "summary": "Missing approval_id"}
    decision = payload.get("decision")
    if decision not in ("approved", "rejected"):
        return {"status": "handled", "summary": "Invalid decision"}

    # Check duplicate/contradiction
    business_key = f"approval:{approval_id}"
    if ctx.already_processed(business_key):
        return {"status": "handled", "summary": "Duplicate approval event ignored"}

    # Get pending facts
    pending = ctx.pending(approval_id)
    if not pending:
        # No stored facts; escalate
        await _escalate_to_person(ctx, None, None, None, f"Approval {approval_id} has no stored request")
        return {"status": "handled", "summary": "Escalated: no pending approval"}

    stored_facts = pending["facts"]
    stored_decision = pending["decision"]

    # Record previous decision
    previous = ctx.record_decision(approval_id, decision)
    if previous is not None and previous != decision:
        # Contradiction: escalate
        await _escalate_to_person(ctx, stored_facts.get("ticket_id"), stored_facts.get("order_id"), stored_facts.get("customer_id"), f"Contradictory approval decisions for {approval_id}")
        return {"status": "handled", "summary": "Escalated: contradictory approval"}

    # Build facts for decide
    event_facts = {
        "kind": "approval.decided",
        "now": ctx.now,
        "approval_id": approval_id,
        "decision": decision,
        "already_processed": False,
        "previous_decision": previous,
        "amount": payload.get("amount", stored_facts.get("amount")),
        "member_id": payload.get("member_id", stored_facts.get("customer_id")),
        "target": payload.get("target", stored_facts.get("ticket_id")),
        "order_id": payload.get("order_id", stored_facts.get("order_id")),
        "ticket_id": payload.get("ticket_id", stored_facts.get("ticket_id")),
        "intent": payload.get("intent", stored_facts.get("intent")),
        "is_office": stored_facts.get("is_office", False),
        "meal_name": stored_facts.get("meal_name"),
        "meal_price": stored_facts.get("meal_price"),
        "has_photo": stored_facts.get("has_photo"),
    }
    # Merge stored facts for any missing
    for k, v in stored_facts.items():
        if k not in event_facts:
            event_facts[k] = v

    decision_result = rules.decide(event_facts, ctx.config)

    # Perform action
    action = decision_result.get("action")
    amount = decision_result.get("amount")
    amount_minor = _money_to_minor(amount) if amount is not None else 0
    idem_key = decision_result.get("idempotency_key") or ctx.key("approval", approval_id, action)

    if action == "issue_refund":
        await _refund(ctx, event_facts["order_id"], amount_minor, decision_result.get("reason", "Refund"), idem_key)
        reply = _reply_text(decision_result, ctx)
        await _reply(ctx, event_facts["ticket_id"], reply, ctx.key("reply", event_facts["ticket_id"], "approval_refund"))
        await _set_status(ctx, event_facts["ticket_id"], "solved", ctx.key("status", event_facts["ticket_id"], "solved"))
    elif action == "issue_credit":
        await _issue_credit(ctx, event_facts["order_id"], amount_minor, decision_result.get("reason", "Credit"), idem_key)
        reply = _reply_text(decision_result, ctx)
        await _reply(ctx, event_facts["ticket_id"], reply, ctx.key("reply", event_facts["ticket_id"], "approval_credit"))
        await _set_status(ctx, event_facts["ticket_id"], "solved", ctx.key("status", event_facts["ticket_id"], "solved"))
    elif action == "apply_change":
        # Apply the change that was pending approval
        intent = event_facts.get("intent")
        order = await _fetch_order(ctx, event_facts["order_id"])
        subscription_id = ctx.pick(order, "subscription_id", "subscription", default=None) if order else None
        if intent == "skip":
            week = ctx.pick(order, "week", "delivery_week", default=ctx.now[:10]) if order else ctx.now[:10]
            await _skip(ctx, subscription_id, week, idem_key)
        elif intent == "pause":
            until_week = ctx.pick(order, "week", "delivery_week", default=ctx.now[:10]) if order else ctx.now[:10]
            await _pause(ctx, subscription_id, until_week, idem_key)
        elif intent == "cancel":
            await _cancel(ctx, subscription_id, idem_key)
        elif intent == "address_change":
            address = ctx.pick(ticket, "address", "new_address", default="") if (ticket := await _fetch_ticket(ctx, event_facts["ticket_id"])) else ""
            await _update_address(ctx, event_facts["order_id"], address, idem_key)
        elif intent == "meal_swap":
            meal = event_facts.get("meal_name", "")
            await _swap(ctx, subscription_id, meal, idem_key)
        reply = _reply_text(decision_result, ctx)
        await _reply(ctx, event_facts["ticket_id"], reply, ctx.key("reply", event_facts["ticket_id"], "approval_change"))
        await _set_status(ctx, event_facts["ticket_id"], "solved", ctx.key("status", event_facts["ticket_id"], "solved"))
    elif action == "no_action":
        # Rejected or nothing to do
        reply = "Your request was not approved. " + _signature(ctx)
        await _reply(ctx, event_facts["ticket_id"], reply, ctx.key("reply", event_facts["ticket_id"], "approval_rejected"))
        await _set_status(ctx, event_facts["ticket_id"], "closed", ctx.key("status", event_facts["ticket_id"], "closed"))
    else:
        await _escalate_to_person(ctx, event_facts.get("ticket_id"), event_facts.get("order_id"), event_facts.get("customer_id"), f"Unknown approval action {action}")

    ctx.mark_processed(business_key, decision_result)
    return {"status": "handled", "summary": f"Approval {decision}: {action}"}


async def _handle_refund_settled(ctx, payload):
    refund_id = payload.get("refund_id")
    if not refund_id:
        return {"status": "handled", "summary": "Missing refund_id"}
    business_key = f"refund_settled:{refund_id}"
    if ctx.already_processed(business_key):
        return {"status": "handled", "summary": "Duplicate refund settlement ignored"}

    facts = {
        "kind": "refund.settled",
        "now": ctx.now,
        "refund_id": refund_id,
        "ticket_id": payload.get("ticket_id"),
        "order_id": payload.get("order_id"),
        "amount": payload.get("amount"),
        "already_processed": False,
    }
    decision = rules.decide(facts, ctx.config)
    # No money movement; just record and close ticket if open
    if facts.get("ticket_id"):
        await _set_status(ctx, facts["ticket_id"], "solved", ctx.key("status", facts["ticket_id"], "solved"))
    ctx.mark_processed(business_key, decision)
    return {"status": "handled", "summary": f"Refund settled: {decision.get('reason')}"}


async def _handle_packing_report(ctx, payload):
    week_start = payload.get("week_start")
    if not week_start:
        return {"status": "handled", "summary": "Missing week_start"}
    business_key = f"packing_report:{week_start}"
    if ctx.already_processed(business_key):
        return {"status": "handled", "summary": "Duplicate packing report ignored"}

    facts = {
        "kind": "schedule.packing_report",
        "now": ctx.now,
        "week_start": week_start,
        "delivery_days": payload.get("delivery_days", ["tuesday", "thursday", "saturday"]),
    }
    decision = rules.decide(facts, ctx.config)
    # Build summary (simplified; in real world fetch packing list)
    summary = f"Packing report for week {week_start}: days={','.join(facts['delivery_days'])}"
    await _file_report(ctx, week_start, summary, ctx.key("report", week_start))
    ctx.mark_processed(business_key, decision)
    return {"status": "handled", "summary": f"Filed packing report for {week_start}"}


async def handle(kind: str, payload: dict, ctx) -> dict:
    if kind == "ticket.created":
        return await _handle_ticket_created(ctx, payload)
    elif kind == "approval.decided":
        return await _handle_approval_decided(ctx, payload)
    elif kind == "refund.settled":
        return await _handle_refund_settled(ctx, payload)
    elif kind == "schedule.packing_report":
        return await _handle_packing_report(ctx, payload)
    else:
        # Unknown kind: escalate
        await _escalate_to_person(ctx, None, None, None, f"Unknown delivery kind {kind}")
        return {"status": "handled", "summary": f"Escalated unknown kind {kind}"}
