# E1: The AI agent that refunded the same order twice

**In short:** at rush hour, Faultline's AI support agent paid 35 out of 100 refunds
more than once and overpaid by 45%. The cause was an ordinary retry. The fix is an
idempotency key, and after it the overpayment is zero.

| Code | Link |
|---|---|
| The broken version (a failing test proves the bug) | [`e1-naive`](https://github.com/Iroshpanday/FaultLine/tree/e1-naive) |
| The fix, as a diff | [`e1-naive...e1-fixed`](https://github.com/Iroshpanday/FaultLine/compare/e1-naive...e1-fixed) |

This is a failure **pattern**, not one company's incident. It happens in any system
that retries a request with side effects (payments, emails, bookings), and AI agents
make it easier to trigger. The numbers below come from a seeded simulation with a
fake payment provider; they show the mechanism, not a real company's losses.

## What happens

A customer asks Momo Mart's AI agent for a refund. The agent calls a `refund_order`
tool, which asks the payment provider to send the money back.

At rush hour the provider is slow. It **pays the refund**, but its reply arrives
after we stopped waiting, so our side sees a timeout. A timeout means *we stopped
waiting*, not *it failed*. The refund already happened.

The agent then does what looks like the helpful thing and **tries again**. The
provider pays a second time.

There are two ways this happens with an AI agent:

1. **The loop retries.** The agent loop retried any tool that timed out. That is
   harmless for reading an order status and costly for a refund.
2. **The model retries.** Even with no timeout, a model may call `refund_order` a
   second time to make sure. It isn't malicious; it wants to help.

Our own database made it worse: it showed one refund `succeeded` and one `pending`,
while the provider had paid both. The books and the bank disagreed, and a customer
who is paid twice doesn't open a support ticket.

## The proof

[`agent/tests/test_e1_double_refund.py`](../../backend/agent/tests/test_e1_double_refund.py)
states what must hold: *the customer is refunded once, and our records say exactly
what the provider did.* On the naive code both scenarios fail:

```
AssertionError: customer was paid 2500.00, not 1250.00
```

The payment provider is a fake ([`commerce/payments.py`](../../backend/commerce/payments.py))
that can pay out and then time out on demand, so the bug reproduces on every run,
with no real money and no network.

## The fix

Make the refund **idempotent**, so repeating it has the same effect as doing it once.
Removing retries is not the fix: the model can still ask twice, and a refund that
genuinely failed would never be completed.

1. **One key per refund request**: `run + order + amount`. Our retry and the model's
   second request produce the same key.
2. **The database refuses a duplicate**: `Refund.idempotency_key` is unique per store,
   so even buggy code stores one refund per request.
3. **The provider gets the key too.** Payment providers already accept idempotency
   keys and pay once per key. The naive code never sent one.
4. **The order row is locked** (`select_for_update`) while refunds are checked against
   the order total, so two separate requests can't both refund it in full. No
   network call happens while the lock is held.
5. **Only tools that are safe to repeat are retried.** A new tool with side effects
   gets one attempt until it is made idempotent.

## The numbers

100 refund requests of Rs 1,250 in a simulated rush hour (fixed seed: 27 slow
provider replies, 11 repeated requests from the model):

| | Naive | Fixed |
|---|---|---|
| Should pay out | Rs 125,000 | Rs 125,000 |
| Paid out | **Rs 181,250** | **Rs 125,000** |
| Overpaid | **Rs 56,250 (+45%)** | Rs 0 |
| Customers paid more than once | **35 of 100** | 0 |
| Refund rows stuck "pending" | 34 | 0 |

The measurement is [`agent/tests/test_e1_measure.py`](../../backend/agent/tests/test_e1_measure.py).
It stays in the test suite, so any change that breaks idempotency fails it.

## Run it yourself

```bash
cd backend
pip install -r requirements-dev.txt
pytest agent/tests/test_e1_double_refund.py -v   # green on e1-fixed, red on e1-naive
pytest agent/tests/test_e1_measure.py -s         # prints the numbers
```

The tests need PostgreSQL; copy `backend/.env.example` to `backend/.env` and fill it in.

## Takeaways

- A timeout means *we stopped waiting*, not *it failed*.
- Reads are safe to retry. Writes with side effects are not, until they are idempotent.
- Don't remove retries; make the operation idempotent so retries are safe.
- Let the database enforce it: a unique constraint holds even when the code is wrong.
