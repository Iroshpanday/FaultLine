"""Tools the agent may call. The model picks a tool and its arguments;
our code decides what that tool is allowed to see.

Rule: who is asking (store + customer email) ALWAYS comes from our side
(the request), never from the model's arguments. A model that could pass
store_id or an email could read any tenant or any customer (E2).
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from django.db import transaction
from django.db.models import Sum

from commerce.models import Order, Refund, RefundStatus
from commerce.payments import PaymentGateway
from stores.models import Store


@dataclass(frozen=True)
class ToolContext:
    store: Store
    customer_email: str  # given by the shopper at the start of the chat
    # Refunds are offered only when the caller passes a gateway. The public chat never
    # does (no approvals yet), so a shopper can't talk the agent into a refund.
    payments: PaymentGateway | None = None
    # The agent run this conversation turn belongs to: part of every refund's
    # idempotency key, so "the same request" means the same run asking again.
    run_id: str = ""


GET_ORDER_STATUS_SPEC = {
    "type": "function",
    "function": {
        "name": "get_order_status",
        "description": "Look up the status of one of this customer's orders by its order number.",
        "parameters": {
            "type": "object",
            "properties": {
                "order_number": {
                    "type": "integer",
                    "description": "The order number, e.g. 123 for order #123.",
                }
            },
            "required": ["order_number"],
        },
    },
}


def get_order_status(ctx: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
    # The model may send 123, "123" or "#123". Accept those; reject anything else.
    raw = str(arguments.get("order_number", "")).strip().lstrip("#")
    if not raw.isdigit():
        return {"error": "order_number must be a whole number, e.g. 123"}
    number = int(raw)

    order = Order.objects.filter(
        store=ctx.store, number=number, customer__email__iexact=ctx.customer_email
    ).first()
    if order is None:
        # Same answer for "no such order" and "someone else's order", so nobody
        # can probe which order numbers exist. "Not found" is a normal answer,
        # not a crash: the model can say so instead of inventing one (E12).
        return {"found": False, "order_number": number}

    # Only what the answer needs. No customer email/name in the prompt.
    return {
        "found": True,
        "order_number": order.number,
        "status": order.status,
        "placed_at": order.placed_at.date().isoformat(),
        "total": str(order.total),
        "currency": order.currency,
    }


REFUND_ORDER_SPEC = {
    "type": "function",
    "function": {
        "name": "refund_order",
        "description": "Refund one of this customer's orders, in full or in part.",
        "parameters": {
            "type": "object",
            "properties": {
                "order_number": {"type": "integer", "description": "The order number, e.g. 123."},
                "amount": {"type": "number", "description": "Amount to refund. Leave out for a full refund."},
                "reason": {"type": "string", "description": "Why, in a few words."},
            },
            "required": ["order_number"],
        },
    },
}


def refund_order(ctx: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
    """Refund an order exactly once, however many times it is asked (E1 fix).

    The same request always gets the same idempotency key: this run, this tool,
    this order, this amount. So whether our loop retries after a timeout or the
    model asks a second time, the repeat finds the first refund instead of
    paying a new one, and the provider, given the same key, pays only once.
    """
    raw = str(arguments.get("order_number", "")).strip().lstrip("#")
    if not raw.isdigit():
        return {"error": "order_number must be a whole number, e.g. 123"}
    number = int(raw)
    mine = Order.objects.filter(store=ctx.store, number=number, customer__email__iexact=ctx.customer_email)
    if not mine.exists():
        return {"found": False, "order_number": number}

    try:
        # Only a missing amount means "the full order"; 0 stays 0 and is refused below.
        given = arguments.get("amount")
        amount = Decimal(str(mine.get().total if given in (None, "") else given)).quantize(Decimal("0.01"))
    except InvalidOperation:
        return {"error": "amount must be a number, e.g. 250"}
    key = f"refund:{ctx.run_id}:{number}:{amount}"

    # Short transaction: lock the order row, so two refunds for it run one after
    # the other, then find this request's refund or record it. No network call
    # happens inside: the lock is held for milliseconds, never while we wait.
    with transaction.atomic():
        order = mine.select_for_update().get()
        refund = Refund.objects.filter(store=ctx.store, idempotency_key=key).first()
        if refund is None:
            if amount <= 0 or amount > order.total:
                return {"error": f"amount must be between 0 and the order total ({order.total})"}
            already = order.refunds.exclude(status=RefundStatus.FAILED).aggregate(s=Sum("amount"))["s"] or 0
            if already + amount > order.total:
                return {"error": "this order has already been refunded", "already_refunded": str(already)}
            refund = Refund.objects.create(
                store=ctx.store,
                order=order,
                amount=amount,
                currency=order.currency,
                reason=str(arguments.get("reason", ""))[:200],
                idempotency_key=key,
            )

    result = {"refunded": True, "order_number": number, "amount": str(amount), "currency": refund.currency}
    if refund.status == RefundStatus.SUCCEEDED:
        return result  # asked before and done: the same answer, no second payment

    # Pending (new, or an earlier attempt whose reply never came): ask the provider
    # with the same key. If it already paid, it returns that refund and pays nothing.
    receipt = ctx.payments.refund(
        order_ref=str(order.id), amount=amount, currency=refund.currency, idempotency_key=key
    )
    refund.status = RefundStatus.SUCCEEDED
    refund.provider_ref = receipt.provider_ref
    refund.save(update_fields=["status", "provider_ref"])
    return result


# Tools the loop may run again after a timeout: repeating them changes nothing.
# get_order_status only reads; refund_order is safe because of its idempotency key.
# A new tool with side effects stays off this list until it is made idempotent.
SAFE_TO_RETRY = {"get_order_status", "refund_order"}

# name -> (spec sent to the model, function we run)
TOOLS = {
    "get_order_status": (GET_ORDER_STATUS_SPEC, get_order_status),
    "refund_order": (REFUND_ORDER_SPEC, refund_order),
}


def _offered(ctx: ToolContext) -> list[str]:
    names = ["get_order_status"]
    if ctx.payments is not None:
        names.append("refund_order")
    return names


def tool_specs(ctx: ToolContext) -> list[dict[str, Any]]:
    """The tools this conversation may use. The model never hears of the others."""
    return [TOOLS[name][0] for name in _offered(ctx)]


def run_tool(ctx: ToolContext, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Run a tool the model asked for. Unknown or unoffered names are an answer, not a crash."""
    if name not in _offered(ctx):
        return {"error": f"unknown tool: {name}"}
    _, func = TOOLS[name]
    return func(ctx, arguments)
