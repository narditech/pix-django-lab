from decimal import Decimal, InvalidOperation

from rest_framework import serializers

from .models import Account, OutboxEvent, Payment

MAX_INTEGER_DIGITS = 12  # DecimalField(max_digits=14, decimal_places=2)


class MoneyField(serializers.Field):
    """Money crosses the wire as a string; JSON numbers (float) are rejected.

    Accepting 12.34 as a JSON number would import binary floating-point
    error into the ledger (12.34 has no exact float representation).
    Clients send "12.34"; integers are accepted as exact.
    """

    default_error_messages = {
        "invalid": "Amount must be a string like \"12.34\".",
        "float_not_allowed": "Send amount as a string (\"12.34\"), never as a JSON number.",
    }

    def to_internal_value(self, data) -> Decimal:
        if isinstance(data, bool) or isinstance(data, float):
            self.fail("float_not_allowed")
        if isinstance(data, int):
            amount = Decimal(data)
        elif isinstance(data, str):
            try:
                amount = Decimal(data.strip())
            except InvalidOperation:
                self.fail("invalid")
        else:
            self.fail("invalid")
        # NaN, Infinity and exponents parse as Decimal but are not money, and
        # comparing or quantizing them raises instead of returning an answer.
        if not amount.is_finite() or amount.adjusted() >= MAX_INTEGER_DIGITS:
            self.fail("invalid")
        return amount

    def to_representation(self, value) -> str:
        return str(Decimal(value).quantize(Decimal("0.01")))


class AccountSerializer(serializers.ModelSerializer):
    balance = MoneyField(read_only=True)

    class Meta:
        model = Account
        fields = ["slug", "name", "balance", "currency", "updated_at"]


class CreatePaymentSerializer(serializers.Serializer):
    payer = serializers.SlugField(max_length=64)
    payee = serializers.SlugField(max_length=64)
    amount = MoneyField()
    description = serializers.CharField(
        max_length=280, required=False, allow_blank=True, default=""
    )


class PaymentSerializer(serializers.ModelSerializer):
    payment_id = serializers.UUIDField(source="id", read_only=True)
    payer = serializers.SlugField(source="payer.slug", read_only=True)
    payee = serializers.SlugField(source="payee.slug", read_only=True)
    amount = MoneyField(read_only=True)

    class Meta:
        model = Payment
        fields = [
            "payment_id",
            "status",
            "payer",
            "payee",
            "amount",
            "currency",
            "description",
            "idempotency_key",
            "created_at",
        ]


class OutboxEventSerializer(serializers.ModelSerializer):
    published = serializers.BooleanField(source="is_published", read_only=True)

    class Meta:
        model = OutboxEvent
        fields = [
            "id",
            "event_type",
            "aggregate_id",
            "payload",
            "created_at",
            "published_at",
            "published",
            "attempts",
            "last_error",
        ]
