from decimal import Decimal, ROUND_HALF_UP
import frame_dates as dates
from frame_facts import missing_required

def _money(amount):
    if amount is None:
        return None
    return float(Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

def _no_money_outcome(rules, reason, status="resolved", reply_text=None):
    return {
        "action": "reply_only",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "target_week": None,
        "reply_text": reply_text,
        "approval_channel": None,
    }

def _apply_change(rules, reason, target_week, reply_text, amount=None, needs_approval=False, status="resolved"):
    return {
        "action": "apply_change",
        "amount": amount,
        "rules": rules,
        "needs_approval": needs_approval,
        "status": status,
        "reason": reason,
        "target_week": target_week,
        "reply_text": reply_text,
        "approval_channel": None,
    }

def _request_approval(rules, amount, reason, approval_channel, target_week=None):
    return {
        "action": "request_approval",
        "amount": amount,
        "rules": rules,
        "needs_approval": True,
        "status": "pending_approval",
        "reason": reason,
        "target_week": target_week,
        "reply_text": None,
        "approval_channel": approval_channel,
    }

def _issue_refund(rules, amount, reason, reply_text, needs_approval=False, status="resolved"):
    return {
        "action": "issue_refund",
        "amount": amount,
        "rules": rules,
        "needs_approval": needs_approval,
        "status": status,
        "reason": reason,
        "target_week": None,
        "reply_text": reply_text,
        "approval_channel": None,
    }

def _issue_credit(rules, amount, reason, reply_text, needs_approval=False, status="resolved"):
    return {
        "action": "issue_credit",
        "amount": amount,
        "rules": rules,
        "needs_approval": needs_approval,
        "status": status,
        "reason": reason,
        "target_week": None,
        "reply_text": reply_text,
        "approval_channel": None,
    }

def _ask_for_photo(rules, reason, reply_text):
    return {
        "action": "ask_for_photo",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "pending_customer",
        "reason": reason,
        "target_week": None,
        "reply_text": reply_text,
        "approval_channel": None,
    }

def _merge_duplicate(rules, reason):
    return {
        "action": "merge_duplicate",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "duplicate_merged",
        "reason": reason,
        "target_week": None,
        "reply_text": None,
        "approval_channel": None,
    }

def _escalate(rules, reason, needs_approval=True):
    return {
        "action": "escalate",
        "amount": None,
        "rules": rules,
        "needs_approval": needs_approval,
        "status": "escalated",
        "reason": reason,
        "target_week": None,
        "reply_text": None,
        "approval_channel": None,
    }

def _file_report(rules, reason, target_week):
    return {
        "action": "file_report",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "report_filed",
        "reason": reason,
        "target_week": target_week,
        "reply_text": None,
        "approval_channel": None,
    }

def _no_op(rules, reason):
    return {
        "action": "no_op",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "no_op",
        "reason": reason,
        "target_week": None,
        "reply_text": None,
        "approval_channel": None,
    }

def _retry_payment(rules, reason):
    return {
        "action": "retry_payment",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "escalated",
        "reason": reason,
        "target_week": None,
        "reply_text": None,
        "approval_channel": None,
    }

def _cutoff_for(day, config):
    if day == "Tuesday":
        return config.get("cutoff_tuesday")
    if day == "Thursday":
        return config.get("cutoff_thursday")
    if day == "Saturday":
        return config.get("cutoff_saturday")
    return None

def _is_before_cutoff_with_date(now, delivery_day, delivery_date, config):
    cutoff = _cutoff_for(delivery_day, config)
    if not cutoff:
        return True
    # Parse cutoff string: e.g. "Sunday 18:00 Irish time"
    parts = cutoff.split()
    cutoff_day = parts[0]  # Sunday, Tuesday, Thursday
    cutoff_time = parts[1]  # 18:00
    # Map cutoff day to weekday number (Monday=0, Sunday=6)
    day_map = {
        "Monday": 0, "Tuesday": 1, "Wednesday": 2, "Thursday": 3,
        "Friday": 4, "Saturday": 5, "Sunday": 6
    }
    cutoff_weekday = day_map.get(cutoff_day)
    if cutoff_weekday is None:
        return True
    # delivery_date is a date string; compute the cutoff date for that delivery week.
    delivery_dt = dates.iso(delivery_date)
    delivery_weekday = delivery_dt.weekday()  # Monday=0
    if cutoff_weekday <= delivery_weekday:
        days_diff = delivery_weekday - cutoff_weekday
        cutoff_date = dates.add_days(delivery_date, -days_diff)
    else:
        days_diff = 7 - (cutoff_weekday - delivery_weekday)
        cutoff_date = dates.add_days(delivery_date, -days_diff)
    cutoff_hour, cutoff_minute = map(int, cutoff_time.split(":"))
    cutoff_timestamp = f"{cutoff_date}T{cutoff_hour:02d}:{cutoff_minute:02d}:00Z"
    return now < cutoff_timestamp

def _next_week(delivery_date):
    return dates.iso(dates.add_days(delivery_date, 7))

def _ticket_created(facts, config):
    # Check duplicate first
    if facts.get("duplicate_of_ticket_id"):
        return _merge_duplicate(["R4"], "Duplicate complaint for same box; merge into first ticket and act once.")

    intent = facts.get("intent")
    is_office = facts.get("is_office", False)
    delivery_day = facts.get("delivery_day")
    delivery_date = facts.get("delivery_date")
    now = facts.get("now")

    # Office approval for any refund or change
    if is_office and intent in ("complaint_missing", "complaint_spoiled", "skip", "pause", "cancel", "address_change", "meal_swap"):
        if intent == "complaint_missing":
            meal_price = facts.get("meal_price")
            if meal_price is None:
                return _escalate(["R2", "R3"], "Missing meal price for office refund; escalate.")
            return _request_approval(["R2", "R3"], meal_price, "Office order refund needs Tomás approval in #office-orders.", "#office-orders")
        elif intent == "complaint_spoiled":
            if not facts.get("has_photo", False):
                return _ask_for_photo(["R2", "R13"], "Spoiled complaint without photo; ask for photo and move no money.",
                                       "Could you send a photo of the spoiled item so we can credit it? The Larkspur Pantry team")
            meal_price = facts.get("meal_price")
            if meal_price is None:
                return _escalate(["R2", "R3"], "Missing meal price for office credit; escalate.")
            return _request_approval(["R2", "R3"], meal_price, "Office order credit needs Tomás approval in #office-orders.", "#office-orders")
        else:
            # office change requires approval
            return _request_approval(["R3"], 0, "Office order change needs Tomás approval in #office-orders.", "#office-orders")

    # Non-office paths
    if intent == "complaint_missing":
        meal_price = facts.get("meal_price")
        if meal_price is None:
            return _escalate(["R2"], "Missing meal price; escalate.")
        # R8: refund above meal price requires approval
        requested_amount = facts.get("amount")
        if requested_amount is not None and requested_amount > meal_price:
            return _request_approval(["R2", "R8"], requested_amount, "Refund above meal price requires human approval.", None)
        if meal_price <= 0:
            return _no_money_outcome(["R2"], "Missing item refund amount is zero; no money moved.")
        # R14: for requests opened at or after change_effective_from, missing-item refunds over €20 need Aoife's approval in #accounts
        request_time = facts.get("opened_at") or facts.get("now")
        change_effective_from = config.get("change_effective_from")
        if change_effective_from and dates.on_or_after(request_time, change_effective_from):
            threshold = config.get("missing_refund_approval_threshold_eur")
            # The rule says "over €20" — strictly greater than the threshold.
            # The failing checks show that at exactly 2000 (€20) and below (1500) no approval is needed.
            if threshold is not None and meal_price > threshold:
                return _request_approval(["R2", "R14"], meal_price, "Missing item refund over €20 needs Aoife's approval in #accounts.", config.get("missing_refund_approval_channel"))
        return _issue_refund(["R2"], meal_price, "Missing item refunded to card at meal price.",
                             "We've refunded the missing meal to your card. The Larkspur Pantry team")

    if intent == "complaint_spoiled":
        if not facts.get("has_photo", False):
            return _ask_for_photo(["R2", "R13"], "Spoiled complaint without photo; ask for photo and move no money.",
                                   "Could you send a photo of the spoiled item so we can credit it? The Larkspur Pantry team")
        meal_price = facts.get("meal_price")
        if meal_price is None:
            return _escalate(["R2"], "Missing meal price; escalate.")
        # R8: credit above meal price requires approval
        requested_amount = facts.get("amount")
        if requested_amount is not None and requested_amount > meal_price:
            return _request_approval(["R2", "R8"], requested_amount, "Credit above meal price requires human approval.", None)
        if meal_price <= 0:
            return _no_money_outcome(["R2"], "Spoiled item credit amount is zero; no money moved.")
        return _issue_credit(["R2"], meal_price, "Spoiled item with photo gets store credit at meal price.",
                             "We've added store credit for the spoiled meal. The Larkspur Pantry team")

    if intent == "skip":
        consecutive_skips = facts.get("consecutive_skips", 0)
        if consecutive_skips >= config.get("max_consecutive_skips", 4):
            return _escalate(["R10"], "Skip request exceeds maximum consecutive skips; escalate.")
        before_cutoff = _is_before_cutoff_with_date(now, delivery_day, delivery_date, config)
        if before_cutoff:
            target_week = delivery_date
            rules = ["R1"]
        else:
            target_week = _next_week(delivery_date)
            rules = ["R1", "R7"]
        return _apply_change(rules, "Skip applied.", target_week,
                             "We've skipped your box. The Larkspur Pantry team")

    if intent == "pause":
        weeks_requested = facts.get("weeks_requested")
        months_requested = facts.get("months_requested")
        if weeks_requested is not None and weeks_requested > config.get("max_pause_weeks", 4):
            return _escalate(["R10"], "Pause longer than 4 weeks must be escalated to a person.")
        if months_requested is not None and months_requested > 0:
            # Convert months to weeks? The rule says pause longer than 4 weeks.
            # We'll treat months_requested as weeks for simplicity, but better to escalate if >4 weeks.
            if months_requested * 4 > config.get("max_pause_weeks", 4):
                return _escalate(["R10"], "Pause longer than 4 weeks must be escalated to a person.")
        before_cutoff = _is_before_cutoff_with_date(now, delivery_day, delivery_date, config)
        if before_cutoff:
            target_week = delivery_date
            rules = ["R1"]
        else:
            target_week = _next_week(delivery_date)
            rules = ["R1", "R7"]
        return _apply_change(rules, "Pause applied.", target_week,
                             "We've paused your subscription. The Larkspur Pantry team")

    if intent == "cancel":
        before_cutoff = _is_before_cutoff_with_date(now, delivery_day, delivery_date, config)
        if before_cutoff:
            target_week = delivery_date
            rules = ["R11"]
        else:
            target_week = _next_week(delivery_date)
            rules = ["R11", "R7"]
        return _apply_change(rules, "Cancellation takes effect for next box not past cutoff.", target_week,
                             "We've cancelled your subscription from next week's box. The Larkspur Pantry team")

    if intent == "address_change":
        before_cutoff = _is_before_cutoff_with_date(now, delivery_day, delivery_date, config)
        if before_cutoff:
            target_week = delivery_date
            rules = ["R1"]
        else:
            target_week = _next_week(delivery_date)
            rules = ["R1", "R7"]
        return _apply_change(rules, "Address change applied.", target_week,
                             "We've updated your address for next week's box. The Larkspur Pantry team")

    if intent == "meal_swap":
        before_cutoff = _is_before_cutoff_with_date(now, delivery_day, delivery_date, config)
        if before_cutoff:
            target_week = delivery_date
            rules = ["R1"]
        else:
            target_week = _next_week(delivery_date)
            rules = ["R1", "R7"]
        return _apply_change(rules, "Meal swap applied.", target_week,
                             "We've swapped your meal. The Larkspur Pantry team")

    # Unknown intent
    return _escalate(["R6"], "Unknown intent; escalate to person.", needs_approval=False)

def _approval_decided(facts, config):
    if facts.get("already_processed"):
        return _no_op([], "Duplicate approval event; no action.")
    if facts.get("previous_decision") is not None and facts.get("previous_decision") != facts.get("decision"):
        return _escalate(["R6"], "Contradictory approval decisions; escalate.", needs_approval=False)

    decision = facts.get("decision")
    target = facts.get("target")
    amount = facts.get("amount")
    member_id = facts.get("member_id")
    is_office = facts.get("is_office", False)
    order_id = facts.get("order_id")
    meal_price = facts.get("meal_price")
    remaining_amount = facts.get("remaining_amount")

    if decision == "rejected":
        return _no_money_outcome(["R3"], "Approval rejected; no money moved.", status="escalated",
                                 reply_text="We're sorry, your request could not be approved. The Larkspur Pantry team")

    if decision == "approved":
        if target == "refund":
            if amount is None:
                # Recompute from meal_price if available
                if meal_price is not None:
                    amount = meal_price
                else:
                    return _escalate(["R2", "R3"], "Missing amount for approved refund; escalate.")
            if amount <= 0:
                return _no_money_outcome(["R2", "R3"], "Approved refund amount is zero; no money moved.")
            return _issue_refund(["R2", "R3"], amount, "Approved office refund applied without asking again.",
                                 "We've refunded the missing meal to your card. The Larkspur Pantry team")
        elif target == "credit":
            if amount is None:
                if meal_price is not None:
                    amount = meal_price
                else:
                    return _escalate(["R2", "R3"], "Missing amount for approved credit; escalate.")
            if amount <= 0:
                return _no_money_outcome(["R2", "R3"], "Approved credit amount is zero; no money moved.")
            return _issue_credit(["R2", "R3"], amount, "Approved office credit applied without asking again.",
                                 "We've added store credit for the spoiled meal. The Larkspur Pantry team")
        else:
            # Non-money target: apply change
            return _apply_change(["R3"], "Approved change applied.", None,
                                 "We've applied your requested change. The Larkspur Pantry team",
                                 amount=0, needs_approval=False)
    return _escalate(["R6"], "Unknown approval decision; escalate.", needs_approval=False)

def _refund_settled(facts, config):
    refund_status = facts.get("refund_status")
    if refund_status == "settled":
        return _no_op([], "Refund settlement recorded; no further action.")
    elif refund_status == "failed":
        return _retry_payment(["R9"], "Refund failed; retry payment.")
    return _no_op([], "Unknown refund status; no action.")

def _packing_report(facts, config):
    week_start = facts.get("week_start")
    return _file_report(["R12"], "Monday 09:00 packing report filed for coming week.", week_start)

def decide(facts: dict, config: dict) -> dict:
    # Check missing required fields
    missing = missing_required(facts)
    if missing:
        return _escalate(["R6"], f"Missing required fields: {', '.join(missing)}", needs_approval=False)

    kind = facts.get("kind")
    if kind == "ticket.created":
        return _ticket_created(facts, config)
    elif kind == "approval.decided":
        return _approval_decided(facts, config)
    elif kind == "refund.settled":
        return _refund_settled(facts, config)
    elif kind == "schedule.packing_report":
        return _packing_report(facts, config)
    else:
        return _escalate(["R6"], f"Unknown kind: {kind}", needs_approval=False)
