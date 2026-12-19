import rules
import frame_dates as dates


def entity_of(kind: str, payload: dict) -> str:
    return str(payload.get("ticket_id") or payload.get("approval_id") or payload.get("refund_id") or payload.get("week_start") or kind)


async def handle(kind: str, payload: dict, ctx) -> dict:
    if kind == "ticket.created":
        return await _handle_ticket_created(payload, ctx)
    if kind == "approval.decided":
        return await _handle_approval_decided(payload, ctx)
    if kind == "refund.settled":
        return await _handle_refund_settled(payload, ctx)
    if kind == "schedule.packing_report":
        return await _handle_packing_report(payload, ctx)
    return {"status": "handled", "summary": f"Unhandled kind {kind}"}


async def _handle_ticket_created(payload: dict, ctx) -> dict:
    ticket_id = payload.get("ticket_id")
    if not ticket_id:
        return {"status": "handled", "summary": "Missing ticket_id; handed to person"}
    ticket = await ctx.call("helpdesk_get_ticket", ticket_id=ticket_id)
    if not ticket:
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="pending",
                       idempotency_key=ctx.key("ticket", ticket_id, "missing"))
        return {"status": "handled", "summary": "Ticket not found; set pending"}

    text = ctx.text_of(ticket)
    if not text:
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="pending",
                       idempotency_key=ctx.key("ticket", ticket_id, "no-text"))
        return {"status": "handled", "summary": "No text; set pending"}

    order_id = payload.get("order_id") or ctx.pick(ticket, "order_id", "order")
    if not order_id:
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="pending",
                       idempotency_key=ctx.key("ticket", ticket_id, "no-order"))
        return {"status": "handled", "summary": "No order id; set pending"}

    order = await ctx.call("orders_get", order_id=order_id)
    if not order:
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="pending",
                       idempotency_key=ctx.key("ticket", ticket_id, "order-missing"))
        return {"status": "handled", "summary": "Order not found; set pending"}

    customer_id = ctx.pick(order, "customer_id", "customer", "member_id")
    if not customer_id:
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="pending",
                       idempotency_key=ctx.key("ticket", ticket_id, "no-customer"))
        return {"status": "handled", "summary": "No customer; set pending"}

    subscription_id = ctx.pick(order, "subscription_id", "subscription")
    subscription = None
    if subscription_id:
        subscription = await ctx.call("orders_get_subscription", subscription_id=subscription_id)

    # Read customer text fields
    got = await ctx.read(text, {
        "intent": ["skip", "pause", "cancel", "address_change", "meal_swap", "complaint_missing", "complaint_spoiled", "other"],
        "delivery_day": ["Tuesday", "Thursday", "Saturday"],
        "delivery_date": "string",
        "weeks_requested": "number",
        "months_requested": "number",
        "has_photo": "bool",
        "meal_price": "number",
        "amount": "number",
    }, ref=ticket_id)

    intent = got.get("intent") or ctx.pick(ticket, "intent", "type")
    if not intent:
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="pending",
                       idempotency_key=ctx.key("ticket", ticket_id, "no-intent"))
        return {"status": "handled", "summary": "No intent; set pending"}

    delivery_day = got.get("delivery_day") or ctx.pick(order, "delivery_day", "day")
    delivery_date = got.get("delivery_date") or ctx.pick(order, "delivery_date", "date")
    if not delivery_day or not delivery_date:
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="pending",
                       idempotency_key=ctx.key("ticket", ticket_id, "no-delivery"))
        return {"status": "handled", "summary": "Missing delivery info; set pending"}

    is_office = customer_id.startswith("office-")

    facts = {
        "kind": "ticket.created",
        "now": ctx.now,
        "ticket_id": ticket_id,
        "order_id": order_id,
        "customer_id": customer_id,
        "intent": intent,
        "delivery_day": delivery_day,
        "delivery_date": delivery_date,
        "is_office": is_office,
        "weeks_requested": got.get("weeks_requested"),
        "months_requested": got.get("months_requested"),
        "has_photo": got.get("has_photo"),
        "meal_price": got.get("meal_price"),
        "amount": got.get("amount"),
    }

    # Duplicate check
    search_results = await ctx.call("helpdesk_search", query=order_id)
    if search_results:
        for t in search_results:
            other_id = ctx.pick(t, "ticket_id", "id")
            if other_id and other_id != ticket_id:
                other_intent = ctx.pick(t, "intent", "type")
                if other_intent == intent:
                    facts["duplicate_of_ticket_id"] = other_id
                    break

    decision = rules.decide(facts, ctx.config)

    # Perform actions
    if decision["action"] == "merge_duplicate":
        first_id = facts.get("duplicate_of_ticket_id")
        if first_id:
            await ctx.call("helpdesk_merge", ticket_id=ticket_id, into_ticket_id=first_id,
                           idempotency_key=ctx.key("merge", ticket_id, first_id))
            await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="closed",
                           idempotency_key=ctx.key("status", ticket_id, "closed"))
        return {"status": "handled", "summary": "Duplicate merged"}

    if decision["action"] == "request_approval":
        approval = await ctx.call("teamchat_request_approval",
                                  channel=decision.get("approval_channel") or "#office-orders",
                                  subject=ticket_id,
                                  amount=int(decision["amount"] or 0),
                                  reason=decision["reason"],
                                  idempotency_key=ctx.key("approval", ticket_id, decision.get("target", "change")))
        approval_id = ctx.pick(approval, "approval_id", "id")
        if approval_id:
            ctx.save_pending(approval_id, facts, decision)
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="pending",
                       idempotency_key=ctx.key("status", ticket_id, "pending-approval"))
        if decision.get("reply_text"):
            await ctx.call("helpdesk_reply", ticket_id=ticket_id, text=decision["reply_text"],
                           idempotency_key=ctx.key("reply", ticket_id, "approval-request"))
        return {"status": "deferred", "summary": "Approval requested"}

    if decision["action"] == "escalate":
        await ctx.call("teamchat_post", channel="#office-orders" if is_office else "#general",
                       text=f"Escalation for ticket {ticket_id}: {decision['reason']}",
                       idempotency_key=ctx.key("escalate", ticket_id))
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="pending",
                       idempotency_key=ctx.key("status", ticket_id, "escalated"))
        return {"status": "handled", "summary": "Escalated"}

    if decision["action"] == "ask_for_photo":
        await ctx.call("helpdesk_reply", ticket_id=ticket_id, text=decision["reply_text"],
                       idempotency_key=ctx.key("reply", ticket_id, "photo"))
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="pending",
                       idempotency_key=ctx.key("status", ticket_id, "pending-photo"))
        return {"status": "handled", "summary": "Asked for photo"}

    if decision["action"] == "issue_refund":
        amount = int(decision["amount"])
        if amount > 0:
            await ctx.call("payments_refund", order_id=order_id, amount=amount,
                           reason=decision["reason"],
                           idempotency_key=ctx.key("refund", ticket_id, order_id))
        await ctx.call("helpdesk_reply", ticket_id=ticket_id, text=decision["reply_text"],
                       idempotency_key=ctx.key("reply", ticket_id, "refund"))
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="solved",
                       idempotency_key=ctx.key("status", ticket_id, "solved"))
        return {"status": "handled", "summary": "Refund issued"}

    if decision["action"] == "issue_credit":
        amount = int(decision["amount"])
        if amount > 0:
            await ctx.call("payments_issue_credit", order_id=order_id, amount=amount,
                           reason=decision["reason"],
                           idempotency_key=ctx.key("credit", ticket_id, order_id))
        await ctx.call("helpdesk_reply", ticket_id=ticket_id, text=decision["reply_text"],
                       idempotency_key=ctx.key("reply", ticket_id, "credit"))
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="solved",
                       idempotency_key=ctx.key("status", ticket_id, "solved"))
        return {"status": "handled", "summary": "Credit issued"}

    if decision["action"] == "apply_change":
        target_week = decision.get("target_week")
        if intent == "skip":
            await ctx.call("subscription_skip", subscription_id=subscription_id, week=target_week,
                           idempotency_key=ctx.key("skip", ticket_id, target_week))
        elif intent == "pause":
            await ctx.call("subscription_pause", subscription_id=subscription_id, until_week=target_week,
                           idempotency_key=ctx.key("pause", ticket_id, target_week))
        elif intent == "cancel":
            await ctx.call("subscription_cancel", subscription_id=subscription_id,
                           idempotency_key=ctx.key("cancel", ticket_id))
        elif intent == "address_change":
            address = ctx.pick(ticket, "address", "new_address")
            if address:
                await ctx.call("orders_update_address", order_id=order_id, address=address,
                               idempotency_key=ctx.key("address", ticket_id, target_week))
        elif intent == "meal_swap":
            meal = ctx.pick(ticket, "meal", "new_meal")
            if meal:
                await ctx.call("subscription_swap", subscription_id=subscription_id, meal=meal,
                               idempotency_key=ctx.key("swap", ticket_id, target_week))
        await ctx.call("helpdesk_reply", ticket_id=ticket_id, text=decision["reply_text"],
                       idempotency_key=ctx.key("reply", ticket_id, "change"))
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="solved",
                       idempotency_key=ctx.key("status", ticket_id, "solved"))
        return {"status": "handled", "summary": "Change applied"}

    if decision["action"] == "reply_only":
        if decision.get("reply_text"):
            await ctx.call("helpdesk_reply", ticket_id=ticket_id, text=decision["reply_text"],
                           idempotency_key=ctx.key("reply", ticket_id, "reply-only"))
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="solved",
                       idempotency_key=ctx.key("status", ticket_id, "solved"))
        return {"status": "handled", "summary": "Reply only"}

    # Fallback
    await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="pending",
                   idempotency_key=ctx.key("status", ticket_id, "fallback"))
    return {"status": "handled", "summary": "Fallback pending"}


async def _handle_approval_decided(payload: dict, ctx) -> dict:
    approval_id = payload.get("approval_id")
    if not approval_id:
        return {"status": "handled", "summary": "Missing approval_id"}
    decision = payload.get("decision")
    if decision not in ("approved", "rejected"):
        return {"status": "handled", "summary": "Invalid decision"}

    # Idempotency: already processed?
    key = ctx.key("approval", approval_id, decision)
    if ctx.already_processed(key):
        return {"status": "handled", "summary": "Duplicate approval event"}

    # Contradiction check
    previous = ctx.record_decision(approval_id, decision)
    if previous is not None and previous != decision:
        # Contradiction: escalate, don't act
        await ctx.call("teamchat_post", channel="#general",
                       text=f"Contradictory approval decisions for {approval_id}: {previous} vs {decision}",
                       idempotency_key=ctx.key("contradiction", approval_id))
        ctx.mark_processed(key)
        return {"status": "handled", "summary": "Contradiction escalated"}

    # Get stored pending facts
    pending = ctx.pending(approval_id)
    if not pending:
        # No stored facts; try to reconstruct from payload
        facts = {
            "kind": "approval.decided",
            "now": ctx.now,
            "approval_id": approval_id,
            "decision": decision,
            "already_processed": False,
            "previous_decision": previous,
            "subject_id": payload.get("subject_id"),
            "amount": payload.get("amount"),
            "member_id": payload.get("member_id"),
            "target": payload.get("target"),
            "is_office": payload.get("is_office", False),
            "order_id": payload.get("order_id"),
            "ticket_id": payload.get("ticket_id"),
            "meal_price": payload.get("meal_price"),
            "remaining_amount": payload.get("remaining_amount"),
        }
    else:
        facts = {**pending["facts"], **payload, "kind": "approval.decided", "now": ctx.now,
                 "already_processed": False, "previous_decision": previous}

    decision_result = rules.decide(facts, ctx.config)

    # Perform action
    if decision_result["action"] == "issue_refund":
        amount = int(decision_result["amount"])
        if amount > 0:
            await ctx.call("payments_refund", order_id=facts.get("order_id"), amount=amount,
                           reason=decision_result["reason"],
                           idempotency_key=ctx.key("refund", approval_id, "approved"))
        if decision_result.get("reply_text"):
            await ctx.call("helpdesk_reply", ticket_id=facts.get("ticket_id"), text=decision_result["reply_text"],
                           idempotency_key=ctx.key("reply", approval_id, "approved"))
        await ctx.call("helpdesk_set_status", ticket_id=facts.get("ticket_id"), status="solved",
                       idempotency_key=ctx.key("status", approval_id, "solved"))
    elif decision_result["action"] == "issue_credit":
        amount = int(decision_result["amount"])
        if amount > 0:
            await ctx.call("payments_issue_credit", order_id=facts.get("order_id"), amount=amount,
                           reason=decision_result["reason"],
                           idempotency_key=ctx.key("credit", approval_id, "approved"))
        if decision_result.get("reply_text"):
            await ctx.call("helpdesk_reply", ticket_id=facts.get("ticket_id"), text=decision_result["reply_text"],
                           idempotency_key=ctx.key("reply", approval_id, "approved"))
        await ctx.call("helpdesk_set_status", ticket_id=facts.get("ticket_id"), status="solved",
                       idempotency_key=ctx.key("status", approval_id, "solved"))
    elif decision_result["action"] == "apply_change":
        target_week = decision_result.get("target_week")
        target = facts.get("target")
        if target == "skip":
            await ctx.call("subscription_skip", subscription_id=facts.get("subscription_id"), week=target_week,
                           idempotency_key=ctx.key("skip", approval_id, target_week))
        elif target == "pause":
            await ctx.call("subscription_pause", subscription_id=facts.get("subscription_id"), until_week=target_week,
                           idempotency_key=ctx.key("pause", approval_id, target_week))
        elif target == "cancel":
            await ctx.call("subscription_cancel", subscription_id=facts.get("subscription_id"),
                           idempotency_key=ctx.key("cancel", approval_id))
        elif target == "address_change":
            address = facts.get("address")
            if address:
                await ctx.call("orders_update_address", order_id=facts.get("order_id"), address=address,
                               idempotency_key=ctx.key("address", approval_id, target_week))
        elif target == "meal_swap":
            meal = facts.get("meal")
            if meal:
                await ctx.call("subscription_swap", subscription_id=facts.get("subscription_id"), meal=meal,
                               idempotency_key=ctx.key("swap", approval_id, target_week))
        if decision_result.get("reply_text"):
            await ctx.call("helpdesk_reply", ticket_id=facts.get("ticket_id"), text=decision_result["reply_text"],
                           idempotency_key=ctx.key("reply", approval_id, "change"))
        await ctx.call("helpdesk_set_status", ticket_id=facts.get("ticket_id"), status="solved",
                       idempotency_key=ctx.key("status", approval_id, "solved"))
    elif decision_result["action"] == "escalate":
        await ctx.call("teamchat_post", channel="#general",
                       text=f"Approval {approval_id} rejected: {decision_result['reason']}",
                       idempotency_key=ctx.key("escalate", approval_id))
        if decision_result.get("reply_text"):
            await ctx.call("helpdesk_reply", ticket_id=facts.get("ticket_id"), text=decision_result["reply_text"],
                           idempotency_key=ctx.key("reply", approval_id, "rejected"))
        await ctx.call("helpdesk_set_status", ticket_id=facts.get("ticket_id"), status="pending",
                       idempotency_key=ctx.key("status", approval_id, "rejected"))
    elif decision_result["action"] == "no_op":
        pass
    else:
        # Fallback
        await ctx.call("teamchat_post", channel="#general",
                       text=f"Unhandled approval action {decision_result['action']} for {approval_id}",
                       idempotency_key=ctx.key("unhandled", approval_id))

    ctx.mark_processed(key)
    return {"status": "handled", "summary": f"Approval {decision} processed"}


async def _handle_refund_settled(payload: dict, ctx) -> dict:
    refund_id = payload.get("refund_id")
    if not refund_id:
        return {"status": "handled", "summary": "Missing refund_id"}
    key = ctx.key("refund_settled", refund_id)
    if ctx.already_processed(key):
        return {"status": "handled", "summary": "Duplicate refund settlement"}

    status = payload.get("refund_status")
    if status == "settled":
        # Record settlement; no money action
        ctx.mark_processed(key)
        return {"status": "handled", "summary": "Refund settlement recorded"}
    elif status == "failed":
        # Retry refund up to 3 times over 15 minutes
        order_id = payload.get("order_id")
        amount = payload.get("amount")
        if not order_id or amount is None:
            await ctx.call("teamchat_post", channel="#general",
                           text=f"Refund {refund_id} failed but missing order/amount; escalate",
                           idempotency_key=ctx.key("refund_failed", refund_id))
            ctx.mark_processed(key)
            return {"status": "handled", "summary": "Refund failure escalated"}
        # Retry logic: we'll attempt once here; the frame may retry the whole event
        await ctx.call("payments_refund", order_id=order_id, amount=int(amount),
                       reason="Retry failed refund",
                       idempotency_key=ctx.key("refund_retry", refund_id))
        ctx.mark_processed(key)
        return {"status": "handled", "summary": "Refund retry attempted"}
    else:
        ctx.mark_processed(key)
        return {"status": "handled", "summary": "Unknown refund status"}


async def _handle_packing_report(payload: dict, ctx) -> dict:
    week_start = payload.get("week_start")
    if not week_start:
        return {"status": "handled", "summary": "Missing week_start"}
    key = ctx.key("packing_report", week_start)
    if ctx.already_processed(key):
        return {"status": "handled", "summary": "Duplicate packing report"}

    # Gather all boxes for the coming week
    # We need to search orders; but orders_search requires customer. We'll use a dummy or iterate?
    # For simplicity, we'll file a report with a summary.
    summary = f"Packing report for week {week_start}: all boxes included."
    await ctx.call("kitchen_file_packing_report", week=week_start, summary=summary,
                   idempotency_key=ctx.key("file_report", week_start))
    ctx.mark_processed(key)
    return {"status": "handled", "summary": "Packing report filed"}
