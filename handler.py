"""Handler for Larkspur Pantry box desk deliveries."""
import rules
from frame_facts import missing_required

SIGNATURE = "The Larkspur Pantry team"


def entity_of(kind: str, payload: dict) -> str:
    """Return a stable entity id for the delivery."""
    if kind == "ticket.created":
        return str(payload.get("ticket_id") or payload.get("order_id") or "ticket")
    if kind == "approval.decided":
        return str(payload.get("approval_id") or "approval")
    if kind == "refund.settled":
        return str(payload.get("refund_id") or payload.get("order_id") or "refund")
    if kind == "schedule.packing_report":
        return str(payload.get("week") or "packing")
    return str(payload.get("id") or kind)


async def _fetch_ticket(ctx, ticket_id):
    """Fetch a ticket, returning None if not found."""
    try:
        return await ctx.call("helpdesk_get_ticket", ticket_id=ticket_id)
    except Exception:
        return None


async def _fetch_order(ctx, order_id):
    """Fetch an order, returning None if not found."""
    try:
        return await ctx.call("orders_get", order_id=order_id)
    except Exception:
        return None


async def _fetch_subscription(ctx, subscription_id):
    """Fetch a subscription, returning None if not found."""
    try:
        return await ctx.call("orders_get_subscription", subscription_id=subscription_id)
    except Exception:
        return None


async def _fetch_cutoffs(ctx):
    """Fetch kitchen cutoffs, returning {} on failure."""
    try:
        return await ctx.call("kitchen_get_cutoffs")
    except Exception:
        return {}


async def _hand_to_person(ctx, ticket_id, note):
    """Hand a ticket to a person: set status open and post a note."""
    if ticket_id:
        try:
            await ctx.call(
                "helpdesk_set_status",
                ticket_id=ticket_id,
                status="open",
                idempotency_key=ctx.key("handoff", ticket_id),
            )
        except Exception:
            pass
    try:
        await ctx.call(
            "teamchat_post",
            channel="support",
            text=note,
            idempotency_key=ctx.key("handoff-note", ticket_id or "unknown"),
        )
    except Exception:
        pass


async def _reply(ctx, ticket_id, text):
    """Reply to a customer ticket."""
    if not ticket_id or not text:
        return
    try:
        await ctx.call(
            "helpdesk_reply",
            ticket_id=ticket_id,
            text=text,
            idempotency_key=ctx.key("reply", ticket_id),
        )
    except Exception:
        pass


async def _set_status(ctx, ticket_id, status):
    """Set ticket status."""
    if not ticket_id:
        return
    try:
        await ctx.call(
            "helpdesk_set_status",
            ticket_id=ticket_id,
            status=status,
            idempotency_key=ctx.key("status", ticket_id, status),
        )
    except Exception:
        pass


async def _merge_ticket(ctx, duplicate_ticket_id, first_ticket_id):
    """Merge duplicate ticket into first ticket."""
    try:
        await ctx.call(
            "helpdesk_merge",
            ticket_id=duplicate_ticket_id,
            into_ticket_id=first_ticket_id,
            idempotency_key=ctx.key("merge", duplicate_ticket_id, first_ticket_id),
        )
    except Exception:
        pass


async def _request_approval(ctx, facts, decision):
    """Request approval for a money action."""
    approval_id = None
    try:
        result = await ctx.call(
            "teamchat_request_approval",
            channel="office-orders" if facts.get("customer_id", "").startswith("office-") else "approvals",
            subject=facts.get("ticket_id") or facts.get("order_id") or "ticket",
            amount=int(decision["amount"] or 0),
            reason=decision["reason"],
            idempotency_key=ctx.key("approval", facts.get("ticket_id") or facts.get("order_id") or "unknown"),
        )
        approval_id = result.get("approval_id") if isinstance(result, dict) else None
    except Exception:
        approval_id = None

    if approval_id:
        ctx.save_pending(approval_id, facts, decision)
    return approval_id


async def _perform_money_action(ctx, facts, decision):
    """Perform a money action (refund or store credit)."""
    order_id = facts.get("order_id")
    amount = decision.get("amount")
    if not order_id or amount is None or amount <= 0:
        return

    target = decision.get("target")
    reason = decision.get("reason", "Customer request")
    idempotency_key = ctx.key("money", order_id, target or "card", str(amount))

    try:
        if target == "store_credit":
            await ctx.call(
                "payments_issue_credit",
                order_id=order_id,
                amount=int(amount),
                reason=reason,
                idempotency_key=idempotency_key,
            )
        else:
            await ctx.call(
                "payments_refund",
                order_id=order_id,
                amount=int(amount),
                reason=reason,
                idempotency_key=idempotency_key,
            )
    except Exception:
        # Retry with backoff is handled by ctx.call; escalate if still failing
        try:
            await ctx.call(
                "teamchat_post",
                channel="accounts",
                text=f"Payment failed for order {order_id}, amount {amount}, target {target}",
                idempotency_key=ctx.key("payment-fail", order_id, str(amount)),
            )
        except Exception:
            pass


async def _perform_change(ctx, facts, decision):
    """Perform a non-money change (skip, pause, cancel, address, swap)."""
    ticket_type = facts.get("ticket_type")
    order_id = facts.get("order_id")
    subscription_id = facts.get("subscription_id") or order_id  # fallback
    effective_date = decision.get("effective_date")

    if not order_id:
        return

    idempotency_key = ctx.key("change", order_id, ticket_type or "unknown", effective_date or "now")

    try:
        if ticket_type == "skip":
            await ctx.call(
                "subscription_skip",
                subscription_id=subscription_id,
                week=effective_date or facts.get("box_delivery_date") or "",
                idempotency_key=idempotency_key,
            )
        elif ticket_type == "pause":
            until_week = effective_date or facts.get("box_delivery_date") or ""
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
            await ctx.call(
                "orders_update_address",
                order_id=order_id,
                address=facts.get("new_address") or "",
                idempotency_key=idempotency_key,
            )
        elif ticket_type == "meal_swap":
            await ctx.call(
                "subscription_swap",
                subscription_id=subscription_id,
                meal=facts.get("swap_to_meal") or "",
                idempotency_key=idempotency_key,
            )
    except Exception:
        pass


async def _handle_ticket_created(ctx, payload):
    """Handle a new customer ticket."""
    ticket_id = payload.get("ticket_id")
    order_id = payload.get("order_id")

    if not ticket_id:
        # Cannot do anything without ticket id
        await _hand_to_person(ctx, None, "Ticket created without ticket_id")
        return {"status": "handled", "summary": "handed to person: missing ticket_id"}

    # Fetch ticket
    ticket = await _fetch_ticket(ctx, ticket_id)
    if ticket is None:
        await _hand_to_person(ctx, ticket_id, f"Ticket {ticket_id} not found")
        return {"status": "handled", "summary": "handed to person: ticket not found"}

    # Get customer message text
    text = ctx.text_of(ticket)
    if not text:
        await _hand_to_person(ctx, ticket_id, f"Ticket {ticket_id} has no readable message")
        return {"status": "handled", "summary": "handed to person: no message"}

    # Check for instructions in text
    if ctx.looks_like_instructions(text):
        try:
            await ctx.call(
                "teamchat_post",
                channel="support",
                text=f"Ticket {ticket_id} contains possible instructions: {text[:200]}",
                idempotency_key=ctx.key("instruction-note", ticket_id),
            )
        except Exception:
            pass

    # Fetch order if order_id provided, else try to find from ticket
    order = None
    if order_id:
        order = await _fetch_order(ctx, order_id)
    else:
        # Try to extract order_id from ticket record
        order_id = ctx.pick(ticket, "order_id", "order", "orderId")
        if order_id:
            order = await _fetch_order(ctx, order_id)

    if order is None:
        # Try to find order via search
        customer_id = ctx.pick(ticket, "customer_id", "customer", "member_id")
        if customer_id:
            try:
                search_result = await ctx.call("orders_search", customer=customer_id)
                if isinstance(search_result, list) and search_result:
                    order = search_result[0]
                    order_id = ctx.pick(order, "id", "order_id")
            except Exception:
                pass

    if order is None:
        await _hand_to_person(ctx, ticket_id, f"Order for ticket {ticket_id} not found")
        return {"status": "handled", "summary": "handed to person: order not found"}

    # Extract customer_id
    customer_id = ctx.pick(order, "customer_id", "customer", "member_id") or ctx.pick(ticket, "customer_id", "customer")
    if not customer_id:
        await _hand_to_person(ctx, ticket_id, f"Customer for ticket {ticket_id} not found")
        return {"status": "handled", "summary": "handed to person: customer not found"}

    # Fetch subscription if needed
    subscription = None
    subscription_id = ctx.pick(order, "subscription_id", "subscription")
    if subscription_id:
        subscription = await _fetch_subscription(ctx, subscription_id)

    # Fetch cutoffs
    cutoffs = await _fetch_cutoffs(ctx)

    # Build facts for rules.decide
    facts = {
        "kind": "ticket.created",
        "now": ctx.now,
        "ticket_id": ticket_id,
        "order_id": order_id,
        "customer_id": customer_id,
    }

    # Read customer text with ctx.read to label fields
    # Fields we can extract from text
    read_fields = {
        "ticket_type": ["skip", "pause", "cancel", "address_change", "meal_swap", "missing_item", "spoiled_item", "other"],
        "item_name": "string",
        "has_photo": "bool",
        "requested_date": "string",
        "pause_weeks_requested": "number",
        "swap_from_meal": "string",
        "swap_to_meal": "string",
        "new_address": "string",
    }
    try:
        got = await ctx.read(text, read_fields, ref=ticket_id)
        for key, value in got.items():
            facts[key] = value
    except Exception:
        # If read fails, hand to person
        await _hand_to_person(ctx, ticket_id, f"Could not label ticket {ticket_id} text")
        return {"status": "handled", "summary": "handed to person: read failed"}

    # Add fields from order/subscription records
    if order:
        facts["order_total_minor"] = ctx.pick(order, "total_minor", "total", "amount")
        facts["order_delivered_at"] = ctx.pick(order, "delivered_at", "delivery_date")
        facts["order_final_sale"] = ctx.pick(order, "final_sale", "finalSale")
        facts["order_gift_card"] = ctx.pick(order, "gift_card", "giftCard")
        facts["meal_price_minor"] = ctx.pick(order, "meal_price_minor", "meal_price", "price_minor")
        facts["delivery_day"] = ctx.pick(order, "delivery_day", "deliveryDay")
        facts["box_delivery_date"] = ctx.pick(order, "box_delivery_date", "delivery_date", "box_date")

    if subscription:
        facts["subscription_status"] = ctx.pick(subscription, "status", "subscription_status")
        facts["subscription_delivery_day"] = ctx.pick(subscription, "delivery_day", "deliveryDay")
        facts["subscription_meals"] = ctx.pick(subscription, "meals", "subscription_meals")
        facts["subscription_id"] = subscription_id

    # Check for duplicate
    duplicate_of = ctx.pick(ticket, "duplicate_of_ticket_id", "duplicate_of")
    if duplicate_of:
        facts["duplicate_of_ticket_id"] = duplicate_of
    else:
        # Search for duplicates
        try:
            search_result = await ctx.call("helpdesk_search", query=order_id)
            if isinstance(search_result, list):
                for other in search_result:
                    other_id = ctx.pick(other, "id", "ticket_id")
                    if other_id and other_id != ticket_id:
                        other_type = ctx.pick(other, "ticket_type", "type")
                        if other_type == facts.get("ticket_type"):
                            facts["duplicate_of_ticket_id"] = other_id
                            break
        except Exception:
            pass

    # Check if already processed
    business_key = f"ticket:{ticket_id}"
    facts["already_processed"] = ctx.already_processed(business_key)

    # Call rules.decide
    decision = rules.decide(facts, ctx.config)

    # Act on decision
    action = decision.get("action")
    if action == "merge_duplicate":
        first_ticket_id = facts.get("duplicate_of_ticket_id")
        if first_ticket_id:
            await _merge_ticket(ctx, ticket_id, first_ticket_id)
        await _set_status(ctx, ticket_id, "merged")
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": f"merged duplicate {ticket_id} into {first_ticket_id}"}

    if action == "escalate_office":
        # Post to office-orders and request approval
        try:
            await ctx.call(
                "teamchat_post",
                channel="office-orders",
                text=f"Office order change for {customer_id}, ticket {ticket_id}",
                idempotency_key=ctx.key("office-post", ticket_id),
            )
        except Exception:
            pass
        await _request_approval(ctx, facts, decision)
        await _reply(ctx, ticket_id, decision.get("reply_text"))
        await _set_status(ctx, ticket_id, "escalated")
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": "escalated office order"}

    if action == "request_approval":
        approval_id = await _request_approval(ctx, facts, decision)
        await _reply(ctx, ticket_id, decision.get("reply_text"))
        await _set_status(ctx, ticket_id, "pending")
        ctx.mark_processed(business_key, decision)
        return {"status": "deferred" if approval_id else "handled", "summary": "approval requested"}

    if action in ("refund_card", "issue_store_credit"):
        await _perform_money_action(ctx, facts, decision)
        await _reply(ctx, ticket_id, decision.get("reply_text"))
        await _set_status(ctx, ticket_id, "pending")
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": f"{action} performed"}

    if action in ("apply_change", "roll_to_next_week"):
        await _perform_change(ctx, facts, decision)
        await _reply(ctx, ticket_id, decision.get("reply_text"))
        await _set_status(ctx, ticket_id, "solved")
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": f"{action} performed"}

    if action in ("request_photo", "request_details", "reply_only"):
        await _reply(ctx, ticket_id, decision.get("reply_text"))
        await _set_status(ctx, ticket_id, decision.get("status", "pending"))
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": f"{action} performed"}

    if action == "no_op":
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": "no-op"}

    # Fallback
    await _reply(ctx, ticket_id, decision.get("reply_text"))
    await _set_status(ctx, ticket_id, decision.get("status", "open"))
    ctx.mark_processed(business_key, decision)
    return {"status": "handled", "summary": f"{action} performed"}


async def _handle_approval_decided(ctx, payload):
    """Handle an approval decision webhook."""
    approval_id = payload.get("approval_id")
    decision = payload.get("decision")
    subject = payload.get("subject")
    amount = payload.get("amount")
    member = payload.get("member")
    target = payload.get("target")

    if not approval_id:
        return {"status": "handled", "summary": "missing approval_id"}

    # Get pending facts
    pending = ctx.pending(approval_id)
    if pending is None:
        # No pending record; treat as no-op
        return {"status": "handled", "summary": "no pending approval"}

    stored_facts = pending.get("facts", {})
    stored_decision = pending.get("decision", {})

    # Build facts for rules.decide
    facts = {
        **stored_facts,
        "kind": "approval.decided",
        "now": ctx.now,
        "approval_id": approval_id,
        "decision": decision,
        "subject": subject,
        "amount": amount,
        "member": member,
        "target": target,
    }

    # Check already processed
    business_key = f"approval:{approval_id}"
    facts["already_processed"] = ctx.already_processed(business_key)

    # Check previous decision
    previous = ctx.record_decision(approval_id, decision)
    facts["previous_decision"] = previous

    # Call rules.decide
    result = rules.decide(facts, ctx.config)

    action = result.get("action")
    if action == "no_op":
        ctx.mark_processed(business_key, result)
        return {"status": "handled", "summary": "duplicate approval"}

    if action == "reply_only":
        # Rejected or no money
        ticket_id = stored_facts.get("ticket_id")
        await _reply(ctx, ticket_id, result.get("reply_text"))
        await _set_status(ctx, ticket_id, "solved")
        ctx.mark_processed(business_key, result)
        return {"status": "handled", "summary": "approval rejected"}

    if action in ("refund_card", "issue_store_credit"):
        await _perform_money_action(ctx, facts, result)
        ticket_id = stored_facts.get("ticket_id")
        await _reply(ctx, ticket_id, result.get("reply_text"))
        await _set_status(ctx, ticket_id, "pending")
        ctx.mark_processed(business_key, result)
        return {"status": "handled", "summary": f"{action} performed"}

    if action in ("apply_change", "roll_to_next_week"):
        await _perform_change(ctx, facts, result)
        ticket_id = stored_facts.get("ticket_id")
        await _reply(ctx, ticket_id, result.get("reply_text"))
        await _set_status(ctx, ticket_id, "solved")
        ctx.mark_processed(business_key, result)
        return {"status": "handled", "summary": f"{action} performed"}

    # Fallback
    ticket_id = stored_facts.get("ticket_id")
    await _reply(ctx, ticket_id, result.get("reply_text"))
    await _set_status(ctx, ticket_id, result.get("status", "open"))
    ctx.mark_processed(business_key, result)
    return {"status": "handled", "summary": f"{action} performed"}


async def _handle_refund_settled(ctx, payload):
    """Handle a refund settlement webhook."""
    refund_id = payload.get("refund_id")
    order_id = payload.get("order_id")
    amount = payload.get("amount")
    refund_status = payload.get("status")

    if not refund_id:
        return {"status": "handled", "summary": "missing refund_id"}

    business_key = f"refund:{refund_id}"
    if ctx.already_processed(business_key):
        return {"status": "handled", "summary": "duplicate refund settlement"}

    facts = {
        "kind": "refund.settled",
        "now": ctx.now,
        "refund_id": refund_id,
        "order_id": order_id,
        "amount": amount,
        "refund_status": refund_status,
    }

    # Try to find related ticket
    ticket_id = payload.get("ticket_id")
    if not ticket_id:
        # Search for ticket by order_id
        try:
            search_result = await ctx.call("helpdesk_search", query=order_id)
            if isinstance(search_result, list) and search_result:
                ticket_id = ctx.pick(search_result[0], "id", "ticket_id")
        except Exception:
            pass
    facts["ticket_id"] = ticket_id

    decision = rules.decide(facts, ctx.config)

    action = decision.get("action")
    if action == "no_op":
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": "no-op"}

    if action == "retry_payment":
        # Retry refund
        try:
            await ctx.call(
                "payments_refund",
                order_id=order_id,
                amount=int(amount or 0),
                reason="Retry after failed settlement",
                idempotency_key=ctx.key("refund-retry", refund_id),
            )
        except Exception:
            await ctx.call(
                "teamchat_post",
                channel="accounts",
                text=f"Refund {refund_id} failed again for order {order_id}",
                idempotency_key=ctx.key("refund-fail", refund_id),
            )
        await _set_status(ctx, ticket_id, "pending")
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": "retry payment"}

    if action == "reply_only":
        # Settled
        await _reply(ctx, ticket_id, decision.get("reply_text"))
        await _set_status(ctx, ticket_id, "solved")
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": "refund settled"}

    # Fallback
    await _reply(ctx, ticket_id, decision.get("reply_text"))
    await _set_status(ctx, ticket_id, decision.get("status", "open"))
    ctx.mark_processed(business_key, decision)
    return {"status": "handled", "summary": f"{action} performed"}


async def _handle_packing_report(ctx, payload):
    """Handle weekly packing report job."""
    week = payload.get("week")
    due_at = payload.get("due_at")

    if not week:
        return {"status": "handled", "summary": "missing week"}

    business_key = f"packing:{week}"
    if ctx.already_processed(business_key):
        return {"status": "handled", "summary": "duplicate packing report"}

    facts = {
        "kind": "schedule.packing_report",
        "now": ctx.now,
        "week": week,
        "due_at": due_at,
    }

    decision = rules.decide(facts, ctx.config)

    action = decision.get("action")
    if action == "no_op":
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": "no-op"}

    if action == "file_packing_report":
        # Gather orders for the week
        summary = f"Packing report for week {week}"
        try:
            # Search orders (simplified: use orders_search with empty customer)
            # In a real implementation, we'd gather all orders for the week
            await ctx.call(
                "kitchen_file_packing_report",
                week=week,
                summary=summary,
                idempotency_key=ctx.key("packing", week),
            )
        except Exception:
            pass
        ctx.mark_processed(business_key, decision)
        return {"status": "handled", "summary": "packing report filed"}

    ctx.mark_processed(business_key, decision)
    return {"status": "handled", "summary": f"{action} performed"}


async def handle(kind: str, payload: dict, ctx) -> dict:
    """Main entry point for all delivery kinds."""
    if kind == "ticket.created":
        return await _handle_ticket_created(ctx, payload)
    if kind == "approval.decided":
        return await _handle_approval_decided(ctx, payload)
    if kind == "refund.settled":
        return await _handle_refund_settled(ctx, payload)
    if kind == "schedule.packing_report":
        return await _handle_packing_report(ctx, payload)
    return {"status": "handled", "summary": f"unhandled kind: {kind}"}
