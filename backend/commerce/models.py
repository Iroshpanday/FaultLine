import uuid

from django.db import models
from django.db.models import Q
from django.utils import timezone


class Customer(models.Model):
    """A shopper of one store. Email/name are personal data (handled in E10)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey("stores.Store", on_delete=models.PROTECT, related_name="customers")
    external_ref = models.CharField(max_length=100)  # the shop's own customer id, e.g. "C-1001"
    email = models.EmailField()
    name = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["store", "external_ref"], name="customer_external_ref_unique_per_store"
            ),
            # Looks redundant (id is already unique), but Postgres needs a
            # unique (id, store) pair so orders can reference it: see the
            # composite foreign key "order_customer_same_store" in
            # migration 0004. That FK is what stops an order in store A
            # pointing at a customer of store B.
            models.UniqueConstraint(fields=["id", "store"], name="customer_id_store_unique"),
        ]

    def __str__(self):
        return f"{self.external_ref} ({self.store})"


class OrderStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    PAID = "paid", "Paid"
    SHIPPED = "shipped", "Shipped"
    DELIVERED = "delivered", "Delivered"
    CANCELLED = "cancelled", "Cancelled"


class Order(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey("stores.Store", on_delete=models.PROTECT, related_name="orders")
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="orders")
    number = models.PositiveIntegerField()  # what the customer sees: "order #123"
    status = models.CharField(max_length=20, choices=OrderStatus.choices, default=OrderStatus.PENDING)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3)  # ISO code: "NPR", "USD", "EUR"
    placed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["store", "number"],
                name="order_number_unique_per_store",
            ),
            models.CheckConstraint(
                condition=Q(total__gte=0),
                name="order_total_not_negative",
            ),
            models.CheckConstraint(
                condition=Q(status__in=OrderStatus.values),
                name="order_status_valid",
            ),
            # (id, store) is unique anyway; Postgres needs it declared so a refund can
            # point at the pair: see "refund_order_same_store" in migration 0005.
            models.UniqueConstraint(fields=["id", "store"], name="order_id_store_unique"),
        ]

        indexes = [
            # Latest orders for a store
            models.Index(
                fields=["store", "placed_at"],
                name="order_store_placed_at_idx",
            ),
        ]

    def __str__(self):
        return f"Order #{self.number} ({self.store})"


class RefundStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    SUCCEEDED = "succeeded", "Succeeded"
    FAILED = "failed", "Failed"


class Refund(models.Model):
    """Money sent back to a customer for an order.

    One refund request = one row, however many times it is attempted: the
    idempotency key is unique per store, so a repeat finds the first row
    instead of creating (and paying) a second one (E1).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey("stores.Store", on_delete=models.PROTECT, related_name="refunds")
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="refunds")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3)
    status = models.CharField(max_length=20, choices=RefundStatus.choices, default=RefundStatus.PENDING)
    reason = models.CharField(max_length=200, blank=True)
    # The payment provider's id for this refund: how we match our row to their records.
    provider_ref = models.CharField(max_length=100, blank=True)
    # Same request, same key: built by the caller from what makes the request unique
    # (agent run + tool + order + amount) and sent to the provider too.
    idempotency_key = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="refund_amount_positive"),
            models.CheckConstraint(condition=Q(status__in=RefundStatus.values), name="refund_status_valid"),
            # The safety net: even if code tries twice, the database stores one refund.
            models.UniqueConstraint(
                fields=["store", "idempotency_key"], name="refund_idempotency_key_unique_per_store"
            ),
        ]

    def __str__(self):
        return f"Refund {self.amount} {self.currency} on {self.order}"
