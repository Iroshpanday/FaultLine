"""E1 measurement: 100 refund requests at rush hour.

Each request refunds one Rs 1,250 order once. Rush hour, from a fixed seed so
every run gives the same numbers:
  - 30% of payment replies are late (a third of those twice in a row)
  - 10% of the time the model asks for the same refund twice

What should leave the shop: 100 x Rs 1,250. On the naive code (tag e1-naive)
more does. Set E1_MEASURE_OUT=<file.json> to save the numbers; run with -s to
print them.
"""

import json
import os
import random
from decimal import Decimal

import pytest

from agent.llm.fake import CallTool, FakeLLM, Reply
from agent.services import run_agent
from commerce.factories import OrderFactory
from commerce.models import Refund
from commerce.payments import FakePaymentGateway

pytestmark = pytest.mark.django_db

RUNS = 100
ORDER_TOTAL = Decimal("1250.00")


def test_100_refunds_at_rush_hour_pay_out_exactly_once_each():
    rng = random.Random(2026)
    paid_twice_or_more = 0
    total_paid = Decimal("0")
    payouts = 0
    late_runs = 0
    double_asks = 0

    for i in range(RUNS):
        roll = rng.random()
        late = 2 if roll < 0.10 else 1 if roll < 0.30 else 0
        asks_twice = rng.random() < 0.10
        late_runs += late > 0
        double_asks += asks_twice

        order = OrderFactory(number=123, total=ORDER_TOTAL)
        gateway = FakePaymentGateway(late_replies=late)
        ask = CallTool("refund_order", {"order_number": 123, "reason": "arrived cold"})
        script = [ask, ask] if asks_twice else [ask]
        llm = FakeLLM([*script, Reply("Your refund is on its way.")])

        run_agent(order.store, "Please refund order #123", f"measure-{i}", llm,
                  customer_email=order.customer.email, payments=gateway)

        total_paid += gateway.total_paid_out
        payouts += len(gateway.payouts)
        paid_twice_or_more += gateway.total_paid_out > ORDER_TOTAL

    expected = ORDER_TOTAL * RUNS
    result = {
        "refund_requests": RUNS,
        "slow_provider_runs": late_runs,
        "model_asked_twice_runs": double_asks,
        "should_pay_out": str(expected),
        "paid_out": str(total_paid),
        "overpaid": str(total_paid - expected),
        "payouts": payouts,
        "customers_paid_more_than_once": paid_twice_or_more,
        "refund_rows": Refund.objects.count(),
        "refund_rows_stuck_pending": Refund.objects.filter(status="pending").count(),
    }
    print("\nE1 measurement:", json.dumps(result, indent=2))
    if os.environ.get("E1_MEASURE_OUT"):
        with open(os.environ["E1_MEASURE_OUT"], "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)

    assert total_paid == expected, f"paid out {total_paid} for {expected} of refunds"
    assert paid_twice_or_more == 0
