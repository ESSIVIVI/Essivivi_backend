from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import HasPermission
from clients.models import Client

from .models import Receipt, Sale


# ---------------------------------------------------------------------------
# Serializers (simples, définis ici pour éviter un fichier supplémentaire)
# ---------------------------------------------------------------------------
class ReceiptSerializer(serializers.ModelSerializer):
    issued_by_name = serializers.SerializerMethodField()
    sale_client_name = serializers.CharField(source="sale.client.business_name", read_only=True)
    sale_total = serializers.DecimalField(source="sale.total", max_digits=12, decimal_places=2, read_only=True)

    class Meta:
        model = Receipt
        fields = [
            "id", "number", "type",
            "sale", "sale_client_name", "sale_total",
            "payment",
            "issued_by", "issued_by_name", "issued_at",
        ]
        read_only_fields = fields

    def get_issued_by_name(self, obj):
        return obj.issued_by.get_full_name() if obj.issued_by else None


class ReceiptIssueSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=Receipt.Type.choices)
    payment_id = serializers.IntegerField(
        required=False, allow_null=True,
        help_text="Obligatoire pour le type 'paiement'.",
    )

    def validate(self, data):
        if data["type"] == Receipt.Type.PAIEMENT and not data.get("payment_id"):
            raise serializers.ValidationError(
                {"payment_id": "Le champ payment_id est obligatoire pour le type 'paiement'."}
            )
        return data


# ---------------------------------------------------------------------------
# GET /receipts
# ---------------------------------------------------------------------------
class ReceiptListView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "receipts.view"

    @extend_schema(
        responses=ReceiptSerializer(many=True),
        summary="Lister les reçus",
        description="Admin/gestionnaire : tous. Client : les siens uniquement.",
        parameters=[
            OpenApiParameter("sale_id", int, description="Filtrer par vente"),
            OpenApiParameter("client_id", int, description="Filtrer par client"),
            OpenApiParameter("type", str, description="vente | paiement | bon_livraison"),
        ],
    )
    def get(self, request):
        qs = Receipt.objects.select_related(
            "sale__client__user", "payment", "issued_by",
        ).order_by("-issued_at")

        role = request.user.role.code
        if role == "client":
            try:
                client = Client.objects.get(user=request.user)
                qs = qs.filter(sale__client=client)
            except Client.DoesNotExist:
                return Response([])

        sale_id = request.query_params.get("sale_id")
        if sale_id:
            qs = qs.filter(sale_id=sale_id)

        client_id = request.query_params.get("client_id")
        if client_id:
            qs = qs.filter(sale__client_id=client_id)

        receipt_type = request.query_params.get("type")
        if receipt_type:
            qs = qs.filter(type=receipt_type)

        return Response(ReceiptSerializer(qs, many=True).data)


# ---------------------------------------------------------------------------
# GET /receipts/{id}/pdf
# ---------------------------------------------------------------------------
class ReceiptPdfView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "receipts.view"

    @extend_schema(
        responses={200: {"type": "object"}},
        summary="Données d'un reçu (PDF à générer côté client)",
        description=(
            "Retourne les données structurées du reçu. "
            "La génération PDF est à la charge du frontend. "
            "Un client ne peut accéder qu'à ses propres reçus."
        ),
    )
    def get(self, request, pk):
        try:
            receipt = Receipt.objects.select_related(
                "sale__client__user",
                "sale__agent__user",
                "sale__created_by",
                "sale__delivery_point",
                "payment",
                "issued_by",
            ).prefetch_related("sale__items__drink").get(pk=pk)
        except Receipt.DoesNotExist:
            return Response({"detail": "Reçu introuvable."}, status=status.HTTP_404_NOT_FOUND)

        role = request.user.role.code
        if role == "client":
            try:
                client = Client.objects.get(user=request.user)
            except Client.DoesNotExist:
                return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)
            if receipt.sale.client_id != client.pk:
                return Response({"detail": "Permission refusée."}, status=status.HTTP_403_FORBIDDEN)

        sale = receipt.sale
        data = {
            "receipt": {
                "number": receipt.number,
                "type": receipt.type,
                "issued_at": receipt.issued_at,
                "issued_by": receipt.issued_by.get_full_name() if receipt.issued_by else None,
            },
            "sale": {
                "id": sale.pk,
                "type": sale.type,
                "status": sale.status,
                "total": sale.total,
                "amount_paid": sale.amount_paid,
                "remaining": sale.remaining,
                "created_at": sale.created_at,
                "delivery_address": sale.delivery_address,
                "delivered_at": sale.delivered_at,
            },
            "client": {
                "id": sale.client.pk,
                "business_name": sale.client.business_name,
                "manager_name": sale.client.manager_name,
                "email": sale.client.user.email,
                "phone": sale.client.user.phone,
            },
            "agent": {
                "name": sale.agent.user.get_full_name(),
            } if sale.agent else None,
            "items": [
                {
                    "drink_name": item.drink.name,
                    "quantity": item.quantity,
                    "unit_price": item.unit_price,
                    "line_total": item.line_total,
                }
                for item in sale.items.all()
            ],
            "payment": {
                "id": receipt.payment.pk,
                "amount": receipt.payment.amount,
                "method": receipt.payment.method,
                "reference": receipt.payment.reference,
                "confirmed_at": receipt.payment.confirmed_at,
            } if receipt.payment else None,
        }
        return Response(data)


# ---------------------------------------------------------------------------
# POST /sales/{id}/receipts
# ---------------------------------------------------------------------------
class SaleReceiptIssueView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "receipts.issue"

    @extend_schema(
        request=ReceiptIssueSerializer,
        responses={201: ReceiptSerializer},
        summary="Émettre (ou réémettre) un reçu",
        description=(
            "Crée un reçu pour la vente. "
            "Type 'vente' : reçu global. "
            "Type 'paiement' : nécessite payment_id. "
            "Type 'bon_livraison' : pour les livraisons."
        ),
    )
    def post(self, request, pk):
        try:
            sale = Sale.objects.select_related("client").get(pk=pk)
        except Sale.DoesNotExist:
            return Response({"detail": "Vente introuvable."}, status=status.HTTP_404_NOT_FOUND)

        serializer = ReceiptIssueSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        payment = None
        if data["type"] == Receipt.Type.PAIEMENT:
            from .models import Payment
            try:
                payment = Payment.objects.get(pk=data["payment_id"], sale=sale)
            except Payment.DoesNotExist:
                return Response(
                    {"detail": "Paiement introuvable pour cette vente."},
                    status=status.HTTP_404_NOT_FOUND,
                )

        if data["type"] == Receipt.Type.BON_LIVRAISON and sale.type != Sale.Type.LIVRAISON:
            return Response(
                {"detail": "Un bon de livraison ne peut être émis que pour une livraison."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        receipt = Receipt.objects.create(
            type=data["type"],
            sale=sale,
            payment=payment,
            issued_by=request.user,
        )

        return Response(ReceiptSerializer(receipt).data, status=status.HTTP_201_CREATED)
