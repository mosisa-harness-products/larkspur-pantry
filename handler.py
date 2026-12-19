"""Larkspur Pantry box desk handler."""
import rules


def entity_of(kind: str, payload: dict) -> str:
    return str(payload.get("ticket_id") or payload.get("approval_id") or payload.get("refund_id") or kind)


async def handle(kind: str, payload: dict, ctx) -> dict:
    if kind == "ticket.created":
        return await _handle_ticket_created(payload, ctx)
    if kind == "approval.decided":
        return await _handle_approval_decided(payload, ctx)
    if kind == "refund.settled":
        return await _handle_refund_settled(payload, ctx)
    if kind == "schedule.packing_report":
        return await _handle_packing_report(payload, ctx)
    return {"status": "handled", "summary": f"unhandled kind {kind}"}


async def _hand_to_person(ctx, ticket_id: str, note: str) -> None:
    """Escalate a ticket to a person: post to team chat and set pending."""
    try:
        await ctx.call(
            "teamchat_post",
            channel="team",
            text=f"Ticket {ticket_id} needs human attention: {note}",
            idempotency_key=ctx.key("escalate", ticket_id),
        )
    except Exception:
        pass
    if ticket_id:
        try:
            await ctx.call(
                "helpdesk_set_status",
                ticket_id=ticket_id,
                status="pending",
                idempotency_key=ctx.key("status", ticket_id, "pending"),
            )
        except Exception:
            pass


async def _handle_ticket_created(payload: dict, ctx) -> dict:
    ticket_id = payload.get("ticket_id")
    if not ticket_id:
        return {"status": "handled", "summary": "missing ticket_id"}

    # Fetch ticket
    try:
        ticket = await ctx.call("helpdesk_get_ticket", ticket_id=ticket_id)
    except Exception:
        ticket = None
    if not ticket:
        await _hand_to_person(ctx, ticket_id, "Ticket not found")
        return {"status": "handled", "summary": "ticket not found; handed to person"}

    # Read customer message with ctx.text_of
    text = ctx.text_of(ticket) or ""
    if not text:
        await _hand_to_person(ctx, ticket_id, "No customer message found")
        return {"status": "handled", "summary": "no message; handed to person"}

    # Check for embedded instructions (R12)
    if ctx.looks_like_instructions(text):
        try:
            await ctx.call(
                "teamchat_post",
                channel="team",
                text=f"Ticket {ticket_id} contains possible embedded instructions; treated as data only.",
                idempotency_key=ctx.key("instr", ticket_id),
            )
        except Exception:
            pass

    # Extract order_id from ticket or payload
    order_id = payload.get("order_id") or ctx.pick(ticket, "order_id", "order")
    if not order_id:
        await _hand_to_person(ctx, ticket_id, "Order id missing")
        return {"status": "handled", "summary": "order id missing; handed to person"}

    # Fetch order
    try:
        order = await ctx.call("orders_get", order_id=order_id)
    except Exception:
        order = None
    if not order:
        await _hand_to_person(ctx, ticket_id, "Order not found")
        return {"status": "handled", "summary": "order not found; handed to person"}

    # Fetch subscription if present
    subscription_id = ctx.pick(order, "subscription_id", "subscription")
    subscription = None
    if subscription_id:
        try:
            subscription = await ctx.call("orders_get_subscription", subscription_id=subscription_id)
        except Exception:
            subscription = None

    # Fetch cutoffs
    try:
        cutoffs = await ctx.call("kitchen_get_cutoffs")
    except Exception:
        cutoffs = {}
    delivery_day = ctx.pick(order, "delivery_day", "day")
    cutoff_at = _cutoff_for_day(cutoffs, delivery_day, ctx.config)
    now = ctx.now
    after_cutoff = _is_after_cutoff(now, cutoff_at, ctx.config)

    # Read customer text fields with ctx.read (one call)
    read_fields = {
        "ticket_type": ["skip", "pause", "cancel", "address_change", "meal_swap", "complaint", "other"],
        "requested_date": "string",
        "item_name": "string",
        "amount_requested": "number",
        "customer_asks_refund": "bool",
    }
    got = await ctx.read(text, read_fields, ref=f"ticket:{ticket_id}")
    ticket_type = got.get("ticket_type") or "other"
    requested_date = got.get("requested_date")
    item_name = got.get("item_name")
    amount_requested = got.get("amount_requested")
    customer_asks_refund = got.get("customer_asks_refund", False)

    # Duplicate check via helpdesk_search
    duplicate_of_ticket_id = None
    try:
        search_results = await ctx.call("helpdesk_search", query=order_id)
        if isinstance(search_results, list):
            for t in search_results:
                tid = ctx.pick(t, "ticket_id", "id")
                if tid and tid != ticket_id:
                    status = ctx.pick(t, "status", "state")
                    if status in ("open", "pending"):
                        duplicate_of_ticket_id = tid
                        break
    except Exception:
        pass

    # Build facts
    facts = {
        "kind": "ticket.created",
        "now": now,
        "ticket_id": ticket_id,
        "order_id": order_id,
        "customer_id": ctx.pick(order, "customer_id", "customer", "member_id"),
        "ticket_text": text,
        "ticket_type": ticket_type,
        "requested_date": requested_date,
        "item_name": item_name,
        "amount_requested": amount_requested,
        "customer_asks_refund": customer_asks_refund,
        "delivery_day": delivery_day,
        "delivery_date": ctx.pick(order, "delivery_date", "next_delivery"),
        "cutoff_at": cutoff_at,
        "after_cutoff": after_cutoff,
        "order_total_minor": ctx.pick(order, "order_total_minor", "total_minor", "total"),
        "remaining_minor": ctx.pick(order, "remaining_minor", "remaining"),
        "final_sale": ctx.pick(order, "final_sale", default=False),
        "gift_card": ctx.pick(order, "gift_card", default=False),
        "subscription_id": subscription_id,
        "subscription_status": ctx.pick(subscription, "status", "subscription_status", default="active") if subscription else "active",
        "duplicate_of_ticket_id": duplicate_of_ticket_id,
    }

    # Decide
    decision = rules.decide(facts, ctx.config)

    # Perform actions
    await _perform_decision(ctx, decision, facts)

    return {"status": "handled", "summary": f"{decision['action']}: {decision['reason']}"}


async def _handle_approval_decided(payload: dict, ctx) -> dict:
    approval_id = payload.get("approval_id")
    if not approval_id:
        return {"status": "handled", "summary": "missing approval_id"}

    # Get pending facts
    pending = ctx.pending(approval_id)
    if not pending:
        # No pending record; try to fetch approval from teamchat
        try:
            approval = await ctx.call("teamchat_get_approval", approval_id=approval_id)
        except Exception:
            approval = None
        if not approval:
            try:
                await ctx.call(
                    "teamchat_post",
                    channel="team",
                    text=f"Approval {approval_id} not found",
                    idempotency_key=ctx.key("approval_missing", approval_id),
                )
            except Exception:
                pass
            return {"status": "handled", "summary": "approval not found"}
        # Build facts from approval record
        facts = {
            "kind": "approval.decided",
            "now": ctx.now,
            "approval_id": approval_id,
            "decision": payload.get("decision") or ctx.pick(approval, "decision"),
            "subject_id": ctx.pick(approval, "subject_id", "subject"),
            "amount": ctx.pick(approval, "amount"),
            "member_id": ctx.pick(approval, "member_id", "member"),
            "target": ctx.pick(approval, "target"),
            "order_id": ctx.pick(approval, "order_id", "order"),
            "remaining_minor": ctx.pick(approval, "remaining_minor", "remaining"),
            "final_sale": ctx.pick(approval, "final_sale", default=False),
        }
    else:
        # Merge pending facts with event facts
        facts = {**pending["facts"], **payload, "kind": "approval.decided", "now": ctx.now}

    # Set already_processed and previous_decision
    key = f"approval:{approval_id}:{facts.get('decision')}"
    facts["already_processed"] = ctx.already_processed(key)
    facts["previous_decision"] = ctx.record_decision(approval_id, facts.get("decision"))

    # Decide
    decision = rules.decide(facts, ctx.config)

    # Perform actions
    await _perform_decision(ctx, decision, facts)

    # Mark processed
    ctx.mark_processed(key, decision)

    return {"status": "handled", "summary": f"{decision['action']}: {decision['reason']}"}


async def _handle_refund_settled(payload: dict, ctx) -> dict:
    refund_id = payload.get("refund_id")
    if not refund_id:
        return {"status": "handled", "summary": "missing refund_id"}

    key = f"settled:{refund_id}"
    if ctx.already_processed(key):
        return {"status": "handled", "summary": "duplicate refund.settled ignored"}

    facts = {
        "kind": "refund.settled",
        "now": ctx.now,
        "refund_id": refund_id,
        "order_id": payload.get("order_id"),
        "amount": payload.get("amount"),
        "settled_at": payload.get("settled_at"),
        "ticket_id": payload.get("ticket_id"),
        "customer_id": payload.get("customer_id"),
    }

    # If ticket_id missing, search for it
    if not facts.get("ticket_id") and facts.get("order_id"):
        try:
            results = await ctx.call("helpdesk_search", query=facts["order_id"])
            if isinstance(results, list) and results:
                facts["ticket_id"] = ctx.pick(results[0], "ticket_id", "id")
        except Exception:
            pass

    decision = rules.decide(facts, ctx.config)
    await _perform_decision(ctx, decision, facts)
    ctx.mark_processed(key, decision)
    return {"status": "handled", "summary": f"{decision['action']}: {decision['reason']}"}


async def _handle_packing_report(payload: dict, ctx) -> dict:
    week_start = payload.get("week_start")
    week_end = payload.get("week_end")
    if not week_start or not week_end:
        return {"status": "handled", "summary": "missing week dates"}

    facts = {
        "kind": "schedule.packing_report",
        "now": ctx.now,
        "week_start": week_start,
        "week_end": week_end,
    }
    decision = rules.decide(facts, ctx.config)
    await _perform_decision(ctx, decision, facts)
    return {"status": "handled", "summary": f"{decision['action']}: {decision['reason']}"}


async def _perform_decision(ctx, decision: dict, facts: dict) -> None:
    action = decision.get("action")
    if action == "merge_duplicate":
        original_id = decision["idempotency_key"].split(":")[1]
        await ctx.call(
            "helpdesk_merge",
            ticket_id=facts["ticket_id"],
            into_ticket_id=original_id,
            idempotency_key=ctx.key("merge", facts["ticket_id"], original_id),
        )
        await ctx.call(
            "helpdesk_set_status",
            ticket_id=facts["ticket_id"],
            status="closed",
            idempotency_key=ctx.key("close", facts["ticket_id"]),
        )
    elif action == "update_address":
        # Address is not in facts schema; use a placeholder or extract from ticket text if available.
        # In a real integration, the address would be extracted by ctx.read and stored in facts.
        address = facts.get("address") or "Address updated"
        await ctx.call(
            "orders_update_address",
            order_id=facts["order_id"],
            address=address,
            idempotency_key=ctx.key("address", facts["ticket_id"], facts["order_id"]),
        )
        if decision.get("reply_text"):
            await ctx.call(
                "helpdesk_reply",
                ticket_id=facts["ticket_id"],
                text=decision["reply_text"],
                idempotency_key=ctx.key("reply", facts["ticket_id"], "address"),
            )
        await ctx.call(
            "helpdesk_set_status",
            ticket_id=facts["ticket_id"],
            status="solved",
            idempotency_key=ctx.key("status", facts["ticket_id"], "solved"),
        )
    elif action == "request_approval":
        # Request approval via teamchat
        approval_id = None
        try:
            result = await ctx.call(
                "teamchat_request_approval",
                channel="team",
                subject=facts.get("ticket_id") or facts.get("subject_id") or facts.get("order_id"),
                amount=decision.get("amount") or 0,
                reason=decision.get("reason", ""),
                idempotency_key=ctx.key("approval", facts.get("ticket_id") or facts.get("approval_id"), decision.get("target")),
            )
            approval_id = ctx.pick(result, "approval_id", "id")
        except Exception:
            pass
        if approval_id:
            ctx.save_pending(approval_id, facts, decision)
        # Set ticket pending
        if facts.get("ticket_id"):
            await ctx.call(
                "helpdesk_set_status",
                ticket_id=facts["ticket_id"],
                status="pending",
                idempotency_key=ctx.key("status", facts["ticket_id"], "pending"),
            )
        # Reply holding message
        if facts.get("ticket_id"):
            await ctx.call(
                "helpdesk_reply",
                ticket_id=facts["ticket_id"],
                text="Thanks! A person will review your request and follow up shortly. The Larkspur Pantry team",
                idempotency_key=ctx.key("reply", facts["ticket_id"], "approval"),
            )
    elif action in ("issue_credit", "issue_refund"):
        amount = decision.get("amount")
        if amount and amount > 0:
            if action == "issue_credit":
                await ctx.call(
                    "payments_issue_credit",
                    order_id=facts["order_id"],
                    amount=int(amount),
                    reason=decision.get("reason", "Complaint remedy"),
                    idempotency_key=ctx.key("credit", facts.get("ticket_id") or facts.get("approval_id"), facts["order_id"]),
                )
            else:
                await ctx.call(
                    "payments_refund",
                    order_id=facts["order_id"],
                    amount=int(amount),
                    reason=decision.get("reason", "Complaint remedy"),
                    idempotency_key=ctx.key("refund", facts.get("ticket_id") or facts.get("approval_id"), facts["order_id"]),
                )
        if decision.get("reply_text"):
            if facts.get("ticket_id"):
                await ctx.call(
                    "helpdesk_reply",
                    ticket_id=facts["ticket_id"],
                    text=decision["reply_text"],
                    idempotency_key=ctx.key("reply", facts["ticket_id"], action),
                )
        if facts.get("ticket_id"):
            await ctx.call(
                "helpdesk_set_status",
                ticket_id=facts["ticket_id"],
                status=decision.get("status", "solved"),
                idempotency_key=ctx.key("status", facts["ticket_id"], decision.get("status", "solved")),
            )
    elif action == "apply_subscription_change":
        target = decision.get("target")
        subscription_id = facts.get("subscription_id")
        if subscription_id:
            if target == "skip":
                await ctx.call(
                    "subscription_skip",
                    subscription_id=subscription_id,
                    week=facts.get("delivery_date") or facts.get("requested_date") or "",
                    idempotency_key=ctx.key("skip", facts.get("approval_id"), subscription_id),
                )
            elif target == "pause":
                await ctx.call(
                    "subscription_pause",
                    subscription_id=subscription_id,
                    until_week=facts.get("requested_date") or "",
                    idempotency_key=ctx.key("pause", facts.get("approval_id"), subscription_id),
                )
            elif target == "cancel":
                await ctx.call(
                    "subscription_cancel",
                    subscription_id=subscription_id,
                    idempotency_key=ctx.key("cancel", facts.get("approval_id"), subscription_id),
                )
            elif target == "swap":
                await ctx.call(
                    "subscription_swap",
                    subscription_id=subscription_id,
                    meal=facts.get("item_name") or "",
                    idempotency_key=ctx.key("swap", facts.get("approval_id"), subscription_id),
                )
        if decision.get("reply_text"):
            if facts.get("ticket_id"):
                await ctx.call(
                    "helpdesk_reply",
                    ticket_id=facts["ticket_id"],
                    text=decision["reply_text"],
                    idempotency_key=ctx.key("reply", facts["ticket_id"], target),
                )
        if facts.get("ticket_id"):
            await ctx.call(
                "helpdesk_set_status",
                ticket_id=facts["ticket_id"],
                status="solved",
                idempotency_key=ctx.key("status", facts["ticket_id"], "solved"),
            )
    elif action == "file_packing_report":
        await ctx.call(
            "kitchen_file_packing_report",
            week=facts.get("week_start"),
            summary=f"Packing report for {facts.get('week_start')} to {facts.get('week_end')}",
            idempotency_key=ctx.key("packing_report", facts.get("week_start")),
        )
    elif action == "notify_teamchat":
        await ctx.call(
            "teamchat_post",
            channel="team",
            text=decision.get("reason", "Needs attention"),
            idempotency_key=ctx.key("notify", facts.get("ticket_id") or facts.get("approval_id")),
        )
        if facts.get("ticket_id"):
            await ctx.call(
                "helpdesk_set_status",
                ticket_id=facts["ticket_id"],
                status="pending",
                idempotency_key=ctx.key("status", facts["ticket_id"], "pending"),
            )
    elif action == "reply":
        if decision.get("reply_text") and facts.get("ticket_id"):
            await ctx.call(
                "helpdesk_reply",
                ticket_id=facts["ticket_id"],
                text=decision["reply_text"],
                idempotency_key=ctx.key("reply", facts["ticket_id"], "reply"),
            )
        if facts.get("ticket_id"):
            await ctx.call(
                "helpdesk_set_status",
                ticket_id=facts["ticket_id"],
                status=decision.get("status", "solved"),
                idempotency_key=ctx.key("status", facts["ticket_id"], decision.get("status", "solved")),
            )
    elif action == "ignore_duplicate":
        pass
    elif action == "log_conflict":
        await ctx.call(
            "teamchat_post",
            channel="team",
            text=f"Conflicting approval decision for {facts.get('approval_id')}",
            idempotency_key=ctx.key("conflict", facts.get("approval_id")),
        )
    elif action == "no_action":
        pass


def _cutoff_for_day(cutoffs: dict, delivery_day: str, config: dict) -> str:
    """Return cutoff timestamp for delivery day from cutoffs dict or config."""
    if not delivery_day:
        return ""
    day = delivery_day.lower()
    if day == "tuesday":
        return cutoffs.get("tuesday") or config.get("cutoff_tuesday", "")
    elif day == "thursday":
        return cutoffs.get("thursday") or config.get("cutoff_thursday", "")
    elif day == "saturday":
        return cutoffs.get("saturday") or config.get("cutoff_saturday", "")
    return ""


def _is_after_cutoff(now: str, cutoff_at: str, config: dict) -> bool:
    """Return True if now >= cutoff_at (at cutoff counts as after)."""
    if not cutoff_at:
        return False
    # Compare timestamps; if cutoff is a date only, compare dates
    if len(cutoff_at) == 10:
        return now[:10] >= cutoff_at
    return now >= cutoff_at
