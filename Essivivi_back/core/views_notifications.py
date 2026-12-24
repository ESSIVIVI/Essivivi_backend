import os

from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import DeviceToken
from accounts.permissions import HasPermission

from .models import Notification


# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------
class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = ["id", "type", "title", "body", "data", "read_at", "created_at"]
        read_only_fields = fields


class DeviceTokenSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=512)
    platform = serializers.ChoiceField(choices=["android", "ios", "web"], default="android")


# ---------------------------------------------------------------------------
# POST /devices
# ---------------------------------------------------------------------------
class DeviceRegisterView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "notifications.receive"

    @extend_schema(
        request=DeviceTokenSerializer,
        responses={201: {"type": "object"}},
        summary="Enregistrer un jeton Firebase",
        description="Associe le jeton push de l'appareil au compte connecté. Met à jour si le jeton existe déjà.",
    )
    def post(self, request):
        serializer = DeviceTokenSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # Mise à jour ou création — le même jeton peut changer d'utilisateur (réinstallation)
        DeviceToken.objects.update_or_create(
            token=data["token"],
            defaults={"user": request.user, "platform": data["platform"]},
        )

        return Response({"detail": "Jeton enregistré."}, status=status.HTTP_201_CREATED)


# ---------------------------------------------------------------------------
# GET /notifications
# ---------------------------------------------------------------------------
class NotificationListView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "notifications.receive"

    @extend_schema(
        responses=NotificationSerializer(many=True),
        summary="Mes notifications",
        parameters=[
            {
                "name": "unread_only",
                "in": "query",
                "schema": {"type": "boolean"},
                "description": "true = non lues uniquement",
            }
        ],
    )
    def get(self, request):
        qs = Notification.objects.filter(user=request.user).order_by("-created_at")

        if request.query_params.get("unread_only", "").lower() == "true":
            qs = qs.filter(read_at__isnull=True)

        return Response(NotificationSerializer(qs, many=True).data)


# ---------------------------------------------------------------------------
# POST /notifications/{id}/read
# ---------------------------------------------------------------------------
class NotificationReadView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "notifications.receive"

    @extend_schema(
        responses={200: NotificationSerializer},
        summary="Marquer une notification comme lue",
    )
    def post(self, request, pk):
        try:
            notif = Notification.objects.get(pk=pk, user=request.user)
        except Notification.DoesNotExist:
            return Response({"detail": "Notification introuvable."}, status=status.HTTP_404_NOT_FOUND)

        if not notif.read_at:
            notif.read_at = timezone.now()
            notif.save(update_fields=["read_at"])

        return Response(NotificationSerializer(notif).data)


# ---------------------------------------------------------------------------
# POST /internal/jobs/expire-orders
# Appelé par la tâche planifiée Render avec une clé secrète en header.
# ---------------------------------------------------------------------------
class ExpireOrdersJobView(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        responses={200: {"type": "object"}},
        summary="[Interne] Expirer les commandes non payées",
        description=(
            "Annule les commandes en 'en_attente' dont expires_at est dépassé "
            "et remet le stock. Protégé par X-Job-Secret."
        ),
        auth=[],
    )
    def post(self, request):
        secret = request.headers.get("X-Job-Secret", "")
        expected = os.environ.get("JOB_SECRET", "")
        if not expected or secret != expected:
            return Response({"detail": "Non autorisé."}, status=status.HTTP_401_UNAUTHORIZED)

        from django.db import transaction
        from django.db.models import F
        from sales.models import Sale, SaleItem
        from catalog.models import Stock, StockMovement

        now = timezone.now()
        expired = Sale.objects.filter(
            type=Sale.Type.LIVRAISON,
            status=Sale.Status.EN_ATTENTE,
            expires_at__lt=now,
        ).select_related("client")

        expired_ids = list(expired.values_list("pk", flat=True))
        if not expired_ids:
            return Response({"expired": 0})

        with transaction.atomic():
            # Remettre le stock pour chaque commande expirée
            items = SaleItem.objects.filter(sale_id__in=expired_ids).select_related("sale")
            for item in items:
                Stock.objects.filter(drink_id=item.drink_id).update(
                    quantity=F("quantity") + item.quantity
                )
                StockMovement.objects.create(
                    drink_id=item.drink_id,
                    delta=item.quantity,
                    reason=StockMovement.Reason.REMISE_EXPIRATION,
                    sale=item.sale,
                    created_by=None,
                )

            Sale.objects.filter(pk__in=expired_ids).update(status=Sale.Status.ANNULEE)

        return Response({"expired": len(expired_ids), "sale_ids": expired_ids})
