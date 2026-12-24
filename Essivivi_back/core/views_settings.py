from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import HasPermission

from .models import ActivityLog, PlatformSetting


# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------
class PlatformSettingSerializer(serializers.ModelSerializer):
    updated_by_name = serializers.SerializerMethodField()

    class Meta:
        model = PlatformSetting
        fields = ["key", "value", "updated_by", "updated_by_name", "updated_at"]
        read_only_fields = ["key", "updated_by", "updated_by_name", "updated_at"]

    def get_updated_by_name(self, obj):
        return obj.updated_by.get_full_name() if obj.updated_by else None


class PlatformSettingUpdateSerializer(serializers.Serializer):
    """PATCH /settings — corps : dict {clé: valeur, ...}"""
    # Accepte n'importe quelle paire clé/valeur JSON
    settings = serializers.DictField(
        child=serializers.JSONField(),
        help_text="Objet JSON {clé: valeur}. Les clés inconnues sont créées ; les existantes sont mises à jour.",
    )


class ActivityLogSerializer(serializers.ModelSerializer):
    user_name = serializers.SerializerMethodField()

    class Meta:
        model = ActivityLog
        fields = [
            "id", "user", "user_name",
            "action", "entity_type", "entity_id",
            "details", "ip_address", "created_at",
        ]
        read_only_fields = fields

    def get_user_name(self, obj):
        return obj.user.get_full_name() if obj.user else None


# ---------------------------------------------------------------------------
# GET /settings   PATCH /settings
# ---------------------------------------------------------------------------
class PlatformSettingView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "settings.manage"

    @extend_schema(
        responses=PlatformSettingSerializer(many=True),
        summary="Lire tous les paramètres de la plateforme",
    )
    def get(self, request):
        qs = PlatformSetting.objects.select_related("updated_by").order_by("key")
        return Response(PlatformSettingSerializer(qs, many=True).data)

    @extend_schema(
        request=PlatformSettingUpdateSerializer,
        responses=PlatformSettingSerializer(many=True),
        summary="Mettre à jour des paramètres",
        description="Crée ou met à jour chaque clé présente dans le corps.",
    )
    def patch(self, request):
        serializer = PlatformSettingUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        settings_data = serializer.validated_data["settings"]

        for key, value in settings_data.items():
            PlatformSetting.objects.update_or_create(
                key=key,
                defaults={"value": value, "updated_by": request.user},
            )

        qs = PlatformSetting.objects.select_related("updated_by").order_by("key")
        return Response(PlatformSettingSerializer(qs, many=True).data)


# ---------------------------------------------------------------------------
# GET /activity-log
# ---------------------------------------------------------------------------
class ActivityLogView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "activity_log.view"

    @extend_schema(
        responses=ActivityLogSerializer(many=True),
        summary="Historique des activités",
        parameters=[
            OpenApiParameter("user_id", int, description="Filtrer par utilisateur"),
            OpenApiParameter("action", str, description="Filtrer par action (ex. 'login', 'sale.create')"),
            OpenApiParameter("start", str, description="Date de début YYYY-MM-DD"),
            OpenApiParameter("end", str, description="Date de fin YYYY-MM-DD"),
        ],
    )
    def get(self, request):
        qs = ActivityLog.objects.select_related("user").order_by("-created_at")

        user_id = request.query_params.get("user_id")
        if user_id:
            qs = qs.filter(user_id=user_id)

        action = request.query_params.get("action")
        if action:
            qs = qs.filter(action__icontains=action)

        start = request.query_params.get("start")
        if start:
            try:
                from datetime import date
                qs = qs.filter(created_at__date__gte=date.fromisoformat(start))
            except ValueError:
                return Response(
                    {"detail": "Format invalide pour 'start' (YYYY-MM-DD)."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        end = request.query_params.get("end")
        if end:
            try:
                from datetime import date
                qs = qs.filter(created_at__date__lte=date.fromisoformat(end))
            except ValueError:
                return Response(
                    {"detail": "Format invalide pour 'end' (YYYY-MM-DD)."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        return Response(ActivityLogSerializer(qs, many=True).data)
