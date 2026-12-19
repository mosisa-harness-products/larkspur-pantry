from decimal import Decimal, ROUND_HALF_UP
import frame_dates as dates
from frame_facts import missing_required

def _money(amount_minor):
    if amount_minor is None:
        return None
    return float(Decimal(str(amount_minor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

def _no_money_outcome(rules, reason, status=None, reply_template=None):
    return {
        "action": "no_action",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "target_week_start": None,
        "reply_template": reply_template,
    }

def _reply_only(rules, reason, status=None, reply_template=None):
    return {
        "action": "reply_only",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "target_week_start": None,
        "reply_template": reply_template,
    }

def _escalate(rules, reason, status="pending", reply_template="escalated"):
    return {
        "action": "escalate",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "target_week_start": None,
        "reply_template": reply_template,
    }

def _request_approval(rules, amount_minor, reason, status="pending", reply_template="pending_approval"):
    return {
        "action": "request_approval",
        "amount": _money(amount_minor),
        "rules": rules,
        "needs_approval": True,
        "status": status,
        "reason": reason,
        "target_week_start": None,
        "reply_template": reply_template,
    }

def _apply_change(rules, target_week_start, reason, status="solved", reply_template=None):
    return {
        "action": "apply_change",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "target_week_start": target_week_start,
        "reply_template": reply_template,
    }

def _issue_refund(rules, amount_minor, reason, status="solved", reply_template="refund_issued"):
    return {
        "action": "issue_refund",
        "amount": _money(amount_minor),
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "target_week_start": None,
        "reply_template": reply_template,
    }

def _issue_credit(rules, amount_minor, reason, status="solved", reply_template="credit_issued"):
    return {
        "action": "issue_credit",
        "amount": _money(amount_minor),
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "target_week_start": None,
        "reply_template": reply_template,
    }

def _merge_ticket(rules, reason, status="closed", reply_template="duplicate_merged"):
    return {
        "action": "merge_ticket",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "target_week_start": None,
        "reply_template": reply_template,
    }

def _ignore_duplicate(rules, reason):
    return {
        "action": "ignore_duplicate",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": None,
        "reason": reason,
        "target_week_start": None,
        "reply_template": None,
    }

def _file_report(rules, reason):
    return {
        "action": "file_report",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": None,
        "reason": reason,
        "target_week_start": None,
        "reply_template": None,
    }

def _ticket_created(facts, config):
    # Duplicate ticket handling first
    if facts.get("duplicate_of_ticket_id"):
        return _merge_ticket(["R4"], "Duplicate complaint merged into first ticket; act once.")

    ticket_type = facts.get("ticket_type")
    is_office = facts.get("is_office_customer", False)
    amount_minor = facts.get("amount_minor")
    meal_price_minor = facts.get("meal_price_minor")
    weeks_requested = facts.get("weeks_requested")
    target_week_start = facts.get("target_week_start")
    cutoff_passed = facts.get("cutoff_passed", False)
    payments_error = facts.get("payments_error", False)

    # Office customer rule R3 overrides everything for changes and refunds/credits
    if is_office:
        # Any refund or change on an office order needs approval
        if ticket_type in ("skip", "pause", "cancel", "address_change", "meal_swap", "missing_item", "spoiled_item"):
            # For missing/spoiled, amount is meal price; for changes amount is None
            if ticket_type in ("missing_item", "spoiled_item"):
                amt = amount_minor if amount_minor is not None else meal_price_minor
                return _request_approval(["R3"], amt, "Office order change requires Tomás approval in #office-orders.")
            else:
                return _request_approval(["R3"], None, "Office order change requires Tomás approval in #office-orders.")

    # Payments error rule R10
    if payments_error:
        if ticket_type in ("missing_item", "spoiled_item"):
            return _escalate(["R2", "R10"], "Payments service error; record failure, leave pending, escalate to accounts.", reply_template="pending_approval")
        # For other types, escalate as well
        return _escalate(["R10"], "Payments service error; record failure, leave pending, escalate to accounts.", reply_template="pending_approval")

    # Missing item: refund to card at meal price
    if ticket_type == "missing_item":
        amt = meal_price_minor if meal_price_minor is not None else amount_minor
        if amt is None:
            return _escalate(["R2"], "Missing item amount not provided; escalate to a person.")
        if amt <= 0:
            return _no_money_outcome(["R2"], "Missing item refund amount is zero; no money moved.")
        # R13 change order: requests opened at or after change_effective_from
        request_time = facts.get("opened_at") or facts.get("now")
        if dates.on_or_after(request_time, config.get("change_effective_from")):
            threshold = config.get("missing_item_approval_threshold_minor", 2000)
            if amt > threshold:
                return _request_approval(["R2", "R13"], amt, "Missing item refund over €20 needs Aoife approval in #accounts.")
            if amt > config.get("approval_threshold_minor", 5000):
                return _request_approval(["R2", "R7"], amt, "Refund above 5000 minor units requires human approval.")
            return _issue_refund(["R2", "R13"], amt, "Missing item refunded to card at meal price.")
        else:
            old_threshold = config.get("old_missing_item_approval_threshold_minor", 30000)
            if amt > old_threshold:
                return _request_approval(["R2", "R13"], amt, "Missing item refund above old threshold requires human approval.")
            if amt > config.get("approval_threshold_minor", 5000):
                return _request_approval(["R2", "R7"], amt, "Refund above 5000 minor units requires human approval.")
            return _issue_refund(["R2", "R13"], amt, "Missing item refunded to card at meal price.")

    # Spoiled item: refund to card with photo after change, credit before
    if ticket_type == "spoiled_item":
        has_photo = facts.get("has_photo", False)
        if not has_photo:
            return _reply_only(["R2"], "Spoiled item without photo: ask for photo, move no money.", status="pending", reply_template="request_photo")
        amt = meal_price_minor if meal_price_minor is not None else amount_minor
        if amt is None:
            return _escalate(["R2"], "Spoiled item amount not provided; escalate to a person.")
        if amt <= 0:
            return _no_money_outcome(["R2"], "Spoiled item amount is zero; no money moved.")
        request_time = facts.get("opened_at") or facts.get("now")
        if dates.on_or_after(request_time, config.get("change_effective_from")):
            if amt > config.get("approval_threshold_minor", 5000):
                return _request_approval(["R2", "R7"], amt, "Refund above 5000 minor units requires human approval.")
            return _issue_refund(["R2"], amt, "Spoiled item refunded to card with photo.")
        else:
            if amt > config.get("approval_threshold_minor", 5000):
                return _request_approval(["R2", "R7"], amt, "Credit above 5000 minor units requires human approval.")
            return _issue_credit(["R2"], amt, "Spoiled item credit issued with photo.")

    # Pause/skip week cap R8
    if ticket_type in ("pause", "skip"):
        if weeks_requested is not None and weeks_requested > config.get("max_pause_skip_weeks", 4):
            return _escalate(["R8"], "Pause request exceeds 4-week cap; escalate to a person.")

    # Change horizon R9
    if ticket_type in ("skip", "pause", "cancel", "address_change", "meal_swap"):
        if target_week_start is not None:
            now = facts.get("now")
            if now is not None:
                # Check if target_week_start is more than 8 weeks ahead
                horizon_weeks = config.get("max_change_horizon_weeks", 8)
                horizon_date = dates.add_months(dates.iso(now), 0)  # placeholder, need proper week calculation
                # Use days: 8 weeks = 56 days
                if dates.days_between(dates.iso(now), target_week_start) > horizon_weeks * 7:
                    return _escalate(["R9"], "Change more than 8 weeks ahead; escalate to a person.")

    # Changes: apply with cutoff rollover R1 and R6
    if ticket_type in ("skip", "pause", "cancel", "address_change", "meal_swap"):
        # Determine target week
        if target_week_start is None:
            # If no target week, we can't apply; escalate
            return _escalate(["R1"], "Change request missing target week; escalate to a person.")
        
        if cutoff_passed:
            # Roll to following week per R6
            # Need to compute following week start (add 7 days)
            rolled_week = dates.add_days(target_week_start, 7)
            return _apply_change(["R1", "R6"], rolled_week, "After cutoff, change rolls to following week automatically.", reply_template="skip_rolled" if ticket_type == "skip" else "change_rolled")
        else:
            return _apply_change(["R1"], target_week_start, "Change before cutoff applies to this week.", reply_template="skip_confirmed" if ticket_type == "skip" else "change_confirmed")

    # Other ticket types
    return _reply_only(["R5"], "Reply signed 'The Larkspur Pantry team', short and warm.", status="solved", reply_template="other_reply")

def _approval_decided(facts, config):
    # Duplicate check
    if facts.get("already_processed"):
        return _ignore_duplicate(["R11"], "Duplicate approval event ignored; record once.")
    
    previous = facts.get("previous_decision")
    decision = facts.get("decision")
    if previous is not None and previous != decision:
        # Contradiction: escalate
        return _escalate(["R7"], "Contradictory approval decisions; escalate to a person.", status="pending", reply_template="escalated")

    amount_minor = facts.get("amount_minor")
    member_id = facts.get("member_id")
    target = facts.get("target")
    subject_id = facts.get("subject_id")
    ticket_type = facts.get("ticket_type")
    is_office = facts.get("is_office_customer", False)

    if decision == "rejected":
        return _reply_only(["R7"], "Approval rejected; no money moved.", status="closed", reply_template="approval_rejected")

    if decision == "approved":
        # Determine action based on ticket_type or stored context
        # If amount_minor is present and > 0, it's a money action
        if amount_minor is not None and amount_minor > 0:
            # Check if office customer
            if is_office:
                # Office orders: still apply money action after approval
                if ticket_type == "missing_item":
                    return _issue_refund(["R3", "R7"], amount_minor, "Approved refund applied to office order.")
                elif ticket_type == "spoiled_item":
                    return _issue_credit(["R3", "R7"], amount_minor, "Approved credit applied to office order.")
                else:
                    return _issue_refund(["R3", "R7"], amount_minor, "Approved money action applied.")
            else:
                if ticket_type == "missing_item":
                    return _issue_refund(["R2", "R7"], amount_minor, "Approved refund applied.")
                elif ticket_type == "spoiled_item":
                    return _issue_credit(["R2", "R7"], amount_minor, "Approved credit applied.")
                else:
                    return _issue_refund(["R2", "R7"], amount_minor, "Approved money action applied.")
        else:
            # Change action (no money)
            if ticket_type in ("skip", "pause", "cancel", "address_change", "meal_swap"):
                target_week_start = facts.get("target_week_start")
                return _apply_change(["R3", "R7"], target_week_start, "Approved change applied.", reply_template="change_confirmed")
            else:
                return _reply_only(["R7"], "Approval approved but no action specified.", status="solved", reply_template="approval_approved")

    # Unknown decision
    return _escalate(["R7"], "Unknown approval decision; escalate to a person.", status="pending", reply_template="escalated")

def _refund_settled(facts, config):
    # Duplicate settlement check
    if facts.get("already_processed"):
        return _ignore_duplicate(["R11"], "Duplicate settlement webhook for same ticket ignored; record once.")
    
    # Record settlement; no money movement here (already settled)
    return _ignore_duplicate(["R11"], "Duplicate settlement webhook for same ticket ignored; record once.")

def _schedule_packing_report(facts, config):
    return _file_report(["R12"], "Weekly packing report filed with kitchen.")

def decide(facts: dict, config: dict) -> dict:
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
        return _escalate(["R5"], f"Unknown delivery kind: {kind}", status="pending", reply_template="escalated")
