import math
import secrets
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import HasPermission
from catalog.models import Stock, StockMovement
from clients.models import Client, DeliveryPoint

from .models import Payment, Receipt, Sale, SaleItem
from .serializers import (
    AssignAgentSerializer,
    DeliverSerializer,
    DeliveryFailedSerializer,
    ForceDeliverSerializer,
    OrderCreateSerializer,
    SaleCreateDirectSerializer,
    SaleSerializer,
)

# Rayon de validation de livraison en mètres
DELIVERY_RADIUS_M = 100


# ---------------------------------------------------------------------------
# Exception interne — rupture de stock
# ---------------------------------------------------------------------------
class _StockUnavailable(Exception):
    def __init__(self, items):
        self.items = items


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_sale(pk):
    try:
        return Sale.objects.select_related(
            "client__user", "agent__user", "created_by",
            "delivery_point", "credit_granted_by",
        ).prefetch_related("items__drink").get(pk=pk)
    except Sale.DoesNotExist:
        return None


def _build_items(sale, items_data):
    """Vérifie le stock et retourne (sale_items, total, unavailable_list).
    Doit être appelé dans un transaction.atomic() — utilise select_for_update.
    """
    unavailable = []
    sale_items = []
    total = Decimal("0")

    for item_data in items_data:
        drink_id = item_data["drink_id"]
        qty = item_data["quantity"]

        try:
            stock = Stock.objects.select_for_update().select_related("drink").get(drink_id=drink_id)
        except Stock.DoesNotExist:
            unavailable.append({"drink_id": drink_id, "reason": "stock introuvable"})
            continue

        if stock.quantity < qty:
            unavailable.append({
                "drink_id": drink_id,
                "drink_name": stock.drink.name,
                "requested": qty,
                "available": stock.quantity,
            })
            continue

        sale_items.append(SaleItem(
            sale=sale,
            drink_id=drink_id,
            quantity=qty,
            unit_price=stock.drink.price,
        ))
        total += stock.drink.price * qty

    return sale_items, total, unavailable


def _deduct_stock(items, sale, user, reason):
    """Déduit le stock et trace les mouvements pour chaque SaleItem."""
    for item in items:
        Stock.objects.filter(drink_id=item.drink_id).update(
            quantity=F("quantity") - item.quantity
        )
        StockMovement.objects.create(
            drink_id=item.drink_id,
            delta=-item.quantity,
            reason=reason,
            sale=sale,
            created_by=user,
        )


def _haversine_m(lat1, lon1, lat2, lon2):
    """Distance en mètres entre deux coordonnées GPS."""
    R = 6_371_000
    phi1 = math.radians(float(lat1))
    phi2 = math.radians(float(lat2))
    dphi = math.radians(float(lat2) - float(lat1))
    dlam = math.radians(float(lon2) - float(lon1))
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def _auto_assign(sale):
    """Attribue automatiquement l'agent disponible le plus adapté.
    Priorité : même zone en premier, puis FIFO sur registered_at.
    Retourne l'agent assigné ou None.
    """
    from agents.models import Agent

    qs = Agent.objects.filter(
        availability=Agent.Availability.DISPO,
        user__is_active=True,
    ).order_by("registered_at")

    agent = qs.filter(zone__icontains=sale.delivery_address[:30]).first() or qs.first()

    if agent:
        Sale.objects.filter(pk=sale.pk).update(
            agent=agent,
            status=Sale.Status.ACCEPTEE,
            assigned_at=timezone.now(),
        )
        Agent.objects.filter(pk=agent.pk).update(
            availability=Agent.Availability.OCCUPE,
        )
        return agent
    return None


# ---------------------------------------------------------------------------
# GET /sales
# ---------------------------------------------------------------------------
class SaleListView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "sales.view"

    @extend_schema(
        responses=SaleSerializer(many=True),
        summary="Lister les ventes",
        description=(
            "Admin / gestionnaire : toutes les ventes. "
            "Agent : ses propres livraisons. "
            "Client : ses propres commandes."
        ),
        parameters=[
            OpenApiParameter("type", str, description="directe | livraison"),
            OpenApiParameter("status", str, description="Statut de la vente"),
            OpenApiParameter("payment_status", str, description="impayee | partiellement_payee | soldee"),
            OpenApiParameter("agent_id", int, description="Filtrer par agent"),
            OpenApiParameter("client_id", int, description="Filtrer par client"),
            OpenApiParameter("drink_id", int, description="Filtrer par boisson"),
            OpenApiParameter("start", str, description="Date de début YYYY-MM-DD"),
            OpenApiParameter("end", str, description="Date de fin YYYY-MM-DD"),
        ],
    )
    def get(self, request):
        role = request.user.role.code
        qs = Sale.objects.select_related(
            "client__user", "agent__user", "created_by", "delivery_point",
        ).prefetch_related("items__drink").order_by("-created_at")

        if role == "agent":
            qs = qs.filter(agent__user=request.user, type=Sale.Type.LIVRAISON)
        elif role == "client":
            try:
                client = Client.objects.get(user=request.user)
                qs = qs.filter(client=client)
            except Client.DoesNotExist:
                return Response([])

        sale_type = request.query_params.get("type")
        if sale_type:
            qs = qs.filter(type=sale_type)

        sale_status = request.query_params.get("status")
        if sale_status:
            qs = qs.filter(status=sale_status)

        payment_status = request.query_params.get("payment_status")
        if payment_status:
            qs = qs.filter(payment_status=payment_status)

        agent_id = request.query_params.get("agent_id")
        if agent_id:
            qs = qs.filter(agent_id=agent_id)

        client_id = request.query_params.get("client_id")
        if client_id:
            qs = qs.filter(client_id=client_id)

        drink_id = request.query_params.get("drink_id")
        if drink_id:
            qs = qs.filter(items__drink_id=drink_id).distinct()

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

        return Response(SaleSerializer(qs, many=True, context={"request": request}).data)


# ---------------------------------------------------------------------------
# GET /sales/{id}
# ---------------------------------------------------------------------------
class SaleDetailView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "sales.view"

    @extend_schema(responses=SaleSerializer, summary="Détail d'une vente")
    def get(self, request, pk):
        sale = _get_sale(pk)
        if not sale:
            return Response({"detail": "Vente introuvable."}, status=status.HTTP_404_NOT_FOUND)

        role = request.user.role.code
        if role == "agent" and (sale.agent is None or sale.agent.user_id != request.user.pk):
            return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)
        if role == "client":
            try:
                client = Client.objects.get(user=request.user)
            except Client.DoesNotExist:
                return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)
            if sale.client_id != client.pk:
                return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)

        return Response(SaleSerializer(sale, context={"request": request}).data)


# ---------------------------------------------------------------------------
# POST /sales/direct
# ---------------------------------------------------------------------------
class SaleDirectCreateView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "sales.create_direct"

    @extend_schema(
        request=SaleCreateDirectSerializer,
        responses={201: SaleSerializer},
        summary="Enregistrer une vente directe",
        description=(
            "Crée une vente directe (paiement intégral ou partiel avec crédit). "
            "Le stock est déduit atomiquement. "
            "Renvoie 409 si certains produits sont en rupture."
        ),
    )
    def post(self, request):
        serializer = SaleCreateDirectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        from accounts.models import User
        try:
            client_user = User.objects.select_related("client_profile").get(
                phone=data["client_phone"], is_active=True,
            )
        except User.DoesNotExist:
            return Response({"detail": "Client introuvable."}, status=status.HTTP_404_NOT_FOUND)

        try:
            client = client_user.client_profile
        except Client.DoesNotExist:
            return Response({"detail": "Ce numéro n'appartient pas à un client."}, status=status.HTTP_400_BAD_REQUEST)

        credit_data = data.get("credit") or None
        has_credit = bool(credit_data)

        if has_credit and not request.user.has_permission("credit.manage"):
            return Response(
                {"detail": "Permission refusée pour accorder un crédit (credit.manage requis)."},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            with transaction.atomic():
                sale = Sale(
                    type=Sale.Type.DIRECTE,
                    status=Sale.Status.TERMINEE,
                    client=client,
                    created_by=request.user,
                    total=Decimal("0"),
                    amount_paid=Decimal("0"),
                )

                if has_credit:
                    from datetime import date as _date
                    upfront = credit_data.get("upfront_required")
                    sale.credit_granted_by = request.user
                    sale.credit_granted_at = timezone.now()
                    sale.credit_note = credit_data.get("note", "")
                    due_str = credit_data.get("due_date")
                    sale.credit_due_date = _date.fromisoformat(str(due_str)) if due_str else None
                    if upfront is not None:
                        sale.upfront_required = Decimal(str(upfront))

                sale.save()

                items_to_create, total, unavailable = _build_items(sale, data["items"])
                if unavailable:
                    raise _StockUnavailable(unavailable)

                sale.total = total
                if has_credit:
                    upfront_val = credit_data.get("upfront_required")
                    sale.amount_paid = Decimal(str(upfront_val)) if upfront_val is not None else Decimal("0")
                else:
                    sale.amount_paid = total

                sale.save(update_fields=[
                    "total", "amount_paid",
                    "credit_granted_by", "credit_granted_at",
                    "credit_note", "credit_due_date", "upfront_required",
                ])

                SaleItem.objects.bulk_create(items_to_create)
                _deduct_stock(items_to_create, sale, request.user, StockMovement.Reason.VENTE_DIRECTE)

                Payment.objects.create(
                    sale=sale,
                    amount=sale.amount_paid if sale.amount_paid > 0 else total,
                    method=data["payment_method"],
                    reference=data.get("payment_reference", ""),
                    status=Payment.Status.CONFIRME,
                    declared_by=request.user,
                    confirmed_by=request.user,
                    confirmed_at=timezone.now(),
                )

                Receipt.objects.create(
                    type=Receipt.Type.VENTE,
                    sale=sale,
                    issued_by=request.user,
                )

        except _StockUnavailable as exc:
            return Response(
                {"code": "stock_insuffisant", "unavailable": exc.items},
                status=status.HTTP_409_CONFLICT,
            )

        sale.refresh_from_db()
        return Response(
            SaleSerializer(sale, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


# ---------------------------------------------------------------------------
# GET /orders   POST /orders
# ---------------------------------------------------------------------------
class OrderListCreateView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]

    def get_required_permission(self):
        return "orders.create" if self.request.method == "POST" else "orders.view"

    @property
    def required_permission(self):
        return self.get_required_permission()

    @extend_schema(
        responses=SaleSerializer(many=True),
        summary="Lister les commandes (livraisons)",
        parameters=[
            OpenApiParameter("status", str, description="Filtrer par statut"),
        ],
    )
    def get(self, request):
        role = request.user.role.code
        qs = Sale.objects.filter(type=Sale.Type.LIVRAISON).select_related(
            "client__user", "agent__user", "created_by", "delivery_point",
        ).prefetch_related("items__drink").order_by("-created_at")

        if role == "agent":
            qs = qs.filter(agent__user=request.user)
        elif role == "client":
            try:
                client = Client.objects.get(user=request.user)
                qs = qs.filter(client=client)
            except Client.DoesNotExist:
                return Response([])

        sale_status = request.query_params.get("status")
        if sale_status:
            qs = qs.filter(status=sale_status)

        return Response(SaleSerializer(qs, many=True, context={"request": request}).data)

    @extend_schema(
        request=OrderCreateSerializer,
        responses={201: SaleSerializer},
        summary="Passer une commande (livraison)",
        description=(
            "Le client crée une commande. Le stock est réservé atomiquement. "
            "La commande passe en 'en_attente' — le client doit ensuite déclarer son paiement. "
            "Renvoie 409 si certains produits sont en rupture."
        ),
    )
    def post(self, request):
        try:
            client = Client.objects.get(user=request.user)
        except Client.DoesNotExist:
            return Response({"detail": "Profil client introuvable."}, status=status.HTTP_403_FORBIDDEN)

        serializer = OrderCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            dp = DeliveryPoint.objects.get(pk=data["delivery_point_id"], client=client)
        except DeliveryPoint.DoesNotExist:
            return Response(
                {"detail": "Ce point de livraison ne vous appartient pas."},
                status=status.HTTP_403_FORBIDDEN,
            )

        delivery_code = str(secrets.randbelow(900000) + 100000)

        try:
            with transaction.atomic():
                sale = Sale(
                    type=Sale.Type.LIVRAISON,
                    status=Sale.Status.EN_ATTENTE,
                    client=client,
                    created_by=request.user,
                    delivery_point=dp,
                    delivery_address=dp.address,
                    latitude=dp.latitude,
                    longitude=dp.longitude,
                    delivery_code=delivery_code,
                    total=Decimal("0"),
                    amount_paid=Decimal("0"),
                    expires_at=timezone.now() + timedelta(hours=24),
                )
                sale.save()

                items_to_create, total, unavailable = _build_items(sale, data["items"])
                if unavailable:
                    raise _StockUnavailable(unavailable)

                sale.total = total
                sale.save(update_fields=["total"])

                SaleItem.objects.bulk_create(items_to_create)
                _deduct_stock(items_to_create, sale, request.user, StockMovement.Reason.COMMANDE)

        except _StockUnavailable as exc:
            return Response(
                {"code": "stock_insuffisant", "unavailable": exc.items},
                status=status.HTTP_409_CONFLICT,
            )

        sale.refresh_from_db()
        return Response(
            SaleSerializer(sale, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


# ---------------------------------------------------------------------------
# GET /orders/{id}
# ---------------------------------------------------------------------------
class OrderDetailView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "orders.view"

    @extend_schema(responses=SaleSerializer, summary="Détail d'une commande")
    def get(self, request, pk):
        sale = _get_sale(pk)
        if not sale or sale.type != Sale.Type.LIVRAISON:
            return Response({"detail": "Commande introuvable."}, status=status.HTTP_404_NOT_FOUND)

        role = request.user.role.code
        if role == "agent" and (sale.agent is None or sale.agent.user_id != request.user.pk):
            return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)
        if role == "client":
            try:
                client = Client.objects.get(user=request.user)
            except Client.DoesNotExist:
                return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)
            if sale.client_id != client.pk:
                return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)

        return Response(SaleSerializer(sale, context={"request": request}).data)


# ---------------------------------------------------------------------------
# GET /orders/queue
# ---------------------------------------------------------------------------
class OrderQueueView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "deliveries.reassign"

    @extend_schema(
        responses=SaleSerializer(many=True),
        summary="File d'attente — commandes payées sans livreur",
    )
    def get(self, request):
        qs = Sale.objects.filter(
            type=Sale.Type.LIVRAISON,
            status=Sale.Status.PAYEE,
            agent__isnull=True,
        ).select_related(
            "client__user", "created_by", "delivery_point",
        ).prefetch_related("items__drink").order_by("created_at")

        return Response(SaleSerializer(qs, many=True, context={"request": request}).data)


# ---------------------------------------------------------------------------
# POST /orders/{id}/assign
# ---------------------------------------------------------------------------
class OrderAssignView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "deliveries.reassign"

    @extend_schema(
        request=AssignAgentSerializer,
        responses=SaleSerializer,
        summary="Attribuer un livreur à une commande",
        description=(
            "Avec agent_id : attribution manuelle. "
            "Sans agent_id (ou null) : relance l'attribution automatique."
        ),
    )
    def post(self, request, pk):
        sale = _get_sale(pk)
        if not sale or sale.type != Sale.Type.LIVRAISON:
            return Response({"detail": "Commande introuvable."}, status=status.HTTP_404_NOT_FOUND)

        if sale.status != Sale.Status.PAYEE:
            return Response(
                {"detail": f"Impossible d'attribuer un livreur : statut '{sale.status}'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = AssignAgentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        agent_id = serializer.validated_data.get("agent_id")

        with transaction.atomic():
            if agent_id:
                from agents.models import Agent
                try:
                    agent = Agent.objects.select_for_update().get(pk=agent_id, user__is_active=True)
                except Agent.DoesNotExist:
                    return Response({"detail": "Agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

                Sale.objects.filter(pk=sale.pk).update(
                    agent=agent,
                    status=Sale.Status.ACCEPTEE,
                    assigned_at=timezone.now(),
                )
                from agents.models import Agent as AgentModel
                AgentModel.objects.filter(pk=agent.pk).update(
                    availability=AgentModel.Availability.OCCUPE,
                )
            else:
                assigned = _auto_assign(sale)
                if not assigned:
                    return Response(
                        {"detail": "Aucun agent disponible pour le moment."},
                        status=status.HTTP_409_CONFLICT,
                    )

        sale.refresh_from_db()
        # Notifier le client et l'agent
        from core.services import log_activity, notify_order_assigned
        notify_order_assigned(sale)
        log_activity(
            request.user, "order.assign",
            entity_type="sale", entity_id=sale.pk,
            details={"sale_id": sale.pk, "agent_id": sale.agent_id},
            request=request,
        )
        return Response(SaleSerializer(sale, context={"request": request}).data)


# ---------------------------------------------------------------------------
# GET /deliveries/mine  (agent uniquement)
# ---------------------------------------------------------------------------
class DeliveryMineView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "deliveries.validate"

    @extend_schema(
        responses=SaleSerializer(many=True),
        summary="Mes livraisons attribuées",
        parameters=[
            OpenApiParameter("status", str, description="Filtrer par statut (acceptee, livree…)"),
        ],
    )
    def get(self, request):
        from agents.models import Agent
        try:
            agent = Agent.objects.get(user=request.user)
        except Agent.DoesNotExist:
            return Response({"detail": "Profil agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        qs = Sale.objects.filter(
            type=Sale.Type.LIVRAISON, agent=agent,
        ).select_related(
            "client__user", "created_by", "delivery_point",
        ).prefetch_related("items__drink").order_by("-created_at")

        sale_status = request.query_params.get("status")
        if sale_status:
            qs = qs.filter(status=sale_status)

        return Response(SaleSerializer(qs, many=True, context={"request": request}).data)


# ---------------------------------------------------------------------------
# POST /orders/{id}/deliver
# ---------------------------------------------------------------------------
class OrderDeliverView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "deliveries.validate"

    @extend_schema(
        request=DeliverSerializer,
        responses=SaleSerializer,
        summary="Valider une livraison",
        description=(
            "L'agent soumet le code de livraison et sa position GPS. "
            "Le code est vérifié (3 essais max). "
            "La position doit être dans un rayon de 100 m du point de livraison."
        ),
    )
    def post(self, request, pk):
        sale = _get_sale(pk)
        if not sale or sale.type != Sale.Type.LIVRAISON:
            return Response({"detail": "Commande introuvable."}, status=status.HTTP_404_NOT_FOUND)

        from agents.models import Agent
        try:
            agent = Agent.objects.get(user=request.user)
        except Agent.DoesNotExist:
            return Response({"detail": "Profil agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        if sale.agent_id != agent.user_id:
            return Response(
                {"detail": "Cette livraison ne vous est pas attribuée."},
                status=status.HTTP_403_FORBIDDEN,
            )

        if sale.status != Sale.Status.ACCEPTEE:
            return Response(
                {"detail": f"Impossible de valider : statut '{sale.status}'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = DeliverSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # Vérification géographique
        if sale.latitude and sale.longitude:
            dist = _haversine_m(
                data["latitude"], data["longitude"],
                sale.latitude, sale.longitude,
            )
            if dist > DELIVERY_RADIUS_M:
                return Response(
                    {"detail": f"Trop loin du point de livraison ({dist:.0f} m, max {DELIVERY_RADIUS_M} m)."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        with transaction.atomic():
            sale_locked = Sale.objects.select_for_update().get(pk=sale.pk)

            if sale_locked.code_attempts >= 3:
                return Response(
                    {"detail": "Nombre maximal de tentatives atteint."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if data["code"] != sale_locked.delivery_code:
                Sale.objects.filter(pk=sale.pk).update(code_attempts=F("code_attempts") + 1)
                remaining = 3 - (sale_locked.code_attempts + 1)
                return Response(
                    {"detail": f"Code invalide. {remaining} tentative(s) restante(s)."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            Sale.objects.filter(pk=sale.pk).update(
                status=Sale.Status.LIVREE,
                delivered_at=timezone.now(),
            )

            from agents.models import Agent as AgentModel
            AgentModel.objects.filter(pk=agent.pk).update(
                availability=AgentModel.Availability.DISPO,
            )

            Receipt.objects.create(
                type=Receipt.Type.BON_LIVRAISON,
                sale=sale_locked,
                issued_by=request.user,
            )

        sale.refresh_from_db()
        # Notifications + log
        from core.services import log_activity, notify_order_delivered
        notify_order_delivered(sale)
        log_activity(
            request.user, "order.deliver",
            entity_type="sale", entity_id=sale.pk,
            details={"sale_id": sale.pk},
            request=request,
        )
        return Response(SaleSerializer(sale, context={"request": request}).data)


# ---------------------------------------------------------------------------
# POST /orders/{id}/delivery-failed
# ---------------------------------------------------------------------------
class OrderDeliveryFailedView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "deliveries.validate"

    @extend_schema(
        request=DeliveryFailedSerializer,
        responses=SaleSerializer,
        summary="Signaler une livraison impossible",
        description="L'agent signale qu'il ne peut pas livrer. La commande repasse en 'payee' et l'agent est libéré.",
    )
    def post(self, request, pk):
        sale = _get_sale(pk)
        if not sale or sale.type != Sale.Type.LIVRAISON:
            return Response({"detail": "Commande introuvable."}, status=status.HTTP_404_NOT_FOUND)

        from agents.models import Agent
        try:
            agent = Agent.objects.get(user=request.user)
        except Agent.DoesNotExist:
            return Response({"detail": "Profil agent introuvable."}, status=status.HTTP_404_NOT_FOUND)

        if sale.agent_id != agent.user_id:
            return Response(
                {"detail": "Cette livraison ne vous est pas attribuée."},
                status=status.HTTP_403_FORBIDDEN,
            )

        if sale.status != Sale.Status.ACCEPTEE:
            return Response(
                {"detail": f"Statut '{sale.status}' : impossible de signaler un échec."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = DeliveryFailedSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        with transaction.atomic():
            Sale.objects.filter(pk=sale.pk).update(
                status=Sale.Status.PAYEE,
                agent=None,
                assigned_at=None,
            )
            from agents.models import Agent as AgentModel
            AgentModel.objects.filter(pk=agent.pk).update(
                availability=AgentModel.Availability.DISPO,
            )

        sale.refresh_from_db()
        return Response(SaleSerializer(sale, context={"request": request}).data)


# ---------------------------------------------------------------------------
# POST /orders/{id}/force-deliver
# ---------------------------------------------------------------------------
class OrderForceDeliverView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "deliveries.force_validate"

    @extend_schema(
        request=ForceDeliverSerializer,
        responses=SaleSerializer,
        summary="Forcer la validation d'une livraison",
        description="Admin / gestionnaire uniquement. Motif obligatoire, tracé dans forced_by.",
    )
    def post(self, request, pk):
        sale = _get_sale(pk)
        if not sale or sale.type != Sale.Type.LIVRAISON:
            return Response({"detail": "Commande introuvable."}, status=status.HTTP_404_NOT_FOUND)

        if sale.status != Sale.Status.ACCEPTEE:
            return Response(
                {"detail": f"Statut '{sale.status}' : impossible de forcer la validation."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = ForceDeliverSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        with transaction.atomic():
            Sale.objects.filter(pk=sale.pk).update(
                status=Sale.Status.LIVREE,
                delivered_at=timezone.now(),
                forced_by=request.user,
            )

            if sale.agent_id:
                from agents.models import Agent as AgentModel
                AgentModel.objects.filter(pk=sale.agent_id).update(
                    availability=AgentModel.Availability.DISPO,
                )

            Receipt.objects.create(
                type=Receipt.Type.BON_LIVRAISON,
                sale=sale,
                issued_by=request.user,
            )

        sale.refresh_from_db()
        return Response(SaleSerializer(sale, context={"request": request}).data)


# ---------------------------------------------------------------------------
# POST /orders/{id}/cancel  — client annule sa commande
# ---------------------------------------------------------------------------
class OrderCancelView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "orders.create"

    @extend_schema(
        responses=SaleSerializer,
        summary="Annuler une commande",
        description=(
            "Le client peut annuler sa commande tant qu'elle est en 'en_attente'. "
            "Une commande déjà payée, acceptée ou livrée ne peut pas être annulée par le client — "
            "contacter un gestionnaire."
        ),
    )
    def post(self, request, pk):
        sale = _get_sale(pk)
        if not sale or sale.type != Sale.Type.LIVRAISON:
            return Response({"detail": "Commande introuvable."}, status=status.HTTP_404_NOT_FOUND)

        # Seul le client propriétaire peut annuler
        try:
            from clients.models import Client
            client = Client.objects.get(user=request.user)
        except Client.DoesNotExist:
            return Response({"detail": "Profil client introuvable."}, status=status.HTTP_403_FORBIDDEN)

        if sale.client_id != client.pk:
            return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)

        if sale.status != Sale.Status.EN_ATTENTE:
            return Response(
                {"detail": f"Une commande au statut '{sale.status}' ne peut pas être annulée. Contactez un gestionnaire."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            # Remettre le stock
            from catalog.models import Stock, StockMovement
            items = SaleItem.objects.filter(sale=sale)
            for item in items:
                Stock.objects.filter(drink_id=item.drink_id).update(
                    quantity=F("quantity") + item.quantity
                )
                StockMovement.objects.create(
                    drink_id=item.drink_id,
                    delta=item.quantity,
                    reason=StockMovement.Reason.REMISE_EXPIRATION,
                    sale=sale,
                    created_by=request.user,
                )

            Sale.objects.filter(pk=sale.pk).update(status=Sale.Status.ANNULEE)

        sale.refresh_from_db()

        # Notification + log
        from core.services import log_activity, notify_order_cancelled
        notify_order_cancelled(sale)
        log_activity(
            request.user, "order.cancel",
            entity_type="sale", entity_id=sale.pk,
            details={"sale_id": sale.pk},
            request=request,
        )

        return Response(SaleSerializer(sale, context={"request": request}).data)
