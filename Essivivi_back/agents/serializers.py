from rest_framework import serializers

from accounts.models import User

from .models import Agent, AgentLocation, AgentPayHistory, AgentPayout


# ---------------------------------------------------------------------------
# Sous-serializer utilisateur imbriqué (lecture seule)
# ---------------------------------------------------------------------------
class AgentUserSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(source="get_full_name", read_only=True)

    class Meta:
        model = User
        fields = ["id", "email", "phone", "first_name", "last_name", "full_name", "is_active"]


# ---------------------------------------------------------------------------
# Lecture d'un agent
# ---------------------------------------------------------------------------
class AgentSerializer(serializers.ModelSerializer):
    user = AgentUserSerializer(read_only=True)
    # user_id est la PK de l'agent (OneToOne avec primary_key=True)
    user_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = Agent
        fields = [
            "user_id", "user",
            "zone", "registered_at",
            "pay_mode", "monthly_salary", "commission_rate",
            "availability", "last_lat", "last_lng", "last_seen",
        ]
        read_only_fields = ["user_id", "user", "registered_at", "availability", "last_lat", "last_lng", "last_seen"]


# ---------------------------------------------------------------------------
# Mise à jour d'un agent (admin)
# ---------------------------------------------------------------------------
class AgentUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Agent
        fields = ["zone", "pay_mode", "monthly_salary", "commission_rate"]

    def validate(self, data):
        # Fusionner avec les valeurs existantes pour la validation croisée
        pay_mode = data.get("pay_mode", self.instance.pay_mode if self.instance else None)
        monthly_salary = data.get("monthly_salary", self.instance.monthly_salary if self.instance else None)
        commission_rate = data.get("commission_rate", self.instance.commission_rate if self.instance else None)

        if pay_mode == Agent.PayMode.SALAIRE:
            if monthly_salary is None:
                raise serializers.ValidationError({"monthly_salary": "Le salaire mensuel est obligatoire pour le mode 'salaire'."})
            if monthly_salary < 0:
                raise serializers.ValidationError({"monthly_salary": "Le salaire ne peut pas être négatif."})
            data["commission_rate"] = None
        elif pay_mode == Agent.PayMode.COMMISSION:
            if commission_rate is None:
                raise serializers.ValidationError({"commission_rate": "Le taux de commission est obligatoire pour le mode 'commission'."})
            if not (0 <= commission_rate <= 100):
                raise serializers.ValidationError({"commission_rate": "Le taux de commission doit être compris entre 0 et 100."})
            data["monthly_salary"] = None

        return data


# ---------------------------------------------------------------------------
# Statut de service (agent lui-même)
# ---------------------------------------------------------------------------
class ServiceStatusSerializer(serializers.Serializer):
    availability = serializers.ChoiceField(choices=Agent.Availability.choices)


# ---------------------------------------------------------------------------
# Position GPS (agent lui-même)
# ---------------------------------------------------------------------------
class AgentLocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = AgentLocation
        fields = ["id", "agent_id", "latitude", "longitude", "accuracy_m", "recorded_at"]
        read_only_fields = ["id", "agent_id", "recorded_at"]

    def validate_latitude(self, value):
        if not (-90 <= value <= 90):
            raise serializers.ValidationError("La latitude doit être comprise entre -90 et 90.")
        return value

    def validate_longitude(self, value):
        if not (-180 <= value <= 180):
            raise serializers.ValidationError("La longitude doit être comprise entre -180 et 180.")
        return value


class LocationInputSerializer(serializers.Serializer):
    latitude = serializers.DecimalField(max_digits=9, decimal_places=6)
    longitude = serializers.DecimalField(max_digits=9, decimal_places=6)
    accuracy_m = serializers.DecimalField(max_digits=8, decimal_places=2, required=False, allow_null=True)

    def validate_latitude(self, value):
        if not (-90 <= value <= 90):
            raise serializers.ValidationError("La latitude doit être comprise entre -90 et 90.")
        return value

    def validate_longitude(self, value):
        if not (-180 <= value <= 180):
            raise serializers.ValidationError("La longitude doit être comprise entre -180 et 180.")
        return value


# ---------------------------------------------------------------------------
# Rémunération mensuelle
# ---------------------------------------------------------------------------
class AgentPayoutSerializer(serializers.ModelSerializer):
    class Meta:
        model = AgentPayout
        fields = [
            "id", "agent_id", "period_month",
            "pay_mode", "sales_base", "commission_rate",
            "amount", "status", "paid_at",
        ]
        read_only_fields = [
            "id", "agent_id", "period_month",
            "pay_mode", "sales_base", "commission_rate",
            "amount", "status", "paid_at",
        ]


# ---------------------------------------------------------------------------
# Historique des modifications de rémunération
# ---------------------------------------------------------------------------
class AgentPayHistorySerializer(serializers.ModelSerializer):
    changed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = AgentPayHistory
        fields = [
            "id", "agent_id",
            "old_pay_mode", "old_monthly_salary", "old_commission_rate",
            "new_pay_mode", "new_monthly_salary", "new_commission_rate",
            "changed_by", "changed_by_name", "changed_at",
        ]
        read_only_fields = [
            "id", "agent_id",
            "old_pay_mode", "old_monthly_salary", "old_commission_rate",
            "new_pay_mode", "new_monthly_salary", "new_commission_rate",
            "changed_by", "changed_by_name", "changed_at",
        ]

    def get_changed_by_name(self, obj):
        if obj.changed_by:
            return obj.changed_by.get_full_name()
        return None


# ---------------------------------------------------------------------------
# Performances d'un agent (lecture calculée)
# ---------------------------------------------------------------------------
class AgentPerformanceSerializer(serializers.Serializer):
    """Serializer de sortie uniquement — construit à la main dans la vue."""
    agent_id = serializers.IntegerField()
    agent_name = serializers.CharField()
    period_start = serializers.DateField(allow_null=True)
    period_end = serializers.DateField(allow_null=True)
    total_deliveries = serializers.IntegerField()
    delivered = serializers.IntegerField()
    cancelled = serializers.IntegerField()
    total_sales_amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    unique_clients = serializers.IntegerField()


# ---------------------------------------------------------------------------
# Dernière position (suivi temps réel)
# ---------------------------------------------------------------------------
class AgentLastLocationSerializer(serializers.ModelSerializer):
    user_id = serializers.IntegerField(read_only=True)
    full_name = serializers.CharField(source="user.get_full_name", read_only=True)
    email = serializers.EmailField(source="user.email", read_only=True)

    class Meta:
        model = Agent
        fields = [
            "user_id", "full_name", "email",
            "zone", "availability",
            "last_lat", "last_lng", "last_seen",
        ]
