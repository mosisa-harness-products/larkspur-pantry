import json
import re
from decimal import Decimal, ROUND_HALF_UP
import datetime as dt

import rules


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


def _money_to_minor(amount):
    """Convert EUR float to minor units (cents) as integer, round half-up."""
    if amount is None:
        return 0
    return int(Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)


def _iso_date(now_str):
    """Return YYYY-MM-DD from an ISO timestamp or date string."""
    if not now_str:
        return ""
    return now_str[:10]


def _week_start(now_str):
    """Return Monday of the current week as YYYY-MM-DD."""
    d = dt.date.fromisoformat(_iso_date(now_str))
    monday = d - dt.timedelta(days=d.weekday())
    return monday.isoformat()


async def _get_cutoffs(ctx):
    """Fetch cutoffs from kitchen_get_cutoffs and return a dict keyed by delivery day."""
    try:
        cutoffs = await ctx.call("kitchen_get_cutoffs")
    except Exception:
        cutoffs = {}
    if isinstance(cutoffs, dict):
        return cutoffs
    if isinstance(cutoffs, list):
        result = {}
        for item in cutoffs:
            if isinstance(item, dict):
                day = item.get("day") or item.get("delivery_day") or item.get("name")
                cutoff = item.get("cutoff") or item.get("time") or item.get("value")
                if day and cutoff:
                    result[str(day).lower()] = cutoff
        return result
    return {}


def _parse_cutoff(cutoff_str, now_str):
    """Return True if now is after the cutoff for the given cutoff string.
    cutoff_str examples: 'Sunday 18:00 Irish time', 'Tuesday 18:00 Irish time', 'Thursday 18:00 Irish time'.
    We compare day-of-week and time in UTC (assuming now_str is UTC)."""
    if not cutoff_str or not now_str:
        return False
    m = re.match(r"(\w+)\s+(\d{1,2}):(\d{2})", cutoff_str.strip())
    if not m:
        return False
    day_name = m.group(1).lower()
    hour = int(m.group(2))
    minute = int(m.group(3))
    days = {
        "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
        "friday": 4, "saturday": 5, "sunday": 6
    }
    if day_name not in days:
        return False
    cutoff_weekday = days[day_name]
    now_dt = dt.datetime.fromisoformat(now_str.replace("Z", "+00:00"))
    now_weekday = now_dt.weekday()
    now_time = now_dt.time()
    cutoff_time = dt.time(hour, minute)
    if now_weekday > cutoff_weekday:
        return True
    if now_weekday == cutoff_weekday and now_time > cutoff_time:
        return True
    return False


def _next_box_date(box_date, delivery_day, cutoff_passed):
    """If cutoff_passed, return the following week's box date for the same delivery day.
    Otherwise return box_date."""
    if not cutoff_passed:
        return box_date
    if not box_date:
        return box_date
    d = dt.date.fromisoformat(box_date)
    next_d = d + dt.timedelta(days=7)
    return next_d.isoformat()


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


async def _search_tickets(ctx, order_id):
    try:
        return await ctx.call("helpdesk_search", query=order_id)
    except Exception:
        return []


async def _search_orders(ctx, customer_id):
    try:
        return await ctx.call("orders_search", customer=customer_id)
    except Exception:
        return []


async def _get_payment(ctx, order_id):
    try:
        return await ctx.call("payments_get", order_id=order_id)
    except Exception:
        return None


async def _post_teamchat(ctx, channel, text, idempotency_key):
    try:
        await ctx.call("teamchat_post", channel=channel, text=text, idempotency_key=idempotency_key)
    except Exception:
        pass


async def _request_approval(ctx, channel, subject, amount_minor, reason, idempotency_key):
    try:
        result = await ctx.call(
            "teamchat_request_approval",
            channel=channel,
            subject=subject,
            amount=amount_minor,
            reason=reason,
            idempotency_key=idempotency_key,
        )
        return result
    except Exception:
        return None


async def _reply_ticket(ctx, ticket_id, text, idempotency_key):
    try:
        await ctx.call("helpdesk_reply", ticket_id=ticket_id, text=text, idempotency_key=idempotency_key)
    except Exception:
        pass


async def _set_ticket_status(ctx, ticket_id, status, idempotency_key):
    try:
        await ctx.call("helpdesk_set_status", ticket_id=ticket_id, status=status, idempotency_key=idempotency_key)
    except Exception:
        pass


async def _merge_tickets(ctx, ticket_id, into_ticket_id, idempotency_key):
    try:
        await ctx.call("helpdesk_merge", ticket_id=ticket_id, into_ticket_id=into_ticket_id, idempotency_key=idempotency_key)
    except Exception:
        pass


async def _refund(ctx, order_id, amount_minor, reason, idempotency_key):
    try:
        await ctx.call("payments_refund", order_id=order_id, amount=amount_minor, reason=reason, idempotency_key=idempotency_key)
    except Exception:
        pass


async def _issue_credit(ctx, order_id, amount_minor, reason, idempotency_key):
    try:
        await ctx.call("payments_issue_credit", order_id=order_id, amount=amount_minor, reason=reason, idempotency_key=idempotency_key)
    except Exception:
        pass


async def _skip_subscription(ctx, subscription_id, week, idempotency_key):
    try:
        await ctx.call("subscription_skip", subscription_id=subscription_id, week=week, idempotency_key=idempotency_key)
    except Exception:
        pass


async def _pause_subscription(ctx, subscription_id, until_week, idempotency_key):
    try:
        await ctx.call("subscription_pause", subscription_id=subscription_id, until_week=until_week, idempotency_key=idempotency_key)
    except Exception:
        pass


async def _cancel_subscription(ctx, subscription_id, idempotency_key):
    try:
        await ctx.call("subscription_cancel", subscription_id=subscription_id, idempotency_key=idempotency_key)
    except Exception:
        pass


async def _swap_subscription(ctx, subscription_id, meal, idempotency_key):
    try:
        await ctx.call("subscription_swap", subscription_id=subscription_id, meal=meal, idempotency_key=idempotency_key)
    except Exception:
        pass


async def _update_address(ctx, order_id, address, idempotency_key):
    try:
        await ctx.call("orders_update_address", order_id=order_id, address=address, idempotency_key=idempotency_key)
    except Exception:
        pass


async def _file_packing_report(ctx, week, summary, idempotency_key):
    try:
        await ctx.call("kitchen_file_packing_report", week=week, summary=summary, idempotency_key=idempotency_key)
    except Exception:
        pass


async def _notify_lead(ctx, text, idempotency_key):
    await _post_teamchat(ctx, "#care", text, idempotency_key)


async def _hand_to_person(ctx, ticket_id, note, idempotency_key):
    """Hand a ticket to a person: set status open and post a note."""
    await _set_ticket_status(ctx, ticket_id, "open", idempotency_key)
    await _post_teamchat(ctx, "#care", f"Ticket {ticket_id}: {note}", idempotency_key)


async def _read_ticket_text(ctx, ticket):
    """Read customer message using ctx.text_of."""
    try:
        return await ctx.text_of(ticket)
    except Exception:
        return ""


async def _read_fields_from_text(ctx, text, ticket_type):
    """Use ctx.read to label text into structured fields.
    Returns dict with keys: ticket_type, box_date, meal_price, has_photo, address, meal, months, days, date.
    """
    fields = {}
    if not text:
        return fields
    ticket_type_values = ["skip", "pause", "cancel", "address_change", "meal_swap", "missing_item", "spoiled_item", "other"]
    try:
        fields["ticket_type"] = await ctx.read(text, {"ticket_type": ticket_type_values}, ref="ticket_type")
    except Exception:
        fields["ticket_type"] = ticket_type
    try:
        fields["box_date"] = await ctx.read(text, {"box_date": "string"}, ref="box_date")
    except Exception:
        fields["box_date"] = None
    try:
        fields["meal_price"] = await ctx.read(text, {"meal_price": "number"}, ref="meal_price")
    except Exception:
        fields["meal_price"] = None
    try:
        fields["has_photo"] = await ctx.read(text, {"has_photo": "bool"}, ref="has_photo")
    except Exception:
        fields["has_photo"] = None
    try:
        fields["address"] = await ctx.read(text, {"address": "string"}, ref="address")
    except Exception:
        fields["address"] = None
    try:
        fields["meal"] = await ctx.read(text, {"meal": "string"}, ref="meal")
    except Exception:
        fields["meal"] = None
    try:
        fields["months"] = await ctx.read(text, {"months": "number"}, ref="months")
    except Exception:
        fields["months"] = None
    try:
        fields["days"] = await ctx.read(text, {"days": "number"}, ref="days")
    except Exception:
        fields["days"] = None
    try:
        fields["date"] = await ctx.read(text, {"date": "string"}, ref="date")
    except Exception:
        fields["date"] = None
    return fields


async def _gather_ticket_facts(ctx, kind, payload):
    """Gather all facts for ticket.created from payload and world tools.
    Returns (facts, ticket, error_note). If error_note is not None, the ticket should be handed to a person.
    """
    facts = {"kind": kind}
    now = ctx.now if hasattr(ctx, "now") else None
    if not now:
        now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    facts["now"] = now

    ticket_id = payload.get("ticket_id") or payload.get("id")
    order_id = payload.get("order_id")
    facts["ticket_id"] = ticket_id
    facts["order_id"] = order_id

    ticket = None
    if ticket_id:
        ticket = await _fetch_ticket(ctx, ticket_id)
    if not ticket:
        return facts, None, "Ticket not found"

    text = await _read_ticket_text(ctx, ticket)
    if not text:
        return facts, ticket, "No customer message"

    labeled = await _read_fields_from_text(ctx, text, payload.get("ticket_type", "other"))
    ticket_type = labeled.get("ticket_type") or payload.get("ticket_type") or "other"
    facts["ticket_type"] = ticket_type

    # box_date: from labeled text, else from ticket/order record
    box_date = labeled.get("box_date")
    if not box_date:
        box_date = ctx.pick(ticket, "box_date", "delivery_date", "date")
    if not box_date and order_id:
        order = await _fetch_order(ctx, order_id)
        if order:
            box_date = ctx.pick(order, "box_date", "delivery_date", "date")
    facts["box_date"] = box_date

    # delivery_day: derive from box_date if possible, else from ticket/order
    delivery_day = ctx.pick(ticket, "delivery_day", "day")
    if not delivery_day and order_id:
        order = await _fetch_order(ctx, order_id)
        if order:
            delivery_day = ctx.pick(order, "delivery_day", "day")
    if not delivery_day and box_date:
        try:
            d = dt.date.fromisoformat(box_date)
            weekday = d.weekday()
            if weekday == 1:
                delivery_day = "tuesday"
            elif weekday == 3:
                delivery_day = "thursday"
            elif weekday == 5:
                delivery_day = "saturday"
        except Exception:
            pass
    facts["delivery_day"] = delivery_day

    # customer_id: from ticket or order
    customer_id = ctx.pick(ticket, "customer_id", "customer", "member_id")
    if not customer_id and order_id:
        order = await _fetch_order(ctx, order_id)
        if order:
            customer_id = ctx.pick(order, "customer_id", "customer", "member_id")
    facts["customer_id"] = customer_id

    # is_office_customer
    is_office = False
    if customer_id and str(customer_id).startswith("office-"):
        is_office = True
    facts["is_office_customer"] = is_office

    # meal_price: from labeled text, else from ticket/order
    meal_price = labeled.get("meal_price")
    if meal_price is None:
        meal_price = ctx.pick(ticket, "meal_price", "price")
    if meal_price is None and order_id:
        order = await _fetch_order(ctx, order_id)
        if order:
            meal_price = ctx.pick(order, "meal_price", "price")
    facts["meal_price"] = meal_price

    # has_photo: from labeled text, else from ticket
    has_photo = labeled.get("has_photo")
    if has_photo is None:
        has_photo = ctx.pick(ticket, "has_photo", "photo")
    facts["has_photo"] = has_photo

    # duplicate_of_ticket_id: from payload or ticket
    duplicate_of = payload.get("duplicate_of_ticket_id") or ctx.pick(ticket, "duplicate_of_ticket_id", "duplicate_of")
    facts["duplicate_of_ticket_id"] = duplicate_of

    # payment_degraded: from payload or ticket
    payment_degraded = payload.get("payment_degraded") or ctx.pick(ticket, "payment_degraded")
    facts["payment_degraded"] = payment_degraded

    # cutoff_passed and next_box_date
    cutoffs = await _get_cutoffs(ctx)
    cutoff_passed = False
    next_box_date = box_date
    if delivery_day and box_date:
        cutoff_str = cutoffs.get(delivery_day.lower()) if cutoffs else None
        if cutoff_str:
            cutoff_passed = _parse_cutoff(cutoff_str, now)
            next_box_date = _next_box_date(box_date, delivery_day, cutoff_passed)
    facts["cutoff_passed"] = cutoff_passed
    facts["next_box_date"] = next_box_date

    # opened_at: from ticket if available
    opened_at = ctx.pick(ticket, "opened_at", "created_at")
    if opened_at:
        facts["opened_at"] = opened_at

    return facts, ticket, None


async def _gather_approval_facts(ctx, kind, payload):
    """Gather facts for approval.decided from payload and stored pending data."""
    facts = {"kind": kind}
    now = ctx.now if hasattr(ctx, "now") else None
    if not now:
        now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    facts["now"] = now

    approval_id = payload.get("approval_id") or payload.get("id")
    facts["approval_id"] = approval_id
    facts["decision"] = payload.get("decision")
    facts["subject_id"] = payload.get("subject_id")
    facts["amount"] = payload.get("amount")
    facts["member_id"] = payload.get("member_id")
    facts["target"] = payload.get("target")
    facts["order_id"] = payload.get("order_id")
    facts["customer_id"] = payload.get("customer_id")
    facts["is_office_customer"] = payload.get("is_office_customer", False)
    facts["ticket_id"] = payload.get("ticket_id")
    facts["meal_price"] = payload.get("meal_price")
    facts["has_photo"] = payload.get("has_photo")
    facts["payment_degraded"] = payload.get("payment_degraded", False)

    # If pending data exists, merge it (stored facts take precedence for missing fields)
    pending = ctx.pending(approval_id) if hasattr(ctx, "pending") else None
    if pending:
        stored_facts = pending.get("facts", {})
        for k, v in stored_facts.items():
            if k not in facts or facts[k] is None:
                facts[k] = v

    # already_processed and previous_decision
    facts["already_processed"] = ctx.already_processed(f"approval:{approval_id}") if hasattr(ctx, "already_processed") else False
    facts["previous_decision"] = ctx.record_decision(approval_id, facts.get("decision")) if hasattr(ctx, "record_decision") else None

    return facts


async def _gather_refund_facts(ctx, kind, payload):
    """Gather facts for refund.settled."""
    facts = {"kind": kind}
    now = ctx.now if hasattr(ctx, "now") else None
    if not now:
        now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    facts["now"] = now
    facts["refund_id"] = payload.get("refund_id") or payload.get("id")
    facts["order_id"] = payload.get("order_id")
    facts["amount"] = payload.get("amount")
    facts["refund_status"] = payload.get("status") or payload.get("refund_status")
    facts["customer_id"] = payload.get("customer_id")
    facts["ticket_id"] = payload.get("ticket_id")
    facts["already_processed"] = ctx.already_processed(f"refund_settled:{facts['refund_id']}") if hasattr(ctx, "already_processed") else False
    return facts


async def _gather_packing_facts(ctx, kind, payload):
    """Gather facts for schedule.packing_report."""
    facts = {"kind": kind}
    now = ctx.now if hasattr(ctx, "now") else None
    if not now:
        now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    facts["now"] = now
    facts["week_start"] = payload.get("week_start") or _week_start(now)
    facts["payment_degraded"] = payload.get("payment_degraded", False)
    return facts


async def _perform_ticket_actions(ctx, facts, decision, ticket):
    """Perform actions for ticket.created decisions."""
    ticket_id = facts.get("ticket_id")
    order_id = facts.get("order_id")
    action = decision.get("action")
    amount = decision.get("amount")
    idem_key = decision.get("idempotency_key")
    status = decision.get("status")
    reply_text = decision.get("reply_text")

    # Merge duplicate
    if action == "merge_duplicate":
        duplicate_of = facts.get("duplicate_of_ticket_id")
        if duplicate_of and ticket_id:
            await _merge_tickets(ctx, ticket_id, duplicate_of, ctx.key("merge", ticket_id, duplicate_of))
            await _set_ticket_status(ctx, ticket_id, "closed", ctx.key("status", ticket_id, "closed"))
        return

    # Request approval
    if action == "request_approval":
        channel = decision.get("approval_channel") or "#accounts"
        subject = f"Ticket {ticket_id} {facts.get('ticket_type')}"
        amount_minor = _money_to_minor(amount) if amount is not None else 0
        reason = decision.get("reason", "")
        approval_key = idem_key or ctx.key("approval", order_id, ticket_id)
        result = await _request_approval(ctx, channel, subject, amount_minor, reason, approval_key)
        if result:
            approval_id = result.get("approval_id") or result.get("id")
            if approval_id:
                # Save pending facts
                if hasattr(ctx, "save_pending"):
                    ctx.save_pending(approval_id, facts, decision)
        # Set ticket pending
        await _set_ticket_status(ctx, ticket_id, "pending", ctx.key("status", ticket_id, "pending"))
        # Holding reply
        if reply_text:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "approval"))
        return

    # Issue refund
    if action == "issue_refund":
        amount_minor = _money_to_minor(amount)
        if amount_minor > 0:
            await _refund(ctx, order_id, amount_minor, decision.get("reason", "Refund"), idem_key or ctx.key("refund", order_id, ticket_id))
        if reply_text:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "refund"))
        await _set_ticket_status(ctx, ticket_id, status or "solved", ctx.key("status", ticket_id, status or "solved"))
        return

    # Issue credit
    if action == "issue_credit":
        amount_minor = _money_to_minor(amount)
        if amount_minor > 0:
            await _issue_credit(ctx, order_id, amount_minor, decision.get("reason", "Credit"), idem_key or ctx.key("credit", order_id, ticket_id))
        if reply_text:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "credit"))
        await _set_ticket_status(ctx, ticket_id, status or "solved", ctx.key("status", ticket_id, status or "solved"))
        return

    # Ask for photo
    if action == "ask_for_photo":
        if reply_text:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "photo"))
        await _set_ticket_status(ctx, ticket_id, "pending", ctx.key("status", ticket_id, "pending"))
        return

    # Apply change
    if action == "apply_change":
        ticket_type = facts.get("ticket_type")
        subscription_id = ctx.pick(ticket, "subscription_id", "sub_id") if ticket else None
        if not subscription_id and order_id:
            order = await _fetch_order(ctx, order_id)
            if order:
                subscription_id = ctx.pick(order, "subscription_id", "sub_id")
        if ticket_type == "skip":
            week = facts.get("next_box_date") or facts.get("box_date")
            await _skip_subscription(ctx, subscription_id, week, ctx.key("skip", subscription_id, week))
        elif ticket_type == "pause":
            until_week = facts.get("next_box_date") or facts.get("box_date")
            await _pause_subscription(ctx, subscription_id, until_week, ctx.key("pause", subscription_id, until_week))
        elif ticket_type == "cancel":
            await _cancel_subscription(ctx, subscription_id, ctx.key("cancel", subscription_id))
        elif ticket_type == "meal_swap":
            meal = facts.get("meal") or ""
            await _swap_subscription(ctx, subscription_id, meal, ctx.key("swap", subscription_id, meal))
        elif ticket_type == "address_change":
            address = facts.get("address") or ""
            await _update_address(ctx, order_id, address, ctx.key("address", order_id, address))
        if reply_text:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "change"))
        await _set_ticket_status(ctx, ticket_id, status or "solved", ctx.key("status", ticket_id, status or "solved"))
        return

    # Roll to next week
    if action == "roll_to_next_week":
        # Same as apply_change but with next_box_date already set
        ticket_type = facts.get("ticket_type")
        subscription_id = ctx.pick(ticket, "subscription_id", "sub_id") if ticket else None
        if not subscription_id and order_id:
            order = await _fetch_order(ctx, order_id)
            if order:
                subscription_id = ctx.pick(order, "subscription_id", "sub_id")
        if ticket_type == "skip":
            week = facts.get("next_box_date") or facts.get("box_date")
            await _skip_subscription(ctx, subscription_id, week, ctx.key("skip", subscription_id, week))
        elif ticket_type == "pause":
            until_week = facts.get("next_box_date") or facts.get("box_date")
            await _pause_subscription(ctx, subscription_id, until_week, ctx.key("pause", subscription_id, until_week))
        elif ticket_type == "cancel":
            await _cancel_subscription(ctx, subscription_id, ctx.key("cancel", subscription_id))
        elif ticket_type == "meal_swap":
            meal = facts.get("meal") or ""
            await _swap_subscription(ctx, subscription_id, meal, ctx.key("swap", subscription_id, meal))
        elif ticket_type == "address_change":
            address = facts.get("address") or ""
            await _update_address(ctx, order_id, address, ctx.key("address", order_id, address))
        if reply_text:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "roll"))
        await _set_ticket_status(ctx, ticket_id, status or "solved", ctx.key("status", ticket_id, status or "solved"))
        return

    # Retry
    if action == "retry":
        # For retry, we don't perform the money action now; just set pending and maybe reply
        await _set_ticket_status(ctx, ticket_id, "pending", ctx.key("status", ticket_id, "pending"))
        if reply_text:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "retry"))
        return

    # No money
    if action == "no_money":
        if reply_text:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "nomoney"))
        await _set_ticket_status(ctx, ticket_id, status or "solved", ctx.key("status", ticket_id, status or "solved"))
        return

    # Reply customer
    if action == "reply_customer":
        if reply_text:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "reply"))
        await _set_ticket_status(ctx, ticket_id, status or "solved", ctx.key("status", ticket_id, status or "solved"))
        return

    # Notify lead
    if action == "notify_lead":
        await _notify_lead(ctx, f"Ticket {ticket_id} needs care lead attention: {decision.get('reason')}", ctx.key("notify", ticket_id))
        await _set_ticket_status(ctx, ticket_id, "open", ctx.key("status", ticket_id, "open"))
        return

    # Close ticket
    if action == "close_ticket":
        await _set_ticket_status(ctx, ticket_id, "closed", ctx.key("status", ticket_id, "closed"))
        return

    # Ignore duplicate
    if action == "ignore_duplicate":
        await _set_ticket_status(ctx, ticket_id, "closed", ctx.key("status", ticket_id, "closed"))
        return


async def _perform_approval_actions(ctx, facts, decision):
    """Perform actions for approval.decided decisions."""
    approval_id = facts.get("approval_id")
    decision_value = facts.get("decision")
    action = decision.get("action")
    amount = decision.get("amount")
    order_id = facts.get("order_id")
    ticket_id = facts.get("ticket_id")
    target = facts.get("target")
    member_id = facts.get("member_id")
    idem_key = decision.get("idempotency_key")
    status = decision.get("status")
    reply_text = decision.get("reply_text")

    # Mark processed
    if hasattr(ctx, "mark_processed"):
        ctx.mark_processed(f"approval:{approval_id}", decision)

    if decision_value == "rejected":
        # Reply to customer and close ticket
        if ticket_id:
            if reply_text:
                await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "approval_rejected"))
            await _set_ticket_status(ctx, ticket_id, "closed", ctx.key("status", ticket_id, "closed"))
        return

    # Approved: apply the stored money/change action
    if action == "issue_refund":
        amount_minor = _money_to_minor(amount)
        if amount_minor > 0:
            await _refund(ctx, order_id, amount_minor, decision.get("reason", "Refund"), idem_key or ctx.key("refund", order_id, ticket_id))
        if ticket_id:
            if reply_text:
                await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "approval_refund"))
            await _set_ticket_status(ctx, ticket_id, "solved", ctx.key("status", ticket_id, "solved"))
    elif action == "issue_credit":
        amount_minor = _money_to_minor(amount)
        if amount_minor > 0:
            await _issue_credit(ctx, order_id, amount_minor, decision.get("reason", "Credit"), idem_key or ctx.key("credit", order_id, ticket_id))
        if ticket_id:
            if reply_text:
                await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "approval_credit"))
            await _set_ticket_status(ctx, ticket_id, "solved", ctx.key("status", ticket_id, "solved"))
    elif action in ("apply_change", "roll_to_next_week"):
        # Apply subscription change
        ticket_type = facts.get("ticket_type")
        subscription_id = None
        if order_id:
            order = await _fetch_order(ctx, order_id)
            if order:
                subscription_id = ctx.pick(order, "subscription_id", "sub_id")
        if ticket_type == "skip":
            week = facts.get("next_box_date") or facts.get("box_date")
            await _skip_subscription(ctx, subscription_id, week, ctx.key("skip", subscription_id, week))
        elif ticket_type == "pause":
            until_week = facts.get("next_box_date") or facts.get("box_date")
            await _pause_subscription(ctx, subscription_id, until_week, ctx.key("pause", subscription_id, until_week))
        elif ticket_type == "cancel":
            await _cancel_subscription(ctx, subscription_id, ctx.key("cancel", subscription_id))
        elif ticket_type == "meal_swap":
            meal = facts.get("meal") or ""
            await _swap_subscription(ctx, subscription_id, meal, ctx.key("swap", subscription_id, meal))
        elif ticket_type == "address_change":
            address = facts.get("address") or ""
            await _update_address(ctx, order_id, address, ctx.key("address", order_id, address))
        if ticket_id:
            if reply_text:
                await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "approval_change"))
            await _set_ticket_status(ctx, ticket_id, "solved", ctx.key("status", ticket_id, "solved"))
    elif action == "no_money":
        if ticket_id:
            if reply_text:
                await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "approval_nomoney"))
            await _set_ticket_status(ctx, ticket_id, "solved", ctx.key("status", ticket_id, "solved"))
    else:
        # Unknown action, just update ticket if possible
        if ticket_id:
            await _set_ticket_status(ctx, ticket_id, "solved", ctx.key("status", ticket_id, "solved"))


async def _perform_refund_actions(ctx, facts, decision):
    """Perform actions for refund.settled decisions."""
    refund_id = facts.get("refund_id")
    order_id = facts.get("order_id")
    ticket_id = facts.get("ticket_id")
    action = decision.get("action")
    status = decision.get("status")
    reply_text = decision.get("reply_text")

    if hasattr(ctx, "mark_processed"):
        ctx.mark_processed(f"refund_settled:{refund_id}", decision)

    if action == "ignore_duplicate":
        return

    if action == "close_ticket":
        if ticket_id:
            await _set_ticket_status(ctx, ticket_id, "closed", ctx.key("status", ticket_id, "closed"))
        return

    if action == "retry":
        # Retry refund
        amount = decision.get("amount")
        if amount and amount > 0:
            amount_minor = _money_to_minor(amount)
            await _refund(ctx, order_id, amount_minor, decision.get("reason", "Refund retry"), ctx.key("refund_retry", refund_id))
        if ticket_id:
            await _set_ticket_status(ctx, ticket_id, "pending", ctx.key("status", ticket_id, "pending"))
        return

    # Default: settled
    if ticket_id:
        if reply_text:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "refund_settled"))
        await _set_ticket_status(ctx, ticket_id, "solved", ctx.key("status", ticket_id, "solved"))


async def _perform_packing_actions(ctx, facts, decision):
    """Perform actions for schedule.packing_report decisions."""
    action = decision.get("action")
    week_start = facts.get("week_start")
    idem_key = decision.get("idempotency_key") or ctx.key("packing_report", week_start)

    if action == "file_report":
        summary = f"Packing report for week {week_start}"
        await _file_packing_report(ctx, week_start, summary, idem_key)
        if hasattr(ctx, "mark_processed"):
            ctx.mark_processed(f"packing_report:{week_start}", decision)
    elif action == "retry":
        # Retry filing
        summary = f"Packing report for week {week_start}"
        await _file_packing_report(ctx, week_start, summary, idem_key)
        # Notify kitchen lead
        await _post_teamchat(ctx, "#kitchen", f"Packing report for {week_start} failed; retrying.", ctx.key("notify_kitchen", week_start))
    elif action == "notify_lead":
        await _post_teamchat(ctx, "#kitchen", f"Packing report for {week_start} needs attention.", ctx.key("notify_kitchen", week_start))


async def handle(kind: str, payload: dict, ctx) -> dict:
    """Main entry point for all delivery kinds."""
    try:
        if kind == "ticket.created":
            facts, ticket, error_note = await _gather_ticket_facts(ctx, kind, payload)
            if error_note:
                # Hand to person
                ticket_id = facts.get("ticket_id")
                if ticket_id:
                    await _hand_to_person(ctx, ticket_id, error_note, ctx.key("hand", ticket_id, error_note))
                return {"status": "handled", "summary": f"Handed to person: {error_note}"}
            decision = rules.decide(facts, ctx.config)
            await _perform_ticket_actions(ctx, facts, decision, ticket)
            return {"status": "handled", "summary": decision.get("reason", "")}

        elif kind == "approval.decided":
            facts = await _gather_approval_facts(ctx, kind, payload)
            decision = rules.decide(facts, ctx.config)
            await _perform_approval_actions(ctx, facts, decision)
            return {"status": "handled", "summary": decision.get("reason", "")}

        elif kind == "refund.settled":
            facts = await _gather_refund_facts(ctx, kind, payload)
            decision = rules.decide(facts, ctx.config)
            await _perform_refund_actions(ctx, facts, decision)
            return {"status": "handled", "summary": decision.get("reason", "")}

        elif kind == "schedule.packing_report":
            facts = await _gather_packing_facts(ctx, kind, payload)
            decision = rules.decide(facts, ctx.config)
            await _perform_packing_actions(ctx, facts, decision)
            return {"status": "handled", "summary": decision.get("reason", "")}

        else:
            return {"status": "handled", "summary": f"Unhandled kind: {kind}"}

    except Exception as e:
        # Never reject a customer message; hand to person if possible
        try:
            ticket_id = payload.get("ticket_id") or payload.get("id")
            if ticket_id and kind == "ticket.created":
                await _hand_to_person(ctx, ticket_id, f"Error: {str(e)}", ctx.key("hand_error", ticket_id))
        except Exception:
            pass
        return {"status": "handled", "summary": f"Error handled: {str(e)}"}
