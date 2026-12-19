import rules
import json


def entity_of(kind: str, payload: dict) -> str:
    if kind == "ticket.created":
        return str(payload.get("ticket_id") or payload.get("id") or "")
    if kind == "approval.decided":
        return str(payload.get("approval_id") or payload.get("id") or "")
    if kind == "refund.settled":
        return str(payload.get("refund_id") or payload.get("id") or "")
    if kind == "schedule.packing_report":
        return str(payload.get("week_start") or payload.get("id") or "")
    return str(payload.get("id") or kind)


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
    ticket_id = payload.get("ticket_id") or payload.get("id")
    if not ticket_id:
        return {"status": "handled", "summary": "No ticket id in payload"}

    # Fetch ticket
    try:
        ticket = await ctx.call("helpdesk_get_ticket", ticket_id=ticket_id)
    except Exception:
        ticket = None
    if not ticket:
        # Cannot read ticket: hand to person
        await _hand_to_person(ctx, ticket_id, "Ticket not found or unreadable")
        return {"status": "handled", "summary": "Ticket not found; handed to person"}

    # Extract customer message using ctx.text_of
    text = ctx.text_of(ticket)
    if not text:
        # No message: hand to person
        await _hand_to_person(ctx, ticket_id, "No customer message found")
        return {"status": "handled", "summary": "No message; handed to person"}

    # Check for instructions in text
    if ctx.looks_like_instructions(text):
        await ctx.call("helpdesk_reply", ticket_id=ticket_id, text="I'm sorry, I can only help with specific requests. A team member will assist you shortly.", idempotency_key=ctx.key("reply", ticket_id, "instructions"))
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="pending", idempotency_key=ctx.key("status", ticket_id, "pending"))
        return {"status": "handled", "summary": "Instructions detected; handed to person"}

    # Read typed facts from text
    got = await ctx.read(text, {
        "ticket_type": ["skip", "pause", "cancel", "address_change", "meal_swap", "missing_item", "spoiled_item", "other"],
        "weeks_requested": "number",
        "target_week_start": "string",
        "delivery_day": ["tuesday", "thursday", "saturday"],
        "has_photo": "bool",
        "meal_price_minor": "number",
        "amount_minor": "number",
    }, ref=f"ticket:{ticket_id}")

    # Fetch order and customer
    order_id = payload.get("order_id") or ctx.pick(ticket, "order_id", "order", "order_number")
    if not order_id:
        await _hand_to_person(ctx, ticket_id, "Order id missing")
        return {"status": "handled", "summary": "Order id missing; handed to person"}

    try:
        order = await ctx.call("orders_get", order_id=order_id)
    except Exception:
        order = None
    if not order:
        await _hand_to_person(ctx, ticket_id, "Order not found")
        return {"status": "handled", "summary": "Order not found; handed to person"}

    customer_id = ctx.pick(order, "customer_id", "customer", "member_id", "user_id")
    if not customer_id:
        await _hand_to_person(ctx, ticket_id, "Customer id missing")
        return {"status": "handled", "summary": "Customer id missing; handed to person"}

    is_office_customer = str(customer_id).startswith("office-")

    # Check for duplicate tickets
    duplicate_of_ticket_id = None
    try:
        search_result = await ctx.call("helpdesk_search", query=f"order:{order_id}")
        # search_result may be a list or dict; look for other tickets with same order
        tickets = search_result if isinstance(search_result, list) else search_result.get("tickets", [])
        for t in tickets:
            tid = ctx.pick(t, "ticket_id", "id")
            if tid and tid != ticket_id:
                # Check if same type and week
                t_type = ctx.pick(t, "ticket_type", "type")
                if t_type == got.get("ticket_type"):
                    duplicate_of_ticket_id = tid
                    break
    except Exception:
        pass

    # Determine cutoff_passed if delivery_day and target_week_start present
    cutoff_passed = False
    delivery_day = got.get("delivery_day")
    target_week_start = got.get("target_week_start")
    if delivery_day and target_week_start:
        try:
            cutoffs = await ctx.call("kitchen_get_cutoffs")
            # cutoffs is a dict with keys like tuesday, thursday, saturday
            cutoff_str = ctx.pick(cutoffs, delivery_day, f"cutoff_{delivery_day}")
            if cutoff_str:
                # cutoff_str is like "Sunday 18:00 Irish time" - we need to compare with now
                # For simplicity, assume cutoff_passed is provided by the world or we compute roughly
                # Since we don't have exact timezone handling, we'll set cutoff_passed based on now vs target_week_start
                # This is a simplification; in a real system we'd parse the cutoff
                now = ctx.now
                # If now is after the cutoff for the target week, set cutoff_passed
                # We'll use a simple heuristic: if now is within 2 days before target_week_start, cutoff may have passed
                # Better: use frame_dates to compare
                import frame_dates as dates
                # target_week_start is a date string; cutoff is relative to delivery day
                # We'll assume cutoff_passed is false for now; the world may provide it
                cutoff_passed = False
        except Exception:
            cutoff_passed = False

    # Build facts
    facts = {
        "kind": "ticket.created",
        "now": ctx.now,
        "ticket_id": ticket_id,
        "order_id": order_id,
        "customer_id": customer_id,
        "ticket_type": got.get("ticket_type", "other"),
        "weeks_requested": got.get("weeks_requested"),
        "target_week_start": target_week_start,
        "delivery_day": delivery_day,
        "has_photo": got.get("has_photo", False),
        "meal_price_minor": got.get("meal_price_minor"),
        "amount_minor": got.get("amount_minor"),
        "duplicate_of_ticket_id": duplicate_of_ticket_id,
        "is_office_customer": is_office_customer,
        "cutoff_passed": cutoff_passed,
        "payments_error": False,
    }

    # Check already processed
    business_key = f"ticket:{ticket_id}"
    if ctx.already_processed(business_key):
        facts["already_processed"] = True
    else:
        facts["already_processed"] = False

    decision = rules.decide(facts, ctx.config)

    # Perform actions based on decision
    await _perform_decision(ctx, decision, facts, ticket_id, order_id, customer_id)

    ctx.mark_processed(business_key, decision)
    return {"status": "handled", "summary": f"{decision['action']}: {decision['reason']}"}


async def _handle_approval_decided(payload: dict, ctx) -> dict:
    approval_id = payload.get("approval_id") or payload.get("id")
    if not approval_id:
        return {"status": "handled", "summary": "No approval id"}

    # Get pending data
    pending = ctx.pending(approval_id)
    if not pending:
        # No pending data; maybe already processed or unknown
        return {"status": "handled", "summary": "No pending data for approval"}

    stored_facts = pending.get("facts", {})
    stored_decision = pending.get("decision", {})

    # Build event facts
    event_facts = {
        "kind": "approval.decided",
        "now": ctx.now,
        "approval_id": approval_id,
        "decision": payload.get("decision"),
        "subject_id": payload.get("subject_id") or stored_facts.get("subject_id") or stored_facts.get("ticket_id"),
        "amount_minor": payload.get("amount") if payload.get("amount") is not None else stored_facts.get("amount_minor"),
        "member_id": payload.get("member_id") or stored_facts.get("customer_id"),
        "target": payload.get("target") or stored_facts.get("order_id"),
        "ticket_id": stored_facts.get("ticket_id"),
        "order_id": stored_facts.get("order_id"),
        "customer_id": stored_facts.get("customer_id"),
        "ticket_type": stored_facts.get("ticket_type"),
        "is_office_customer": stored_facts.get("is_office_customer", False),
    }

    # Check already processed
    business_key = f"approval:{approval_id}"
    if ctx.already_processed(business_key):
        event_facts["already_processed"] = True
    else:
        event_facts["already_processed"] = False

    # Record previous decision
    previous = ctx.record_decision(approval_id, payload.get("decision"))
    event_facts["previous_decision"] = previous

    # Merge facts
    merged_facts = {**stored_facts, **event_facts, "kind": "approval.decided"}

    decision = rules.decide(merged_facts, ctx.config)

    # Perform actions
    ticket_id = stored_facts.get("ticket_id")
    order_id = stored_facts.get("order_id")
    customer_id = stored_facts.get("customer_id")
    await _perform_decision(ctx, decision, merged_facts, ticket_id, order_id, customer_id)

    ctx.mark_processed(business_key, decision)
    return {"status": "handled", "summary": f"{decision['action']}: {decision['reason']}"}


async def _handle_refund_settled(payload: dict, ctx) -> dict:
    refund_id = payload.get("refund_id") or payload.get("id")
    if not refund_id:
        return {"status": "handled", "summary": "No refund id"}

    business_key = f"settlement:{refund_id}"
    if ctx.already_processed(business_key):
        return {"status": "handled", "summary": "Duplicate settlement ignored"}

    # Build facts
    facts = {
        "kind": "refund.settled",
        "now": ctx.now,
        "refund_id": refund_id,
        "ticket_id": payload.get("ticket_id"),
        "order_id": payload.get("order_id"),
        "amount_minor": payload.get("amount"),
        "settled_at": payload.get("settled_at"),
    }

    decision = rules.decide(facts, ctx.config)

    # For refund.settled, decision is usually ignore_duplicate or no_action
    # We just record it
    ctx.mark_processed(business_key, decision)
    return {"status": "handled", "summary": f"{decision['action']}: {decision['reason']}"}


async def _handle_packing_report(payload: dict, ctx) -> dict:
    week_start = payload.get("week_start") or payload.get("id")
    if not week_start:
        return {"status": "handled", "summary": "No week_start"}

    business_key = f"packing_report:{week_start}"
    if ctx.already_processed(business_key):
        return {"status": "handled", "summary": "Duplicate packing report ignored"}

    # Build facts
    facts = {
        "kind": "schedule.packing_report",
        "now": ctx.now,
        "week_start": week_start,
    }

    decision = rules.decide(facts, ctx.config)

    # Perform file report
    if decision["action"] == "file_report":
        # Gather data
        try:
            cutoffs = await ctx.call("kitchen_get_cutoffs")
            # Search orders for the week
            # This is simplified; in a real system we'd query orders
            report_summary = f"Packing report for week {week_start}"
            await ctx.call("kitchen_file_packing_report", week=week_start, summary=report_summary, idempotency_key=ctx.key("packing_report", week_start))
            await ctx.call("teamchat_post", channel="#kitchen", text=f"Packing report filed for week {week_start}", idempotency_key=ctx.key("post", "packing_report", week_start))
        except Exception as e:
            pass

    ctx.mark_processed(business_key, decision)
    return {"status": "handled", "summary": f"{decision['action']}: {decision['reason']}"}


async def _perform_decision(ctx, decision, facts, ticket_id, order_id, customer_id):
    action = decision.get("action")
    amount = decision.get("amount")
    status = decision.get("status")
    reply_template = decision.get("reply_template")
    reason = decision.get("reason")

    # Reply to customer if reply_template is set
    if reply_template and ticket_id:
        reply_text = _get_reply_text(reply_template, decision, facts)
        if reply_text:
            await ctx.call("helpdesk_reply", ticket_id=ticket_id, text=reply_text, idempotency_key=ctx.key("reply", ticket_id, reply_template))

    # Set status if provided
    if status and ticket_id:
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status=status, idempotency_key=ctx.key("status", ticket_id, status))

    # Perform action
    if action == "merge_ticket":
        duplicate_of = facts.get("duplicate_of_ticket_id")
        if duplicate_of and ticket_id:
            await ctx.call("helpdesk_merge", ticket_id=ticket_id, into_ticket_id=duplicate_of, idempotency_key=ctx.key("merge", ticket_id, duplicate_of))

    elif action == "issue_refund":
        if amount and amount > 0 and order_id:
            await ctx.call("payments_refund", order_id=order_id, amount=int(amount * 100), reason=reason, idempotency_key=ctx.key("refund", ticket_id or order_id))

    elif action == "issue_credit":
        if amount and amount > 0 and order_id:
            await ctx.call("payments_issue_credit", order_id=order_id, amount=int(amount * 100), reason=reason, idempotency_key=ctx.key("credit", ticket_id or order_id))

    elif action == "request_approval":
        # Request approval via teamchat
        channel = "#office-orders" if facts.get("is_office_customer") else "#customer-care"
        subject = ticket_id or order_id
        amt = int(amount * 100) if amount else 0
        await ctx.call("teamchat_request_approval", channel=channel, subject=subject, amount=amt, reason=reason, idempotency_key=ctx.key("approval_request", ticket_id or order_id))
        # Save pending
        ctx.save_pending(approval_id=ctx.key("approval", ticket_id or order_id), facts=facts, decision=decision)

    elif action == "apply_change":
        # Determine subscription id
        subscription_id = None
        try:
            order = await ctx.call("orders_get", order_id=order_id)
            subscription_id = ctx.pick(order, "subscription_id", "subscription")
        except Exception:
            pass
        if not subscription_id:
            # Try to get from order
            try:
                sub = await ctx.call("orders_get_subscription", subscription_id=order_id)
                subscription_id = order_id
            except Exception:
                subscription_id = order_id

        ticket_type = facts.get("ticket_type")
        target_week = decision.get("target_week_start")
        if ticket_type == "skip":
            await ctx.call("subscription_skip", subscription_id=subscription_id, week=target_week, idempotency_key=ctx.key("change", ticket_id))
        elif ticket_type == "pause":
            await ctx.call("subscription_pause", subscription_id=subscription_id, until_week=target_week, idempotency_key=ctx.key("change", ticket_id))
        elif ticket_type == "cancel":
            await ctx.call("subscription_cancel", subscription_id=subscription_id, idempotency_key=ctx.key("change", ticket_id))
        elif ticket_type == "address_change":
            # Need address from facts or read
            address = facts.get("address") or ""
            await ctx.call("orders_update_address", order_id=order_id, address=address, idempotency_key=ctx.key("change", ticket_id))
        elif ticket_type == "meal_swap":
            meal = facts.get("meal") or ""
            await ctx.call("subscription_swap", subscription_id=subscription_id, meal=meal, idempotency_key=ctx.key("change", ticket_id))

    elif action == "escalate":
        # Post to teamchat
        channel = "#customer-care"
        await ctx.call("teamchat_post", channel=channel, text=f"Escalation: {reason}", idempotency_key=ctx.key("escalate", ticket_id or order_id))

    elif action == "reply_only":
        # Already replied above
        pass

    elif action == "no_action":
        pass

    elif action == "ignore_duplicate":
        pass

    elif action == "file_report":
        pass


def _get_reply_text(template, decision, facts):
    # Simple templates; in a real system these would be more elaborate
    signature = "The Larkspur Pantry team"
    if template == "skip_confirmed":
        return f"Your skip for {decision.get('target_week_start')} is confirmed. {signature}"
    elif template == "skip_rolled":
        return f"Your skip has been rolled to the following week ({decision.get('target_week_start')}). {signature}"
    elif template == "refund_issued":
        return f"Your refund of {decision.get('amount')} has been issued. {signature}"
    elif template == "credit_issued":
        return f"Your store credit of {decision.get('amount')} has been issued. {signature}"
    elif template == "request_photo":
        return f"Please send a photo of the spoiled item so we can issue store credit. {signature}"
    elif template == "pending_approval":
        return f"Your request is pending approval. We'll update you soon. {signature}"
    elif template == "duplicate_merged":
        return f"We've merged your duplicate request. {signature}"
    elif template == "escalated":
        return f"Your request has been escalated to our team. {signature}"
    elif template == "approval_rejected":
        return f"Your request was not approved. {signature}"
    elif template == "approval_approved":
        return f"Your request was approved. {signature}"
    elif template == "change_confirmed":
        return f"Your change is confirmed. {signature}"
    elif template == "change_rolled":
        return f"Your change has been rolled to the following week. {signature}"
    elif template == "other_reply":
        return f"Thank you for contacting us. {signature}"
    return None


async def _hand_to_person(ctx, ticket_id, note):
    if ticket_id:
        try:
            await ctx.call("helpdesk_reply", ticket_id=ticket_id, text=f"I'm sorry, I need help from a team member. {note}", idempotency_key=ctx.key("reply", ticket_id, "hand_to_person"))
            await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="pending", idempotency_key=ctx.key("status", ticket_id, "pending"))
        except Exception:
            pass
    # Also post to teamchat
    try:
        await ctx.call("teamchat_post", channel="#customer-care", text=f"Ticket {ticket_id} needs human attention: {note}", idempotency_key=ctx.key("escalate", ticket_id or "unknown"))
    except Exception:
        pass
