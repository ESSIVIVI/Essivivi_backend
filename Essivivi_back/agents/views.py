from django.db import connection, transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import HasPermission

from .models import Agent, AgentLocation, AgentPayHistory, AgentPayout
from .serializers import (
    AgentLastLocationSerializer,
    AgentLocationSerializer,
    AgentPayHistorySerializer,
    AgentPayoutSerializer,
    AgentPerformanceSerializer,
    AgentSerializer,
    AgentUpdateSerializer,
    LocationInputSerializer,
    ServiceStatusSerializer,
)


def _get_agent(pk):
    try:
        return Agent.objects.select_related("user").get(pk=pk)
    except Agent.DoesNotExist:
        return None


def _require_agent_profile(user):
    """Retourne le profil agent de l'utilisateur connecté, ou None."""
    try:
        return Agent.objects.select_related("user").get(user=user)
    except Agent.DoesNotExist:
        return None


# ---------------------------------------------------------------------------
# GET /agents
# ---------------------------------------------------------------------------
class AgentListView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "agents.view_performance"

    @extend_schema(
        responses=AgentSerializer(many=True),
        summary="Lister les agents",
        parameters=[
            OpenApiParameter("availability", str, description="Filtrer par disponibilité (hors_service, dispo, occupe)"),
            OpenApiParameter("zone", str, description="Filtrer par zone (recherche partielle)"),
            OpenApiParameter("search", str, description="Recherche sur nom ou e-mail"),
            OpenApiParameter("is_active", bool, description="Filtrer par statut du compte"),
        ],
    )
    def get(self, request):
        qs = Agent.objects.select_related("user__role").order_by("user__last_name", "user__first_name")

        availability = request.query_params.get("availability")
        if availability:
            qs = qs.filter(availability=availability)

        zone = request.query_params.get("zone")
        if zone:
            qs = qs.filter(zone__icontains=zone)

        search = request.query_params.get("search")
        if search:
            qs = qs.filter(
                Q(user__first_name__icontains=search)
                | Q(user__last_name__icontains=search)
                | Q(user__email__icontains=search)
            )

        is_active = request.query_params.get("is_active")
        if is_active is not None:
            qs = qs.filter(user__is_active=is_active.lower() == "true")

        return Response(AgentSerializer(qs, many=True).data)


# ---------------------------------------------------------------------------
# GET/PATCH /agents/{id}
# ---------------------------------------------------------------------------
class AgentDetailView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "agents.view_performance"

    @extend_schema(responses=AgentSerializer, summary="Détail d'un agent")
    def get(self, request, pk):
        agent = _get_agent(pk)
        if not agent:
            return Response({"detail": "Agent introuvable."}, status=status.HTTP_404_NOT_FOUND)
        return Response(AgentSerializer(agent).data)

    @extend_schema(
        request=AgentUpdateSerializer,
        responses=AgentSerializer,
        summary="Modifier un agent (zone, rémunération)",
        description=(
            "Modifie la zone ou le mode de rémunération d'un agent. "
            "Le changement de rémunération est automatiquement tracé dans l'historique "
            "via le trigger PostgreSQL."
        ),
    )
    def patch(self, request, pk):
        if not request.user.has_permission("agents.manage"):
            return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)

        agent = _get_agent(pk)
        if not agent:
            return Response({"detail": "Agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        serializer = AgentUpdateSerializer(agent, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        pay_fields = {"pay_mode", "monthly_salary", "commission_rate"}
        changes_pay = bool(pay_fields & set(serializer.validated_data.keys()))

        with transaction.atomic():
            if changes_pay:
                # Le trigger PostgreSQL lit app.user_id pour renseigner changed_by
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL app.user_id = %s", [str(request.user.pk)])
            serializer.save()

        agent.refresh_from_db()
        return Response(AgentSerializer(agent).data)


# ---------------------------------------------------------------------------
# POST /agents/{id}/deactivate
# ---------------------------------------------------------------------------
class AgentDeactivateView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "agents.manage"

    @extend_schema(responses=AgentSerializer, summary="Désactiver un agent")
    def post(self, request, pk):
        agent = _get_agent(pk)
        if not agent:
            return Response({"detail": "Agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        if agent.user.pk == request.user.pk:
            return Response(
                {"detail": "Vous ne pouvez pas désactiver votre propre compte."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        agent.user.is_active = False
        agent.user.save(update_fields=["is_active"])
        # Mettre hors service automatiquement
        agent.availability = Agent.Availability.HORS_SERVICE
        agent.save(update_fields=["availability"])

        agent.refresh_from_db()
        return Response(AgentSerializer(agent).data)


# ---------------------------------------------------------------------------
# GET /agents/{id}/performance
# ---------------------------------------------------------------------------
class AgentPerformanceView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "agents.view_performance"

    @extend_schema(
        responses=AgentPerformanceSerializer,
        summary="Performances d'un agent",
        parameters=[
            OpenApiParameter("start", str, description="Date de début (YYYY-MM-DD)"),
            OpenApiParameter("end", str, description="Date de fin (YYYY-MM-DD)"),
        ],
    )
    def get(self, request, pk):
        agent = _get_agent(pk)
        if not agent:
            return Response({"detail": "Agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        # Un agent ne peut consulter que ses propres performances
        if request.user.role.code == "agent" and agent.user_id != request.user.pk:
            return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)

        from sales.models import Sale

        qs = Sale.objects.filter(agent=agent, type=Sale.Type.LIVRAISON)

        start = request.query_params.get("start")
        end = request.query_params.get("end")
        period_start = period_end = None

        if start:
            try:
                from datetime import date
                period_start = date.fromisoformat(start)
                qs = qs.filter(created_at__date__gte=period_start)
            except ValueError:
                return Response({"detail": "Format de date invalide pour 'start' (YYYY-MM-DD)."}, status=status.HTTP_400_BAD_REQUEST)
        if end:
            try:
                from datetime import date
                period_end = date.fromisoformat(end)
                qs = qs.filter(created_at__date__lte=period_end)
            except ValueError:
                return Response({"detail": "Format de date invalide pour 'end' (YYYY-MM-DD)."}, status=status.HTTP_400_BAD_REQUEST)

        agg = qs.aggregate(
            total=Count("id"),
            delivered=Count("id", filter=Q(status=Sale.Status.LIVREE)),
            cancelled=Count("id", filter=Q(status=Sale.Status.ANNULEE)),
            total_amount=Sum("total", filter=Q(status=Sale.Status.LIVREE)),
            unique_clients=Count("client_id", distinct=True),
        )

        data = {
            "agent_id": agent.user_id,
            "agent_name": agent.user.get_full_name(),
            "period_start": period_start,
            "period_end": period_end,
            "total_deliveries": agg["total"] or 0,
            "delivered": agg["delivered"] or 0,
            "cancelled": agg["cancelled"] or 0,
            "total_sales_amount": agg["total_amount"] or 0,
            "unique_clients": agg["unique_clients"] or 0,
        }
        return Response(AgentPerformanceSerializer(data).data)


# ---------------------------------------------------------------------------
# GET /agents/{id}/activity
# ---------------------------------------------------------------------------
class AgentActivityView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "agents.view_performance"

    @extend_schema(
        responses={"200": {"type": "array", "items": {"type": "object"}}},
        summary="Activité récente d'un agent (livraisons)",
        parameters=[
            OpenApiParameter("status", str, description="Filtrer par statut"),
            OpenApiParameter("start", str, description="Date de début (YYYY-MM-DD)"),
            OpenApiParameter("end", str, description="Date de fin (YYYY-MM-DD)"),
        ],
    )
    def get(self, request, pk):
        agent = _get_agent(pk)
        if not agent:
            return Response({"detail": "Agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        if request.user.role.code == "agent" and agent.user_id != request.user.pk:
            return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)

        from sales.models import Sale

        qs = Sale.objects.filter(agent=agent, type=Sale.Type.LIVRAISON).select_related(
            "client", "delivery_point"
        ).order_by("-created_at")

        sale_status = request.query_params.get("status")
        if sale_status:
            qs = qs.filter(status=sale_status)

        start = request.query_params.get("start")
        if start:
            try:
                from datetime import date
                qs = qs.filter(created_at__date__gte=date.fromisoformat(start))
            except ValueError:
                return Response({"detail": "Format de date invalide pour 'start'."}, status=status.HTTP_400_BAD_REQUEST)

        end = request.query_params.get("end")
        if end:
            try:
                from datetime import date
                qs = qs.filter(created_at__date__lte=date.fromisoformat(end))
            except ValueError:
                return Response({"detail": "Format de date invalide pour 'end'."}, status=status.HTTP_400_BAD_REQUEST)

        data = [
            {
                "sale_id": s.pk,
                "client_name": s.client.business_name,
                "delivery_address": s.delivery_address,
                "total": s.total,
                "status": s.status,
                "payment_status": s.payment_status,
                "assigned_at": s.assigned_at,
                "delivered_at": s.delivered_at,
                "created_at": s.created_at,
            }
            for s in qs
        ]
        return Response(data)


# ---------------------------------------------------------------------------
# GET /agents/{id}/payouts
# ---------------------------------------------------------------------------
class AgentPayoutsView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "agents.view_commission"

    @extend_schema(
        responses=AgentPayoutSerializer(many=True),
        summary="Rémunérations mensuelles d'un agent",
        parameters=[
            OpenApiParameter("status", str, description="Filtrer par statut (a_payer, paye)"),
        ],
    )
    def get(self, request, pk):
        agent = _get_agent(pk)
        if not agent:
            return Response({"detail": "Agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        # Un agent ne peut consulter que ses propres rémunérations
        if request.user.role.code == "agent" and agent.user_id != request.user.pk:
            return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)

        qs = AgentPayout.objects.filter(agent=agent).order_by("-period_month")

        payout_status = request.query_params.get("status")
        if payout_status:
            qs = qs.filter(status=payout_status)

        return Response(AgentPayoutSerializer(qs, many=True).data)


# ---------------------------------------------------------------------------
# GET /agents/{id}/pay-history
# ---------------------------------------------------------------------------
class AgentPayHistoryView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "agents.manage"

    @extend_schema(
        responses=AgentPayHistorySerializer(many=True),
        summary="Historique des modifications de rémunération d'un agent",
    )
    def get(self, request, pk):
        agent = _get_agent(pk)
        if not agent:
            return Response({"detail": "Agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        qs = AgentPayHistory.objects.filter(agent=agent).select_related("changed_by").order_by("-changed_at")
        return Response(AgentPayHistorySerializer(qs, many=True).data)


# ---------------------------------------------------------------------------
# PUT /agents/me/service-status
# ---------------------------------------------------------------------------
class AgentMeServiceStatusView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "agents.set_service_status"

    @extend_schema(
        request=ServiceStatusSerializer,
        responses=AgentSerializer,
        summary="Changer son statut de service",
        description="L'agent passe en service (dispo) ou hors service. Le statut 'occupe' est géré automatiquement par le système.",
    )
    def put(self, request):
        agent = _require_agent_profile(request.user)
        if not agent:
            return Response({"detail": "Profil agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        serializer = ServiceStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        new_availability = serializer.validated_data["availability"]
        if new_availability == Agent.Availability.OCCUPE:
            return Response(
                {"detail": "Le statut 'occupe' est géré automatiquement par le système."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        agent.availability = new_availability
        agent.save(update_fields=["availability"])
        agent.refresh_from_db()
        return Response(AgentSerializer(agent).data)


# ---------------------------------------------------------------------------
# POST /agents/me/location
# ---------------------------------------------------------------------------
class AgentMeLocationView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "agents.set_service_status"

    @extend_schema(
        request=LocationInputSerializer,
        responses={201: AgentLocationSerializer},
        summary="Envoyer sa position GPS",
        description="Enregistre la position dans l'historique et met à jour last_lat/last_lng/last_seen sur l'agent.",
    )
    def post(self, request):
        agent = _require_agent_profile(request.user)
        if not agent:
            return Response({"detail": "Profil agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        if agent.availability == Agent.Availability.HORS_SERVICE:
            return Response(
                {"detail": "Vous devez être en service pour envoyer votre position."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = LocationInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        now = timezone.now()
        with transaction.atomic():
            location = AgentLocation.objects.create(
                agent=agent,
                latitude=data["latitude"],
                longitude=data["longitude"],
                accuracy_m=data.get("accuracy_m"),
            )
            Agent.objects.filter(pk=agent.pk).update(
                last_lat=data["latitude"],
                last_lng=data["longitude"],
                last_seen=now,
            )

        return Response(AgentLocationSerializer(location).data, status=status.HTTP_201_CREATED)


# ---------------------------------------------------------------------------
# GET /agents/me/stats
# ---------------------------------------------------------------------------
class AgentMeStatsView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "stats.personal"

    @extend_schema(
        responses={"200": {"type": "object"}},
        summary="Statistiques personnelles de l'agent",
        parameters=[
            OpenApiParameter("month", str, description="Mois au format YYYY-MM (défaut : mois courant)"),
        ],
    )
    def get(self, request):
        agent = _require_agent_profile(request.user)
        if not agent:
            return Response({"detail": "Profil agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        from datetime import date

        month_param = request.query_params.get("month")
        if month_param:
            try:
                parts = month_param.split("-")
                period_start = date(int(parts[0]), int(parts[1]), 1)
            except (ValueError, IndexError):
                return Response({"detail": "Format de mois invalide (YYYY-MM)."}, status=status.HTTP_400_BAD_REQUEST)
        else:
            today = date.today()
            period_start = date(today.year, today.month, 1)

        # Fin du mois
        import calendar
        last_day = calendar.monthrange(period_start.year, period_start.month)[1]
        period_end = date(period_start.year, period_start.month, last_day)

        from sales.models import Sale

        qs = Sale.objects.filter(
            agent=agent,
            type=Sale.Type.LIVRAISON,
            created_at__date__gte=period_start,
            created_at__date__lte=period_end,
        )

        agg = qs.aggregate(
            total=Count("id"),
            delivered=Count("id", filter=Q(status=Sale.Status.LIVREE)),
            cancelled=Count("id", filter=Q(status=Sale.Status.ANNULEE)),
            in_progress=Count("id", filter=Q(status__in=[Sale.Status.ACCEPTEE])),
            total_amount=Sum("total", filter=Q(status=Sale.Status.LIVREE)),
        )

        # Rémunération du mois si disponible
        try:
            payout = AgentPayout.objects.get(agent=agent, period_month=period_start)
            payout_data = {
                "pay_mode": payout.pay_mode,
                "amount": payout.amount,
                "status": payout.status,
            }
        except AgentPayout.DoesNotExist:
            payout_data = None

        return Response({
            "agent_id": agent.user_id,
            "agent_name": agent.user.get_full_name(),
            "period": str(period_start)[:7],
            "total_deliveries": agg["total"] or 0,
            "delivered": agg["delivered"] or 0,
            "cancelled": agg["cancelled"] or 0,
            "in_progress": agg["in_progress"] or 0,
            "total_sales_amount": agg["total_amount"] or 0,
            "payout": payout_data,
        })


# ---------------------------------------------------------------------------
# GET /agents/me/commissions
# ---------------------------------------------------------------------------
class AgentMeCommissionsView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "agents.view_commission"

    @extend_schema(
        responses=AgentPayoutSerializer(many=True),
        summary="Mes rémunérations",
        parameters=[
            OpenApiParameter("status", str, description="Filtrer par statut (a_payer, paye)"),
        ],
    )
    def get(self, request):
        agent = _require_agent_profile(request.user)
        if not agent:
            return Response({"detail": "Profil agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        qs = AgentPayout.objects.filter(agent=agent).order_by("-period_month")

        payout_status = request.query_params.get("status")
        if payout_status:
            qs = qs.filter(status=payout_status)

        return Response(AgentPayoutSerializer(qs, many=True).data)


# ---------------------------------------------------------------------------
# GET /agents/locations  — dernière position de chaque agent
# ---------------------------------------------------------------------------
class AgentLocationsView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "deliveries.track_agents"

    @extend_schema(
        responses=AgentLastLocationSerializer(many=True),
        summary="Dernière position de tous les agents",
        description="Retourne uniquement les agents ayant une position connue (last_lat non null). Rafraîchir toutes les 5 s.",
        parameters=[
            OpenApiParameter("availability", str, description="Filtrer par disponibilité"),
        ],
    )
    def get(self, request):
        qs = Agent.objects.select_related("user").exclude(last_lat__isnull=True)

        availability = request.query_params.get("availability")
        if availability:
            qs = qs.filter(availability=availability)

        return Response(AgentLastLocationSerializer(qs, many=True).data)


# ---------------------------------------------------------------------------
# GET /agents/{id}/track  — historique des positions d'un agent
# ---------------------------------------------------------------------------
class AgentTrackView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "deliveries.track_agents"

    @extend_schema(
        responses=AgentLocationSerializer(many=True),
        summary="Historique des positions d'un agent",
        parameters=[
            OpenApiParameter("sale_id", int, description="Filtrer par livraison (optionnel)"),
            OpenApiParameter("limit", int, description="Nombre de points à retourner (défaut 100)"),
        ],
    )
    def get(self, request, pk):
        agent = _get_agent(pk)
        if not agent:
            return Response({"detail": "Agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        qs = AgentLocation.objects.filter(agent=agent).order_by("-recorded_at")

        try:
            limit = int(request.query_params.get("limit", 100))
            limit = max(1, min(limit, 500))
        except ValueError:
            limit = 100

        qs = qs[:limit]
        return Response(AgentLocationSerializer(qs, many=True).data)
