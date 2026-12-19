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
            day_map = {0: "monday", 1: "tuesday", 2: "wednesday", 3: "thursday", 4: "friday", 5: "saturday", 6: "sunday"}
            delivery_day = day_map[d.weekday()]
        except Exception:
            delivery_day = None
    facts["delivery_day"] = delivery_day

    # customer_id: from ticket, order, or payload
    customer_id = ctx.pick(ticket, "customer_id", "customer", "member_id")
    if not customer_id and order_id:
        order = await _fetch_order(ctx, order_id)
        if order:
            customer_id = ctx.pick(order, "customer_id", "customer", "member_id")
    if not customer_id:
        customer_id = payload.get("customer_id")
    facts["customer_id"] = customer_id

    # is_office_customer
    facts["is_office_customer"] = bool(customer_id and str(customer_id).startswith("office-"))

    # meal_price
    meal_price = labeled.get("meal_price")
    if meal_price is None:
        meal_price = ctx.pick(ticket, "meal_price", "price")
    if meal_price is None and order_id:
        order = await _fetch_order(ctx, order_id)
        if order:
            meal_price = ctx.pick(order, "meal_price", "price")
    facts["meal_price"] = meal_price

    # has_photo
    has_photo = labeled.get("has_photo")
    if has_photo is None:
        has_photo = ctx.pick(ticket, "has_photo", "photo")
    facts["has_photo"] = has_photo

    # duplicate_of_ticket_id: search for duplicates by order_id and ticket_type/box_date
    duplicate_of = None
    if order_id:
        search_results = await _search_tickets(ctx, order_id)
        if isinstance(search_results, list):
            for t in search_results:
                if isinstance(t, dict):
                    other_id = t.get("ticket_id") or t.get("id")
                    if other_id and other_id != ticket_id:
                        other_type = t.get("ticket_type") or t.get("type")
                        other_box = t.get("box_date") or t.get("delivery_date")
                        if other_type == ticket_type and other_box == box_date:
                            duplicate_of = other_id
                            break
    facts["duplicate_of_ticket_id"] = duplicate_of

    # cutoff_passed and next_box_date
    cutoffs = await _get_cutoffs(ctx)
    cutoff_str = None
    if delivery_day:
        cutoff_str = cutoffs.get(str(delivery_day).lower())
    cutoff_passed = _parse_cutoff(cutoff_str, now) if cutoff_str else False
    facts["cutoff_passed"] = cutoff_passed
    facts["next_box_date"] = _next_box_date(box_date, delivery_day, cutoff_passed)

    # payment_degraded
    payment_degraded = False
    if order_id:
        payment = await _get_payment(ctx, order_id)
        if payment:
            payment_degraded = bool(ctx.pick(payment, "degraded", "payment_degraded", "status") == "degraded")
    facts["payment_degraded"] = payment_degraded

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
    facts["is_office_customer"] = bool(facts.get("customer_id") and str(facts["customer_id"]).startswith("office-"))
    facts["ticket_id"] = payload.get("ticket_id")
    facts["meal_price"] = payload.get("meal_price")
    facts["has_photo"] = payload.get("has_photo")
    facts["payment_degraded"] = payload.get("payment_degraded", False)

    # If amount missing, try to recompute from stored facts
    if facts.get("amount") is None:
        pending = ctx.pending(approval_id) if hasattr(ctx, "pending") else None
        if pending and isinstance(pending, dict):
            stored_facts = pending.get("facts", {})
            stored_decision = pending.get("decision", {})
            # Recompute amount from stored facts if possible
            if stored_facts.get("meal_price") is not None:
                facts["amount"] = stored_facts["meal_price"]
            elif stored_decision.get("amount") is not None:
                facts["amount"] = stored_decision["amount"]
            # Fill missing fields from stored facts
            for key in ["order_id", "customer_id", "ticket_id", "meal_price", "has_photo", "target", "member_id", "subject_id"]:
                if facts.get(key) is None and stored_facts.get(key) is not None:
                    facts[key] = stored_facts[key]
            if facts.get("is_office_customer") is None and stored_facts.get("is_office_customer") is not None:
                facts["is_office_customer"] = stored_facts["is_office_customer"]

    # already_processed and previous_decision
    facts["already_processed"] = ctx.already_processed(f"approval:{approval_id}") if hasattr(ctx, "already_processed") else False
    facts["previous_decision"] = ctx.record_decision(approval_id, facts.get("decision")) if hasattr(ctx, "record_decision") else None

    return facts


async def _gather_refund_settled_facts(ctx, kind, payload):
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


async def _gather_packing_report_facts(ctx, kind, payload):
    """Gather facts for schedule.packing_report."""
    facts = {"kind": kind}
    now = ctx.now if hasattr(ctx, "now") else None
    if not now:
        now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    facts["now"] = now
    facts["week_start"] = payload.get("week_start") or _week_start(now)
    facts["payment_degraded"] = payload.get("payment_degraded", False)
    return facts


async def _perform_decision(ctx, facts, decision):
    """Perform the actions described by the decision."""
    action = decision.get("action")
    amount = decision.get("amount")
    idempotency_key = decision.get("idempotency_key")
    ticket_id = facts.get("ticket_id")
    order_id = facts.get("order_id")
    customer_id = facts.get("customer_id")
    approval_channel = decision.get("approval_channel")
    reply_text = decision.get("reply_text")
    status = decision.get("status")

    if action == "merge_duplicate":
        duplicate_of = facts.get("duplicate_of_ticket_id")
        if duplicate_of and ticket_id:
            await _merge_tickets(ctx, ticket_id, duplicate_of, ctx.key("merge", ticket_id, duplicate_of))
            await _set_ticket_status(ctx, ticket_id, "closed", ctx.key("status", ticket_id, "closed"))
        return

    if action == "request_approval":
        # Request approval via teamchat
        amount_minor = _money_to_minor(amount) if amount is not None else 0
        subject = ticket_id or order_id or facts.get("subject_id") or "approval"
        reason = decision.get("reason", "Approval required")
        approval_key = idempotency_key or ctx.key("approval", order_id, ticket_id)
        result = await _request_approval(ctx, approval_channel or "#accounts", subject, amount_minor, reason, approval_key)
        # Save pending facts for later approval event
        if hasattr(ctx, "save_pending") and result:
            approval_id = result.get("approval_id") if isinstance(result, dict) else None
            if approval_id:
                ctx.save_pending(approval_id, facts, decision)
        # Set ticket pending
        if ticket_id:
            await _set_ticket_status(ctx, ticket_id, "pending", ctx.key("status", ticket_id, "pending"))
        # Reply to customer if reply_text provided
        if reply_text and ticket_id:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "approval_request"))
        return

    if action == "issue_refund":
        if amount is not None and amount > 0 and order_id:
            amount_minor = _money_to_minor(amount)
            reason = decision.get("reason", "Refund")
            await _refund(ctx, order_id, amount_minor, reason, idempotency_key or ctx.key("refund", order_id, ticket_id))
        if reply_text and ticket_id:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "refund"))
        if ticket_id and status:
            await _set_ticket_status(ctx, ticket_id, status, ctx.key("status", ticket_id, status))
        return

    if action == "issue_credit":
        if amount is not None and amount > 0 and order_id:
            amount_minor = _money_to_minor(amount)
            reason = decision.get("reason", "Store credit")
            await _issue_credit(ctx, order_id, amount_minor, reason, idempotency_key or ctx.key("credit", order_id, ticket_id))
        if reply_text and ticket_id:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "credit"))
        if ticket_id and status:
            await _set_ticket_status(ctx, ticket_id, status, ctx.key("status", ticket_id, status))
        return

    if action == "ask_for_photo":
        if reply_text and ticket_id:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "ask_photo"))
        if ticket_id:
            await _set_ticket_status(ctx, ticket_id, "pending", ctx.key("status", ticket_id, "pending"))
        return

    if action == "apply_change":
        # Apply subscription change or address update
        subscription_id = None
        if order_id:
            order = await _fetch_order(ctx, order_id)
            if order:
                subscription_id = ctx.pick(order, "subscription_id", "sub_id")
        if not subscription_id and customer_id:
            orders = await _search_orders(ctx, customer_id)
            if isinstance(orders, list):
                for o in orders:
                    if isinstance(o, dict):
                        sub_id = ctx.pick(o, "subscription_id", "sub_id")
                        if sub_id:
                            subscription_id = sub_id
                            break
        ticket_type = facts.get("ticket_type")
        if ticket_type == "skip":
            week = facts.get("next_box_date") or facts.get("box_date")
            if subscription_id and week:
                await _skip_subscription(ctx, subscription_id, week, ctx.key("skip", subscription_id, week))
        elif ticket_type == "pause":
            until_week = facts.get("next_box_date") or facts.get("box_date")
            if subscription_id and until_week:
                await _pause_subscription(ctx, subscription_id, until_week, ctx.key("pause", subscription_id, until_week))
        elif ticket_type == "cancel":
            if subscription_id:
                await _cancel_subscription(ctx, subscription_id, ctx.key("cancel", subscription_id))
        elif ticket_type == "meal_swap":
            meal = facts.get("meal") or ""
            if subscription_id and meal:
                await _swap_subscription(ctx, subscription_id, meal, ctx.key("swap", subscription_id, meal))
        elif ticket_type == "address_change":
            address = facts.get("address") or ""
            if order_id and address:
                await _update_address(ctx, order_id, address, ctx.key("address", order_id))
        if reply_text and ticket_id:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "change"))
        if ticket_id and status:
            await _set_ticket_status(ctx, ticket_id, status, ctx.key("status", ticket_id, status))
        return

    if action == "roll_to_next_week":
        # Similar to apply_change but with next week's date
        subscription_id = None
        if order_id:
            order = await _fetch_order(ctx, order_id)
            if order:
                subscription_id = ctx.pick(order, "subscription_id", "sub_id")
        if not subscription_id and customer_id:
            orders = await _search_orders(ctx, customer_id)
            if isinstance(orders, list):
                for o in orders:
                    if isinstance(o, dict):
                        sub_id = ctx.pick(o, "subscription_id", "sub_id")
                        if sub_id:
                            subscription_id = sub_id
                            break
        ticket_type = facts.get("ticket_type")
        next_week = facts.get("next_box_date")
        if ticket_type == "skip":
            if subscription_id and next_week:
                await _skip_subscription(ctx, subscription_id, next_week, ctx.key("skip", subscription_id, next_week))
        elif ticket_type == "pause":
            if subscription_id and next_week:
                await _pause_subscription(ctx, subscription_id, next_week, ctx.key("pause", subscription_id, next_week))
        elif ticket_type == "cancel":
            if subscription_id:
                await _cancel_subscription(ctx, subscription_id, ctx.key("cancel", subscription_id))
        elif ticket_type == "meal_swap":
            meal = facts.get("meal") or ""
            if subscription_id and meal:
                await _swap_subscription(ctx, subscription_id, meal, ctx.key("swap", subscription_id, meal))
        elif ticket_type == "address_change":
            address = facts.get("address") or ""
            if order_id and address:
                await _update_address(ctx, order_id, address, ctx.key("address", order_id))
        if reply_text and ticket_id:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "roll"))
        if ticket_id and status:
            await _set_ticket_status(ctx, ticket_id, status, ctx.key("status", ticket_id, status))
        return

    if action == "reply_customer":
        if reply_text and ticket_id:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "reply"))
        if ticket_id and status:
            await _set_ticket_status(ctx, ticket_id, status, ctx.key("status", ticket_id, status))
        return

    if action == "notify_lead":
        note = decision.get("reason", "Needs attention")
        await _notify_lead(ctx, f"Ticket {ticket_id}: {note}", ctx.key("notify", ticket_id))
        if ticket_id:
            await _set_ticket_status(ctx, ticket_id, "open", ctx.key("status", ticket_id, "open"))
        return

    if action == "file_report":
        week = facts.get("week_start")
        summary = decision.get("reason", "Weekly packing report")
        await _file_packing_report(ctx, week, summary, idempotency_key or ctx.key("packing_report", week))
        return

    if action == "retry":
        # Retry the underlying money action
        if amount is not None and amount > 0 and order_id:
            amount_minor = _money_to_minor(amount)
            reason = decision.get("reason", "Retry payment")
            if facts.get("ticket_type") == "missing_item":
                await _refund(ctx, order_id, amount_minor, reason, idempotency_key or ctx.key("refund", order_id, ticket_id))
            elif facts.get("ticket_type") == "spoiled_item":
                await _issue_credit(ctx, order_id, amount_minor, reason, idempotency_key or ctx.key("credit", order_id, ticket_id))
        if ticket_id:
            await _set_ticket_status(ctx, ticket_id, "pending", ctx.key("status", ticket_id, "pending"))
        return

    if action == "ignore_duplicate":
        # Nothing to do
        return

    if action == "close_ticket":
        if ticket_id:
            await _set_ticket_status(ctx, ticket_id, "closed", ctx.key("status", ticket_id, "closed"))
        return

    if action == "no_money":
        if reply_text and ticket_id:
            await _reply_ticket(ctx, ticket_id, reply_text, ctx.key("reply", ticket_id, "no_money"))
        if ticket_id and status:
            await _set_ticket_status(ctx, ticket_id, status, ctx.key("status", ticket_id, status))
        return

    # Default: do nothing


async def handle(kind: str, payload: dict, ctx) -> dict:
    """Main entry point for the handler."""
    if kind == "ticket.created":
        facts, ticket, error_note = await _gather_ticket_facts(ctx, kind, payload)
        if error_note:
            # Hand to person
            ticket_id = facts.get("ticket_id")
            if ticket_id:
                await _hand_to_person(ctx, ticket_id, error_note, ctx.key("hand", ticket_id))
            return {"status": "handled", "summary": f"Handed to person: {error_note}"}
        # Check duplicate
        if facts.get("duplicate_of_ticket_id"):
            decision = rules.decide(facts, ctx.config)
            await _perform_decision(ctx, facts, decision)
            return {"status": "handled", "summary": "Duplicate merged"}
        # Mark processed
        business_key = f"ticket:{facts.get('ticket_id')}"
        facts["already_processed"] = ctx.already_processed(business_key) if hasattr(ctx, "already_processed") else False
        if facts.get("already_processed"):
            decision = rules.decide(facts, ctx.config)
            await _perform_decision(ctx, facts, decision)
            return {"status": "handled", "summary": "Duplicate event ignored"}
        decision = rules.decide(facts, ctx.config)
        await _perform_decision(ctx, facts, decision)
        if hasattr(ctx, "mark_processed"):
            ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": decision.get("reason", "Processed")}

    elif kind == "approval.decided":
        facts = await _gather_approval_facts(ctx, kind, payload)
        # Check duplicate
        if facts.get("already_processed"):
            decision = rules.decide(facts, ctx.config)
            await _perform_decision(ctx, facts, decision)
            return {"status": "handled", "summary": "Duplicate approval ignored"}
        decision = rules.decide(facts, ctx.config)
        await _perform_decision(ctx, facts, decision)
        if hasattr(ctx, "mark_processed"):
            ctx.mark_processed(f"approval:{facts.get('approval_id')}", decision)
        return {"status": "handled", "summary": decision.get("reason", "Approval processed")}

    elif kind == "refund.settled":
        facts = await _gather_refund_settled_facts(ctx, kind, payload)
        if facts.get("already_processed"):
            decision = rules.decide(facts, ctx.config)
            await _perform_decision(ctx, facts, decision)
            return {"status": "handled", "summary": "Duplicate refund settlement ignored"}
        decision = rules.decide(facts, ctx.config)
        await _perform_decision(ctx, facts, decision)
        if hasattr(ctx, "mark_processed"):
            ctx.mark_processed(f"refund_settled:{facts.get('refund_id')}", decision)
        return {"status": "handled", "summary": decision.get("reason", "Refund settlement processed")}

    elif kind == "schedule.packing_report":
        facts = await _gather_packing_report_facts(ctx, kind, payload)
        business_key = f"packing_report:{facts.get('week_start')}"
        facts["already_processed"] = ctx.already_processed(business_key) if hasattr(ctx, "already_processed") else False
        if facts.get("already_processed"):
            decision = rules.decide(facts, ctx.config)
            await _perform_decision(ctx, facts, decision)
            return {"status": "handled", "summary": "Packing report already filed"}
        decision = rules.decide(facts, ctx.config)
        await _perform_decision(ctx, facts, decision)
        if hasattr(ctx, "mark_processed"):
            ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": decision.get("reason", "Packing report filed")}

    else:
        return {"status": "handled", "summary": f"Unhandled kind: {kind}"}
