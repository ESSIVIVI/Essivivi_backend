import secrets

from rest_framework import serializers

from catalog.models import Drink
from clients.models import Client, DeliveryPoint

from .models import Payment, Receipt, Sale, SaleItem


# ---------------------------------------------------------------------------
# Ligne de vente
# ---------------------------------------------------------------------------
class SaleItemInputSerializer(serializers.Serializer):
    drink_id = serializers.IntegerField()
    quantity = serializers.IntegerField(min_value=1)

    def validate_drink_id(self, value):
        if not Drink.objects.filter(pk=value, is_available=True).exists():
            raise serializers.ValidationError(f"Boisson {value} introuvable ou indisponible.")
        return value


class SaleItemSerializer(serializers.ModelSerializer):
    drink_id = serializers.IntegerField(source="drink.id", read_only=True)
    drink_name = serializers.CharField(source="drink.name", read_only=True)

    class Meta:
        model = SaleItem
        fields = ["id", "drink_id", "drink_name", "quantity", "unit_price", "line_total"]
        read_only_fields = ["id", "drink_id", "drink_name", "unit_price", "line_total"]


# ---------------------------------------------------------------------------
# Lecture d'une vente (liste et détail)
# ---------------------------------------------------------------------------
class SaleSerializer(serializers.ModelSerializer):
    items = SaleItemSerializer(many=True, read_only=True)
    client_name = serializers.CharField(source="client.business_name", read_only=True)
    client_id = serializers.IntegerField(source="client.pk", read_only=True)
    agent_name = serializers.SerializerMethodField()
    created_by_name = serializers.SerializerMethodField()
    # Le code de livraison n'est visible que par le client propriétaire de la commande
    delivery_code = serializers.SerializerMethodField()

    class Meta:
        model = Sale
        fields = [
            "id", "type", "status",
            "client_id", "client_name",
            "agent", "agent_name",
            "created_by", "created_by_name",
            "delivery_point",
            "delivery_address", "latitude", "longitude",
            "total", "amount_paid", "remaining", "payment_status",
            "delivery_code",
            "items",
            # crédit
            "credit_granted_by", "credit_granted_at", "credit_note", "credit_due_date",
            "upfront_required",
            # dates
            "expires_at", "assigned_at", "delivered_at", "created_at",
        ]
        read_only_fields = fields

    def get_agent_name(self, obj):
        if obj.agent:
            return obj.agent.user.get_full_name()
        return None

    def get_created_by_name(self, obj):
        return obj.created_by.get_full_name()

    def get_delivery_code(self, obj):
        """Le code n'est exposé qu'au client propriétaire."""
        request = self.context.get("request")
        if not request:
            return None
        user = request.user
        if obj.type == Sale.Type.LIVRAISON and hasattr(obj.client, "user") and obj.client.user_id == user.pk:
            return obj.delivery_code
        # admin et gestionnaire voient aussi le code (pour le support)
        if user.role.code in ("admin", "gestionnaire"):
            return obj.delivery_code
        return None


# ---------------------------------------------------------------------------
# Vente directe — création
# ---------------------------------------------------------------------------
class SaleCreateDirectSerializer(serializers.Serializer):
    """
    Corps attendu :
    {
        "client_phone": "...",   // repérage du client par téléphone
        "items": [{"drink_id": 1, "quantity": 3}, ...],
        "payment_method": "especes" | "mobile_money",
        "payment_reference": "...",   // optionnel
        // Crédit (optionnel, exige permission credit.manage) :
        "credit": {
            "note": "...",
            "due_date": "2026-01-15",
            "upfront_required": 5000
        }
    }
    """
    client_phone = serializers.CharField(max_length=30)
    items = SaleItemInputSerializer(many=True, min_length=1)
    payment_method = serializers.ChoiceField(choices=Payment.Method.choices)
    payment_reference = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    credit = serializers.DictField(required=False, allow_null=True, default=None)

    def validate_client_phone(self, value):
        from accounts.models import User
        try:
            user = User.objects.select_related("client_profile").get(phone=value, is_active=True)
            if not hasattr(user, "client_profile"):
                raise serializers.ValidationError("Ce numéro n'appartient pas à un client.")
        except User.DoesNotExist:
            raise serializers.ValidationError("Aucun client actif trouvé avec ce numéro.")
        return value

    def validate_items(self, value):
        drink_ids = [item["drink_id"] for item in value]
        if len(drink_ids) != len(set(drink_ids)):
            raise serializers.ValidationError("La même boisson ne peut pas apparaître deux fois.")
        return value

    def validate_credit(self, value):
        if value is None:
            return value
        upfront = value.get("upfront_required")
        if upfront is not None:
            try:
                upfront = float(upfront)
                if upfront < 0:
                    raise serializers.ValidationError({"upfront_required": "La part à payer ne peut pas être négative."})
            except (TypeError, ValueError):
                raise serializers.ValidationError({"upfront_required": "Valeur numérique attendue."})
        due_date = value.get("due_date")
        if due_date:
            from datetime import date
            try:
                date.fromisoformat(str(due_date))
            except ValueError:
                raise serializers.ValidationError({"due_date": "Format de date invalide (YYYY-MM-DD)."})
        return value


# ---------------------------------------------------------------------------
# Commande client (livraison) — création
# ---------------------------------------------------------------------------
class OrderCreateSerializer(serializers.Serializer):
    """
    Corps attendu :
    {
        "delivery_point_id": 12,
        "items": [{"drink_id": 1, "quantity": 2}, ...]
    }
    """
    delivery_point_id = serializers.IntegerField()
    items = SaleItemInputSerializer(many=True, min_length=1)

    def validate_items(self, value):
        drink_ids = [item["drink_id"] for item in value]
        if len(drink_ids) != len(set(drink_ids)):
            raise serializers.ValidationError("La même boisson ne peut pas apparaître deux fois.")
        return value

    def validate_delivery_point_id(self, value):
        if not DeliveryPoint.objects.filter(pk=value).exists():
            raise serializers.ValidationError("Point de livraison introuvable.")
        return value


# ---------------------------------------------------------------------------
# Attribution manuelle d'un livreur
# ---------------------------------------------------------------------------
class AssignAgentSerializer(serializers.Serializer):
    agent_id = serializers.IntegerField(required=False, allow_null=True)

    def validate_agent_id(self, value):
        if value is not None:
            from agents.models import Agent
            try:
                Agent.objects.get(pk=value, user__is_active=True)
            except Agent.DoesNotExist:
                raise serializers.ValidationError("Agent introuvable ou inactif.")
        return value


# ---------------------------------------------------------------------------
# Validation de livraison (agent)
# ---------------------------------------------------------------------------
class DeliverSerializer(serializers.Serializer):
    code = serializers.CharField(min_length=4, max_length=10)
    latitude = serializers.DecimalField(max_digits=9, decimal_places=6)
    longitude = serializers.DecimalField(max_digits=9, decimal_places=6)

    def validate_latitude(self, value):
        if not (-90 <= value <= 90):
            raise serializers.ValidationError("Latitude invalide.")
        return value

    def validate_longitude(self, value):
        if not (-180 <= value <= 180):
            raise serializers.ValidationError("Longitude invalide.")
        return value


# ---------------------------------------------------------------------------
# Validation forcée (admin / gestionnaire)
# ---------------------------------------------------------------------------
class ForceDeliverSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=5, max_length=500)


# ---------------------------------------------------------------------------
# Échec de livraison
# ---------------------------------------------------------------------------
class DeliveryFailedSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=5, max_length=500)
