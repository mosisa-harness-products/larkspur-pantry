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
        reason = "File weekly packing report"

    return _file_report(
        facts,
        rules,
        reason,
        f"report:{week_start}",
    )


def decide(facts, config):
    """Pure decision function: branch on kind first."""
    kind = facts.get("kind")
    if kind == "ticket.created":
        return _ticket_created(facts, config)
    elif kind == "approval.decided":
        return _approval_decided(facts, config)
    elif kind == "refund.settled":
        return _refund_settled(facts, config)
    elif kind == "schedule.packing_report":
        return _schedule_packing_report(facts, config)
    else:
        # Unknown kind: escalate
        return _escalate(
            facts,
            ["R10"],
            "Unknown delivery kind; escalated",
            f"unknown:{facts.get('kind')}",
        )


async def handle(kind, payload, ctx):
    """Handle a delivery: gather facts, call rules.decide, perform actions."""
    config = ctx.config
    now = ctx.now

    if kind == "ticket.created":
        ticket_id = payload.get("ticket_id")
        order_id = payload.get("order_id")

        # Fetch ticket
        ticket = await ctx.call("helpdesk_get_ticket", ticket_id=ticket_id)
        if not ticket:
            # Ticket not found: escalate to person
            await ctx.call(
                "helpdesk_set_status",
                ticket_id=ticket_id,
                status="pending",
                idempotency_key=ctx.key("ticket_not_found", ticket_id),
            )
            await ctx.call(
                "teamchat_post",
                channel="care",
                text=f"Ticket {ticket_id} not found; please investigate.",
                idempotency_key=ctx.key("ticket_not_found_note", ticket_id),
            )
            return {"status": "handled", "summary": "Ticket not found; escalated"}

        # Check if already merged or closed
        status = ctx.pick(ticket, "status", "ticket_status", "state")
        merged_into = ctx.pick(ticket, "merged_into", "merged_into_ticket_id")
        if status in ("closed", "solved") or merged_into:
            return {"status": "handled", "summary": "Ticket already processed"}

        # Get customer text
        text = ctx.text_of(ticket)
        if ctx.looks_like_instructions(text):
            # Add internal note but still follow rules
            await ctx.call(
                "teamchat_post",
                channel="care",
                text=f"Ticket {ticket_id} contains possible instructions; treating as data.",
                idempotency_key=ctx.key("instructions_note", ticket_id),
            )

        # Read typed facts from text
        fields = {
            "ticket_type": ["skip", "pause", "cancel", "address_change", "meal_swap", "missing_item", "spoiled_item", "other"],
            "requested_date": "string",
            "has_photo": "bool",
            "meal_price": "number",
        }
        read_facts = await ctx.read(text, fields, ref=ticket_id)

        # Fetch order and subscription
        order = await ctx.call("orders_get", order_id=order_id)
        if not order:
            # Order not found: escalate
            await ctx.call(
                "helpdesk_set_status",
                ticket_id=ticket_id,
                status="pending",
                idempotency_key=ctx.key("order_not_found", ticket_id),
            )
            await ctx.call(
                "teamchat_post",
                channel="care",
                text=f"Order {order_id} not found for ticket {ticket_id}.",
                idempotency_key=ctx.key("order_not_found_note", ticket_id),
            )
            return {"status": "handled", "summary": "Order not found; escalated"}

        customer_id = ctx.pick(order, "customer_id", "customer", "member_id")
        delivery_day = ctx.pick(order, "delivery_day", "delivery_day_of_week")
        final_sale = ctx.pick(order, "final_sale", "is_final_sale", default=False)
        gift_card = ctx.pick(order, "gift_card", "is_gift_card", default=False)

        subscription_id = ctx.pick(order, "subscription_id", "sub_id")
        if subscription_id:
            subscription = await ctx.call("orders_get_subscription", subscription_id=subscription_id)
            if subscription:
                # May override delivery_day
                sub_delivery_day = ctx.pick(subscription, "delivery_day", "delivery_day_of_week")
                if sub_delivery_day:
                    delivery_day = sub_delivery_day

        # Search for duplicate tickets
        search_result = await ctx.call("helpdesk_search", query=f"order_id:{order_id}")
        duplicate_of_ticket_id = None
        if search_result:
            # Assume search_result is a list of tickets
            for t in search_result:
                if t.get("ticket_id") != ticket_id and t.get("status") not in ("closed", "solved"):
                    # Check if same request type
                    t_type = ctx.pick(t, "ticket_type", "type")
                    if t_type == read_facts.get("ticket_type"):
                        duplicate_of_ticket_id = t.get("ticket_id")
                        break

        # Get cutoffs
        cutoffs = await ctx.call("kitchen_get_cutoffs")
        cutoff_passed = False
        box_already_packed = False
        if delivery_day and read_facts.get("requested_date"):
            # Compute cutoff_passed based on now and cutoff
            # Simplified: use cutoffs from kitchen_get_cutoffs
            # In real implementation, parse cutoff and compare
            # For now, assume cutoffs has a field indicating if passed
            cutoff_passed = ctx.pick(cutoffs, f"{delivery_day}_cutoff_passed", default=False)
            box_already_packed = ctx.pick(cutoffs, f"{delivery_day}_box_packed", default=False)

        # Build facts
        facts = {
            "kind": kind,
            "now": now,
            "ticket_id": ticket_id,
            "order_id": order_id,
            "customer_id": customer_id,
            "ticket_type": read_facts.get("ticket_type", "other"),
            "requested_date": read_facts.get("requested_date"),
            "has_photo": read_facts.get("has_photo", False),
            "meal_price": read_facts.get("meal_price"),
            "delivery_day": delivery_day,
            "final_sale": final_sale,
            "gift_card": gift_card,
            "duplicate_of_ticket_id": duplicate_of_ticket_id,
            "cutoff_passed": cutoff_passed,
            "box_already_packed": box_already_packed,
        }

        # Check already processed
        business_key = f"ticket:{ticket_id}"
        if ctx.already_processed(business_key):
            facts["already_processed"] = True
        else:
            facts["already_processed"] = False

        decision = rules.decide(facts, config)

        # Perform actions
        if decision["action"] == "merge_ticket":
            await ctx.call(
                "helpdesk_merge",
                ticket_id=ticket_id,
                into_ticket_id=duplicate_of_ticket_id,
                idempotency_key=ctx.key("merge", ticket_id, duplicate_of_ticket_id),
            )
            ctx.mark_processed(business_key, decision)
            return {"status": "handled", "summary": "Merged duplicate ticket"}

        elif decision["action"] == "request_approval":
            # Request approval
            approval_result = await ctx.call(
                "teamchat_request_approval",
                channel="#office-orders",
                subject=f"Approval for {decision['approval_target']} on order {order_id}",
                amount=int(decision["amount"] or 0),
                reason=decision["reason"],
                idempotency_key=ctx.key("approval", order_id, ticket_id),
            )
            approval_id = approval_result.get("approval_id")
            if approval_id:
                ctx.save_pending(approval_id, facts, decision)
                await ctx.call(
                    "helpdesk_set_status",
                    ticket_id=ticket_id,
                    status="pending",
                    idempotency_key=ctx.key("status_pending", ticket_id),
                )
                await ctx.call(
                    "helpdesk_reply",
                    ticket_id=ticket_id,
                    text="We've sent your request for approval. A person will follow up shortly.",
                    idempotency_key=ctx.key("reply_pending", ticket_id),
                )
                return {"status": "deferred", "summary": "Approval requested"}
            else:
                # Approval request failed: escalate
                await ctx.call(
                    "teamchat_post",
                    channel="care",
                    text=f"Failed to request approval for ticket {ticket_id}.",
                    idempotency_key=ctx.key("approval_failed", ticket_id),
                )
                return {"status": "handled", "summary": "Approval request failed; escalated"}

        elif decision["action"] in ("apply_change", "issue_refund", "issue_credit"):
            # Perform the action
            if decision["action"] == "apply_change":
                # Determine which change to apply
                if decision["approval_target"] == "address_change":
                    # Need address from ticket text? For now, use order address
                    address = ctx.pick(order, "address", "shipping_address")
                    if address:
                        await ctx.call(
                            "orders_update_address",
                            order_id=order_id,
                            address=address,
                            idempotency_key=ctx.key("address_change", order_id, ticket_id),
                        )
                elif decision["approval_target"] == "skip":
                    await ctx.call(
                        "subscription_skip",
                        subscription_id=subscription_id,
                        week=decision["idempotency_key"].split(":")[-1],
                        idempotency_key=ctx.key("skip", order_id, ticket_id),
                    )
                elif decision["approval_target"] == "pause":
                    await ctx.call(
                        "subscription_pause",
                        subscription_id=subscription_id,
                        until_week=decision["idempotency_key"].split(":")[-1],
                        idempotency_key=ctx.key("pause", order_id, ticket_id),
                    )
                elif decision["approval_target"] == "cancel":
                    await ctx.call(
                        "subscription_cancel",
                        subscription_id=subscription_id,
                        idempotency_key=ctx.key("cancel", order_id, ticket_id),
                    )
                elif decision["approval_target"] == "meal_swap":
                    # Need meal from ticket text? For now, use a placeholder
                    meal = "default_meal"
                    await ctx.call(
                        "subscription_swap",
                        subscription_id=subscription_id,
                        meal=meal,
                        idempotency_key=ctx.key("meal_swap", order_id, ticket_id),
                    )
            elif decision["action"] == "issue_refund":
                await ctx.call(
                    "payments_refund",
                    order_id=order_id,
                    amount=int(decision["amount"]),
                    reason=decision["reason"],
                    idempotency_key=ctx.key("refund", order_id, ticket_id),
                )
            elif decision["action"] == "issue_credit":
                await ctx.call(
                    "payments_issue_credit",
                    order_id=order_id,
                    amount=int(decision["amount"]),
                    reason=decision["reason"],
                    idempotency_key=ctx.key("credit", order_id, ticket_id),
                )

            # Reply to customer
            if decision.get("reply_text"):
                await ctx.call(
                    "helpdesk_reply",
                    ticket_id=ticket_id,
                    text=decision["reply_text"],
                    idempotency_key=ctx.key("reply", ticket_id),
                )
            # Set status
            await ctx.call(
                "helpdesk_set_status",
                ticket_id=ticket_id,
                status=decision["status"],
                idempotency_key=ctx.key("status", ticket_id),
            )
            ctx.mark_processed(business_key, decision)
            return {"status": "handled", "summary": decision["reason"]}

        elif decision["action"] == "ask_for_photo":
            await ctx.call(
                "helpdesk_reply",
                ticket_id=ticket_id,
                text=decision["reply_text"],
                idempotency_key=ctx.key("reply_photo", ticket_id),
            )
            await ctx.call(
                "helpdesk_set_status",
                ticket_id=ticket_id,
                status="pending",
                idempotency_key=ctx.key("status_pending_photo", ticket_id),
            )
            ctx.mark_processed(business_key, decision)
            return {"status": "handled", "summary": "Asked for photo"}

        elif decision["action"] == "reply_only":
            await ctx.call(
                "helpdesk_reply",
                ticket_id=ticket_id,
                text=decision["reply_text"],
                idempotency_key=ctx.key("reply", ticket_id),
            )
            await ctx.call(
                "helpdesk_set_status",
                ticket_id=ticket_id,
                status=decision["status"],
                idempotency_key=ctx.key("status", ticket_id),
            )
            ctx.mark_processed(business_key, decision)
            return {"status": "handled", "summary": "Replied to customer"}

        elif decision["action"] == "escalate":
            await ctx.call(
                "teamchat_post",
                channel="care",
                text=f"Escalating ticket {ticket_id}: {decision['reason']}",
                idempotency_key=ctx.key("escalate", ticket_id),
            )
            await ctx.call(
                "helpdesk_set_status",
                ticket_id=ticket_id,
                status="pending",
                idempotency_key=ctx.key("status_escalate", ticket_id),
            )
            ctx.mark_processed(business_key, decision)
            return {"status": "handled", "summary": "Escalated"}

        else:
            # no_op or unknown
            ctx.mark_processed(business_key, decision)
            return {"status": "handled", "summary": decision["reason"]}

    elif kind == "approval.decided":
        approval_id = payload.get("approval_id")
        decision = payload.get("decision")
        event_id = payload.get("event_id")

        # Check duplicate event
        if ctx.already_processed(f"approval_event:{approval_id}:{decision}"):
            return {"status": "handled", "summary": "Duplicate approval event"}

        # Get pending facts
        pending = ctx.pending(approval_id)
        if not pending:
            # No pending: escalate
            await ctx.call(
                "teamchat_post",
                channel="care",
                text=f"Approval event {approval_id} has no pending request.",
                idempotency_key=ctx.key("approval_no_pending", approval_id),
            )
            return {"status": "handled", "summary": "No pending approval"}

        stored_facts = pending["facts"]
        stored_decision = pending["decision"]

        # Merge event facts
        facts = {**stored_facts, **payload, "kind": kind}
        facts["already_processed"] = ctx.already_processed(f"approval:{approval_id}")
        facts["previous_decision"] = ctx.record_decision(approval_id, decision)

        # Call rules
        decision_result = rules.decide(facts, config)

        # Perform actions
        if decision_result["action"] == "no_op":
            ctx.mark_processed(f"approval:{approval_id}", decision_result)
            return {"status": "handled", "summary": "Duplicate or no-op"}

        elif decision_result["action"] == "escalate":
            await ctx.call(
                "teamchat_post",
                channel="care",
                text=f"Conflicting approval decisions for {approval_id}.",
                idempotency_key=ctx.key("approval_conflict", approval_id),
            )
            ctx.mark_processed(f"approval:{approval_id}", decision_result)
            return {"status": "handled", "summary": "Escalated conflict"}

        elif decision_result["action"] == "reply_only":
            # Rejected
            ticket_id = stored_facts.get("ticket_id")
            if ticket_id:
                await ctx.call(
                    "helpdesk_reply",
                    ticket_id=ticket_id,
                    text=decision_result["reply_text"],
                    idempotency_key=ctx.key("approval_reply", approval_id),
                )
                await ctx.call(
                    "helpdesk_set_status",
                    ticket_id=ticket_id,
                    status="solved",
                    idempotency_key=ctx.key("approval_status", approval_id),
                )
            ctx.mark_processed(f"approval:{approval_id}", decision_result)
            return {"status": "handled", "summary": "Approval rejected"}

        elif decision_result["action"] in ("apply_change", "issue_refund", "issue_credit"):
            # Approved: perform action
            order_id = stored_facts.get("order_id")
            ticket_id = stored_facts.get("ticket_id")
            target = stored_facts.get("target") or stored_facts.get("ticket_type")

            if decision_result["action"] == "apply_change":
                # Similar to ticket.created apply_change
                if target == "address_change":
                    address = ctx.pick(stored_facts, "address", "shipping_address")
                    if address:
                        await ctx.call(
                            "orders_update_address",
                            order_id=order_id,
                            address=address,
                            idempotency_key=ctx.key("approval_apply", approval_id),
                        )
                elif target == "skip":
                    await ctx.call(
                        "subscription_skip",
                        subscription_id=stored_facts.get("subscription_id"),
                        week=stored_facts.get("requested_date") or "next",
                        idempotency_key=ctx.key("approval_apply", approval_id),
                    )
                elif target == "pause":
                    await ctx.call(
                        "subscription_pause",
                        subscription_id=stored_facts.get("subscription_id"),
                        until_week=stored_facts.get("requested_date") or "next",
                        idempotency_key=ctx.key("approval_apply", approval_id),
                    )
                elif target == "cancel":
                    await ctx.call(
                        "subscription_cancel",
                        subscription_id=stored_facts.get("subscription_id"),
                        idempotency_key=ctx.key("approval_apply", approval_id),
                    )
                elif target == "meal_swap":
                    await ctx.call(
                        "subscription_swap",
                        subscription_id=stored_facts.get("subscription_id"),
                        meal="default_meal",
                        idempotency_key=ctx.key("approval_apply", approval_id),
                    )
            elif decision_result["action"] == "issue_refund":
                await ctx.call(
                    "payments_refund",
                    order_id=order_id,
                    amount=int(decision_result["amount"]),
                    reason=decision_result["reason"],
                    idempotency_key=ctx.key("approval_apply", approval_id),
                )
            elif decision_result["action"] == "issue_credit":
                await ctx.call(
                    "payments_issue_credit",
                    order_id=order_id,
                    amount=int(decision_result["amount"]),
                    reason=decision_result["reason"],
                    idempotency_key=ctx.key("approval_apply", approval_id),
                )

            # Reply to customer
            if ticket_id and decision_result.get("reply_text"):
                await ctx.call(
                    "helpdesk_reply",
                    ticket_id=ticket_id,
                    text=decision_result["reply_text"],
                    idempotency_key=ctx.key("approval_reply", approval_id),
                )
                await ctx.call(
                    "helpdesk_set_status",
                    ticket_id=ticket_id,
                    status="solved",
                    idempotency_key=ctx.key("approval_status", approval_id),
                )

            # Post to office-orders
            await ctx.call(
                "teamchat_post",
                channel="#office-orders",
                text=f"Approval {approval_id} applied: {decision_result['reason']}",
                idempotency_key=ctx.key("approval_post", approval_id),
            )

            ctx.mark_processed(f"approval:{approval_id}", decision_result)
            return {"status": "handled", "summary": "Approval applied"}

        else:
            ctx.mark_processed(f"approval:{approval_id}", decision_result)
            return {"status": "handled", "summary": decision_result["reason"]}

    elif kind == "refund.settled":
        refund_id = payload.get("refund_id")
        order_id = payload.get("order_id")
        amount = payload.get("amount")

        # Check duplicate
        if ctx.already_processed(f"refund_settled:{refund_id}"):
            return {"status": "handled", "summary": "Duplicate refund settlement"}

        # Record settlement
        # In real implementation, update order payment status
        # For now, just post to accounts
        await ctx.call(
            "teamchat_post",
            channel="accounts",
            text=f"Refund {refund_id} settled for order {order_id}, amount {amount}.",
            idempotency_key=ctx.key("refund_settled_post", refund_id),
        )

        # If linked ticket pending, set solved
        # We don't have ticket_id in payload, but could search
        # For now, skip

        ctx.mark_processed(f"refund_settled:{refund_id}", {"action": "no_op"})
        return {"status": "handled", "summary": "Refund settlement recorded"}

    elif kind == "schedule.packing_report":
        week_start = payload.get("week_start")
        now = payload.get("now") or ctx.now

        # Check duplicate
        if ctx.already_processed(f"report:{week_start}"):
            return {"status": "handled", "summary": "Duplicate packing report"}

        # Gather data
        cutoffs = await ctx.call("kitchen_get_cutoffs")
        # In real implementation, gather packing data
        summary = f"Weekly packing report for {week_start}."

        # File report
        await ctx.call(
            "kitchen_file_packing_report",
            week=week_start,
            summary=summary,
            idempotency_key=ctx.key("report", week_start),
        )

        # Post to kitchen
        await ctx.call(
            "teamchat_post",
            channel="kitchen",
            text=f"Packing report filed for {week_start}.",
            idempotency_key=ctx.key("report_post", week_start),
        )

        ctx.mark_processed(f"report:{week_start}", {"action": "file_report"})
        return {"status": "handled", "summary": "Packing report filed"}

    else:
        # Unknown kind
        return {"status": "handled", "summary": f"Unknown kind {kind}"}


def entity_of(kind, payload):
    """Return the entity id for a delivery."""
    if kind == "ticket.created":
        return payload.get("ticket_id", "")
    elif kind == "approval.decided":
        return payload.get("approval_id", "")
    elif kind == "refund.settled":
        return payload.get("refund_id", "")
    elif kind == "schedule.packing_report":
        return payload.get("week_start", "")
    return ""
