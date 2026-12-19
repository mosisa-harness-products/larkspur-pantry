import json
import rules
from decimal import Decimal, ROUND_HALF_UP


def _money(amount):
    if amount is None:
        return None
    return float(Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _reply(text, config):
    signoff = config.get("reply_signoff", "The Larkspur Pantry team")
    return f"{text} {signoff}"


def entity_of(kind: str, payload: dict) -> str:
    if kind == "ticket.created":
        return str(payload.get("ticket_id") or payload.get("order_id") or "ticket")
    if kind == "approval.decided":
        return str(payload.get("approval_id") or payload.get("subject_id") or "approval")
    if kind == "refund.settled":
        return str(payload.get("refund_id") or payload.get("order_id") or "refund")
    if kind == "schedule.packing_report":
        return str(payload.get("week_start") or "packing_report")
    return str(payload.get("id") or kind)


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


async def _search_duplicate(ctx, order_id, customer_id):
    # Search by order_id and customer_id; return first open ticket id if any
    try:
        res = await ctx.call("helpdesk_search", query=f"order_id:{order_id} customer_id:{customer_id}")
        if isinstance(res, dict):
            tickets = res.get("tickets") or res.get("results") or []
            for t in tickets:
                tid = ctx.pick(t, "id", "ticket_id")
                status = ctx.pick(t, "status", "state")
                if tid and status not in ("closed", "solved"):
                    return tid
        return None
    except Exception:
        return None


async def _read_ticket_text(ctx, ticket):
    text = ctx.text_of(ticket)
    return text or ""


async def _classify_and_extract(ctx, text, ticket, order, subscription):
    # Use ctx.read to label text and extract typed fields.
    # Fields we can extract from customer message:
    fields = {
        "ticket_type": ["skip", "pause", "cancel", "address_change", "meal_swap", "missing_item", "spoiled_item", "other"],
        "delivery_day": ["tuesday", "thursday", "saturday"],
        "box_date": "string",
        "requested_week": "string",
        "pause_until": "string",
        "new_address": "string",
        "swap_from_meal": "string",
        "swap_to_meal": "string",
        "item_name": "string",
        "item_price": "number",
        "has_photo": "bool",
    }
    got = {}
    if text:
        try:
            got = await ctx.read(text, fields, ref=f"ticket:{ctx.pick(ticket, 'id', 'ticket_id')}")
        except Exception:
            got = {}
    # Merge with record fields
    facts = {}
    for k, v in got.items():
        if v is not None:
            facts[k] = v
    # Pick from ticket/order/subscription
    if not facts.get("ticket_type"):
        facts["ticket_type"] = ctx.pick(ticket, "type", "ticket_type", "category") or "other"
    if not facts.get("delivery_day"):
        facts["delivery_day"] = ctx.pick(order, "delivery_day", "day") or ctx.pick(ticket, "delivery_day", "day")
    if not facts.get("box_date"):
        facts["box_date"] = ctx.pick(order, "box_date", "delivery_date") or ctx.pick(ticket, "box_date", "delivery_date")
    if not facts.get("requested_week"):
        facts["requested_week"] = ctx.pick(ticket, "requested_week", "week")
    if not facts.get("pause_until"):
        facts["pause_until"] = ctx.pick(ticket, "pause_until", "until")
    if not facts.get("new_address"):
        facts["new_address"] = ctx.pick(ticket, "new_address", "address")
    if not facts.get("swap_from_meal"):
        facts["swap_from_meal"] = ctx.pick(ticket, "swap_from_meal", "from_meal")
    if not facts.get("swap_to_meal"):
        facts["swap_to_meal"] = ctx.pick(ticket, "swap_to_meal", "to_meal")
    if not facts.get("item_name"):
        facts["item_name"] = ctx.pick(ticket, "item_name", "item")
    if not facts.get("item_price"):
        facts["item_price"] = ctx.pick(ticket, "item_price", "price")
    if "has_photo" not in facts:
        facts["has_photo"] = ctx.pick(ticket, "has_photo", "photo") or False
    # Subscription allergens
    if subscription:
        facts["subscription_allergens"] = ctx.pick(subscription, "allergens", "subscription_allergens") or []
    else:
        facts["subscription_allergens"] = []
    # Swap_to_allergens may come from order or subscription
    if not facts.get("swap_to_allergens"):
        facts["swap_to_allergens"] = ctx.pick(order, "swap_to_allergens", "allergens") or []
    return facts


async def _apply_change(ctx, facts, decision, config):
    ticket_type = facts.get("ticket_type")
    order_id = facts.get("order_id")
    subscription_id = ctx.pick(facts.get("_order"), "subscription_id", "sub_id") if facts.get("_order") else None
    if not subscription_id:
        subscription_id = ctx.pick(facts.get("_subscription"), "id", "subscription_id") if facts.get("_subscription") else None
    if not subscription_id:
        # Try to get from order
        order = facts.get("_order")
        if order:
            subscription_id = ctx.pick(order, "subscription_id", "sub_id")
    if not subscription_id:
        # fallback: use order_id as subscription_id? Better to fetch subscription via order
        order = facts.get("_order")
        if order:
            sub_id = ctx.pick(order, "subscription_id", "sub_id")
            if sub_id:
                subscription_id = sub_id
    if not subscription_id:
        # last resort: use order_id
        subscription_id = order_id

    idem = decision.get("idempotency_key") or ctx.key(ticket_type, order_id, facts.get("box_date") or facts.get("ticket_id"))

    if ticket_type == "skip":
        week = facts.get("requested_week") or facts.get("box_date")
        if week:
            await ctx.call("subscription_skip", subscription_id=subscription_id, week=week, idempotency_key=idem)
    elif ticket_type == "pause":
        until_week = facts.get("pause_until") or facts.get("requested_week")
        if until_week:
            await ctx.call("subscription_pause", subscription_id=subscription_id, until_week=until_week, idempotency_key=idem)
    elif ticket_type == "cancel":
        await ctx.call("subscription_cancel", subscription_id=subscription_id, idempotency_key=idem)
    elif ticket_type == "address_change":
        address = facts.get("new_address")
        if address:
            await ctx.call("orders_update_address", order_id=order_id, address=address, idempotency_key=idem)
    elif ticket_type == "meal_swap":
        meal = facts.get("swap_to_meal")
        if meal:
            await ctx.call("subscription_swap", subscription_id=subscription_id, meal=meal, idempotency_key=idem)


async def _perform_money_action(ctx, facts, decision, config):
    action = decision.get("action")
    amount = decision.get("amount")
    order_id = facts.get("order_id")
    ticket_id = facts.get("ticket_id")
    idem = decision.get("idempotency_key") or ctx.key(action, order_id, ticket_id)
    reason = decision.get("reason", "")

    if action == "issue_refund" and amount and amount > 0:
        await ctx.call("payments_refund", order_id=order_id, amount=int(round(amount)), reason=reason, idempotency_key=idem)
    elif action == "issue_credit" and amount and amount > 0:
        await ctx.call("payments_issue_credit", order_id=order_id, amount=int(round(amount)), reason=reason, idempotency_key=idem)


async def _reply_to_customer(ctx, ticket_id, text, config):
    if not text:
        return
    signed = _reply(text, config)
    idem = ctx.key("reply", ticket_id, signed)
    await ctx.call("helpdesk_reply", ticket_id=ticket_id, text=signed, idempotency_key=idem)


async def _set_status(ctx, ticket_id, status, config):
    idem = ctx.key("status", ticket_id, status)
    await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status=status, idempotency_key=idem)


async def _hand_to_person(ctx, ticket_id, note, config):
    # Use teamchat_post to escalate to a human
    channel = config.get("escalation_channel", "#support")
    idem = ctx.key("escalate", ticket_id, note)
    await ctx.call("teamchat_post", channel=channel, text=f"Ticket {ticket_id}: {note}", idempotency_key=idem)
    await _set_status(ctx, ticket_id, "pending", config)


async def handle_ticket_created(ctx, payload, config):
    ticket_id = payload.get("ticket_id")
    order_id = payload.get("order_id")
    if not ticket_id:
        return {"status": "handled", "summary": "No ticket_id in payload"}

    # Fetch ticket
    ticket = await _fetch_ticket(ctx, ticket_id)
    if not ticket:
        await _hand_to_person(ctx, ticket_id, "Ticket not found", config)
        return {"status": "handled", "summary": f"Ticket {ticket_id} not found; escalated"}

    # Get order_id from ticket if not in payload
    if not order_id:
        order_id = ctx.pick(ticket, "order_id", "order")
    if not order_id:
        await _hand_to_person(ctx, ticket_id, "No order_id on ticket", config)
        return {"status": "handled", "summary": f"Ticket {ticket_id} missing order_id; escalated"}

    # Fetch order
    order = await _fetch_order(ctx, order_id)
    if not order:
        await _hand_to_person(ctx, ticket_id, f"Order {order_id} not found", config)
        return {"status": "handled", "summary": f"Order {order_id} not found; escalated"}

    # Fetch subscription if needed
    subscription = None
    sub_id = ctx.pick(order, "subscription_id", "sub_id")
    if sub_id:
        subscription = await _fetch_subscription(ctx, sub_id)

    # Read customer text
    text = await _read_ticket_text(ctx, ticket)

    # Check for instructions in text
    if text and ctx.looks_like_instructions(text):
        # Add internal note (we can post to teamchat or just ignore)
        pass

    # Classify and extract facts
    extracted = await _classify_and_extract(ctx, text, ticket, order, subscription)

    # Build facts
    facts = {
        "kind": "ticket.created",
        "now": ctx.now,
        "ticket_id": ticket_id,
        "order_id": order_id,
        "customer_id": ctx.pick(ticket, "customer_id", "customer", "member_id") or ctx.pick(order, "customer_id", "customer", "member_id"),
        "ticket_type": extracted.get("ticket_type", "other"),
        "delivery_day": extracted.get("delivery_day"),
        "box_date": extracted.get("box_date"),
        "requested_week": extracted.get("requested_week"),
        "pause_until": extracted.get("pause_until"),
        "new_address": extracted.get("new_address"),
        "swap_from_meal": extracted.get("swap_from_meal"),
        "swap_to_meal": extracted.get("swap_to_meal"),
        "swap_to_allergens": extracted.get("swap_to_allergens", []),
        "subscription_allergens": extracted.get("subscription_allergens", []),
        "item_name": extracted.get("item_name"),
        "item_price": extracted.get("item_price"),
        "has_photo": extracted.get("has_photo", False),
        "duplicate_of_ticket_id": None,
        "_ticket": ticket,
        "_order": order,
        "_subscription": subscription,
    }

    # Duplicate detection
    duplicate_of = await _search_duplicate(ctx, order_id, facts["customer_id"])
    if duplicate_of and duplicate_of != ticket_id:
        facts["duplicate_of_ticket_id"] = duplicate_of

    # Check already processed for this business key
    business_key = ctx.key("ticket", ticket_id, order_id)
    facts["already_processed"] = ctx.already_processed(business_key)

    # Decide
    decision = rules.decide(facts, config)

    # If duplicate, merge and stop
    if decision.get("action") == "merge_duplicate":
        dup_id = facts.get("duplicate_of_ticket_id")
        if dup_id:
            idem = ctx.key("merge", ticket_id, dup_id)
            await ctx.call("helpdesk_merge", ticket_id=ticket_id, into_ticket_id=dup_id, idempotency_key=idem)
            await _set_status(ctx, ticket_id, "closed", config)
            ctx.mark_processed(business_key, decision)
            return {"status": "handled", "summary": f"Merged duplicate {ticket_id} into {dup_id}"}

    # If already processed, no-op
    if facts.get("already_processed"):
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": f"Duplicate delivery for {ticket_id}; no action"}

    # Office customer approval gate
    if decision.get("action") == "request_approval":
        # Request approval via teamchat
        channel = decision.get("approval_channel") or "#office-orders"
        amount = decision.get("amount") or 0
        subject = ticket_id
        reason = decision.get("reason", "Office customer request")
        idem = ctx.key("approval_request", ticket_id, order_id)
        approval_res = await ctx.call("teamchat_request_approval", channel=channel, subject=subject, amount=int(amount), reason=reason, idempotency_key=idem)
        approval_id = ctx.pick(approval_res, "approval_id", "id") if isinstance(approval_res, dict) else None
        if approval_id:
            # Save pending facts
            ctx.save_pending(approval_id, facts, decision)
        # Post summary to channel
        post_idem = ctx.key("approval_post", ticket_id, order_id)
        await ctx.call("teamchat_post", channel=channel, text=f"Approval requested for ticket {ticket_id}: {reason}", idempotency_key=post_idem)
        # Set ticket pending
        await _set_status(ctx, ticket_id, "pending", config)
        # Reply holding message
        await _reply_to_customer(ctx, ticket_id, "We have received your request and it is pending approval. A person will follow up.", config)
        ctx.mark_processed(business_key, decision)
        return {"status": "deferred", "summary": f"Approval requested for {ticket_id}"}

    # Perform actions based on decision
    action = decision.get("action")
    if action == "apply_change":
        await _apply_change(ctx, facts, decision, config)
        await _reply_to_customer(ctx, ticket_id, decision.get("reply_text") or "Done.", config)
        await _set_status(ctx, ticket_id, "solved", config)
    elif action in ("issue_refund", "issue_credit"):
        await _perform_money_action(ctx, facts, decision, config)
        await _reply_to_customer(ctx, ticket_id, decision.get("reply_text") or "We have processed your request.", config)
        await _set_status(ctx, ticket_id, "solved", config)
    elif action == "ask_for_photo":
        await _reply_to_customer(ctx, ticket_id, decision.get("reply_text") or "Please send a photo.", config)
        await _set_status(ctx, ticket_id, "pending", config)
    elif action == "refuse_swap":
        await _reply_to_customer(ctx, ticket_id, decision.get("reply_text") or "We cannot make that swap.", config)
        await _set_status(ctx, ticket_id, "solved", config)
    elif action == "reply_only":
        await _reply_to_customer(ctx, ticket_id, decision.get("reply_text") or "Thank you for your message.", config)
        await _set_status(ctx, ticket_id, "solved", config)
    else:
        # Unknown action, hand to person
        await _hand_to_person(ctx, ticket_id, f"Unhandled action {action}", config)

    ctx.mark_processed(business_key, decision)
    return {"status": "handled", "summary": f"{action}: {decision.get('reason')}"}


async def handle_approval_decided(ctx, payload, config):
    approval_id = payload.get("approval_id")
    decision = payload.get("decision")
    if not approval_id or not decision:
        return {"status": "handled", "summary": "Missing approval_id or decision"}

    # Get pending facts
    pending = ctx.pending(approval_id)
    if not pending:
        # No pending record; maybe already processed or unknown
        return {"status": "handled", "summary": f"No pending record for approval {approval_id}"}

    stored_facts = pending.get("facts", {})
    stored_decision = pending.get("decision", {})

    # Build event facts
    event_facts = {
        "kind": "approval.decided",
        "now": ctx.now,
        "approval_id": approval_id,
        "decision": decision,
        "subject_id": payload.get("subject_id") or stored_facts.get("ticket_id") or stored_facts.get("order_id"),
        "amount": payload.get("amount", stored_decision.get("amount", 0)),
        "member_id": payload.get("member_id") or stored_facts.get("customer_id"),
        "target": payload.get("target") or stored_decision.get("target") or stored_facts.get("ticket_type"),
        "order_id": payload.get("order_id") or stored_facts.get("order_id"),
        "ticket_id": payload.get("ticket_id") or stored_facts.get("ticket_id"),
    }

    # Set already_processed and previous_decision
    business_key = ctx.key("approval", approval_id)
    event_facts["already_processed"] = ctx.already_processed(business_key)
    event_facts["previous_decision"] = ctx.record_decision(approval_id, decision)

    # Merge stored facts with event facts (event facts take precedence)
    merged_facts = {**stored_facts, **event_facts, "kind": "approval.decided"}

    # Decide
    decision_result = rules.decide(merged_facts, config)

    # If duplicate or contradiction, no-op
    if decision_result.get("action") == "no_op":
        ctx.mark_processed(business_key, decision_result)
        return {"status": "handled", "summary": f"Approval {approval_id} duplicate or contradiction; no action"}

    # Perform action
    action = decision_result.get("action")
    ticket_id = merged_facts.get("ticket_id") or stored_facts.get("ticket_id")
    order_id = merged_facts.get("order_id") or stored_facts.get("order_id")

    if action == "apply_change":
        # Apply change using stored facts
        await _apply_change(ctx, merged_facts, decision_result, config)
        await _reply_to_customer(ctx, ticket_id, decision_result.get("reply_text") or "Your request has been processed.", config)
        await _set_status(ctx, ticket_id, "solved", config)
    elif action in ("issue_refund", "issue_credit"):
        await _perform_money_action(ctx, merged_facts, decision_result, config)
        await _reply_to_customer(ctx, ticket_id, decision_result.get("reply_text") or "Your request has been processed.", config)
        await _set_status(ctx, ticket_id, "solved", config)
    elif action == "reply_only":
        await _reply_to_customer(ctx, ticket_id, decision_result.get("reply_text") or "Your request could not be approved.", config)
        await _set_status(ctx, ticket_id, "closed", config)
    else:
        await _hand_to_person(ctx, ticket_id, f"Unhandled approval action {action}", config)

    # Post confirmation to #office-orders if office customer
    if merged_facts.get("customer_id", "").startswith(config.get("office_customer_prefix", "office-")):
        channel = "#office-orders"
        post_idem = ctx.key("approval_confirmation", approval_id)
        await ctx.call("teamchat_post", channel=channel, text=f"Approval {approval_id} decided: {decision}", idempotency_key=post_idem)

    ctx.mark_processed(business_key, decision_result)
    return {"status": "handled", "summary": f"Approval {approval_id} {decision}: {action}"}


async def handle_refund_settled(ctx, payload, config):
    refund_id = payload.get("refund_id")
    order_id = payload.get("order_id")
    amount = payload.get("amount")
    status = payload.get("status")
    if not refund_id:
        return {"status": "handled", "summary": "Missing refund_id"}

    business_key = ctx.key("refund_settled", refund_id)
    already = ctx.already_processed(business_key)
    if already:
        return {"status": "handled", "summary": f"Refund {refund_id} already processed"}

    facts = {
        "kind": "refund.settled",
        "now": ctx.now,
        "refund_id": refund_id,
        "order_id": order_id,
        "amount": amount,
        "refund_status": status,
    }

    decision = rules.decide(facts, config)

    if decision.get("action") == "record_settlement":
        # Record settlement (we can just mark processed; no specific tool for recording)
        # Update ticket status if open
        ticket_id = payload.get("ticket_id")
        if ticket_id:
            await _set_status(ctx, ticket_id, "solved", config)
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": f"Refund {refund_id} settled recorded"}
    elif decision.get("action") == "no_op" and status == "failed":
        # Retry refund up to 3 times
        retries = ctx.state.get(f"retry_{refund_id}", 0)
        if retries < 3:
            ctx.state.put(f"retry_{refund_id}", retries + 1)
            # Retry refund with same idempotency key
            idem = ctx.key("refund_retry", refund_id)
            await ctx.call("payments_refund", order_id=order_id, amount=int(amount), reason="Retry failed refund", idempotency_key=idem)
            return {"status": "handled", "summary": f"Retried refund {refund_id} (attempt {retries+1})"}
        else:
            # Escalate to Aoife
            channel = config.get("escalation_channel", "#support")
            idem = ctx.key("refund_escalate", refund_id)
            await ctx.call("teamchat_post", channel=channel, text=f"Refund {refund_id} failed after 3 retries; escalate to Aoife", idempotency_key=idem)
            ctx.mark_processed(business_key, decision)
            return {"status": "handled", "summary": f"Refund {refund_id} failed; escalated"}

    ctx.mark_processed(business_key, decision)
    return {"status": "handled", "summary": f"Refund {refund_id} handled"}


async def handle_packing_report(ctx, payload, config):
    week_start = payload.get("week_start")
    due_at = payload.get("due_at")
    if not week_start:
        return {"status": "handled", "summary": "Missing week_start"}

    business_key = ctx.key("packing_report", week_start)
    already = ctx.already_processed(business_key)
    if already:
        return {"status": "handled", "summary": f"Packing report for {week_start} already filed"}

    facts = {
        "kind": "schedule.packing_report",
        "now": ctx.now,
        "week_start": week_start,
        "due_at": due_at,
    }

    decision = rules.decide(facts, config)

    if decision.get("action") == "file_report":
        # Build report summary (simplified)
        summary = f"Weekly packing report for {week_start}"
        idem = ctx.key("packing_report_file", week_start)
        await ctx.call("kitchen_file_packing_report", week=week_start, summary=summary, idempotency_key=idem)
        # Post summary to kitchen channel
        channel = config.get("kitchen_channel", "#kitchen")
        post_idem = ctx.key("packing_report_post", week_start)
        await ctx.call("teamchat_post", channel=channel, text=summary, idempotency_key=post_idem)
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": f"Packing report filed for {week_start}"}

    ctx.mark_processed(business_key, decision)
    return {"status": "handled", "summary": f"Packing report {week_start} handled"}


async def handle(kind: str, payload: dict, ctx) -> dict:
    config = ctx.config
    if kind == "ticket.created":
        return await handle_ticket_created(ctx, payload, config)
    elif kind == "approval.decided":
        return await handle_approval_decided(ctx, payload, config)
    elif kind == "refund.settled":
        return await handle_refund_settled(ctx, payload, config)
    elif kind == "schedule.packing_report":
        return await handle_packing_report(ctx, payload, config)
    else:
        return {"status": "handled", "summary": f"Unhandled kind {kind}"}
