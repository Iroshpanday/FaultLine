from django.db import migrations, models


class Migration(migrations.Migration):
    """E1 fix: one refund request, one row. No refund rows existed when this was
    written, so the one-off default for existing rows is never used."""

    dependencies = [
        ("commerce", "0005_refund"),
    ]

    operations = [
        migrations.AddField(
            model_name="refund",
            name="idempotency_key",
            field=models.CharField(default="", max_length=100),
            preserve_default=False,
        ),
        migrations.AddConstraint(
            model_name="refund",
            constraint=models.UniqueConstraint(
                fields=("store", "idempotency_key"), name="refund_idempotency_key_unique_per_store"
            ),
        ),
    ]
