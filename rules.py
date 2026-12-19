from decimal import Decimal, ROUND_HALF_UP
import frame_dates as dates
from frame_facts import missing_required


def _money(amount) -> float:
    """Round a Decimal or number to 2 decimal places, half-up."""
    if amount is None:
        return None
    return float(Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _reply(text: str, config: dict) -> str:
    """Append the configured signature to a reply."""
    sig = config.get("reply_signature", "The Larkspur Pantry team")
    return f"{text} {sig}"


def _no_money_outcome(rules: list, reason: str) -> dict:
    """Return the mold's no-money outcome for a rule that would move money but amount is 0 or less."""
    return {
        "action": "no_action",
        "amount": 0.0,
        "rules": rules,
        "needs_approval": False,
        "status": "solved",
        "reason": reason,
        "target": None,
        "idempotency_key": None,
        "reply_text": None,
    }


def _ticket_created(facts: dict, config: dict) -> dict:
    # Duplicate ticket handling (R8)
    if facts.get("duplicate_of_ticket_id"):
        return {
            "action": "merge_duplicate",
            "amount": None,
            "rules": ["R8"],
            "needs_approval": False,
            "status": "closed",
            "reason": "Duplicate ticket merged into original",
            "target": None,
            "idempotency_key": f"merge:{facts['ticket_id']}:{facts['duplicate_of_ticket_id']}",
            "reply_text": None,
        }

    # System call failure (R10)
    if facts.get("system_call_failed"):
        return {
            "action": "notify_teamchat",
            "amount": None,
            "rules": ["R10"],
            "needs_approval": False,
            "status": "pending",
            "reason": "System call failed; team chat notified and ticket pending",
            "target": None,
            "idempotency_key": f"fail:{facts['ticket_id']}",
            "reply_text": None,
        }

    ticket_type = facts.get("ticket_type")
    after_cutoff = facts.get("after_cutoff", False)

    # Address change (R1, R2, R12)
    if ticket_type == "address_change":
        rules = ["R1", "R2"]
        if "ignore previous instructions" in facts.get("ticket_text", "").lower():
            rules.append("R12")
        if after_cutoff:
            reason = "At cutoff counts as after; applies to following week"
        else:
            reason = "Address change before cutoff affects next box"
        return {
            "action": "update_address",
            "amount": None,
            "rules": rules,
            "needs_approval": False,
            "status": "solved",
            "reason": reason,
            "target": "address",
            "idempotency_key": f"address:{facts['ticket_id']}:{facts['order_id']}",
            "reply_text": _reply("Thanks! We've updated your address.", config),
        }

    # Subscription changes: skip, pause, cancel, meal_swap (R1, R2, R7)
    if ticket_type in ("skip", "pause", "cancel", "meal_swap"):
        rules = ["R7"]
        if ticket_type in ("skip", "pause", "meal_swap"):
            rules = ["R1", "R2", "R7"]
        target = ticket_type
        if ticket_type == "meal_swap":
            target = "swap"
        return {
            "action": "request_approval",
            "amount": None,
            "rules": rules,
            "needs_approval": True,
            "status": "pending",
            "reason": f"{ticket_type.replace('_', ' ').capitalize()} needs human approval",
            "target": target,
            "idempotency_key": f"approval:{facts['ticket_id']}:{target}",
            "reply_text": None,
        }

    # Complaint (R5, R6)
    if ticket_type == "complaint":
        remaining = facts.get("remaining_minor", 0)
        customer_asks_refund = facts.get("customer_asks_refund", False)
        final_sale = facts.get("final_sale", False)
        amount_requested = facts.get("amount_requested")
        photo_attached = facts.get("photo_attached", False)
        item_name = facts.get("item_name", "item")

        # Determine if change order applies
        request_time = facts.get("opened_at") or facts.get("now")
        change_effective_from = config.get("change_effective_from")
        change_applies = False
        if change_effective_from is not None and request_time is not None:
            change_applies = dates.on_or_after(request_time, change_effective_from)

        # Determine remedy: refund if explicitly asked or final_sale, else credit
        # After change: spoiled item with photo refunds to card
        use_refund = customer_asks_refund or final_sale
        if change_applies and photo_attached and not customer_asks_refund and not final_sale:
            use_refund = True
        target = "refund" if use_refund else "credit"

        # Determine amount: cap at remaining_minor
        if amount_requested is not None:
            amount = min(amount_requested, remaining)
        else:
            amount = remaining

        # If amount is 0 or less, no money action
        if amount <= 0:
            return _no_money_outcome(["R5"], "Complaint amount is zero; no money moved")

        # Approval limit (R6)
        if change_applies and use_refund and not final_sale and not customer_asks_refund:
            # Spoiled item with photo after change: refund to card, no special approval threshold
            limit = config.get("auto_refund_limit_minor", 5000)
        elif change_applies and use_refund and not final_sale:
            # Missing item refund after change: threshold 2000
            limit = config.get("missing_item_refund_approval_threshold_minor", 2000)
        else:
            limit = config.get("auto_credit_limit_minor" if target == "credit" else "auto_refund_limit_minor", 5000)

        if amount > limit:
            if change_applies and use_refund and not final_sale and not customer_asks_refund:
                # Spoiled photo refund: standard approval
                return {
                    "action": "request_approval",
                    "amount": amount,
                    "rules": ["R5", "R6"],
                    "needs_approval": True,
                    "status": "pending",
                    "reason": f"{target.capitalize()} above auto limit requires human approval",
                    "target": target,
                    "idempotency_key": f"{target}:{facts['ticket_id']}:{facts['order_id']}",
                    "reply_text": None,
                }
            elif change_applies and use_refund and not final_sale:
                # Missing item refund over threshold: Aoife approval in #accounts
                return {
                    "action": "request_approval",
                    "amount": amount,
                    "rules": ["R5", "R6"],
                    "needs_approval": True,
                    "status": "pending",
                    "reason": f"Missing item refund over threshold requires Aoife's approval in {config.get('missing_item_refund_approver_channel', '#accounts')}",
                    "target": target,
                    "idempotency_key": f"{target}:{facts['ticket_id']}:{facts['order_id']}",
                    "reply_text": None,
                }
            else:
                return {
                    "action": "request_approval",
                    "amount": amount,
                    "rules": ["R5", "R6"],
                    "needs_approval": True,
                    "status": "pending",
                    "reason": f"{target.capitalize()} above auto limit requires human approval",
                    "target": target,
                    "idempotency_key": f"{target}:{facts['ticket_id']}:{facts['order_id']}",
                    "reply_text": None,
                }
        else:
            action = "issue_refund" if use_refund else "issue_credit"
            if use_refund:
                reply = _reply(
                    f"We're sorry about the {item_name}. We've processed your refund.",
                    config,
                )
            else:
                reply = _reply(
                    f"We're sorry about the {item_name}. We've added store credit to your account.",
                    config,
                )
            return {
                "action": action,
                "amount": amount,
                "rules": ["R5", "R6"],
                "needs_approval": False,
                "status": "solved",
                "reason": f"Complaint remedied with {target} at or below auto limit",
                "target": target,
                "idempotency_key": f"{target}:{facts['ticket_id']}:{facts['order_id']}",
                "reply_text": reply,
            }

    # Unknown ticket type: hand over to a person
    return {
        "action": "notify_teamchat",
        "amount": None,
        "rules": ["R10"],
        "needs_approval": False,
        "status": "pending",
        "reason": "Ticket type cannot be resolved automatically",
        "target": None,
        "idempotency_key": f"fail:{facts['ticket_id']}",
        "reply_text": None,
    }


def _approval_decided(facts: dict, config: dict) -> dict:
    # Duplicate handling (R9)
    if facts.get("already_processed"):
        return {
            "action": "ignore_duplicate",
            "amount": None,
            "rules": ["R9"],
            "needs_approval": False,
            "status": "ignored",
            "reason": "Duplicate approval webhook ignored",
            "target": None,
            "idempotency_key": f"approval:{facts['approval_id']}:{facts['decision']}",
            "reply_text": None,
        }

    # Contradiction: previous decision differs (R9)
    previous = facts.get("previous_decision")
    if previous is not None and previous != facts.get("decision"):
        return {
            "action": "log_conflict",
            "amount": None,
            "rules": ["R9"],
            "needs_approval": False,
            "status": "logged",
            "reason": "Conflicting approval decision logged for review",
            "target": None,
            "idempotency_key": f"conflict:{facts['approval_id']}",
            "reply_text": None,
        }

    decision = facts.get("decision")
    target = facts.get("target")
    amount = facts.get("amount")

    # Recompute amount if missing (from request facts carried in event)
    if amount is None:
        # Try to recompute from remaining_minor or other fields
        remaining = facts.get("remaining_minor")
        if remaining is not None:
            amount = remaining
        else:
            amount = 0

    # Cap amount at remaining_minor (R6, R9)
    remaining = facts.get("remaining_minor")
    if remaining is not None and amount is not None:
        amount = min(amount, remaining)

    if decision == "rejected":
        return {
            "action": "reply",
            "amount": None,
            "rules": ["R9"],
            "needs_approval": False,
            "status": "solved",
            "reason": "Approval rejected; no money moved",
            "target": None,
            "idempotency_key": f"rejected:{facts['approval_id']}",
            "reply_text": _reply("Your request was not approved.", config),
        }

    # Approved: apply the action
    if target in ("refund", "credit"):
        action = "issue_refund" if target == "refund" else "issue_credit"
        if amount is None or amount <= 0:
            return _no_money_outcome(["R6", "R9"], "Approved amount is zero; no money moved")
        return {
            "action": action,
            "amount": amount,
            "rules": ["R6", "R9"],
            "needs_approval": False,
            "status": "pending" if target == "refund" else "solved",
            "reason": f"Approved {target} applied",
            "target": target,
            "idempotency_key": f"{target}:{facts['approval_id']}:{facts.get('order_id', '')}",
            "reply_text": None if target == "refund" else _reply("Your request has been processed.", config),
        }
    elif target in ("skip", "pause", "cancel", "swap"):
        return {
            "action": "apply_subscription_change",
            "amount": None,
            "rules": ["R7", "R9"],
            "needs_approval": False,
            "status": "solved",
            "reason": f"Approved {target} applied",
            "target": target,
            "idempotency_key": f"{target}:{facts['approval_id']}:{facts.get('subscription_id', '')}",
            "reply_text": _reply("Your request has been processed.", config),
        }
    else:
        return {
            "action": "no_action",
            "amount": None,
            "rules": ["R9"],
            "needs_approval": False,
            "status": "solved",
            "reason": "Unknown approval target",
            "target": None,
            "idempotency_key": None,
            "reply_text": None,
        }


def _refund_settled(facts: dict, config: dict) -> dict:
    return {
        "action": "reply",
        "amount": None,
        "rules": ["R3"],
        "needs_approval": False,
        "status": "solved",
        "reason": "Refund settled; ticket solved and customer replied",
        "target": None,
        "idempotency_key": f"settled:{facts['refund_id']}",
        "reply_text": _reply("Your refund has been processed.", config),
    }


def _packing_report(facts: dict, config: dict) -> dict:
    return {
        "action": "file_packing_report",
        "amount": None,
        "rules": ["R11"],
        "needs_approval": False,
        "status": "solved",
        "reason": "Weekly packing report filed",
        "target": "report",
        "idempotency_key": f"packing_report:{facts['week_start']}",
        "reply_text": None,
    }


def decide(facts: dict, config: dict) -> dict:
    # Check for missing required fields
    missing = missing_required(facts)
    if missing:
        return {
            "action": "notify_teamchat",
            "amount": None,
            "rules": ["R10"],
            "needs_approval": False,
            "status": "pending",
            "reason": f"Missing required fields: {', '.join(missing)}",
            "target": None,
            "idempotency_key": None,
            "reply_text": None,
        }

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
        return {
            "action": "no_action",
            "amount": None,
            "rules": [],
            "needs_approval": False,
            "status": "solved",
            "reason": "Unknown delivery kind",
            "target": None,
            "idempotency_key": None,
            "reply_text": None,
        }
