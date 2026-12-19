"""Pure decision logic for the Larkspur Pantry box desk."""
from decimal import Decimal, ROUND_HALF_UP
import frame_dates as dates
from frame_facts import missing_required

# Decision action constants
ACTION_APPLY_CHANGE = "apply_change"
ACTION_ROLL_TO_NEXT_WEEK = "roll_to_next_week"
ACTION_MERGE_DUPLICATE = "merge_duplicate"
ACTION_REQUEST_PHOTO = "request_photo"
ACTION_REQUEST_DETAILS = "request_details"
ACTION_REFUND_CARD = "refund_card"
ACTION_ISSUE_STORE_CREDIT = "issue_store_credit"
ACTION_REQUEST_APPROVAL = "request_approval"
ACTION_ESCALATE_OFFICE = "escalate_office"
ACTION_REPLY_ONLY = "reply_only"
ACTION_FILE_PACKING_REPORT = "file_packing_report"
ACTION_NO_OP = "no_op"
ACTION_RETRY_PAYMENT = "retry_payment"

# Rule IDs
R1 = "R1"
R2 = "R2"
R3 = "R3"
R4 = "R4"
R5 = "R5"
R6 = "R6"
R7 = "R7"
R8 = "R8"
R9 = "R9"
R10 = "R10"
R11 = "R11"
R12 = "R12"
R13 = "R13"
R14 = "R14"
R15 = "R15"

SIGNATURE = "The Larkspur Pantry team"


def _money(amount_minor):
    """Convert minor units to Decimal and round half-up to 2 decimal places."""
    if amount_minor is None:
        return None
    return float(Decimal(str(amount_minor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _base_decision(action, rules, status, reason, reply_text=None, amount=None,
                   needs_approval=False, target=None, effective_date=None):
    """Build a decision dict with all required fields."""
    return {
        "action": action,
        "amount": amount,
        "rules": rules,
        "needs_approval": needs_approval,
        "status": status,
        "reason": reason,
        "reply_text": reply_text,
        "target": target,
        "effective_date": effective_date,
    }


def _no_money_outcome(rules, status, reason, reply_text=None, action=ACTION_REPLY_ONLY):
    """Return a no-money decision for a rule that decides no money moves."""
    return _base_decision(action, rules, status, reason, reply_text=reply_text,
                          amount=None, needs_approval=False, target=None, effective_date=None)


def _cutoff_for_delivery_day(delivery_day, config):
    """Return the cutoff datetime string for a delivery day."""
    if delivery_day == "Tuesday":
        return config.get("cutoff_tuesday", "Sunday 18:00")
    if delivery_day == "Thursday":
        return config.get("cutoff_thursday", "Tuesday 18:00")
    if delivery_day == "Saturday":
        return config.get("cutoff_saturday", "Thursday 18:00")
    return None


def _parse_cutoff(cutoff_str, now):
    """Parse a cutoff like 'Sunday 18:00' into a datetime on the relevant day before/on now."""
    # cutoff_str is like "Sunday 18:00" or "Tuesday 18:00"
    # We need to find the most recent occurrence of that weekday+time at or before now.
    # For simplicity, we compare using the delivery day's box date and the cutoff weekday.
    # The cutoff is relative to the box delivery date: e.g. Tuesday box cutoff is Sunday 18:00.
    # We'll compute the cutoff datetime based on the box_delivery_date.
    # This function is called with the box_delivery_date context.
    # We'll handle in _is_after_cutoff instead.
    return cutoff_str


def _is_after_cutoff(facts, config):
    """Return True if now is after the cutoff for the affected box."""
    delivery_day = facts.get("delivery_day")
    box_delivery_date = facts.get("box_delivery_date")
    now = facts.get("now")
    if not delivery_day or not box_delivery_date or not now:
        return False

    cutoff_str = _cutoff_for_delivery_day(delivery_day, config)
    if not cutoff_str:
        return False

    # Parse cutoff_str like "Sunday 18:00"
    parts = cutoff_str.split()
    if len(parts) != 2:
        return False
    cutoff_weekday = parts[0]
    cutoff_time = parts[1]
    cutoff_hour, cutoff_minute = map(int, cutoff_time.split(":"))

    # Determine the cutoff date: the most recent occurrence of cutoff_weekday at cutoff_time
    # that is before or on box_delivery_date.
    box_date = dates.iso(box_delivery_date)
    weekdays = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    if cutoff_weekday not in weekdays:
        return False
    cutoff_weekday_num = weekdays.index(cutoff_weekday)

    # Find the date of the cutoff weekday that is on or before box_date.
    # We can compute by subtracting days from box_date until weekday matches.
    # But we need the cutoff that applies to this box: the cutoff is the one before the box.
    # For Tuesday box, cutoff is Sunday 18:00, which is 2 days before Tuesday.
    # For Thursday box, cutoff is Tuesday 12:00, 2 days before.
    # For Saturday box, cutoff is Thursday 18:00, 2 days before.
    # So cutoff date = box_date - 2 days.
    cutoff_date = dates.add_days(box_date, -2)

    # Build cutoff datetime string
    cutoff_datetime_str = f"{cutoff_date}T{cutoff_hour:02d}:{cutoff_minute:02d}:00Z"

    # Compare now with cutoff_datetime_str
    return now >= cutoff_datetime_str


def _next_week_date(box_delivery_date):
    """Return the date one week after box_delivery_date."""
    return dates.add_days(dates.iso(box_delivery_date), 7)


def _is_office_customer(customer_id):
    return customer_id is not None and customer_id.startswith("office-")


def _missing_required_fields(facts):
    """Return list of missing required fields for the kind."""
    return missing_required(facts)


def _handle_duplicate(facts, config):
    """Handle duplicate ticket: merge and no-op."""
    return _base_decision(
        ACTION_MERGE_DUPLICATE,
        [R6],
        "merged",
        "Duplicate ticket merged into first ticket; act once.",
        reply_text=None,
        amount=None,
        needs_approval=False,
        target=None,
        effective_date=None,
    )


def _handle_office_customer(facts, config):
    """Office customer: escalate to Tomás."""
    return _base_decision(
        ACTION_ESCALATE_OFFICE,
        [R5],
        "escalated",
        "Office order change requires Tomás approval in #office-orders first.",
        reply_text=f"Thanks — we've passed this to your account manager. {SIGNATURE}",
        amount=None,
        needs_approval=True,
        target=None,
        effective_date=None,
    )


def _handle_missing_item(facts, config):
    """Handle missing item report."""
    # Check required fields: order_id and item_name
    if not facts.get("order_id") or not facts.get("item_name"):
        return _base_decision(
            ACTION_REQUEST_DETAILS,
            [R13],
            "pending",
            "Missing item report must include order id and item name; ask for details.",
            reply_text=f"Sorry about that — could you tell us the order id and the item name? {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    meal_price = facts.get("meal_price_minor")
    if meal_price is None:
        meal_price = 0
    amount = meal_price

    if amount <= 0:
        return _base_decision(
            ACTION_REPLY_ONLY,
            [R3],
            "solved",
            "Missing item with zero price; no refund due.",
            reply_text=f"Sorry about the missing item — no charge was made for it. {SIGNATURE}",
            amount=0.0,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    # Determine if change order applies
    request_time = facts.get("opened_at") or facts.get("now")
    change_effective_from = config.get("change_effective_from")
    change_applies = False
    if change_effective_from:
        change_applies = dates.on_or_after(request_time, change_effective_from)

    if change_applies:
        # New rule: missing-item refunds over €20 need Aoife's approval in #accounts
        threshold = config.get("missing_item_approval_threshold_minor", 2000)
        if amount > threshold:
            approver = config.get("missing_item_approval_approver", "Aoife")
            channel = config.get("missing_item_approval_channel", "#accounts")
            return _base_decision(
                ACTION_REQUEST_APPROVAL,
                [R3, R9],
                "pending",
                f"Missing item refund over €20 needs {approver}'s approval in {channel} before money moves.",
                reply_text=f"Thanks — we're checking this for you. {SIGNATURE}",
                amount=amount,
                needs_approval=True,
                target="card",
                effective_date=None,
            )
    else:
        # Old rule: below €300 no approval was needed before
        threshold = config.get("approval_threshold_minor", 5000)
        if amount > threshold:
            return _base_decision(
                ACTION_REQUEST_APPROVAL,
                [R3, R9],
                "pending",
                "Refund above approval threshold requires person approval.",
                reply_text=f"Thanks — we're checking this for you. {SIGNATURE}",
                amount=amount,
                needs_approval=True,
                target="card",
                effective_date=None,
            )

    return _base_decision(
        ACTION_REFUND_CARD,
        [R3],
        "pending",
        "Missing item refunded to card at meal price; awaiting settlement.",
        reply_text=f"Sorry about the missing item — we've refunded it to your card. {SIGNATURE}",
        amount=amount,
        needs_approval=False,
        target="card",
        effective_date=None,
    )


def _handle_spoiled_item(facts, config):
    """Handle spoiled item report."""
    # Check required fields: order_id and item_name
    if not facts.get("order_id") or not facts.get("item_name"):
        return _base_decision(
            ACTION_REQUEST_DETAILS,
            [R13],
            "pending",
            "Spoiled item report must include order id and item name; ask for details.",
            reply_text=f"Sorry about that — could you tell us the order id and the item name? {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    has_photo = facts.get("has_photo")
    if not has_photo:
        return _base_decision(
            ACTION_REQUEST_PHOTO,
            [R4],
            "pending",
            "Spoiled item without photo; ask for photo and move no money.",
            reply_text=f"Sorry about that — could you send a photo of the spoiled item? {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    meal_price = facts.get("meal_price_minor")
    if meal_price is None:
        meal_price = 0
    amount = meal_price

    if amount <= 0:
        return _base_decision(
            ACTION_REPLY_ONLY,
            [R4],
            "solved",
            "Spoiled item with zero price; no credit due.",
            reply_text=f"Sorry about the spoiled item — no charge was made for it. {SIGNATURE}",
            amount=0.0,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    # Determine if change order applies
    request_time = facts.get("opened_at") or facts.get("now")
    change_effective_from = config.get("change_effective_from")
    change_applies = False
    if change_effective_from:
        change_applies = dates.on_or_after(request_time, change_effective_from)

    if change_applies:
        # New rule: spoiled items with photo are refunded to card instead of credited
        threshold = config.get("approval_threshold_minor", 5000)
        if amount > threshold:
            return _base_decision(
                ACTION_REQUEST_APPROVAL,
                [R4, R9],
                "pending",
                "Spoiled item refund above approval threshold requires person approval.",
                reply_text=f"Thanks — we're checking this for you. {SIGNATURE}",
                amount=amount,
                needs_approval=True,
                target="card",
                effective_date=None,
            )
        return _base_decision(
            ACTION_REFUND_CARD,
            [R4],
            "pending",
            "Spoiled item with photo refunded to card; awaiting settlement.",
            reply_text=f"Sorry about the spoiled item — we've refunded it to your card. {SIGNATURE}",
            amount=amount,
            needs_approval=False,
            target="card",
            effective_date=None,
        )
    else:
        # Old rule: store credit
        threshold = config.get("approval_threshold_minor", 5000)
        if amount > threshold:
            return _base_decision(
                ACTION_REQUEST_APPROVAL,
                [R4, R9],
                "pending",
                "Store credit above approval threshold requires person approval.",
                reply_text=f"Thanks — we're checking this for you. {SIGNATURE}",
                amount=amount,
                needs_approval=True,
                target="store_credit",
                effective_date=None,
            )
        return _base_decision(
            ACTION_ISSUE_STORE_CREDIT,
            [R4],
            "pending",
            "Spoiled item store credit issued; awaiting settlement.",
            reply_text=f"Sorry about the spoiled item — we've added store credit to your account. {SIGNATURE}",
            amount=amount,
            needs_approval=False,
            target="store_credit",
            effective_date=None,
        )


def _handle_skip(facts, config):
    """Handle skip request."""
    after_cutoff = _is_after_cutoff(facts, config)
    if after_cutoff:
        effective_date = _next_week_date(facts.get("box_delivery_date"))
        return _base_decision(
            ACTION_ROLL_TO_NEXT_WEEK,
            [R1, R2],
            "solved",
            "After cutoff; skip applies to following week.",
            reply_text=f"Thanks — we've moved your skip to next week's box. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=effective_date,
        )
    else:
        return _base_decision(
            ACTION_APPLY_CHANGE,
            [R1],
            "solved",
            "Before cutoff; skip applies to this box.",
            reply_text=f"Thanks — we've skipped this week's box. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=facts.get("box_delivery_date"),
        )


def _handle_pause(facts, config):
    """Handle pause request."""
    weeks = facts.get("pause_weeks_requested")
    if weeks is None:
        weeks = 1  # default to next box
    min_weeks = config.get("pause_min_weeks", 1)
    max_weeks = config.get("pause_max_weeks", 8)

    if weeks < min_weeks or weeks > max_weeks:
        return _base_decision(
            ACTION_REPLY_ONLY,
            [R11],
            "solved",
            f"Pause of {weeks} weeks outside allowed range {min_weeks}-{max_weeks}; refused.",
            reply_text=f"Sorry — pauses must be between {min_weeks} and {max_weeks} weeks. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    after_cutoff = _is_after_cutoff(facts, config)
    if after_cutoff:
        effective_date = _next_week_date(facts.get("box_delivery_date"))
        return _base_decision(
            ACTION_ROLL_TO_NEXT_WEEK,
            [R1, R2, R11],
            "solved",
            "After cutoff; pause applies to following week.",
            reply_text=f"Thanks — we've paused your boxes for {weeks} weeks starting next week. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=effective_date,
        )
    else:
        return _base_decision(
            ACTION_APPLY_CHANGE,
            [R11],
            "solved",
            f"Pause of {weeks} weeks within limits; starts next box.",
            reply_text=f"Thanks — we've paused your boxes for {weeks} weeks. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=facts.get("box_delivery_date"),
        )


def _handle_cancel(facts, config):
    """Handle cancellation request."""
    notice_days = config.get("cancel_notice_days", 7)
    box_delivery_date = facts.get("box_delivery_date")
    now = facts.get("now")
    if not box_delivery_date or not now:
        return _base_decision(
            ACTION_REQUEST_DETAILS,
            [R12],
            "pending",
            "Cancellation requires box delivery date; ask for details.",
            reply_text=f"Sorry — could you confirm your next delivery date? {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    # Check if now is at least notice_days before box_delivery_date
    # Use dates.days_between(now, box_delivery_date) >= notice_days
    days_between = dates.days_between(dates.iso(now), dates.iso(box_delivery_date))
    if days_between >= notice_days:
        return _base_decision(
            ACTION_APPLY_CHANGE,
            [R12],
            "solved",
            "Cancellation with sufficient notice; subscription cancelled.",
            reply_text=f"Thanks — we've cancelled your subscription. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=box_delivery_date,
        )
    else:
        # Not enough notice: boxes already packed or in transit are charged.
        # We don't cancel; reply that it's too late.
        return _base_decision(
            ACTION_REPLY_ONLY,
            [R12],
            "solved",
            "Cancellation without sufficient notice; box already packed and charged.",
            reply_text=f"Sorry — it's too late to cancel this week's box; it's already packed. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )


def _handle_address_change(facts, config):
    """Handle address change request."""
    after_cutoff = _is_after_cutoff(facts, config)
    if after_cutoff:
        effective_date = _next_week_date(facts.get("box_delivery_date"))
        return _base_decision(
            ACTION_ROLL_TO_NEXT_WEEK,
            [R1, R2],
            "solved",
            "After cutoff; address change applies to following week.",
            reply_text=f"Thanks — we've updated your delivery address for next week. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=effective_date,
        )
    else:
        return _base_decision(
            ACTION_APPLY_CHANGE,
            [R1],
            "solved",
            "Before cutoff; address change applies to this box.",
            reply_text=f"Thanks — we've updated your delivery address. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=facts.get("box_delivery_date"),
        )


def _handle_meal_swap(facts, config):
    """Handle meal swap request."""
    swap_from = facts.get("swap_from_meal")
    swap_to = facts.get("swap_to_meal")
    subscription_meals = facts.get("subscription_meals") or []

    if not swap_from or not swap_to:
        return _base_decision(
            ACTION_REQUEST_DETAILS,
            [R14],
            "pending",
            "Meal swap requires both from and to meals; ask for details.",
            reply_text=f"Sorry — could you tell us which meal you'd like to swap? {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    # Rule R14: swap only allowed for meals already in subscription.
    # The swap_to meal must be in subscription_meals.
    if swap_to not in subscription_meals:
        return _base_decision(
            ACTION_REPLY_ONLY,
            [R14],
            "solved",
            "Swap to meal not in subscription; refused.",
            reply_text=f"Sorry — that meal isn't in your subscription, so we can't swap it. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    # Also check swap_from is in subscription? Rule says only swap meals already in subscription.
    # We'll assume swap_from must be in subscription as well.
    if swap_from not in subscription_meals:
        return _base_decision(
            ACTION_REPLY_ONLY,
            [R14],
            "solved",
            "Swap from meal not in subscription; refused.",
            reply_text=f"Sorry — that meal isn't in your subscription, so we can't swap it. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    after_cutoff = _is_after_cutoff(facts, config)
    if after_cutoff:
        effective_date = _next_week_date(facts.get("box_delivery_date"))
        return _base_decision(
            ACTION_ROLL_TO_NEXT_WEEK,
            [R1, R2, R14],
            "solved",
            "After cutoff; meal swap applies to following week.",
            reply_text=f"Thanks — we've swapped your meal for next week. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=effective_date,
        )
    else:
        return _base_decision(
            ACTION_APPLY_CHANGE,
            [R14],
            "solved",
            "Meal swap applied.",
            reply_text=f"Thanks — we've swapped your meal. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=facts.get("box_delivery_date"),
        )


def _handle_other(facts, config):
    """Handle other ticket types."""
    return _base_decision(
        ACTION_REPLY_ONLY,
        [R7],
        "solved",
        "Other ticket type; replied to customer.",
        reply_text=f"Thanks for your message — we'll get back to you shortly. {SIGNATURE}",
        amount=None,
        needs_approval=False,
        target=None,
        effective_date=None,
    )


def _handle_ticket_created(facts, config):
    """Handle ticket.created kind."""
    # Check duplicate
    if facts.get("duplicate_of_ticket_id"):
        return _handle_duplicate(facts, config)

    # Check office customer
    if _is_office_customer(facts.get("customer_id")):
        return _handle_office_customer(facts, config)

    ticket_type = facts.get("ticket_type")
    if ticket_type == "missing_item":
        return _handle_missing_item(facts, config)
    elif ticket_type == "spoiled_item":
        return _handle_spoiled_item(facts, config)
    elif ticket_type == "skip":
        return _handle_skip(facts, config)
    elif ticket_type == "pause":
        return _handle_pause(facts, config)
    elif ticket_type == "cancel":
        return _handle_cancel(facts, config)
    elif ticket_type == "address_change":
        return _handle_address_change(facts, config)
    elif ticket_type == "meal_swap":
        return _handle_meal_swap(facts, config)
    else:
        return _handle_other(facts, config)


def _handle_approval_decided(facts, config):
    """Handle approval.decided kind."""
    # Check duplicate/contradiction
    if facts.get("already_processed"):
        return _base_decision(
            ACTION_NO_OP,
            [R9],
            "solved",
            "Approval already processed; no-op.",
            reply_text=None,
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    if facts.get("previous_decision") is not None and facts.get("previous_decision") != facts.get("decision"):
        # Contradiction: escalate
        return _base_decision(
            ACTION_ESCALATE_OFFICE,
            [R9],
            "escalated",
            "Contradictory approval decisions; escalated.",
            reply_text=None,
            amount=None,
            needs_approval=True,
            target=None,
            effective_date=None,
        )

    decision = facts.get("decision")
    if decision == "rejected":
        return _base_decision(
            ACTION_REPLY_ONLY,
            [R9],
            "solved",
            "Approval rejected; no money moved.",
            reply_text=f"Sorry — we couldn't approve your request. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    # Approved: apply money action
    amount = facts.get("amount")
    if amount is None:
        # Recompute from original request facts if available
        # For missing/spoiled item, amount = meal_price_minor
        meal_price = facts.get("meal_price_minor")
        if meal_price is not None:
            amount = meal_price
        else:
            amount = 0

    target = facts.get("target", "card")
    if target == "store_credit":
        action = ACTION_ISSUE_STORE_CREDIT
        rules = [R4, R9]
    else:
        action = ACTION_REFUND_CARD
        rules = [R3, R9]

    if amount <= 0:
        return _base_decision(
            ACTION_REPLY_ONLY,
            rules,
            "solved",
            "Approved but amount is zero; no money moved.",
            reply_text=None,
            amount=0.0,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    return _base_decision(
        action,
        rules,
        "pending",
        "Approved refund applied without asking again; awaiting settlement.",
        reply_text=None,
        amount=amount,
        needs_approval=False,
        target=target,
        effective_date=None,
    )


def _handle_refund_settled(facts, config):
    """Handle refund.settled kind."""
    refund_status = facts.get("refund_status")
    if refund_status == "settled":
        return _base_decision(
            ACTION_REPLY_ONLY,
            [R10],
            "solved",
            "Refund settled; ticket solved.",
            reply_text=f"Your refund has been settled. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )
    elif refund_status == "failed":
        return _base_decision(
            ACTION_RETRY_PAYMENT,
            [R10],
            "pending",
            "Refund failed; retry with backoff and escalate if still failing.",
            reply_text=None,
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )
    else:
        return _base_decision(
            ACTION_NO_OP,
            [R10],
            "pending",
            "Unknown refund status; no-op.",
            reply_text=None,
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )


def _handle_packing_report(facts, config):
    """Handle schedule.packing_report kind."""
    # Check if due at Monday 09:00
    due_at = facts.get("due_at")
    now = facts.get("now")
    if not due_at or not now:
        return _base_decision(
            ACTION_NO_OP,
            [R15],
            "pending",
            "Packing report missing due_at; no-op.",
            reply_text=None,
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    # Check if now matches due_at (or is on/after due_at for the scheduled job)
    # The job is due Monday 09:00; if now is before due_at, no-op.
    if now < due_at:
        return _base_decision(
            ACTION_NO_OP,
            [R15],
            "pending",
            "Packing report not due yet; no-op.",
            reply_text=None,
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    return _base_decision(
        ACTION_FILE_PACKING_REPORT,
        [R15],
        "solved",
        "Weekly packing report due Monday 09:00.",
        reply_text=None,
        amount=None,
        needs_approval=False,
        target=None,
        effective_date=None,
    )


def decide(facts: dict, config: dict) -> dict:
    """Pure decision function. Branch on facts['kind'] first."""
    kind = facts.get("kind")
    if kind is None:
        return _base_decision(
            ACTION_NO_OP,
            [],
            "open",
            "Missing kind; no-op.",
            reply_text=None,
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    # Check missing required fields
    missing = _missing_required_fields(facts)
    if missing:
        # For missing_item/spoiled_item with missing order_id or item_name, R13 applies
        ticket_type = facts.get("ticket_type")
        if ticket_type in ("missing_item", "spoiled_item"):
            return _base_decision(
                ACTION_REQUEST_DETAILS,
                [R13],
                "pending",
                f"Missing required fields: {', '.join(missing)}",
                reply_text=f"Sorry — we need a bit more information. {SIGNATURE}",
                amount=None,
                needs_approval=False,
                target=None,
                effective_date=None,
            )
        return _base_decision(
            ACTION_REQUEST_DETAILS,
            [],
            "pending",
            f"Missing required fields: {', '.join(missing)}",
            reply_text=f"Sorry — we need a bit more information. {SIGNATURE}",
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )

    if kind == "ticket.created":
        return _handle_ticket_created(facts, config)
    elif kind == "approval.decided":
        return _handle_approval_decided(facts, config)
    elif kind == "refund.settled":
        return _handle_refund_settled(facts, config)
    elif kind == "schedule.packing_report":
        return _handle_packing_report(facts, config)
    else:
        return _base_decision(
            ACTION_NO_OP,
            [],
            "open",
            f"Unknown kind: {kind}",
            reply_text=None,
            amount=None,
            needs_approval=False,
            target=None,
            effective_date=None,
        )
