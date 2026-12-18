from decimal import Decimal, ROUND_HALF_UP
import frame_dates as dates
from frame_facts import missing_required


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


def _no_money_outcome(rules, reason, status="solved", reply_text=None, idempotency_key=None):
    """Return a no-money decision for a rule that would move money but amount is 0."""
    return {
        "action": "no_op",
        "amount": 0.0,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": reply_text,
        "approval_target": None,
        "idempotency_key": idempotency_key,
    }


def _apply_change(facts, rules, reason, reply_text, idempotency_key, amount=None):
    """Build an apply_change decision."""
    return {
        "action": "apply_change",
        "amount": amount,
        "rules": rules,
        "needs_approval": False,
        "status": "solved",
        "reason": reason,
        "reply_text": reply_text,
        "approval_target": None,
        "idempotency_key": idempotency_key,
    }


def _request_approval(facts, rules, reason, approval_target, idempotency_key, amount=None):
    """Build a request_approval decision."""
    return {
        "action": "request_approval",
        "amount": amount,
        "rules": rules,
        "needs_approval": True,
        "status": "pending",
        "reason": reason,
        "reply_text": None,
        "approval_target": approval_target,
        "idempotency_key": idempotency_key,
    }


def _issue_refund(facts, rules, amount, reason, reply_text, idempotency_key):
    """Build an issue_refund decision."""
    return {
        "action": "issue_refund",
        "amount": _money(amount),
        "rules": rules,
        "needs_approval": False,
        "status": "solved",
        "reason": reason,
        "reply_text": reply_text,
        "approval_target": None,
        "idempotency_key": idempotency_key,
    }


def _issue_credit(facts, rules, amount, reason, reply_text, idempotency_key):
    """Build an issue_credit decision."""
    return {
        "action": "issue_credit",
        "amount": _money(amount),
        "rules": rules,
        "needs_approval": False,
        "status": "solved",
        "reason": reason,
        "reply_text": reply_text,
        "approval_target": None,
        "idempotency_key": idempotency_key,
    }


def _ask_for_photo(facts, rules, reason, reply_text, idempotency_key):
    """Build an ask_for_photo decision."""
    return {
        "action": "ask_for_photo",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "pending",
        "reason": reason,
        "reply_text": reply_text,
        "approval_target": None,
        "idempotency_key": idempotency_key,
    }


def _merge_ticket(facts, rules, reason, idempotency_key):
    """Build a merge_ticket decision."""
    return {
        "action": "merge_ticket",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "merged",
        "reason": reason,
        "reply_text": None,
        "approval_target": None,
        "idempotency_key": idempotency_key,
    }


def _reply_only(facts, rules, reason, reply_text, idempotency_key):
    """Build a reply_only decision."""
    return {
        "action": "reply_only",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "solved",
        "reason": reason,
        "reply_text": reply_text,
        "approval_target": None,
        "idempotency_key": idempotency_key,
    }


def _escalate(facts, rules, reason, idempotency_key):
    """Build an escalate decision."""
    return {
        "action": "escalate",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "escalated",
        "reason": reason,
        "reply_text": None,
        "approval_target": None,
        "idempotency_key": idempotency_key,
    }


def _file_report(facts, rules, reason, idempotency_key):
    """Build a file_report decision."""
    return {
        "action": "file_report",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "filed",
        "reason": reason,
        "reply_text": None,
        "approval_target": None,
        "idempotency_key": idempotency_key,
    }


def _no_op(facts, rules, reason, idempotency_key):
    """Build a no_op decision."""
    return {
        "action": "no_op",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "solved",
        "reason": reason,
        "reply_text": None,
        "approval_target": None,
        "idempotency_key": idempotency_key,
    }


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


def decide(facts: dict, config: dict) -> dict:
    """Pure function implementing every rule in the mold exactly."""
    kind = facts.get("kind")

    # Branch on kind FIRST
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
            f"unknown:{kind}",
        )
