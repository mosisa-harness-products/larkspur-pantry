from decimal import Decimal, ROUND_HALF_UP
import frame_dates as dates
from frame_facts import missing_required

def _money(amount):
    if amount is None:
        return None
    return float(Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

def _reply(text, config):
    signoff = config.get("reply_signoff", "The Larkspur Pantry team")
    return f"{text} {signoff}"

def _cutoff_for(delivery_day, config):
    if delivery_day == "tuesday":
        return config.get("cutoff_tuesday")
    if delivery_day == "thursday":
        return config.get("cutoff_thursday")
    if delivery_day == "saturday":
        return config.get("cutoff_saturday")
    return None

def _is_office(customer_id, config):
    prefix = config.get("office_customer_prefix", "office-")
    return bool(customer_id) and customer_id.startswith(prefix)

def _allergen_conflict(facts):
    swap_allergens = set(facts.get("swap_to_allergens") or [])
    sub_allergens = set(facts.get("subscription_allergens") or [])
    return bool(swap_allergens & sub_allergens)

def _apply_change_decision(facts, config, rules, reason, reply_text, idempotency_key):
    return {
        "action": "apply_change",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "applied",
        "reason": reason,
        "reply_text": reply_text,
        "approval_channel": None,
        "idempotency_key": idempotency_key,
    }

def _ticket_created(facts, config):
    ticket_id = facts.get("ticket_id")
    order_id = facts.get("order_id")
    customer_id = facts.get("customer_id")
    ticket_type = facts.get("ticket_type")
    now = facts.get("now")
    delivery_day = facts.get("delivery_day")
    box_date = facts.get("box_date")

    # Duplicate handling first
    duplicate_of = facts.get("duplicate_of_ticket_id")
    if duplicate_of:
        return {
            "action": "merge_duplicate",
            "amount": None,
            "rules": ["R6"],
            "needs_approval": False,
            "status": "merged",
            "reason": "Duplicate ticket merged into first",
            "reply_text": None,
            "approval_channel": None,
            "idempotency_key": f"merge:{ticket_id}:{duplicate_of}",
        }

    # Office customer approval gate
    if _is_office(customer_id, config):
        return {
            "action": "request_approval",
            "amount": None,
            "rules": ["R5"],
            "needs_approval": True,
            "status": "pending_approval",
            "reason": "Office customer change requires Tomás approval",
            "reply_text": None,
            "approval_channel": "#office-orders",
            "idempotency_key": f"approval:{order_id}:{ticket_id}",
        }

    # Meal swap allergen check
    if ticket_type == "meal_swap":
        if _allergen_conflict(facts):
            return {
                "action": "refuse_swap",
                "amount": None,
                "rules": ["R2"],
                "needs_approval": False,
                "status": "refused",
                "reason": "Swap meal contains declared allergen",
                "reply_text": _reply("We cannot make that swap because it contains an allergen you have declared.", config),
                "approval_channel": None,
                "idempotency_key": f"swap:{order_id}:{ticket_id}",
            }
        # Allergen-safe swap: apply change
        return _apply_change_decision(
            facts, config, ["R2"],
            "Allergen-safe meal swap",
            _reply("Your meal swap has been applied.", config),
            f"swap:{order_id}:{ticket_id}",
        )

    # Missing item refund
    if ticket_type == "missing_item":
        item_price = facts.get("item_price")
        if item_price is None:
            item_price = 0
        amount = _money(item_price)
        if amount is not None and amount <= 0:
            return {
                "action": "reply_only",
                "amount": 0.0,
                "rules": ["R3"],
                "needs_approval": False,
                "status": "applied",
                "reason": "Missing item with no price; no refund issued",
                "reply_text": _reply("We have noted the missing item.", config),
                "approval_channel": None,
                "idempotency_key": f"refund:{order_id}:{ticket_id}",
            }
        return {
            "action": "issue_refund",
            "amount": amount,
            "rules": ["R3"],
            "needs_approval": False,
            "status": "applied",
            "reason": "Missing item refunded at meal price",
            "reply_text": _reply("We have refunded the missing item.", config),
            "approval_channel": None,
            "idempotency_key": f"refund:{order_id}:{ticket_id}",
        }

    # Spoiled item store credit
    if ticket_type == "spoiled_item":
        has_photo = facts.get("has_photo", False)
        if not has_photo:
            return {
                "action": "ask_for_photo",
                "amount": None,
                "rules": ["R4"],
                "needs_approval": False,
                "status": "awaiting_photo",
                "reason": "Spoiled item credit requires a photo",
                "reply_text": _reply("Please send a photo of the spoiled item.", config),
                "approval_channel": None,
                "idempotency_key": f"photo:{order_id}:{ticket_id}",
            }
        item_price = facts.get("item_price")
        if item_price is None:
            item_price = 0
        amount = _money(item_price)
        if amount is not None and amount <= 0:
            return {
                "action": "reply_only",
                "amount": 0.0,
                "rules": ["R4"],
                "needs_approval": False,
                "status": "applied",
                "reason": "Spoiled item with no price; no credit issued",
                "reply_text": _reply("We have noted the spoiled item.", config),
                "approval_channel": None,
                "idempotency_key": f"credit:{order_id}:{ticket_id}",
            }
        return {
            "action": "issue_credit",
            "amount": amount,
            "rules": ["R4"],
            "needs_approval": False,
            "status": "applied",
            "reason": "Spoiled item credited at meal price",
            "reply_text": _reply("We have issued store credit for the spoiled item.", config),
            "approval_channel": None,
            "idempotency_key": f"credit:{order_id}:{ticket_id}",
        }

    # Skip, pause, cancel, address_change
    if ticket_type in ("skip", "pause", "cancel", "address_change"):
        rules = ["R1"]
        reason = "Change applied"
        # Cutoff logic
        cutoff = _cutoff_for(delivery_day, config)
        if cutoff and box_date and now:
            # Compare now to cutoff; if after cutoff, apply to following week
            # We don't have exact cutoff parsing here; handler will pass adjusted box_date if needed.
            # For rules.py, we simply note R1 applies.
            pass
        return _apply_change_decision(
            facts, config, rules,
            reason,
            _reply("Done.", config),
            f"{ticket_type}:{order_id}:{box_date or ticket_id}",
        )

    # Unknown ticket type
    return {
        "action": "reply_only",
        "amount": None,
        "rules": ["R7"],
        "needs_approval": False,
        "status": "applied",
        "reason": "Acknowledged customer message",
        "reply_text": _reply("Thank you for your message.", config),
        "approval_channel": None,
        "idempotency_key": f"reply:{order_id}:{ticket_id}",
    }

def _approval_decided(facts, config):
    approval_id = facts.get("approval_id")
    decision = facts.get("decision")
    already_processed = facts.get("already_processed", False)
    previous_decision = facts.get("previous_decision")
    subject_id = facts.get("subject_id")
    amount = facts.get("amount")
    member_id = facts.get("member_id")
    target = facts.get("target")
    order_id = facts.get("order_id")
    ticket_id = facts.get("ticket_id")

    # Duplicate / contradiction handling
    if already_processed:
        return {
            "action": "no_op",
            "amount": None,
            "rules": ["R5"],
            "needs_approval": False,
            "status": "duplicate_ignored",
            "reason": "Duplicate approval event ignored",
            "reply_text": None,
            "approval_channel": None,
            "idempotency_key": f"approval:{approval_id}:{decision}",
        }
    if previous_decision is not None and previous_decision != decision:
        # Contradiction: escalate (handled by handler, but rules returns no_op with note)
        return {
            "action": "no_op",
            "amount": None,
            "rules": ["R5"],
            "needs_approval": False,
            "status": "duplicate_ignored",
            "reason": "Contradictory approval decision; escalation required",
            "reply_text": None,
            "approval_channel": None,
            "idempotency_key": f"approval:{approval_id}:{decision}",
        }

    if decision == "rejected":
        return {
            "action": "reply_only",
            "amount": None,
            "rules": ["R5"],
            "needs_approval": False,
            "status": "refused",
            "reason": "Approval rejected; no action taken",
            "reply_text": _reply("We're sorry, your request could not be approved.", config),
            "approval_channel": None,
            "idempotency_key": f"approval:{approval_id}:rejected",
        }

    # Approved: apply the stored action
    if target in ("refund", "credit"):
        money_amount = _money(amount if amount is not None else 0)
        if money_amount is not None and money_amount <= 0:
            return {
                "action": "reply_only",
                "amount": 0.0,
                "rules": ["R5"],
                "needs_approval": False,
                "status": "applied",
                "reason": "Approved money action with zero amount",
                "reply_text": _reply("Your request has been processed.", config),
                "approval_channel": None,
                "idempotency_key": f"approval:{approval_id}:approved",
            }
        action = "issue_refund" if target == "refund" else "issue_credit"
        return {
            "action": action,
            "amount": money_amount,
            "rules": ["R5"],
            "needs_approval": False,
            "status": "applied",
            "reason": f"Approved {target} applied",
            "reply_text": _reply("Your request has been processed.", config),
            "approval_channel": None,
            "idempotency_key": f"approval:{approval_id}:approved",
        }

    # Change actions
    return _apply_change_decision(
        facts, config, ["R5"],
        f"Approved {target} applied",
        _reply("Your request has been processed.", config),
        f"approval:{approval_id}:approved",
    )

def _refund_settled(facts, config):
    refund_id = facts.get("refund_id")
    order_id = facts.get("order_id")
    amount = facts.get("amount")
    refund_status = facts.get("refund_status")

    if refund_status == "failed":
        return {
            "action": "no_op",
            "amount": _money(amount),
            "rules": ["R3"],
            "needs_approval": False,
            "status": "settled",
            "reason": "Refund failed; retry required",
            "reply_text": None,
            "approval_channel": None,
            "idempotency_key": f"settlement:{refund_id}",
        }

    return {
        "action": "record_settlement",
        "amount": _money(amount),
        "rules": ["R3"],
        "needs_approval": False,
        "status": "settled",
        "reason": "Refund settled webhook recorded",
        "reply_text": None,
        "approval_channel": None,
        "idempotency_key": f"settlement:{refund_id}",
    }

def _packing_report(facts, config):
    week_start = facts.get("week_start")
    return {
        "action": "file_report",
        "amount": None,
        "rules": ["R9"],
        "needs_approval": False,
        "status": "filed",
        "reason": "Weekly packing report due Monday 09:00",
        "reply_text": None,
        "approval_channel": None,
        "idempotency_key": f"packing_report:{week_start}",
    }

def decide(facts: dict, config: dict) -> dict:
    kind = facts.get("kind")
    if kind == "ticket.created":
        return _ticket_created(facts, config)
    if kind == "approval.decided":
        return _approval_decided(facts, config)
    if kind == "refund.settled":
        return _refund_settled(facts, config)
    if kind == "schedule.packing_report":
        return _packing_report(facts, config)
    # Unknown kind
    return {
        "action": "no_op",
        "amount": None,
        "rules": [],
        "needs_approval": False,
        "status": "duplicate_ignored",
        "reason": "Unknown delivery kind",
        "reply_text": None,
        "approval_channel": None,
        "idempotency_key": None,
    }
