from decimal import Decimal

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import HasPermission
from clients.models import Client

from .models import Payment, Receipt, Sale
from .payment_serializers import (
    CreditGrantSerializer,
    CreditSaleSerializer,
    OrderPaymentDeclareSerializer,
    PaymentConfirmSerializer,
    PaymentRejectSerializer,
    PaymentSerializer,
    SalePaymentRecordSerializer,
)


def _get_sale(pk):
    try:
        return Sale.objects.select_related(
            "client__user", "credit_granted_by",
        ).get(pk=pk)
    except Sale.DoesNotExist:
        return None


def _get_payment(pk):
    try:
        return Payment.objects.select_related(
            "sale__client__user", "declared_by", "confirmed_by",
        ).get(pk=pk)
    except Payment.DoesNotExist:
        return None


def _trigger_auto_assign(sale):
    """Déclenche l'attribution automatique si la commande vient de passer 'payée'."""
    from sales.views import _auto_assign
    _auto_assign(sale)


# ---------------------------------------------------------------------------
# POST /orders/{id}/payments  — client déclare son paiement
# ---------------------------------------------------------------------------
class OrderPaymentDeclareView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "orders.create"

    @extend_schema(
        request=OrderPaymentDeclareSerializer,
        responses={201: PaymentSerializer},
        summary="Déclarer un paiement sur une commande",
        description=(
            "Le client soumet son mode de paiement et sa référence. "
            "Le paiement est créé en 'en_attente' — un gestionnaire doit le confirmer. "
            "Le montant ne peut pas dépasser le reste à payer."
        ),
    )
    def post(self, request, pk):
        sale = _get_sale(pk)
        if not sale or sale.type != Sale.Type.LIVRAISON:
            return Response({"detail": "Commande introuvable."}, status=status.HTTP_404_NOT_FOUND)

        # Seul le client propriétaire de la commande
        try:
            client = Client.objects.get(user=request.user)
        except Client.DoesNotExist:
            return Response({"detail": "Profil client introuvable."}, status=status.HTTP_403_FORBIDDEN)

        if sale.client_id != client.pk:
            return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)

        if sale.status not in (Sale.Status.EN_ATTENTE,):
            return Response(
                {"detail": f"Impossible de déclarer un paiement sur une commande au statut '{sale.status}'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = OrderPaymentDeclareSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # Le montant ne doit pas dépasser le reste à payer
        if data["amount"] > sale.remaining:
            return Response(
                {"detail": f"Le montant ({data['amount']}) dépasse le reste à payer ({sale.remaining})."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        payment = Payment.objects.create(
            sale=sale,
            amount=data["amount"],
            method=data["method"],
            reference=data.get("reference", ""),
            status=Payment.Status.EN_ATTENTE,
            declared_by=request.user,
        )

        return Response(
            PaymentSerializer(payment).data,
            status=status.HTTP_201_CREATED,
        )


# ---------------------------------------------------------------------------
# POST /sales/{id}/payments  — gestionnaire enregistre un versement
# ---------------------------------------------------------------------------
class SalePaymentRecordView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "payments.record"

    @extend_schema(
        request=SalePaymentRecordSerializer,
        responses={201: PaymentSerializer},
        summary="Enregistrer un versement sur une vente",
        description=(
            "Enregistre un versement en 'en_attente'. "
            "Un versement partiel (ne soldant pas la vente) exige la permission 'credit.manage'. "
            "Le montant ne peut pas dépasser le reste à payer."
        ),
    )
    def post(self, request, pk):
        sale = _get_sale(pk)
        if not sale:
            return Response({"detail": "Vente introuvable."}, status=status.HTTP_404_NOT_FOUND)

        if sale.status in (Sale.Status.ANNULEE,):
            return Response(
                {"detail": "Impossible d'enregistrer un paiement sur une vente annulée."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = SalePaymentRecordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if data["amount"] > sale.remaining:
            return Response(
                {"detail": f"Le montant ({data['amount']}) dépasse le reste à payer ({sale.remaining})."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Un versement partiel exige credit.manage
        new_paid = sale.amount_paid + data["amount"]
        is_partial = new_paid < sale.total
        if is_partial and not request.user.has_permission("credit.manage"):
            return Response(
                {"detail": "Un versement partiel nécessite la permission 'credit.manage'."},
                status=status.HTTP_403_FORBIDDEN,
            )

        payment = Payment.objects.create(
            sale=sale,
            amount=data["amount"],
            method=data["method"],
            reference=data.get("reference", ""),
            status=Payment.Status.EN_ATTENTE,
            declared_by=request.user,
        )

        return Response(
            PaymentSerializer(payment).data,
            status=status.HTTP_201_CREATED,
        )


# ---------------------------------------------------------------------------
# POST /payments/{id}/confirm
# ---------------------------------------------------------------------------
class PaymentConfirmView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "payments.record"

    @extend_schema(
        request=PaymentConfirmSerializer,
        responses={200: PaymentSerializer},
        summary="Confirmer un paiement",
        description=(
            "Met à jour Sale.amount_paid atomiquement (select_for_update). "
            "Si la part exigée avant livraison est atteinte, passe la commande à 'payée' "
            "et déclenche l'attribution automatique d'un livreur. "
            "Génère un reçu de paiement."
        ),
    )
    def post(self, request, pk):
        payment = _get_payment(pk)
        if not payment:
            return Response({"detail": "Paiement introuvable."}, status=status.HTTP_404_NOT_FOUND)

        if payment.status != Payment.Status.EN_ATTENTE:
            return Response(
                {"detail": f"Ce paiement est déjà au statut '{payment.status}'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            sale = Sale.objects.select_for_update().get(pk=payment.sale_id)

            if sale.status == Sale.Status.ANNULEE:
                return Response(
                    {"detail": "Impossible de confirmer un paiement sur une vente annulée."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Vérifier que le paiement ne dépasse pas le reste à payer
            if payment.amount > sale.remaining:
                return Response(
                    {"detail": f"Le montant ({payment.amount}) dépasse le reste à payer ({sale.remaining})."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            now = timezone.now()

            # Confirmer le paiement
            Payment.objects.filter(pk=payment.pk).update(
                status=Payment.Status.CONFIRME,
                confirmed_by=request.user,
                confirmed_at=now,
            )

            # Mettre à jour le montant payé sur la vente
            new_amount_paid = sale.amount_paid + payment.amount
            Sale.objects.filter(pk=sale.pk).update(amount_paid=new_amount_paid)

            # Déterminer le seuil pour passer la commande à "payée"
            # Sans crédit : paiement intégral. Avec crédit : upfront_required (ou 0 si null)
            threshold = sale.upfront_required if sale.upfront_required is not None else sale.total

            order_now_payable = (
                sale.type == Sale.Type.LIVRAISON
                and sale.status == Sale.Status.EN_ATTENTE
                and new_amount_paid >= threshold
            )

            if order_now_payable:
                Sale.objects.filter(pk=sale.pk).update(status=Sale.Status.PAYEE)

            # Émettre le reçu de paiement
            Receipt.objects.create(
                type=Receipt.Type.PAIEMENT,
                sale=sale,
                payment=payment,
                issued_by=request.user,
            )

        # Recharger pour récupérer les valeurs générées
        payment.refresh_from_db()
        sale.refresh_from_db()

        # Notifications + log
        from core.services import log_activity, notify_payment_confirmed
        notify_payment_confirmed(sale, payment)
        log_activity(
            request.user, "payment.confirm",
            entity_type="payment", entity_id=payment.pk,
            details={"sale_id": sale.pk, "amount": str(payment.amount)},
            request=request,
        )

        # Déclencher l'attribution hors de la transaction pour éviter les deadlocks
        if order_now_payable:
            _trigger_auto_assign(sale)

        return Response(PaymentSerializer(payment).data)


# ---------------------------------------------------------------------------
# POST /payments/{id}/reject
# ---------------------------------------------------------------------------
class PaymentRejectView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "payments.record"

    @extend_schema(
        request=PaymentRejectSerializer,
        responses={200: PaymentSerializer},
        summary="Rejeter un paiement",
        description="Motif obligatoire. Le paiement passe à 'rejeté' ; Sale.amount_paid n'est pas modifié.",
    )
    def post(self, request, pk):
        payment = _get_payment(pk)
        if not payment:
            return Response({"detail": "Paiement introuvable."}, status=status.HTTP_404_NOT_FOUND)

        if payment.status != Payment.Status.EN_ATTENTE:
            return Response(
                {"detail": f"Ce paiement est déjà au statut '{payment.status}'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = PaymentRejectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        Payment.objects.filter(pk=payment.pk).update(
            status=Payment.Status.REJETE,
        )

        payment.refresh_from_db()
        return Response(PaymentSerializer(payment).data)


# ---------------------------------------------------------------------------
# GET /payments
# ---------------------------------------------------------------------------
class PaymentListView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "payments.view"

    @extend_schema(
        responses=PaymentSerializer(many=True),
        summary="Lister les paiements",
        description="Admin/gestionnaire : tous. Client : les siens uniquement.",
        parameters=[
            OpenApiParameter("client_id", int, description="Filtrer par client"),
            OpenApiParameter("status", str, description="Filtrer par statut (en_attente, confirme, rejete)"),
            OpenApiParameter("sale_id", int, description="Filtrer par vente"),
        ],
    )
    def get(self, request):
        qs = Payment.objects.select_related(
            "sale__client__user", "declared_by", "confirmed_by",
        ).order_by("-created_at")

        role = request.user.role.code
        if role == "client":
            try:
                client = Client.objects.get(user=request.user)
                qs = qs.filter(sale__client=client)
            except Client.DoesNotExist:
                return Response([])

        client_id = request.query_params.get("client_id")
        if client_id:
            qs = qs.filter(sale__client_id=client_id)

        payment_status = request.query_params.get("status")
        if payment_status:
            qs = qs.filter(status=payment_status)

        sale_id = request.query_params.get("sale_id")
        if sale_id:
            qs = qs.filter(sale_id=sale_id)

        return Response(PaymentSerializer(qs, many=True).data)


# ---------------------------------------------------------------------------
# GET /sales/{id}/payments   POST /sales/{id}/payments
# ---------------------------------------------------------------------------
class SalePaymentsView(APIView):
    """
    GET  → liste les paiements (payments.view)
    POST → enregistre un versement (payments.record)
    """
    permission_classes = [IsAuthenticated, HasPermission]

    def get_required_permission(self):
        return "payments.record" if self.request.method == "POST" else "payments.view"

    @property
    def required_permission(self):
        return self.get_required_permission()

    @extend_schema(
        responses=PaymentSerializer(many=True),
        summary="Paiements d'une vente",
    )
    def get(self, request, pk):
        sale = _get_sale(pk)
        if not sale:
            return Response({"detail": "Vente introuvable."}, status=status.HTTP_404_NOT_FOUND)

        role = request.user.role.code
        if role == "client":
            try:
                client = Client.objects.get(user=request.user)
            except Client.DoesNotExist:
                return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)
            if sale.client_id != client.pk:
                return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)

        qs = Payment.objects.filter(sale=sale).select_related(
            "declared_by", "confirmed_by",
        ).order_by("-created_at")

        return Response(PaymentSerializer(qs, many=True).data)

    @extend_schema(
        request=SalePaymentRecordSerializer,
        responses={201: PaymentSerializer},
        summary="Enregistrer un versement sur une vente",
        description=(
            "Enregistre un versement en 'en_attente'. "
            "Un versement partiel (ne soldant pas la vente) exige la permission 'credit.manage'. "
            "Le montant ne peut pas dépasser le reste à payer."
        ),
    )
    def post(self, request, pk):
        sale = _get_sale(pk)
        if not sale:
            return Response({"detail": "Vente introuvable."}, status=status.HTTP_404_NOT_FOUND)

        if sale.status == Sale.Status.ANNULEE:
            return Response(
                {"detail": "Impossible d'enregistrer un paiement sur une vente annulée."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = SalePaymentRecordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if data["amount"] > sale.remaining:
            return Response(
                {"detail": f"Le montant ({data['amount']}) dépasse le reste à payer ({sale.remaining})."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        new_paid = sale.amount_paid + data["amount"]
        is_partial = new_paid < sale.total
        if is_partial and not request.user.has_permission("credit.manage"):
            return Response(
                {"detail": "Un versement partiel nécessite la permission 'credit.manage'."},
                status=status.HTTP_403_FORBIDDEN,
            )

        payment = Payment.objects.create(
            sale=sale,
            amount=data["amount"],
            method=data["method"],
            reference=data.get("reference", ""),
            status=Payment.Status.EN_ATTENTE,
            declared_by=request.user,
        )

        return Response(PaymentSerializer(payment).data, status=status.HTTP_201_CREATED)


# ---------------------------------------------------------------------------
# GET /credits
# ---------------------------------------------------------------------------
class CreditListView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "payments.view"

    @extend_schema(
        responses=CreditSaleSerializer(many=True),
        summary="Ventes à crédit et restes à payer",
        description="Liste toutes les ventes avec un crédit accordé et un reste à payer non nul.",
        parameters=[
            OpenApiParameter("client_id", int, description="Filtrer par client"),
            OpenApiParameter("overdue", bool, description="true = uniquement les crédits en retard"),
        ],
    )
    def get(self, request):
        from datetime import date

        qs = Sale.objects.filter(
            credit_granted_by__isnull=False,
        ).exclude(
            payment_status="soldee",
        ).select_related(
            "client__user", "credit_granted_by",
        ).order_by("credit_due_date", "-created_at")

        client_id = request.query_params.get("client_id")
        if client_id:
            qs = qs.filter(client_id=client_id)

        if request.query_params.get("overdue", "").lower() == "true":
            qs = qs.filter(credit_due_date__lt=date.today())

        return Response(CreditSaleSerializer(qs, many=True).data)


# ---------------------------------------------------------------------------
# POST /sales/{id}/credit
# ---------------------------------------------------------------------------
class SaleCreditGrantView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "credit.manage"

    @extend_schema(
        request=CreditGrantSerializer,
        responses={200: CreditSaleSerializer},
        summary="Accorder un crédit sur une vente",
        description=(
            "Gestionnaire ou administrateur. "
            "Paramètres : note libre, échéance, part à payer avant livraison (upfront_required). "
            "Si upfront_required = 0 ou déjà réglé, passe la commande à 'payée' et déclenche l'attribution."
        ),
    )
    def post(self, request, pk):
        sale = _get_sale(pk)
        if not sale:
            return Response({"detail": "Vente introuvable."}, status=status.HTTP_404_NOT_FOUND)

        # Un crédit ne peut pas être accordé sur une vente déjà soldée ou annulée
        if sale.status in (Sale.Status.ANNULEE, Sale.Status.LIVREE, Sale.Status.TERMINEE):
            return Response(
                {"detail": f"Impossible d'accorder un crédit sur une vente au statut '{sale.status}'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if sale.credit_granted_by_id:
            return Response(
                {"detail": "Un crédit a déjà été accordé sur cette vente."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = CreditGrantSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        upfront = data.get("upfront_required")

        # upfront ne peut pas dépasser le total
        if upfront is not None and upfront > sale.total:
            return Response(
                {"detail": f"La part à payer ({upfront}) ne peut pas dépasser le total ({sale.total})."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            sale_locked = Sale.objects.select_for_update().get(pk=sale.pk)

            now = timezone.now()
            update_fields = {
                "credit_granted_by": request.user,
                "credit_granted_at": now,
                "credit_note": data.get("note", ""),
                "credit_due_date": data.get("due_date"),
                "upfront_required": upfront,
                "upfront_set_by": request.user,
            }

            # Déterminer si la commande peut passer immédiatement à "payée"
            threshold = upfront if upfront is not None else sale_locked.total
            order_ready = (
                sale_locked.type == Sale.Type.LIVRAISON
                and sale_locked.status == Sale.Status.EN_ATTENTE
                and sale_locked.amount_paid >= threshold
            )

            if order_ready:
                update_fields["status"] = Sale.Status.PAYEE

            Sale.objects.filter(pk=sale.pk).update(**update_fields)

        sale.refresh_from_db()

        if order_ready:
            _trigger_auto_assign(sale)

        return Response(CreditSaleSerializer(sale).data)
