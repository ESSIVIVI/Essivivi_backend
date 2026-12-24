from decimal import Decimal

from rest_framework import serializers

from .models import Payment, Sale


# ---------------------------------------------------------------------------
# Lecture d'un paiement
# ---------------------------------------------------------------------------
class PaymentSerializer(serializers.ModelSerializer):
    declared_by_name = serializers.SerializerMethodField()
    confirmed_by_name = serializers.SerializerMethodField()
    sale_total = serializers.DecimalField(source="sale.total", max_digits=12, decimal_places=2, read_only=True)
    client_name = serializers.CharField(source="sale.client.business_name", read_only=True)

    class Meta:
        model = Payment
        fields = [
            "id", "sale_id", "sale_total", "client_name",
            "amount", "method", "reference",
            "status",
            "declared_by", "declared_by_name",
            "confirmed_by", "confirmed_by_name", "confirmed_at",
            "created_at",
        ]
        read_only_fields = fields

    def get_declared_by_name(self, obj):
        return obj.declared_by.get_full_name() if obj.declared_by else None

    def get_confirmed_by_name(self, obj):
        return obj.confirmed_by.get_full_name() if obj.confirmed_by else None


# ---------------------------------------------------------------------------
# Client déclare son paiement sur une commande  POST /orders/{id}/payments
# ---------------------------------------------------------------------------
class OrderPaymentDeclareSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    method = serializers.ChoiceField(choices=Payment.Method.choices)
    reference = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError("Le montant doit être positif.")
        return value


# ---------------------------------------------------------------------------
# Gestionnaire/admin enregistre un versement  POST /sales/{id}/payments
# ---------------------------------------------------------------------------
class SalePaymentRecordSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    method = serializers.ChoiceField(choices=Payment.Method.choices)
    reference = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError("Le montant doit être positif.")
        return value


# ---------------------------------------------------------------------------
# Confirmer un paiement  POST /payments/{id}/confirm
# ---------------------------------------------------------------------------
class PaymentConfirmSerializer(serializers.Serializer):
    """Corps vide accepté — la confirmation ne prend pas de paramètre."""
    pass


# ---------------------------------------------------------------------------
# Rejeter un paiement  POST /payments/{id}/reject
# ---------------------------------------------------------------------------
class PaymentRejectSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=3, max_length=500)


# ---------------------------------------------------------------------------
# Accorder un crédit  POST /sales/{id}/credit
# ---------------------------------------------------------------------------
class CreditGrantSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")
    due_date = serializers.DateField(required=False, allow_null=True)
    upfront_required = serializers.DecimalField(
        max_digits=12, decimal_places=2,
        required=False, allow_null=True,
        help_text="Part à payer avant la livraison. 0 = aucun acompte exigé. NULL = paiement intégral.",
    )

    def validate_upfront_required(self, value):
        if value is not None and value < 0:
            raise serializers.ValidationError("La part à payer ne peut pas être négative.")
        return value


# ---------------------------------------------------------------------------
# Lecture d'une vente à crédit (liste GET /credits)
# ---------------------------------------------------------------------------
class CreditSaleSerializer(serializers.ModelSerializer):
    client_name = serializers.CharField(source="client.business_name", read_only=True)
    client_id = serializers.IntegerField(source="client.pk", read_only=True)
    credit_granted_by_name = serializers.SerializerMethodField()

    class Meta:
        model = Sale
        fields = [
            "id", "type", "status",
            "client_id", "client_name",
            "total", "amount_paid", "remaining", "payment_status",
            "credit_note", "credit_due_date", "credit_granted_at",
            "credit_granted_by", "credit_granted_by_name",
            "upfront_required",
            "created_at",
        ]
        read_only_fields = fields

    def get_credit_granted_by_name(self, obj):
        return obj.credit_granted_by.get_full_name() if obj.credit_granted_by else None
