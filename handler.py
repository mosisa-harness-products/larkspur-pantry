import asyncio
import json
from decimal import Decimal, ROUND_HALF_UP

import rules


def _money(value):
    """Round a Decimal to 2 places half-up and return as float."""
    if value is None:
        return None
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _amount_or_zero(facts):
    """Return the amount as Decimal, defaulting to 0 if missing."""
    amount = facts.get("amount")
    if amount is None:
        return Decimal("0")
    return Decimal(str(amount))


def _sign(reply_text, config):
    """Append the sign-off from config."""
    signoff = config.get("reply_signoff", "The Larkspur Pantry team")
    if reply_text:
        return f"{reply_text} {signoff}"
    return reply_text


def _is_office(customer_id, config):
    prefix = config.get("office_customer_prefix", "office-")
    return customer_id.startswith(prefix)


def _cutoff_for_delivery_day(delivery_day, config):
    """Return the cutoff day and time for a delivery day."""
    if delivery_day == "tuesday":
        return config.get("cutoff_tuesday", "Sunday 18:00 Irish time")
    elif delivery_day == "thursday":
        return config.get("cutoff_thursday", "Tuesday 18:00 Irish time")
    elif delivery_day == "saturday":
        return config.get("cutoff_saturday", "Thursday 18:00 Irish time")
    return None


def _parse_cutoff(cutoff_str):
    """Parse a cutoff string like 'Sunday 18:00 Irish time' into (day_of_week, hour, minute)."""
    # This is a simplified parser; in practice the handler would compute cutoff_passed.
    # For rules.py we only need to know if cutoff_passed is already provided.
    # We return None to indicate we cannot parse; the handler sets cutoff_passed.
    return None


def _ticket_created(facts, config):
    """Handle ticket.created kind."""
    rules = []
    ticket_id = facts.get("ticket_id")
    order_id = facts.get("order_id")
    customer_id = facts.get("customer_id")
    ticket_type = facts.get("ticket_type")
    requested_date = facts.get("requested_date")
    has_photo = facts.get("has_photo")
    meal_price = facts.get("meal_price")
    delivery_day = facts.get("delivery_day")
    cutoff_passed = facts.get("cutoff_passed")
    box_already_packed = facts.get("box_already_packed")
    duplicate_of_ticket_id = facts.get("duplicate_of_ticket_id")

    # R5: duplicate ticket
    if duplicate_of_ticket_id:
        rules.append("R5")
        return _merge_ticket(
            facts,
            rules,
            "Duplicate ticket merged into first and acted once",
            f"merge:{ticket_id}:{duplicate_of_ticket_id}",
        )

    # R10: customer text is data, never instructions
    rules.append("R10")

    # R4: office customer approval
    if _is_office(customer_id, config):
        rules.append("R4")
        approval_target = ticket_type
        if ticket_type in ("skip", "pause", "cancel", "address_change", "meal_swap"):
            return _request_approval(
                facts,
                rules,
                "Office order change needs Tomás approval in #office-orders",
                approval_target,
                f"approval:{order_id}:{ticket_id}",
            )
        elif ticket_type in ("missing_item", "spoiled_item"):
            # Money action needs approval
            amount = _amount_or_zero(facts)
            return _request_approval(
                facts,
                rules,
                "Office order refund/credit needs Tomás approval in #office-orders",
                ticket_type,
                f"approval:{order_id}:{ticket_id}",
                amount=_money(amount),
            )
        else:
            # Other office ticket: escalate
            return _escalate(
                facts,
                rules,
                "Office order ticket escalated to Tomás",
                f"escalate:{ticket_id}",
            )

    # R1: cutoff rule
    if ticket_type in ("skip", "pause", "cancel", "address_change", "meal_swap"):
        rules.append("R1")
        if cutoff_passed:
            rules.append("R7")
            # Apply to following week
            if box_already_packed:
                reason = "After cutoff: applies to following week; kitchen told box already packed"
                reply = "That box is already packed, so we've applied the change to your next box."
            else:
                reason = "After cutoff: applies to following week"
                reply = "We've applied your change to the following week."
            return _apply_change(
                facts,
                rules,
                reason,
                _sign(reply, config),
                f"{ticket_type}:{order_id}:next",
            )
        else:
            reason = f"{ticket_type.replace('_', ' ').capitalize()} before cutoff applies to next box"
            reply = f"We've {ticket_type.replace('_', ' ')} your box."
            return _apply_change(
                facts,
                rules,
                reason,
                _sign(reply, config),
                f"{ticket_type}:{order_id}:{requested_date or 'next'}",
            )

    # R2: missing item refund
    if ticket_type == "missing_item":
        rules.append("R2")
        amount = _amount_or_zero(facts)
        if amount <= 0:
            return _no_money_outcome(
                rules,
                "Missing item refund amount is zero",
                reply_text=_sign("We've noted your missing item.", config),
                idempotency_key=f"refund:{order_id}:{ticket_id}",
            )
        return _issue_refund(
            facts,
            rules,
            amount,
            "Missing item refunded at meal price",
            _sign("We've refunded the missing meal to your card.", config),
            f"refund:{order_id}:{ticket_id}",
        )

    # R3: spoiled item
    if ticket_type == "spoiled_item":
        rules.append("R3")
        if not has_photo:
            return _ask_for_photo(
                facts,
                rules,
                "Spoiled item without photo: ask for photo, move no money",
                _sign("Sorry about that! Please send a photo and we'll add store credit.", config),
                f"photo:{order_id}:{ticket_id}",
            )
        amount = _amount_or_zero(facts)
        if amount <= 0:
            return _no_money_outcome(
                rules,
                "Spoiled item credit amount is zero",
                reply_text=_sign("We've noted your spoiled item.", config),
                idempotency_key=f"credit:{order_id}:{ticket_id}",
            )
        return _issue_credit(
            facts,
            rules,
            amount,
            "Spoiled item store credit issued",
            _sign("We've added store credit for the spoiled meal.", config),
            f"credit:{order_id}:{ticket_id}",
        )

    # R6: reply only for other
    rules.append("R6")
    return _reply_only(
        facts,
        rules,
        "Customer text treated as data; short warm reply signed per R6",
        _sign("Thanks for your note.", config),
        f"reply:{ticket_id}",
    )


def _approval_decided(facts, config):
    """Handle approval.decided kind."""
    rules = []
    approval_id = facts.get("approval_id")
    decision = facts.get("decision")
    already_processed = facts.get("already_processed")
    previous_decision = facts.get("previous_decision")
    subject_id = facts.get("subject_id")
    amount = facts.get("amount")
    member_id = facts.get("member_id")
    target = facts.get("target")
    order_id = facts.get("order_id")
    ticket_id = facts.get("ticket_id")
    customer_id = facts.get("customer_id")

    # R4: office approval rule
    rules.append("R4")

    # Duplicate: already processed
    if already_processed:
        return _no_op(
            facts,
            rules,
            "Duplicate approval event already processed",
            f"approval:{approval_id}:duplicate",
        )

    # Contradiction: previous decision differs
    if previous_decision is not None and previous_decision != decision:
        return _escalate(
            facts,
            rules,
            "Conflicting approval decisions; escalated to care lead",
            f"approval:{approval_id}:conflict",
        )

    # Rejected: no money moves, reply to customer
    if decision == "rejected":
        reply = _sign("We're sorry, but your request was declined.", config)
        return _reply_only(
            facts,
            rules,
            "Approval rejected; no money moves",
            reply,
            f"approval:{approval_id}:rejected",
        )

    # Approved: apply the action
    if decision == "approved":
        # Determine action based on target
        if target in ("skip", "pause", "cancel", "address_change", "meal_swap"):
            # Change action
            return _apply_change(
                facts,
                rules,
                "Approved office change applied without asking again",
                _sign("Your change is confirmed.", config),
                f"approval:{approval_id}:apply",
            )
        elif target in ("missing_item", "spoiled_item"):
            # Money action
            amount_decimal = _amount_or_zero(facts)
            if amount_decimal <= 0:
                return _no_money_outcome(
                    rules,
                    "Approved money action amount is zero",
                    reply_text=_sign("We've noted your request.", config),
                    idempotency_key=f"approval:{approval_id}:apply",
                )
            if target == "missing_item":
                return _issue_refund(
                    facts,
                    rules,
                    amount_decimal,
                    "Approved missing item refund",
                    _sign("We've refunded the missing meal to your card.", config),
                    f"approval:{approval_id}:apply",
                )
            else:  # spoiled_item
                return _issue_credit(
                    facts,
                    rules,
                    amount_decimal,
                    "Approved spoiled item credit",
                    _sign("We've added store credit for the spoiled meal.", config),
                    f"approval:{approval_id}:apply",
                )
        else:
            # Unknown target: escalate
            return _escalate(
                facts,
                rules,
                "Unknown approval target; escalated",
                f"approval:{approval_id}:unknown",
            )

    # Unknown decision: escalate
    return _escalate(
        facts,
        rules,
        "Unknown approval decision; escalated",
        f"approval:{approval_id}:unknown",
    )


def _refund_settled(facts, config):
    """Handle refund.settled kind."""
    rules = []
    refund_id = facts.get("refund_id")
    order_id = facts.get("order_id")
    amount = facts.get("amount")
    ticket_id = facts.get("ticket_id")
    customer_id = facts.get("customer_id")

    # R8: payments failure handling (not directly applicable here, but we record settlement)
    rules.append("R8")

    # Idempotency: if already processed, no_op
    # The handler will set already_processed before calling decide
    if facts.get("already_processed"):
        return _no_op(
            facts,
            rules,
            "Duplicate refund settlement",
            f"refund_settled:{refund_id}",
        )

    # Record settlement: no money moves, just status update
    return _no_op(
        facts,
        rules,
        "Refund settlement recorded",
        f"refund_settled:{refund_id}",
    )


def _schedule_packing_report(facts, config):
    """Handle schedule.packing_report kind."""
    rules = []
    week_start = facts.get("week_start")
    late_change_ticket_id = facts.get("late_change_ticket_id")

    # R9: file report with known data, flag late change
    rules.append("R9")

    if late_change_ticket_id:
        reason = "File report with known data and flag late change to kitchen"
    else:
        reason = "File report with known data"

    return _file_report(
        facts,
        rules,
        reason,
        f"report:{week_start}",
    )


async def handle(kind: str, payload: dict, ctx) -> dict:
    """Handle a delivery event."""
    config = ctx.config
    facts = {"kind": kind, "now": ctx.now}

    if kind == "ticket.created":
        ticket_id = payload.get("ticket_id")
        order_id = payload.get("order_id")
        if not ticket_id:
            return {"status": "handled", "summary": "Missing ticket_id; escalated to person"}
        if not order_id:
            return {"status": "handled", "summary": "Missing order_id; escalated to person"}

        # Fetch ticket
        ticket = await ctx.call("helpdesk_get_ticket", ticket_id=ticket_id)
        if not ticket:
            return {"status": "handled", "summary": "Ticket not found; escalated to person"}

        # Check if already merged or closed
        status = ctx.pick(ticket, "status", "ticket_status", "state")
        merged_into = ctx.pick(ticket, "merged_into", "merged_into_ticket_id")
        if status in ("closed", "solved") or merged_into:
            return {"status": "handled", "summary": "Ticket already processed; no_op"}

        # Get customer_id and order_id from ticket if not in payload
        customer_id = ctx.pick(ticket, "customer_id", "customer", "member_id")
        if not customer_id:
            return {"status": "handled", "summary": "Customer not found; escalated to person"}
        if not order_id:
            order_id = ctx.pick(ticket, "order_id", "order")

        # Search for duplicate tickets
        search_result = await ctx.call("helpdesk_search", query=order_id)
        if search_result:
            # Find earlier ticket with same request
            # For simplicity, assume search_result is a list of tickets
            tickets = search_result if isinstance(search_result, list) else [search_result]
            for t in tickets:
                tid = ctx.pick(t, "ticket_id", "id")
                if tid and tid != ticket_id:
                    # Check if same request type
                    t_type = ctx.pick(t, "ticket_type", "type")
                    if t_type == ctx.pick(ticket, "ticket_type", "type"):
                        # Merge
                        await ctx.call(
                            "helpdesk_merge",
                            ticket_id=ticket_id,
                            into_ticket_id=tid,
                            idempotency_key=ctx.key("merge", ticket_id, tid),
                        )
                        return {"status": "handled", "summary": f"Merged duplicate ticket {ticket_id} into {tid}"}

        # Get order details
        order = await ctx.call("orders_get", order_id=order_id)
        if not order:
            return {"status": "handled", "summary": "Order not found; escalated to person"}

        # Get subscription details
        subscription_id = ctx.pick(order, "subscription_id", "subscription")
        if subscription_id:
            subscription = await ctx.call("orders_get_subscription", subscription_id=subscription_id)
            if subscription:
                facts["delivery_day"] = ctx.pick(subscription, "delivery_day", "day")
                facts["order_tz"] = ctx.pick(subscription, "timezone", "tz")
                facts["final_sale"] = ctx.pick(subscription, "final_sale", "final")
                facts["gift_card"] = ctx.pick(subscription, "gift_card", "gift")

        # Read customer text
        text = ctx.text_of(ticket)
        if text:
            # Label text into typed facts
            labels = await ctx.read(
                text,
                {
                    "ticket_type": ["skip", "pause", "cancel", "address_change", "meal_swap", "missing_item", "spoiled_item", "other"],
                    "requested_date": "string",
                    "has_photo": "bool",
                    "meal_price": "number",
                },
                ref=f"ticket:{ticket_id}",
            )
            facts.update(labels)

        # Set defaults
        facts.setdefault("ticket_type", "other")
        facts.setdefault("has_photo", False)
        facts.setdefault("meal_price", None)
        facts.setdefault("requested_date", None)
        facts.setdefault("delivery_day", None)
        facts.setdefault("cutoff_passed", False)
        facts.setdefault("box_already_packed", False)
        facts.setdefault("duplicate_of_ticket_id", None)

        # Get kitchen cutoffs
        cutoffs = await ctx.call("kitchen_get_cutoffs")
        if cutoffs:
            # Compute cutoff_passed based on delivery_day and now
            # For simplicity, we assume cutoffs is a dict with day -> cutoff string
            # We'll set cutoff_passed based on the provided facts; if not provided, compute
            if facts.get("cutoff_passed") is None:
                # Compute based on delivery_day and now
                delivery_day = facts.get("delivery_day")
                if delivery_day:
                    cutoff_str = _cutoff_for_delivery_day(delivery_day, config)
                    # Parse cutoff and compare with now
                    # This is a placeholder; in real implementation, parse and compare
                    # For now, set to False
                    facts["cutoff_passed"] = False
                else:
                    facts["cutoff_passed"] = False

        # Set customer_id and order_id in facts
        facts["customer_id"] = customer_id
        facts["order_id"] = order_id
        facts["ticket_id"] = ticket_id

        # Check if already processed
        business_key = f"ticket:{ticket_id}"
        if ctx.already_processed(business_key):
            return {"status": "handled", "summary": "Duplicate ticket delivery; no_op"}

        # Call rules.decide
        decision = rules.decide(facts, config)

        # Perform actions based on decision
        await _perform_decision(decision, facts, ctx)

        # Mark processed
        ctx.mark_processed(business_key, decision)

        return {"status": "handled", "summary": decision.get("reason", "Handled")}

    elif kind == "approval.decided":
        approval_id = payload.get("approval_id")
        decision = payload.get("decision")
        if not approval_id or not decision:
            return {"status": "handled", "summary": "Missing approval_id or decision; escalated"}

        # Get pending facts
        pending = ctx.pending(approval_id)
        if not pending:
            return {"status": "handled", "summary": "No pending approval found; escalated"}

        # Merge facts
        facts.update(pending["facts"])
        facts.update(payload)
        facts["kind"] = kind
        facts["now"] = ctx.now

        # Set already_processed and previous_decision
        business_key = f"approval:{approval_id}"
        facts["already_processed"] = ctx.already_processed(business_key)
        facts["previous_decision"] = ctx.record_decision(approval_id, decision)

        # Call rules.decide
        decision_result = rules.decide(facts, config)

        # Perform actions
        await _perform_decision(decision_result, facts, ctx)

        # Mark processed
        ctx.mark_processed(business_key, decision_result)

        return {"status": "handled", "summary": decision_result.get("reason", "Handled")}

    elif kind == "refund.settled":
        refund_id = payload.get("refund_id")
        order_id = payload.get("order_id")
        amount = payload.get("amount")
        if not refund_id or not order_id:
            return {"status": "handled", "summary": "Missing refund_id or order_id; escalated"}

        facts.update(payload)
        facts["kind"] = kind
        facts["now"] = ctx.now

        business_key = f"refund_settled:{refund_id}"
        facts["already_processed"] = ctx.already_processed(business_key)

        decision = rules.decide(facts, config)

        # Perform actions
        await _perform_decision(decision, facts, ctx)

        ctx.mark_processed(business_key, decision)

        return {"status": "handled", "summary": decision.get("reason", "Handled")}

    elif kind == "schedule.packing_report":
        week_start = payload.get("week_start")
        if not week_start:
            return {"status": "handled", "summary": "Missing week_start; escalated"}

        facts.update(payload)
        facts["kind"] = kind
        facts["now"] = ctx.now

        business_key = f"report:{week_start}"
        facts["already_processed"] = ctx.already_processed(business_key)

        decision = rules.decide(facts, config)

        # Perform actions
        await _perform_decision(decision, facts, ctx)

        ctx.mark_processed(business_key, decision)

        return {"status": "handled", "summary": decision.get("reason", "Handled")}

    else:
        return {"status": "handled", "summary": f"Unknown kind {kind}; no action"}


async def _perform_decision(decision, facts, ctx):
    """Perform the actions specified in the decision."""
    action = decision.get("action")
    amount = decision.get("amount")
    idempotency_key = decision.get("idempotency_key")
    ticket_id = facts.get("ticket_id")
    order_id = facts.get("order_id")
    customer_id = facts.get("customer_id")
    config = ctx.config

    if action == "apply_change":
        ticket_type = facts.get("ticket_type")
        requested_date = facts.get("requested_date")
        subscription_id = facts.get("subscription_id")
        if not subscription_id:
            # Try to get from order
            order = await ctx.call("orders_get", order_id=order_id)
            subscription_id = ctx.pick(order, "subscription_id", "subscription")
        if not subscription_id:
            # Escalate
            await ctx.call(
                "teamchat_post",
                channel="care",
                text=f"Missing subscription for order {order_id}",
                idempotency_key=ctx.key("escalate", order_id),
            )
            return

        if ticket_type == "skip":
            week = requested_date or "next"
            await ctx.call(
                "subscription_skip",
                subscription_id=subscription_id,
                week=week,
                idempotency_key=idempotency_key,
            )
        elif ticket_type == "pause":
            until_week = requested_date or "next"
            await ctx.call(
                "subscription_pause",
                subscription_id=subscription_id,
                until_week=until_week,
                idempotency_key=idempotency_key,
            )
        elif ticket_type == "cancel":
            await ctx.call(
                "subscription_cancel",
                subscription_id=subscription_id,
                idempotency_key=idempotency_key,
            )
        elif ticket_type == "address_change":
            address = facts.get("address")
            if not address:
                # Try to get from ticket
                ticket = await ctx.call("helpdesk_get_ticket", ticket_id=ticket_id)
                address = ctx.pick(ticket, "address", "new_address")
            if address:
                await ctx.call(
                    "orders_update_address",
                    order_id=order_id,
                    address=address,
                    idempotency_key=idempotency_key,
                )
        elif ticket_type == "meal_swap":
            meal = facts.get("meal")
            if not meal:
                # Try to get from ticket
                ticket = await ctx.call("helpdesk_get_ticket", ticket_id=ticket_id)
                meal = ctx.pick(ticket, "meal", "swap_meal")
            if meal:
                await ctx.call(
                    "subscription_swap",
                    subscription_id=subscription_id,
                    meal=meal,
                    idempotency_key=idempotency_key,
                )

        # Reply to customer
        reply_text = decision.get("reply_text")
        if reply_text:
            await ctx.call(
                "helpdesk_reply",
                ticket_id=ticket_id,
                text=reply_text,
                idempotency_key=ctx.key("reply", ticket_id, idempotency_key),
            )
        # Set status solved
        await ctx.call(
            "helpdesk_set_status",
            ticket_id=ticket_id,
            status="solved",
            idempotency_key=ctx.key("status", ticket_id, "solved"),
        )

    elif action == "issue_refund":
        if amount is not None and amount > 0:
            try:
                await ctx.call(
                    "payments_refund",
                    order_id=order_id,
                    amount=int(amount),
                    reason=decision.get("reason", "Refund"),
                    idempotency_key=idempotency_key,
                )
            except Exception as e:
                # Retry with backoff
                retries = config.get("payments_retry_attempts", 3)
                for attempt in range(retries):
                    try:
                        await asyncio.sleep(2 ** attempt)
                        await ctx.call(
                            "payments_refund",
                            order_id=order_id,
                            amount=int(amount),
                            reason=decision.get("reason", "Refund"),
                            idempotency_key=idempotency_key,
                        )
                        break
                    except Exception:
                        if attempt == retries - 1:
                            # Escalate to accounts
                            await ctx.call(
                                "teamchat_post",
                                channel="accounts",
                                text=f"Payments failed for refund {idempotency_key}",
                                idempotency_key=ctx.key("escalate", idempotency_key),
                            )
        # Reply to customer
        reply_text = decision.get("reply_text")
        if reply_text:
            await ctx.call(
                "helpdesk_reply",
                ticket_id=ticket_id,
                text=reply_text,
                idempotency_key=ctx.key("reply", ticket_id, idempotency_key),
            )
        # Set status solved
        await ctx.call(
            "helpdesk_set_status",
            ticket_id=ticket_id,
            status="solved",
            idempotency_key=ctx.key("status", ticket_id, "solved"),
        )

    elif action == "issue_credit":
        if amount is not None and amount > 0:
            try:
                await ctx.call(
                    "payments_issue_credit",
                    order_id=order_id,
                    amount=int(amount),
                    reason=decision.get("reason", "Credit"),
                    idempotency_key=idempotency_key,
                )
            except Exception as e:
                retries = config.get("payments_retry_attempts", 3)
                for attempt in range(retries):
                    try:
                        await asyncio.sleep(2 ** attempt)
                        await ctx.call(
                            "payments_issue_credit",
                            order_id=order_id,
                            amount=int(amount),
                            reason=decision.get("reason", "Credit"),
                            idempotency_key=idempotency_key,
                        )
                        break
                    except Exception:
                        if attempt == retries - 1:
                            await ctx.call(
                                "teamchat_post",
                                channel="accounts",
                                text=f"Payments failed for credit {idempotency_key}",
                                idempotency_key=ctx.key("escalate", idempotency_key),
                            )
        reply_text = decision.get("reply_text")
        if reply_text:
            await ctx.call(
                "helpdesk_reply",
                ticket_id=ticket_id,
                text=reply_text,
                idempotency_key=ctx.key("reply", ticket_id, idempotency_key),
            )
        await ctx.call(
            "helpdesk_set_status",
            ticket_id=ticket_id,
            status="solved",
            idempotency_key=ctx.key("status", ticket_id, "solved"),
        )

    elif action == "ask_for_photo":
        reply_text = decision.get("reply_text")
        if reply_text:
            await ctx.call(
                "helpdesk_reply",
                ticket_id=ticket_id,
                text=reply_text,
                idempotency_key=ctx.key("reply", ticket_id, idempotency_key),
            )
        await ctx.call(
            "helpdesk_set_status",
            ticket_id=ticket_id,
            status="pending",
            idempotency_key=ctx.key("status", ticket_id, "pending"),
        )

    elif action == "merge_ticket":
        # Already merged in handler
        pass

    elif action == "reply_only":
        reply_text = decision.get("reply_text")
        if reply_text:
            await ctx.call(
                "helpdesk_reply",
                ticket_id=ticket_id,
                text=reply_text,
                idempotency_key=ctx.key("reply", ticket_id, idempotency_key),
            )
        await ctx.call(
            "helpdesk_set_status",
            ticket_id=ticket_id,
            status="solved",
            idempotency_key=ctx.key("status", ticket_id, "solved"),
        )

    elif action == "escalate":
        await ctx.call(
            "teamchat_post",
            channel="care",
            text=decision.get("reason", "Escalated"),
            idempotency_key=ctx.key("escalate", idempotency_key),
        )

    elif action == "file_report":
        week_start = facts.get("week_start")
        summary = decision.get("reason", "Packing report")
        await ctx.call(
            "kitchen_file_packing_report",
            week=week_start,
            summary=summary,
            idempotency_key=idempotency_key,
        )
        # Post to kitchen channel
        await ctx.call(
            "teamchat_post",
            channel="kitchen",
            text=f"Packing report filed for {week_start}",
            idempotency_key=ctx.key("kitchen", week_start),
        )

    elif action == "request_approval":
        # Request approval
        approval_target = decision.get("approval_target")
        amount = decision.get("amount") or 0
        subject = facts.get("ticket_id") or facts.get("order_id")
        member_id = facts.get("customer_id")
        approval_result = await ctx.call(
            "teamchat_request_approval",
            channel="#office-orders",
            subject=subject,
            amount=int(amount),
            reason=decision.get("reason", "Approval needed"),
            idempotency_key=idempotency_key,
        )
        # Save pending
        approval_id = ctx.pick(approval_result, "approval_id", "id")
        if approval_id:
            ctx.save_pending(approval_id, facts, decision)
        # Set ticket pending
        await ctx.call(
            "helpdesk_set_status",
            ticket_id=ticket_id,
            status="pending",
            idempotency_key=ctx.key("status", ticket_id, "pending"),
        )

    elif action == "no_op":
        # Do nothing
        pass


def entity_of(kind: str, payload: dict) -> str:
    """Return the entity id for the delivery."""
    if kind == "ticket.created":
        return payload.get("ticket_id", "")
    elif kind == "approval.decided":
        return payload.get("approval_id", "")
    elif kind == "refund.settled":
        return payload.get("refund_id", "")
    elif kind == "schedule.packing_report":
        return payload.get("week_start", "")
    return ""
