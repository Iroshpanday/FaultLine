"""E1: the double refund.

A customer asks the AI agent for a refund. The payment provider is slow
(rush hour): it pays the refund, but its reply arrives too late. What must hold:

    the customer is refunded ONCE, and our records say exactly what the provider did.

On the naive code (tag e1-naive) both tests fail: the customer is paid twice.
"""

from decimal import Decimal

import pytest

from agent.llm.fake import CallTool, FakeLLM, Reply
from agent.services import run_agent
from commerce.factories import OrderFactory
from commerce.models import Refund
from commerce.payments import FakePaymentGateway

pytestmark = pytest.mark.django_db

ORDER_TOTAL = Decimal("1250.00")


def refund_request():
    return CallTool("refund_order", {"order_number": 123, "reason": "arrived cold"})


def assert_refunded_exactly_once(gateway, order):
    # What the provider actually paid out: the money that left the shop.
    assert gateway.total_paid_out == ORDER_TOTAL, f"customer was paid {gateway.total_paid_out}, not {ORDER_TOTAL}"
    # What our own records say: one refund, finished, matching the provider's.
    refunds = list(Refund.objects.filter(order=order))
    assert len(refunds) == 1, f"{len(refunds)} refund rows for one refund"
    assert refunds[0].status == "succeeded"
    assert refunds[0].provider_ref == gateway.payouts[0]["ref"]
    # And never more than the order was worth.
    assert sum(r.amount for r in refunds) <= order.total


def test_a_slow_payment_provider_does_not_refund_twice():
    """Reason 1: our loop retries the tool when it times out."""
    order = OrderFactory(number=123, total=ORDER_TOTAL)
    gateway = FakePaymentGateway(late_replies=1)  # rush hour: the first reply is late
    llm = FakeLLM([refund_request(), Reply("Your refund is on its way.")])

    run_agent(order.store, "Please refund order #123", "key-1", llm,
              customer_email=order.customer.email, payments=gateway)

    assert_refunded_exactly_once(gateway, order)


def test_the_model_asking_twice_does_not_refund_twice():
    """Reason 2: the model itself asks again. It isn't malicious; it wants to be sure."""
    order = OrderFactory(number=123, total=ORDER_TOTAL)
    gateway = FakePaymentGateway()
    llm = FakeLLM([refund_request(), refund_request(), Reply("Your refund is on its way.")])

    run_agent(order.store, "Please refund order #123", "key-1", llm,
              customer_email=order.customer.email, payments=gateway)

    assert_refunded_exactly_once(gateway, order)
