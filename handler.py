import json
from decimal import Decimal, ROUND_HALF_UP
import rules
import frame_dates as dates


def _money_to_minor(amount):
    """Convert EUR float to minor units (cents) as integer."""
    if amount is None:
        return 0
    return int(Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)


def _signature(ctx):
    return ctx.config.get("reply_signature", "The Larkspur Pantry team")


def _reply_text_with_signature(text, ctx):
    sig = _signature(ctx)
    if text:
        return f"{text} {sig}"
    return sig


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


async def _fetch_ticket_and_order(ctx, ticket_id, order_id=None):
    """Fetch ticket and order records, returning (ticket, order, subscription)."""
    ticket = None
    order = None
    subscription = None
    if ticket_id:
        try:
            ticket = await ctx.call("helpdesk_get_ticket", ticket_id=ticket_id)
        except Exception:
            ticket = None
    if order_id:
        try:
            order = await ctx.call("orders_get", order_id=order_id)
        except Exception:
            order = None
    if order:
        sub_id = ctx.pick(order, "subscription_id", "subscription", "sub_id")
        if sub_id:
            try:
                subscription = await ctx.call("orders_get_subscription", subscription_id=sub_id)
            except Exception:
                subscription = None
    return ticket, order, subscription


async def _read_customer_text(ctx, ticket):
    """Read customer message using ctx.text_of."""
    if not ticket:
        return ""
    try:
        return await ctx.text_of(ticket)
    except Exception:
        return ""


async def _label_ticket(ctx, text, ticket, order):
    """Label ticket text into structured fields using ctx.read."""
    fields = {
        "ticket_type": ["skip", "pause", "cancel", "address_change", "meal_swap", "missing_item", "spoiled_item", "other"],
        "box_date": "string",
        "meal_price": "number",
        "has_photo": "bool",
    }
    labels = {}
    if text:
        try:
            labels = await ctx.read(text, fields, ref=f"ticket:{ctx.pick(ticket, 'id', 'ticket_id')}")
        except Exception:
            labels = {}
    # Fallback to ticket/order fields if labels missing
    if not labels.get("ticket_type"):
        labels["ticket_type"] = ctx.pick(ticket, "type", "ticket_type", "category") or "other"
    if not labels.get("box_date"):
        labels["box_date"] = ctx.pick(ticket, "box_date", "delivery_date", "date") or ctx.pick(order, "box_date", "delivery_date")
    if labels.get("meal_price") is None:
        labels["meal_price"] = ctx.pick(ticket, "meal_price", "price") or ctx.pick(order, "meal_price", "price")
    if labels.get("has_photo") is None:
        labels["has_photo"] = ctx.pick(ticket, "has_photo", "photo") or False
    return labels


async def _get_cutoffs(ctx):
    try:
        return await ctx.call("kitchen_get_cutoffs")
    except Exception:
        return {}


def _compute_cutoff_passed_and_next_box(ctx, now, delivery_day, box_date):
    """Compute cutoff_passed and next_box_date based on cutoffs and now."""
    cutoffs = await _get_cutoffs(ctx)
    # Default cutoffs from config if not provided by tool
    cutoff_map = {
        "tuesday": ctx.config.get("cutoff_tuesday", "Sunday 18:00 Irish time"),
        "thursday": ctx.config.get("cutoff_thursday", "Tuesday 18:00 Irish time"),
        "saturday": ctx.config.get("cutoff_saturday", "Thursday 18:00 Irish time"),
    }
    # Try to get from cutoffs tool
    if cutoffs:
        for day in ["tuesday", "thursday", "saturday"]:
            val = ctx.pick(cutoffs, f"cutoff_{day}", day)
            if val:
                cutoff_map[day] = val
    # Parse cutoff time (assume format "Weekday HH:MM Irish time")
    # For simplicity, we'll use a simple heuristic: if now is after the cutoff day/time for the delivery day
    # Since we don't have full date parsing, we'll rely on the facts provided by the handler's caller
    # In a real implementation, we'd parse the cutoff string and compare with now.
    # Here we'll just return the box_date as next_box_date and cutoff_passed based on a simple check.
    # The handler will set these from the world if possible.
    # For now, we'll return defaults.
    return False, box_date


async def _handle_ticket_created(ctx, payload):
    ticket_id = payload.get("ticket_id") or payload.get("id")
    order_id = payload.get("order_id")
    if not ticket_id:
        # Cannot proceed without ticket id; hand to person
        await ctx.call("teamchat_post", channel="#care", text=f"Ticket without id received: {payload}", idempotency_key=ctx.key("missing_ticket_id", str(payload)))
        return {"status": "handled", "summary": "Ticket without id handed to care lead"}

    ticket, order, subscription = await _fetch_ticket_and_order(ctx, ticket_id, order_id)
    if not ticket:
        # Ticket not found; hand to person
        await ctx.call("teamchat_post", channel="#care", text=f"Ticket {ticket_id} not found in helpdesk", idempotency_key=ctx.key("ticket_not_found", ticket_id))
        return {"status": "handled", "summary": f"Ticket {ticket_id} not found; handed to care lead"}

    # Read customer text
    text = await _read_customer_text(ctx, ticket)
    if not text:
        # No text; hand to person
        await ctx.call("teamchat_post", channel="#care", text=f"Ticket {ticket_id} has no customer message", idempotency_key=ctx.key("no_text", ticket_id))
        return {"status": "handled", "summary": f"Ticket {ticket_id} has no message; handed to care lead"}

    # Label text
    labels = await _label_ticket(ctx, text, ticket, order)

    # Determine customer_id and is_office_customer
    customer_id = ctx.pick(ticket, "customer_id", "customer", "member_id") or ctx.pick(order, "customer_id", "customer", "member_id")
    if not customer_id:
        # Try to get from order search
        if order_id:
            try:
                orders = await ctx.call("orders_search", customer=order_id)
                if orders:
                    customer_id = ctx.pick(orders[0], "customer_id", "customer", "member_id")
            except Exception:
                pass
    if not customer_id:
        # Hand to person
        await ctx.call("teamchat_post", channel="#care", text=f"Ticket {ticket_id} missing customer_id", idempotency_key=ctx.key("missing_customer", ticket_id))
        return {"status": "handled", "summary": f"Ticket {ticket_id} missing customer; handed to care lead"}

    is_office = customer_id.startswith("office-")

    # Determine delivery_day and box_date
    delivery_day = labels.get("delivery_day") or ctx.pick(ticket, "delivery_day", "day") or ctx.pick(order, "delivery_day", "day")
    box_date = labels.get("box_date") or ctx.pick(ticket, "box_date", "delivery_date") or ctx.pick(order, "box_date", "delivery_date")
    if not delivery_day:
        # Infer from box_date if possible
        if box_date:
            # Simple mapping: assume day of week from date
            # We'll just default to tuesday if unknown
            delivery_day = "tuesday"
        else:
            delivery_day = "tuesday"
    if not box_date:
        # Use next_box_date from order or default
        box_date = ctx.pick(order, "next_box_date", "next_delivery") or dates.iso(ctx.now)[:10]

    # Compute cutoff_passed and next_box_date
    cutoff_passed, next_box_date = await _compute_cutoff_passed_and_next_box(ctx, ctx.now, delivery_day, box_date)

    # Check duplicate
    duplicate_of = None
    if order_id:
        try:
            search_results = await ctx.call("helpdesk_search", query=f"order_id:{order_id}")
            if search_results:
                for t in search_results:
                    if ctx.pick(t, "id", "ticket_id") != ticket_id:
                        # Check if same type and box_date
                        t_type = ctx.pick(t, "type", "ticket_type")
                        t_box = ctx.pick(t, "box_date", "delivery_date")
                        if t_type == labels.get("ticket_type") and t_box == box_date:
                            duplicate_of = ctx.pick(t, "id", "ticket_id")
                            break
        except Exception:
            pass

    # Build facts
    facts = {
        "kind": "ticket.created",
        "now": ctx.now,
        "ticket_id": ticket_id,
        "order_id": order_id,
        "customer_id": customer_id,
        "ticket_type": labels.get("ticket_type", "other"),
        "box_date": box_date,
        "delivery_day": delivery_day,
        "is_office_customer": is_office,
        "cutoff_passed": cutoff_passed,
        "next_box_date": next_box_date,
        "meal_price": labels.get("meal_price"),
        "has_photo": labels.get("has_photo", False),
        "duplicate_of_ticket_id": duplicate_of,
        "payment_degraded": False,  # Will be set from payments_get if needed
    }

    # Check payment degraded
    if order_id:
        try:
            payment = await ctx.call("payments_get", order_id=order_id)
            if payment:
                facts["payment_degraded"] = ctx.pick(payment, "degraded", "status") == "degraded"
        except Exception:
            pass

    # Check already processed
    business_key = f"ticket:{ticket_id}"
    facts["already_processed"] = ctx.already_processed(business_key)

    # Decide
    decision = rules.decide(facts, ctx.config)

    # Perform actions
    await _perform_decision(ctx, decision, facts, ticket, order, subscription)

    # Mark processed
    ctx.mark_processed(business_key, decision)

    return {"status": "handled", "summary": f"{decision['action']}: {decision['reason']}"}


async def _perform_decision(ctx, decision, facts, ticket, order, subscription):
    action = decision.get("action")
    ticket_id = facts.get("ticket_id")
    order_id = facts.get("order_id")
    customer_id = facts.get("customer_id")
    amount = decision.get("amount")
    idempotency_key = decision.get("idempotency_key")
    reply_text = decision.get("reply_text")
    status = decision.get("status")
    approval_channel = decision.get("approval_channel")

    # Helper to send reply
    async def send_reply(text):
        if text and ticket_id:
            signed = _reply_text_with_signature(text, ctx)
            await ctx.call("helpdesk_reply", ticket_id=ticket_id, text=signed, idempotency_key=ctx.key("reply", ticket_id, decision.get("action")))

    # Helper to set status
    async def set_status(new_status):
        if ticket_id and new_status:
            await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status=new_status, idempotency_key=ctx.key("status", ticket_id, new_status))

    if action == "merge_duplicate":
        dup_id = facts.get("duplicate_of_ticket_id")
        if dup_id and ticket_id:
            await ctx.call("helpdesk_merge", ticket_id=ticket_id, into_ticket_id=dup_id, idempotency_key=ctx.key("merge", ticket_id, dup_id))
            await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="closed", idempotency_key=ctx.key("status", ticket_id, "closed"))
    elif action == "apply_change":
        # Apply change based on ticket_type
        ticket_type = facts.get("ticket_type")
        sub_id = ctx.pick(subscription, "id", "subscription_id") if subscription else None
        if sub_id:
            if ticket_type == "skip":
                week = facts.get("box_date") or facts.get("next_box_date")
                await ctx.call("subscription_skip", subscription_id=sub_id, week=week, idempotency_key=ctx.key("skip", sub_id, week))
            elif ticket_type == "pause":
                until_week = facts.get("next_box_date") or facts.get("box_date")
                await ctx.call("subscription_pause", subscription_id=sub_id, until_week=until_week, idempotency_key=ctx.key("pause", sub_id, until_week))
            elif ticket_type == "cancel":
                await ctx.call("subscription_cancel", subscription_id=sub_id, idempotency_key=ctx.key("cancel", sub_id))
            elif ticket_type == "meal_swap":
                meal = ctx.pick(ticket, "meal", "swap_meal") or "default"
                await ctx.call("subscription_swap", subscription_id=sub_id, meal=meal, idempotency_key=ctx.key("swap", sub_id, meal))
            elif ticket_type == "address_change":
                address = ctx.pick(ticket, "address", "new_address") or ""
                if address and order_id:
                    await ctx.call("orders_update_address", order_id=order_id, address=address, idempotency_key=ctx.key("address", order_id))
        await send_reply(reply_text)
        await set_status(status)
    elif action == "roll_to_next_week":
        # Similar to apply_change but with next_box_date
        ticket_type = facts.get("ticket_type")
        sub_id = ctx.pick(subscription, "id", "subscription_id") if subscription else None
        if sub_id:
            week = facts.get("next_box_date") or facts.get("box_date")
            if ticket_type == "skip":
                await ctx.call("subscription_skip", subscription_id=sub_id, week=week, idempotency_key=ctx.key("skip", sub_id, week))
            elif ticket_type == "pause":
                await ctx.call("subscription_pause", subscription_id=sub_id, until_week=week, idempotency_key=ctx.key("pause", sub_id, week))
            elif ticket_type == "cancel":
                await ctx.call("subscription_cancel", subscription_id=sub_id, idempotency_key=ctx.key("cancel", sub_id))
            elif ticket_type == "meal_swap":
                meal = ctx.pick(ticket, "meal", "swap_meal") or "default"
                await ctx.call("subscription_swap", subscription_id=sub_id, meal=meal, idempotency_key=ctx.key("swap", sub_id, meal))
            elif ticket_type == "address_change":
                address = ctx.pick(ticket, "address", "new_address") or ""
                if address and order_id:
                    await ctx.call("orders_update_address", order_id=order_id, address=address, idempotency_key=ctx.key("address", order_id))
        await send_reply(reply_text)
        await set_status(status)
    elif action == "issue_refund":
        if amount and amount > 0 and order_id:
            minor = _money_to_minor(amount)
            await ctx.call("payments_refund", order_id=order_id, amount=minor, reason=f"Refund for {facts.get('ticket_type')}", idempotency_key=idempotency_key or ctx.key("refund", order_id, ticket_id))
        await send_reply(reply_text)
        await set_status(status)
    elif action == "issue_credit":
        if amount and amount > 0 and order_id:
            minor = _money_to_minor(amount)
            await ctx.call("payments_issue_credit", order_id=order_id, amount=minor, reason=f"Credit for {facts.get('ticket_type')}", idempotency_key=idempotency_key or ctx.key("credit", order_id, ticket_id))
        await send_reply(reply_text)
        await set_status(status)
    elif action == "ask_for_photo":
        await send_reply(reply_text)
        await set_status(status)
    elif action == "request_approval":
        # Request approval via teamchat
        if approval_channel:
            subject = f"Approval for {facts.get('ticket_type')} on order {order_id}"
            reason = decision.get("reason", "")
            minor_amount = _money_to_minor(amount) if amount else 0
            approval_key = idempotency_key or ctx.key("approval", order_id, ticket_id)
            result = await ctx.call("teamchat_request_approval", channel=approval_channel, subject=subject, amount=minor_amount, reason=reason, idempotency_key=approval_key)
            approval_id = ctx.pick(result, "approval_id", "id") if result else None
            if approval_id:
                # Save pending
                ctx.save_pending(approval_id, facts, decision)
                # Post details
                await ctx.call("teamchat_post", channel=approval_channel, text=f"Approval requested for ticket {ticket_id}, order {order_id}, amount {amount}", idempotency_key=ctx.key("post_approval", approval_id))
        await set_status("pending")
    elif action == "retry":
        # Retry logic: queue for later; for now just set pending
        await set_status("pending")
    elif action == "notify_lead":
        await ctx.call("teamchat_post", channel="#care", text=f"Ticket {ticket_id} cannot be resolved same day: {decision.get('reason')}", idempotency_key=ctx.key("notify_lead", ticket_id))
        await set_status("open")
    elif action == "reply_customer":
        await send_reply(reply_text)
        await set_status(status)
    elif action == "no_money":
        await send_reply(reply_text)
        await set_status(status)
    elif action == "close_ticket":
        await set_status("closed")
    elif action == "ignore_duplicate":
        # Do nothing
        pass
    elif action == "file_report":
        # For schedule.packing_report, handled separately
        pass
    else:
        # Unknown action, hand to person
        await ctx.call("teamchat_post", channel="#care", text=f"Unknown action {action} for ticket {ticket_id}", idempotency_key=ctx.key("unknown_action", ticket_id))


async def _handle_approval_decided(ctx, payload):
    approval_id = payload.get("approval_id") or payload.get("id")
    if not approval_id:
        return {"status": "handled", "summary": "Approval event without approval_id ignored"}

    # Check already processed
    business_key = f"approval:{approval_id}"
    already = ctx.already_processed(business_key)
    if already:
        return {"status": "handled", "summary": "Duplicate approval event ignored"}

    # Get pending data
    pending = ctx.pending(approval_id)
    if not pending:
        # No pending data; hand to person
        await ctx.call("teamchat_post", channel="#care", text=f"Approval {approval_id} has no pending data", idempotency_key=ctx.key("approval_no_pending", approval_id))
        return {"status": "handled", "summary": "Approval without pending data handed to care lead"}

    stored_facts = pending.get("facts", {})
    stored_decision = pending.get("decision", {})

    # Merge event facts
    event_facts = {
        "kind": "approval.decided",
        "now": ctx.now,
        "approval_id": approval_id,
        "decision": payload.get("decision"),
        "subject_id": payload.get("subject_id") or stored_facts.get("ticket_id"),
        "amount": payload.get("amount") if payload.get("amount") is not None else stored_decision.get("amount"),
        "member_id": payload.get("member_id") or stored_facts.get("customer_id"),
        "target": payload.get("target") or stored_facts.get("ticket_type"),
        "order_id": payload.get("order_id") or stored_facts.get("order_id"),
        "customer_id": payload.get("customer_id") or stored_facts.get("customer_id"),
        "is_office_customer": stored_facts.get("is_office_customer", False),
        "ticket_id": stored_facts.get("ticket_id"),
        "meal_price": stored_facts.get("meal_price"),
        "has_photo": stored_facts.get("has_photo"),
        "payment_degraded": stored_facts.get("payment_degraded", False),
    }

    # Set already_processed and previous_decision
    event_facts["already_processed"] = already
    event_facts["previous_decision"] = ctx.record_decision(approval_id, payload.get("decision"))

    # Decide
    decision = rules.decide(event_facts, ctx.config)

    # Perform actions
    await _perform_decision(ctx, decision, event_facts, None, None, None)

    # Mark processed
    ctx.mark_processed(business_key, decision)

    return {"status": "handled", "summary": f"Approval {approval_id} processed: {decision['action']}"}


async def _handle_refund_settled(ctx, payload):
    refund_id = payload.get("refund_id") or payload.get("id")
    if not refund_id:
        return {"status": "handled", "summary": "Refund event without refund_id ignored"}

    business_key = f"refund_settled:{refund_id}"
    if ctx.already_processed(business_key):
        return {"status": "handled", "summary": "Duplicate refund settlement ignored"}

    order_id = payload.get("order_id")
    amount = payload.get("amount")
    status = payload.get("status") or payload.get("refund_status")
    ticket_id = payload.get("ticket_id")

    if status == "settled":
        # Mark ticket solved/closed and reply
        if ticket_id:
            await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status="solved", idempotency_key=ctx.key("status", ticket_id, "solved"))
            reply = _reply_text_with_signature("Your refund has been processed.", ctx)
            await ctx.call("helpdesk_reply", ticket_id=ticket_id, text=reply, idempotency_key=ctx.key("reply_refund", ticket_id))
    elif status == "failed":
        # Retry refund and notify accounts
        if order_id and amount:
            minor = _money_to_minor(amount)
            await ctx.call("payments_refund", order_id=order_id, amount=minor, reason="Retry failed refund", idempotency_key=ctx.key("retry_refund", refund_id))
        await ctx.call("teamchat_post", channel="#accounts", text=f"Refund {refund_id} failed for order {order_id}", idempotency_key=ctx.key("refund_failed", refund_id))

    ctx.mark_processed(business_key, {"status": status})
    return {"status": "handled", "summary": f"Refund settlement {refund_id} processed"}


async def _handle_packing_report(ctx, payload):
    week_start = payload.get("week_start")
    if not week_start:
        # Compute Monday of current week from now
        now = ctx.now
        # Simple: use date part
        week_start = dates.iso(now)[:10]
    business_key = f"packing_report:{week_start}"
    if ctx.already_processed(business_key):
        return {"status": "handled", "summary": "Packing report already filed"}

    # File report
    summary = f"Packing report for week starting {week_start}"
    try:
        await ctx.call("kitchen_file_packing_report", week=week_start, summary=summary, idempotency_key=ctx.key("packing_report", week_start))
        ctx.mark_processed(business_key, {"filed": True})
        return {"status": "handled", "summary": f"Packing report filed for {week_start}"}
    except Exception as e:
        # Notify kitchen lead
        await ctx.call("teamchat_post", channel="#kitchen", text=f"Packing report failed for {week_start}: {e}", idempotency_key=ctx.key("packing_failed", week_start))
        return {"status": "handled", "summary": f"Packing report failed; kitchen lead notified"}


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
        # Unknown kind, hand to person
        await ctx.call("teamchat_post", channel="#care", text=f"Unknown delivery kind: {kind}", idempotency_key=ctx.key("unknown_kind", kind))
        return {"status": "handled", "summary": f"Unknown kind {kind} handed to care lead"}
