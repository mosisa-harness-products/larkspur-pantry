from decimal import Decimal, ROUND_HALF_UP
import frame_dates as dates
from frame_facts import missing_required


def _money(value):
    """Round a Decimal/float to 2 decimal places as float."""
    if value is None:
        return None
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _no_money_decision(rules, reason, status="solved", reply_text=None, amount=0.0):
    return {
        "action": "no_money",
        "amount": amount,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": reply_text,
        "approval_channel": None,
        "idempotency_key": None,
        "retry": False,
    }


def _apply_change_decision(rules, reason, status="solved", reply_text=None, amount=None):
    return {
        "action": "apply_change",
        "amount": amount,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": reply_text,
        "approval_channel": None,
        "idempotency_key": None,
        "retry": False,
    }


def _roll_to_next_week_decision(rules, reason, status="solved", reply_text=None):
    return {
        "action": "roll_to_next_week",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": reply_text,
        "approval_channel": None,
        "idempotency_key": None,
        "retry": False,
    }


def _request_approval_decision(rules, reason, amount, approval_channel, idempotency_key, status="pending"):
    return {
        "action": "request_approval",
        "amount": amount,
        "rules": rules,
        "needs_approval": True,
        "status": status,
        "reason": reason,
        "reply_text": None,
        "approval_channel": approval_channel,
        "idempotency_key": idempotency_key,
        "retry": False,
    }


def _issue_refund_decision(rules, reason, amount, idempotency_key, status="solved", reply_text=None):
    return {
        "action": "issue_refund",
        "amount": amount,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": reply_text,
        "approval_channel": None,
        "idempotency_key": idempotency_key,
        "retry": True,
    }


def _issue_credit_decision(rules, reason, amount, idempotency_key, status="solved", reply_text=None):
    return {
        "action": "issue_credit",
        "amount": amount,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": reply_text,
        "approval_channel": None,
        "idempotency_key": idempotency_key,
        "retry": True,
    }


def _ask_for_photo_decision(rules, reason, status="pending", reply_text=None):
    return {
        "action": "ask_for_photo",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": reply_text,
        "approval_channel": None,
        "idempotency_key": None,
        "retry": False,
    }


def _merge_duplicate_decision(rules, reason, status="merged"):
    return {
        "action": "merge_duplicate",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": None,
        "approval_channel": None,
        "idempotency_key": None,
        "retry": False,
    }


def _reply_customer_decision(rules, reason, reply_text, status="solved"):
    return {
        "action": "reply_customer",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": reply_text,
        "approval_channel": None,
        "idempotency_key": None,
        "retry": False,
    }


def _notify_lead_decision(rules, reason, status="open"):
    return {
        "action": "notify_lead",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": None,
        "approval_channel": None,
        "idempotency_key": None,
        "retry": False,
    }


def _file_report_decision(rules, reason, idempotency_key, status="solved"):
    return {
        "action": "file_report",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": None,
        "approval_channel": None,
        "idempotency_key": idempotency_key,
        "retry": True,
    }


def _retry_decision(rules, reason, amount, idempotency_key, status="pending"):
    return {
        "action": "retry",
        "amount": amount,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": None,
        "approval_channel": None,
        "idempotency_key": idempotency_key,
        "retry": True,
    }


def _ignore_duplicate_decision(rules, reason):
    return {
        "action": "ignore_duplicate",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "closed",
        "reason": reason,
        "reply_text": None,
        "approval_channel": None,
        "idempotency_key": None,
        "retry": False,
    }


def _close_ticket_decision(rules, reason, status="closed"):
    return {
        "action": "close_ticket",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": None,
        "approval_channel": None,
        "idempotency_key": None,
        "retry": False,
    }


def _handle_ticket_created(facts, config):
    # Duplicate handling first
    if facts.get("duplicate_of_ticket_id"):
        return _merge_duplicate_decision(["R6"], f"Duplicate of {facts['duplicate_of_ticket_id']}; merge and act once.")

    ticket_type = facts.get("ticket_type")
    is_office = facts.get("is_office_customer", False)
    cutoff_passed = facts.get("cutoff_passed", False)
    next_box_date = facts.get("next_box_date")
    box_date = facts.get("box_date")
    order_id = facts.get("order_id")
    ticket_id = facts.get("ticket_id")
    meal_price = facts.get("meal_price")
    has_photo = facts.get("has_photo")
    payment_degraded = facts.get("payment_degraded", False)

    # Office customer rule R5: any change or refund requires approval
    if is_office:
        # Determine amount if money action
        amount = None
        if ticket_type in ("missing_item", "spoiled_item"):
            amount = meal_price if meal_price is not None else 0.0
        # For changes, amount is null
        return _request_approval_decision(
            ["R5"],
            "Office customer change requires Tomás approval in #office-orders.",
            amount,
            "#office-orders",
            f"approval:{order_id}:{ticket_id}",
            status="pending"
        )

    # Missing item: refund to card at meal price (R3)
    if ticket_type == "missing_item":
        if meal_price is None:
            # Missing required meal_price; should not happen if handler read it, but fallback
            return _notify_lead_decision(["R8"], "Missing meal price for missing item; notify care lead.", status="open")
        amount = _money(meal_price)
        if amount <= 0:
            return _no_money_decision(["R3"], "Missing item refund amount is zero; no money moved.", status="solved",
                                      reply_text="We've noted your missing item. The Larkspur Pantry team", amount=0.0)
        # Change order R12: requests opened at or after change_effective_from
        request_time = facts.get("opened_at") or facts.get("now")
        change_effective_from = config.get("change_effective_from")
        if change_effective_from and dates.on_or_after(request_time, change_effective_from):
            # New rules: missing-item refunds over 20.00 EUR require Aoife's approval in #accounts
            if amount > config.get("missing_item_approval_threshold_eur", 20.0):
                return _request_approval_decision(
                    ["R3", "R12"],
                    "Missing item refund over 20 EUR requires Aoife approval in #accounts.",
                    amount,
                    config.get("missing_item_approval_channel", "#accounts"),
                    f"approval:{order_id}:{ticket_id}",
                    status="pending"
                )
            # At or below threshold: no approval needed, continue to refund with R12 cited
            # Approval threshold R9 (old rule for requests before change)
            if amount > config.get("approval_threshold_eur", 50.0):
                return _request_approval_decision(
                    ["R3", "R12", "R9"],
                    "Refund above 50 EUR requires human approval.",
                    amount,
                    "#accounts",
                    f"approval:{order_id}:{ticket_id}",
                    status="pending"
                )
            # Payment degraded R10
            if payment_degraded:
                return _retry_decision(
                    ["R3", "R12", "R10"],
                    "Payments degraded; retry with backoff and queue.",
                    amount,
                    f"refund:{order_id}:{ticket_id}",
                    status="pending"
                )
            return _issue_refund_decision(
                ["R3", "R12"],
                "Missing item refunded to card at meal price.",
                amount,
                f"refund:{order_id}:{ticket_id}",
                status="solved",
                reply_text="We've refunded the missing meal to your card. The Larkspur Pantry team"
            )
        # Approval threshold R9 (old rule for requests before change)
        if amount > config.get("approval_threshold_eur", 50.0):
            return _request_approval_decision(
                ["R3", "R9"],
                "Refund above 50 EUR requires human approval.",
                amount,
                "#accounts",
                f"approval:{order_id}:{ticket_id}",
                status="pending"
            )
        # Payment degraded R10
        if payment_degraded:
            return _retry_decision(
                ["R3", "R10"],
                "Payments degraded; retry with backoff and queue.",
                amount,
                f"refund:{order_id}:{ticket_id}",
                status="pending"
            )
        return _issue_refund_decision(
            ["R3"],
            "Missing item refunded to card at meal price.",
            amount,
            f"refund:{order_id}:{ticket_id}",
            status="solved",
            reply_text="We've refunded the missing meal to your card. The Larkspur Pantry team"
        )

    # Spoiled item: store credit only with photo (R4)
    if ticket_type == "spoiled_item":
        if not has_photo:
            return _ask_for_photo_decision(
                ["R4"],
                "Spoiled item without photo; ask for photo and move no money.",
                status="pending",
                reply_text="Sorry about that! Please send a photo of the spoiled item so we can help. The Larkspur Pantry team"
            )
        if meal_price is None:
            return _notify_lead_decision(["R8"], "Missing meal price for spoiled item; notify care lead.", status="open")
        amount = _money(meal_price)
        if amount <= 0:
            return _no_money_decision(["R4"], "Spoiled item credit amount is zero; no money moved.", status="solved",
                                      reply_text="We've noted your spoiled item. The Larkspur Pantry team", amount=0.0)
        # Approval threshold R9
        if amount > config.get("approval_threshold_eur", 50.0):
            return _request_approval_decision(
                ["R4", "R9"],
                "Store credit above 50 EUR requires human approval.",
                amount,
                "#accounts",
                f"approval:{order_id}:{ticket_id}",
                status="pending"
            )
        # Payment degraded R10
        if payment_degraded:
            return _retry_decision(
                ["R4", "R10"],
                "Payments degraded; retry with backoff and queue.",
                amount,
                f"credit:{order_id}:{ticket_id}",
                status="pending"
            )
        return _issue_credit_decision(
            ["R4"],
            "Spoiled item store credit issued.",
            amount,
            f"credit:{order_id}:{ticket_id}",
            status="solved",
            reply_text="We've added store credit for the spoiled meal. The Larkspur Pantry team"
        )

    # Changes: skip, pause, cancel, address_change, meal_swap
    if ticket_type in ("skip", "pause", "cancel", "address_change", "meal_swap"):
        # Cutoff rule R1 and R2
        if cutoff_passed:
            return _roll_to_next_week_decision(
                ["R1", "R2"],
                "After packing cutoff; change rolls to following week.",
                status="solved",
                reply_text=f"We've applied your {ticket_type.replace('_', ' ')} to next week's box. The Larkspur Pantry team"
            )
        else:
            return _apply_change_decision(
                ["R1"],
                f"Before cutoff; {ticket_type.replace('_', ' ')} applies to this box.",
                status="solved",
                reply_text=f"Your {ticket_type.replace('_', ' ')} is applied. The Larkspur Pantry team"
            )

    # Other ticket types: cannot resolve same day, notify lead (R8)
    return _notify_lead_decision(["R8"], "Cannot resolve same day; notify care lead.", status="open")


def _handle_approval_decided(facts, config):
    # Duplicate check
    if facts.get("already_processed"):
        return _ignore_duplicate_decision(["R10"], "Duplicate approval event; ignore.")

    # Contradiction check
    previous = facts.get("previous_decision")
    if previous is not None and previous != facts.get("decision"):
        # Contradiction: escalate (notify lead)
        return _notify_lead_decision(["R8"], "Contradictory approval decisions; notify care lead.", status="open")

    decision = facts.get("decision")
    target = facts.get("target")
    amount = facts.get("amount")
    order_id = facts.get("order_id")
    ticket_id = facts.get("ticket_id")
    member_id = facts.get("member_id")
    is_office = facts.get("is_office_customer", False)

    # If rejected: close ticket, no money
    if decision == "rejected":
        return _no_money_decision(["R5"], "Approval rejected; no action taken.", status="closed", amount=0.0)

    # Approved: apply the stored action
    if target in ("refund", "credit"):
        # Money action
        if amount is None:
            # Recompute from meal_price if available
            meal_price = facts.get("meal_price")
            if meal_price is not None:
                amount = _money(meal_price)
            else:
                return _notify_lead_decision(["R8"], "Missing amount for approved money action; notify care lead.", status="open")
        amount = _money(amount)
        if amount <= 0:
            return _no_money_decision(["R3", "R4"], "Approved money action amount is zero; no money moved.", status="solved",
                                      reply_text="We've noted your request. The Larkspur Pantry team", amount=0.0)
        if target == "refund":
            return _issue_refund_decision(
                ["R3", "R5"],
                "Approved refund issued.",
                amount,
                f"refund:{order_id}:{ticket_id}",
                status="solved",
                reply_text="We've refunded your request. The Larkspur Pantry team"
            )
        else:  # credit
            return _issue_credit_decision(
                ["R4", "R5"],
                "Approved store credit issued.",
                amount,
                f"credit:{order_id}:{ticket_id}",
                status="solved",
                reply_text="We've added store credit for your request. The Larkspur Pantry team"
            )
    else:
        # Change action (skip, pause, cancel, address_change, meal_swap)
        return _apply_change_decision(
            ["R5"],
            f"Approved {target} applied.",
            status="solved",
            reply_text=f"Your {target.replace('_', ' ')} has been applied. The Larkspur Pantry team"
        )


def _handle_refund_settled(facts, config):
    # Duplicate check
    if facts.get("already_processed"):
        return _ignore_duplicate_decision(["R10"], "Duplicate refund settlement; ignore.")

    refund_status = facts.get("refund_status")
    if refund_status == "settled":
        return _close_ticket_decision(["R10"], "Refund settled; ticket closed.", status="closed")
    else:  # failed
        return _retry_decision(
            ["R10"],
            "Refund failed; retry with backoff.",
            facts.get("amount"),
            f"refund_settled:{facts.get('refund_id')}",
            status="pending"
        )


def _handle_packing_report(facts, config):
    # Duplicate check
    if facts.get("already_processed"):
        return _ignore_duplicate_decision(["R11"], "Duplicate packing report; ignore.")

    week_start = facts.get("week_start")
    now = facts.get("now")
    report_time = config.get("packing_report_time")
    # Parse report time to get hour and minute (assume format "Monday 09:00 Irish time")
    # Simple check: if now is after 09:00 on Monday, it's late
    # Use dates.on_or_after to compare now with report time
    # For simplicity, compare hour portion of now with 09:00
    # But need to handle timezone; assume UTC for now
    if now and report_time:
        # Extract hour and minute from report_time
        import re
        match = re.search(r"(\d{2}):(\d{2})", report_time)
        if match:
            report_hour = int(match.group(1))
            report_minute = int(match.group(2))
            # Parse now
            from datetime import datetime
            now_dt = datetime.strptime(now, "%Y-%m-%dT%H:%M:%SZ")
            # Check if now is Monday and after report time
            if now_dt.weekday() == 0 and (now_dt.hour > report_hour or (now_dt.hour == report_hour and now_dt.minute > report_minute)):
                return _retry_decision(
                    ["R11"],
                    "Packing report is late; retry and notify kitchen lead.",
                    None,
                    f"packing_report:{week_start}",
                    status="pending"
                )
    return _file_report_decision(
        ["R11"],
        "File Monday 09:00 packing report for current week.",
        f"packing_report:{week_start}",
        status="solved"
    )


def decide(facts: dict, config: dict) -> dict:
    """Pure decision function. Branch on facts['kind'] first."""
    kind = facts.get("kind")
    if kind == "ticket.created":
        return _handle_ticket_created(facts, config)
    elif kind == "approval.decided":
        return _handle_approval_decided(facts, config)
    elif kind == "refund.settled":
        return _handle_refund_settled(facts, config)
    elif kind == "schedule.packing_report":
        return _handle_packing_report(facts, config)
    else:
        # Unknown kind: notify lead
        return _notify_lead_decision(["R8"], f"Unknown delivery kind: {kind}", status="open")
