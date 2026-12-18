from decimal import Decimal, ROUND_HALF_UP
import frame_dates as dates
from frame_facts import missing_required


def _money(value):
    if value is None:
        return None
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _no_money_outcome(rules, reason, status="solved", reply_text=None, idempotency_key=None):
    return {
        "action": "no_action",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": reply_text,
        "approval_channel": None,
        "approver_id": None,
        "idempotency_key": idempotency_key,
    }


def _apply_change(rules, reason, status="solved", reply_text=None, idempotency_key=None, amount=None):
    return {
        "action": "apply_change",
        "amount": amount,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": reply_text,
        "approval_channel": None,
        "approver_id": None,
        "idempotency_key": idempotency_key,
    }


def _request_approval(rules, amount, reason, idempotency_key, approval_channel="#office-orders", approver_id="tomas"):
    return {
        "action": "request_approval",
        "amount": amount,
        "rules": rules,
        "needs_approval": True,
        "status": "pending",
        "reason": reason,
        "reply_text": None,
        "approval_channel": approval_channel,
        "approver_id": approver_id,
        "idempotency_key": idempotency_key,
    }


def _issue_refund(rules, amount, reason, idempotency_key, status="solved", reply_text=None):
    return {
        "action": "issue_refund",
        "amount": amount,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": reply_text,
        "approval_channel": None,
        "approver_id": None,
        "idempotency_key": idempotency_key,
    }


def _issue_credit(rules, amount, reason, idempotency_key, status="solved", reply_text=None):
    return {
        "action": "issue_credit",
        "amount": amount,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": reply_text,
        "approval_channel": None,
        "approver_id": None,
        "idempotency_key": idempotency_key,
    }


def _ask_customer(rules, reason, idempotency_key, reply_text=None):
    return {
        "action": "ask_customer",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "pending",
        "reason": reason,
        "reply_text": reply_text,
        "approval_channel": None,
        "approver_id": None,
        "idempotency_key": idempotency_key,
    }


def _escalate(rules, reason, idempotency_key):
    return {
        "action": "escalate",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "escalated",
        "reason": reason,
        "reply_text": None,
        "approval_channel": None,
        "approver_id": None,
        "idempotency_key": idempotency_key,
    }


def _merge_duplicate(rules, reason, idempotency_key):
    return {
        "action": "merge_duplicate",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "closed",
        "reason": reason,
        "reply_text": None,
        "approval_channel": None,
        "approver_id": None,
        "idempotency_key": idempotency_key,
    }


def _file_report(rules, reason, idempotency_key):
    return {
        "action": "file_report",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "solved",
        "reason": reason,
        "reply_text": None,
        "approval_channel": None,
        "approver_id": None,
        "idempotency_key": idempotency_key,
    }


def _ignore_duplicate(rules, reason, idempotency_key):
    return {
        "action": "ignore_duplicate",
        "amount": None,
        "rules": rules,
        "needs_approval": False,
        "status": "solved",
        "reason": reason,
        "reply_text": None,
        "approval_channel": None,
        "approver_id": None,
        "idempotency_key": idempotency_key,
    }


def _no_action(rules, reason, idempotency_key, amount=None, status="solved"):
    return {
        "action": "no_action",
        "amount": amount,
        "rules": rules,
        "needs_approval": False,
        "status": status,
        "reason": reason,
        "reply_text": None,
        "approval_channel": None,
        "approver_id": None,
        "idempotency_key": idempotency_key,
    }


def _handle_ticket_created(facts, config):
    # Duplicate handling first
    if facts.get("duplicate_of_ticket_id"):
        return _merge_duplicate(
            ["R5"],
            "Duplicate ticket merged into first ticket.",
            f"merge:{facts['ticket_id']}:{facts['duplicate_of_ticket_id']}"
        )

    # Missing required fields
    missing = missing_required(facts)
    if missing:
        return _ask_customer(
            ["R12"],
            f"Missing required details: {', '.join(missing)}",
            f"ask:{facts['ticket_id']}",
            reply_text="Could you clarify? The Larkspur Pantry team"
        )

    # Ambiguous ticket
    if facts.get("ambiguous"):
        return _ask_customer(
            ["R12"],
            "Ambiguous ticket; ask customer and escalate after 24h unanswered.",
            f"ask:{facts['ticket_id']}",
            reply_text="Could you clarify? The Larkspur Pantry team"
        )

    intent = facts.get("intent")
    is_office = facts.get("is_office", False)
    after_cutoff = facts.get("after_cutoff", False)
    ticket_id = facts.get("ticket_id")
    order_id = facts.get("order_id")
    customer_id = facts.get("customer_id")

    # Office orders always need approval for any change or refund
    if is_office:
        # Determine amount if money action
        amount = None
        if intent == "missing_item":
            amount = _money(facts.get("meal_price"))
        elif intent == "spoiled_item" and facts.get("has_photo"):
            amount = _money(facts.get("meal_price"))

        rules = ["R4", "R20"]
        if after_cutoff:
            rules.append("R21")

        reason = "Office order change needs Tomás approval in #office-orders."
        if after_cutoff:
            reason += " Change applies to following week."

        return _request_approval(
            rules,
            amount,
            reason,
            f"approval:{ticket_id}:{order_id}",
            approval_channel="#office-orders",
            approver_id="tomas"
        )

    # Non-office intents
    if intent == "skip":
        consecutive = facts.get("consecutive_skips_pauses", 0)
        if consecutive > config.get("max_consecutive_skips_pauses", 4):
            return _escalate(
                ["R14", "R13"],
                "Exceeds max consecutive skips/pauses; hand off to customer care.",
                f"escalate:{ticket_id}"
            )
        rules = ["R1", "R7", "R18"]
        reason = "Skip before cutoff applies to next box." if not after_cutoff else "Skip after cutoff applies to following week."
        return _apply_change(
            rules,
            reason,
            reply_text="Done. The Larkspur Pantry team",
            idempotency_key=f"skip:{ticket_id}:{order_id}"
        )

    elif intent == "pause":
        consecutive = facts.get("consecutive_skips_pauses", 0)
        if consecutive > config.get("max_consecutive_skips_pauses", 4):
            return _escalate(
                ["R14", "R13"],
                "Exceeds max consecutive skips/pauses; hand off to customer care.",
                f"escalate:{ticket_id}"
            )
        rules = ["R1", "R7", "R18"]
        reason = "Pause before cutoff applies to next box." if not after_cutoff else "Pause after cutoff applies to following week."
        return _apply_change(
            rules,
            reason,
            reply_text="Done. The Larkspur Pantry team",
            idempotency_key=f"pause:{ticket_id}:{order_id}"
        )

    elif intent == "cancel":
        rules = ["R15"]
        reason = "Cancellation before cutoff; next box still delivered, refund only for unpacked boxes." if not after_cutoff else "Cancellation after cutoff; applies to following week."
        return _apply_change(
            rules,
            reason,
            reply_text="Cancelled. The Larkspur Pantry team",
            idempotency_key=f"cancel:{ticket_id}:{order_id}"
        )

    elif intent == "address_change":
        rules = ["R1", "R7"]
        reason = "Address change before cutoff applies to next box." if not after_cutoff else "Address change after cutoff applies to following week."
        return _apply_change(
            rules,
            reason,
            reply_text="Done. The Larkspur Pantry team",
            idempotency_key=f"address:{ticket_id}:{order_id}"
        )

    elif intent == "meal_swap":
        rules = ["R1", "R7", "R18"]
        reason = "Meal swap before cutoff applies to next box." if not after_cutoff else "Meal swap after cutoff applies to following week."
        return _apply_change(
            rules,
            reason,
            reply_text="Done. The Larkspur Pantry team",
            idempotency_key=f"swap:{ticket_id}:{order_id}"
        )

    elif intent == "missing_item":
        meal_price = _money(facts.get("meal_price"))
        if meal_price is None:
            return _ask_customer(
                ["R2", "R12"],
                "Missing item price not provided.",
                f"ask:{ticket_id}",
                reply_text="Could you clarify? The Larkspur Pantry team"
            )
        if meal_price <= config.get("auto_approval_limit_eur", 50):
            return _issue_refund(
                ["R2", "R16"],
                meal_price,
                "Missing item refunded to card at meal price under auto limit.",
                f"refund:{ticket_id}:{order_id}:{meal_price}",
                reply_text="Sorry about that. The Larkspur Pantry team"
            )
        else:
            return _request_approval(
                ["R2", "R16"],
                meal_price,
                "Refund above auto-approval limit requires approval.",
                f"approval:{ticket_id}:{order_id}:{meal_price}"
            )

    elif intent == "spoiled_item":
        has_photo = facts.get("has_photo", False)
        if not has_photo:
            return _ask_customer(
                ["R3", "R12"],
                "Spoiled item needs a photo before any credit.",
                f"ask:{ticket_id}",
                reply_text="Please send a photo. The Larkspur Pantry team"
            )
        meal_price = _money(facts.get("meal_price"))
        if meal_price is None:
            return _ask_customer(
                ["R3", "R12"],
                "Spoiled item price not provided.",
                f"ask:{ticket_id}",
                reply_text="Could you clarify? The Larkspur Pantry team"
            )
        if meal_price <= config.get("auto_approval_limit_eur", 50):
            return _issue_credit(
                ["R3", "R16"],
                meal_price,
                "Spoiled item store credit issued under auto limit.",
                f"credit:{ticket_id}:{order_id}:{meal_price}",
                reply_text="Sorry about that. The Larkspur Pantry team"
            )
        else:
            return _request_approval(
                ["R3", "R16"],
                meal_price,
                "Store credit above auto-approval limit requires approval.",
                f"approval:{ticket_id}:{order_id}:{meal_price}"
            )

    else:
        return _ask_customer(
            ["R12"],
            "Unrecognized intent; ask customer.",
            f"ask:{ticket_id}",
            reply_text="Could you clarify? The Larkspur Pantry team"
        )


def _handle_approval_decided(facts, config):
    # Duplicate / contradiction handling
    if facts.get("already_processed"):
        return _ignore_duplicate(
            ["R10"],
            "Duplicate approval event ignored.",
            f"duplicate:{facts.get('approval_id')}"
        )
    if facts.get("previous_decision") is not None and facts.get("previous_decision") != facts.get("decision"):
        return _escalate(
            ["R13"],
            "Contradictory approval decision; escalate to customer care.",
            f"contradiction:{facts.get('approval_id')}"
        )

    decision = facts.get("decision")
    approval_id = facts.get("approval_id")
    target = facts.get("target")
    order_id = facts.get("order_id")
    ticket_id = facts.get("ticket_id")
    intent = facts.get("intent")
    amount = _money(facts.get("amount"))

    # If amount missing, recompute from original request facts carried in event
    if amount is None:
        if intent == "missing_item":
            amount = _money(facts.get("meal_price"))
        elif intent == "spoiled_item" and facts.get("has_photo"):
            amount = _money(facts.get("meal_price"))

    if decision == "approved":
        if intent == "missing_item":
            # Refund to card
            if amount is None:
                return _ask_customer(
                    ["R2", "R12"],
                    "Approved refund amount missing.",
                    f"ask:{ticket_id}",
                    reply_text="Could you clarify? The Larkspur Pantry team"
                )
            return _issue_refund(
                ["R2", "R16"],
                amount,
                "Approved refund applied without asking again.",
                f"refund:{approval_id}:{target}:{order_id}:{amount}",
                reply_text="Your refund has been approved and processed. The Larkspur Pantry team"
            )
        elif intent == "spoiled_item":
            # Store credit
            if amount is None:
                return _ask_customer(
                    ["R3", "R12"],
                    "Approved credit amount missing.",
                    f"ask:{ticket_id}",
                    reply_text="Could you clarify? The Larkspur Pantry team"
                )
            return _issue_credit(
                ["R3", "R16"],
                amount,
                "Approved store credit applied without asking again.",
                f"credit:{approval_id}:{target}:{order_id}:{amount}",
                reply_text="Your store credit has been approved and applied. The Larkspur Pantry team"
            )
        else:
            # Non-money change approval (office change)
            return _apply_change(
                ["R4", "R20"],
                "Approved office change applied.",
                reply_text="Your change has been approved and applied. The Larkspur Pantry team",
                idempotency_key=f"change:{approval_id}:{target}"
            )
    elif decision == "rejected":
        # No money movement; reply to customer
        return _no_action(
            ["R4", "R20"],
            "Approval rejected; no action taken.",
            idempotency_key=f"rejected:{approval_id}",
            status="closed",
            reply_text="Your request was not approved. The Larkspur Pantry team"
        )
    else:
        return _escalate(
            ["R13"],
            "Unknown approval decision.",
            f"unknown:{approval_id}"
        )


def _handle_refund_settled(facts, config):
    if facts.get("already_processed"):
        return _ignore_duplicate(
            ["R10"],
            "Duplicate refund settlement ignored.",
            f"duplicate:{facts.get('refund_id')}"
        )
    return _no_action(
        ["R10", "R17"],
        "Refund settled; record and close.",
        idempotency_key=f"settled:{facts.get('refund_id')}",
        amount=_money(facts.get("amount")),
        status="solved"
    )


def _handle_schedule_packing_report(facts, config):
    return _file_report(
        ["R8", "R19"],
        "File current weekly packing report.",
        f"report:{facts.get('week_start')}"
    )


def decide(facts: dict, config: dict) -> dict:
    kind = facts.get("kind")
    if kind == "ticket.created":
        return _handle_ticket_created(facts, config)
    elif kind == "approval.decided":
        return _handle_approval_decided(facts, config)
    elif kind == "refund.settled":
        return _handle_refund_settled(facts, config)
    elif kind == "schedule.packing_report":
        return _handle_schedule_packing_report(facts, config)
    else:
        return _escalate(
            ["R13"],
            f"Unknown delivery kind: {kind}",
            f"unknown:{kind}"
        )
