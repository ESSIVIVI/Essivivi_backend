import calendar
from datetime import date, timedelta

from django.db.models import Count, DecimalField, F, Q, Sum
from django.db.models.functions import Coalesce, TruncMonth
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import HasPermission


def _parse_date(value, field_name):
    try:
        return date.fromisoformat(value), None
    except ValueError:
        return None, {"detail": f"Format invalide pour '{field_name}' (YYYY-MM-DD)."}


def _sale_qs():
    from sales.models import Sale
    return Sale.objects


# ---------------------------------------------------------------------------
# GET /stats/dashboard
# ---------------------------------------------------------------------------
class DashboardStatsView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "stats.dashboard"

    @extend_schema(
        responses={"200": {"type": "object"}},
        summary="Tableau de bord global",
        parameters=[
            OpenApiParameter("start", str, description="Date de début YYYY-MM-DD"),
            OpenApiParameter("end", str, description="Date de fin YYYY-MM-DD"),
        ],
    )
    def get(self, request):
        from sales.models import Sale
        from agents.models import Agent
        from clients.models import Client
        from catalog.models import Drink

        qs = Sale.objects.exclude(status="annulee")

        start = request.query_params.get("start")
        end = request.query_params.get("end")

        if start:
            d, err = _parse_date(start, "start")
            if err:
                return Response(err, status=status.HTTP_400_BAD_REQUEST)
            qs = qs.filter(created_at__date__gte=d)

        if end:
            d, err = _parse_date(end, "end")
            if err:
                return Response(err, status=status.HTTP_400_BAD_REQUEST)
            qs = qs.filter(created_at__date__lte=d)

        # --- Agrégats financiers ---
        agg = qs.aggregate(
            total_revenue=Coalesce(Sum("total"), 0, output_field=DecimalField()),
            total_collected=Coalesce(Sum("amount_paid"), 0, output_field=DecimalField()),
            total_remaining=Coalesce(Sum("remaining"), 0, output_field=DecimalField()),
            total_sales=Count("id"),
            direct_sales=Count("id", filter=Q(type="directe")),
            deliveries=Count("id", filter=Q(type="livraison")),
            delivered=Count("id", filter=Q(status="livree")),
            cancelled=Count("id", filter=Q(status="annulee")),
        )

        # --- Meilleur agent (livraisons livrées) ---
        best_agent = (
            qs.filter(type="livraison", status="livree")
            .values("agent__user__first_name", "agent__user__last_name", "agent_id")
            .annotate(count=Count("id"), amount=Coalesce(Sum("total"), 0, output_field=DecimalField()))
            .order_by("-count")
            .first()
        )

        # --- Boisson la plus vendue ---
        from sales.models import SaleItem
        best_drink = (
            SaleItem.objects.filter(sale__in=qs)
            .values("drink__name", "drink_id")
            .annotate(total_qty=Sum("quantity"))
            .order_by("-total_qty")
            .first()
        )

        # --- Point de livraison le plus rentable ---
        best_dp = (
            qs.filter(type="livraison", status="livree")
            .exclude(delivery_point__isnull=True)
            .values("delivery_point__label", "delivery_point_id")
            .annotate(revenue=Coalesce(Sum("total"), 0, output_field=DecimalField()))
            .order_by("-revenue")
            .first()
        )

        return Response({
            "revenue": {
                "total": agg["total_revenue"],
                "collected": agg["total_collected"],
                "remaining": agg["total_remaining"],
            },
            "sales": {
                "total": agg["total_sales"],
                "direct": agg["direct_sales"],
                "deliveries": agg["deliveries"],
                "delivered": agg["delivered"],
                "cancelled": agg["cancelled"],
            },
            "counts": {
                "clients": Client.objects.count(),
                "agents": Agent.objects.filter(user__is_active=True).count(),
                "drinks_available": Drink.objects.filter(is_available=True).count(),
            },
            "best_agent": {
                "agent_id": best_agent["agent_id"],
                "name": f"{best_agent['agent__user__first_name']} {best_agent['agent__user__last_name']}".strip(),
                "deliveries": best_agent["count"],
                "amount": best_agent["amount"],
            } if best_agent else None,
            "best_drink": {
                "drink_id": best_drink["drink_id"],
                "name": best_drink["drink__name"],
                "total_quantity": best_drink["total_qty"],
            } if best_drink else None,
            "best_delivery_point": {
                "delivery_point_id": best_dp["delivery_point_id"],
                "label": best_dp["delivery_point__label"],
                "revenue": best_dp["revenue"],
            } if best_dp else None,
        })


# ---------------------------------------------------------------------------
# GET /stats/sales-by-period
# ---------------------------------------------------------------------------
class SalesByPeriodView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "stats.dashboard"

    @extend_schema(
        responses={"200": {"type": "array", "items": {"type": "object"}}},
        summary="Ventes par période et par type de boisson",
        parameters=[
            OpenApiParameter("start", str, description="Date de début YYYY-MM-DD"),
            OpenApiParameter("end", str, description="Date de fin YYYY-MM-DD"),
            OpenApiParameter("drink_id", int, description="Filtrer par boisson"),
            OpenApiParameter("granularity", str, description="month (défaut) | day"),
        ],
    )
    def get(self, request):
        from sales.models import Sale, SaleItem

        qs = SaleItem.objects.select_related("sale", "drink")

        start = request.query_params.get("start")
        end = request.query_params.get("end")
        drink_id = request.query_params.get("drink_id")

        if start:
            d, err = _parse_date(start, "start")
            if err:
                return Response(err, status=status.HTTP_400_BAD_REQUEST)
            qs = qs.filter(sale__created_at__date__gte=d)

        if end:
            d, err = _parse_date(end, "end")
            if err:
                return Response(err, status=status.HTTP_400_BAD_REQUEST)
            qs = qs.filter(sale__created_at__date__lte=d)

        if drink_id:
            qs = qs.filter(drink_id=drink_id)

        # Exclure les ventes annulées
        qs = qs.exclude(sale__status="annulee")

        granularity = request.query_params.get("granularity", "month")
        if granularity == "day":
            from django.db.models.functions import TruncDay
            qs = qs.annotate(period=TruncDay("sale__created_at"))
        else:
            qs = qs.annotate(period=TruncMonth("sale__created_at"))

        rows = (
            qs.values("period", "drink_id", "drink__name", "drink__drink_type")
            .annotate(
                total_quantity=Sum("quantity"),
                total_amount=Coalesce(Sum("line_total"), 0, output_field=DecimalField()),
            )
            .order_by("period", "drink__name")
        )

        return Response([
            {
                "period": r["period"],
                "drink_id": r["drink_id"],
                "drink_name": r["drink__name"],
                "drink_type": r["drink__drink_type"],
                "total_quantity": r["total_quantity"],
                "total_amount": r["total_amount"],
            }
            for r in rows
        ])


# ---------------------------------------------------------------------------
# GET /reports/daily
# ---------------------------------------------------------------------------
class DailyReportView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "reports.view"

    @extend_schema(
        responses={"200": {"type": "object"}},
        summary="Rapport journalier",
        parameters=[
            OpenApiParameter("date", str, description="Date YYYY-MM-DD (défaut : aujourd'hui)"),
        ],
    )
    def get(self, request):
        from sales.models import Sale, SaleItem, Payment

        date_param = request.query_params.get("date")
        if date_param:
            report_date, err = _parse_date(date_param, "date")
            if err:
                return Response(err, status=status.HTTP_400_BAD_REQUEST)
        else:
            report_date = date.today()

        sales = Sale.objects.filter(created_at__date=report_date).exclude(status="annulee")

        agg = sales.aggregate(
            count=Count("id"),
            revenue=Coalesce(Sum("total"), 0, output_field=DecimalField()),
            collected=Coalesce(Sum("amount_paid"), 0, output_field=DecimalField()),
        )

        items = (
            SaleItem.objects.filter(sale__in=sales)
            .values("drink__name", "drink_id")
            .annotate(qty=Sum("quantity"), amount=Coalesce(Sum("line_total"), 0, output_field=DecimalField()))
            .order_by("-qty")
        )

        payments = Payment.objects.filter(
            sale__in=sales, status="confirme",
        ).aggregate(
            by_cash=Coalesce(Sum("amount", filter=Q(method="especes")), 0, output_field=DecimalField()),
            by_mobile=Coalesce(Sum("amount", filter=Q(method="mobile_money")), 0, output_field=DecimalField()),
        )

        return Response({
            "date": report_date,
            "sales_count": agg["count"],
            "revenue": agg["revenue"],
            "collected": agg["collected"],
            "remaining": agg["revenue"] - agg["collected"],
            "payments": {
                "cash": payments["by_cash"],
                "mobile_money": payments["by_mobile"],
            },
            "items": [
                {"drink_id": r["drink_id"], "drink_name": r["drink__name"],
                 "quantity": r["qty"], "amount": r["amount"]}
                for r in items
            ],
        })


# ---------------------------------------------------------------------------
# GET /reports/monthly
# ---------------------------------------------------------------------------
class MonthlyReportView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "reports.view"

    @extend_schema(
        responses={"200": {"type": "object"}},
        summary="Rapport mensuel",
        parameters=[
            OpenApiParameter("month", str, description="Mois YYYY-MM (défaut : mois courant)"),
        ],
    )
    def get(self, request):
        from sales.models import Sale, SaleItem, Payment

        month_param = request.query_params.get("month")
        if month_param:
            try:
                parts = month_param.split("-")
                period_start = date(int(parts[0]), int(parts[1]), 1)
            except (ValueError, IndexError):
                return Response(
                    {"detail": "Format invalide pour 'month' (YYYY-MM)."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        else:
            today = date.today()
            period_start = date(today.year, today.month, 1)

        last_day = calendar.monthrange(period_start.year, period_start.month)[1]
        period_end = date(period_start.year, period_start.month, last_day)

        sales = Sale.objects.filter(
            created_at__date__gte=period_start,
            created_at__date__lte=period_end,
        ).exclude(status="annulee")

        agg = sales.aggregate(
            count=Count("id"),
            revenue=Coalesce(Sum("total"), 0, output_field=DecimalField()),
            collected=Coalesce(Sum("amount_paid"), 0, output_field=DecimalField()),
            direct=Count("id", filter=Q(type="directe")),
            deliveries=Count("id", filter=Q(type="livraison")),
            delivered=Count("id", filter=Q(status="livree")),
        )

        # Top 5 boissons
        top_drinks = (
            SaleItem.objects.filter(sale__in=sales)
            .values("drink__name", "drink_id")
            .annotate(qty=Sum("quantity"), amount=Coalesce(Sum("line_total"), 0, output_field=DecimalField()))
            .order_by("-qty")[:5]
        )

        # Top 5 agents
        top_agents = (
            sales.filter(type="livraison", status="livree")
            .values("agent__user__first_name", "agent__user__last_name", "agent_id")
            .annotate(count=Count("id"), amount=Coalesce(Sum("total"), 0, output_field=DecimalField()))
            .order_by("-count")[:5]
        )

        return Response({
            "month": str(period_start)[:7],
            "period_start": period_start,
            "period_end": period_end,
            "sales_count": agg["count"],
            "revenue": agg["revenue"],
            "collected": agg["collected"],
            "remaining": agg["revenue"] - agg["collected"],
            "breakdown": {
                "direct": agg["direct"],
                "deliveries": agg["deliveries"],
                "delivered": agg["delivered"],
            },
            "top_drinks": [
                {"drink_id": r["drink_id"], "drink_name": r["drink__name"],
                 "quantity": r["qty"], "amount": r["amount"]}
                for r in top_drinks
            ],
            "top_agents": [
                {
                    "agent_id": r["agent_id"],
                    "name": f"{r['agent__user__first_name']} {r['agent__user__last_name']}".strip(),
                    "deliveries": r["count"],
                    "amount": r["amount"],
                }
                for r in top_agents
            ],
        })


# ---------------------------------------------------------------------------
# GET /reports
# ---------------------------------------------------------------------------
class ReportView(APIView):
    permission_classes = [IsAuthenticated, HasPermission]
    required_permission = "reports.view"

    @extend_schema(
        responses={"200": {"type": "object"}},
        summary="Rapport filtré",
        parameters=[
            OpenApiParameter("start", str, description="Date de début YYYY-MM-DD"),
            OpenApiParameter("end", str, description="Date de fin YYYY-MM-DD"),
            OpenApiParameter("agent_id", int, description="Filtrer par agent"),
            OpenApiParameter("client_id", int, description="Filtrer par client"),
            OpenApiParameter("drink_id", int, description="Filtrer par boisson"),
            OpenApiParameter("zone", str, description="Filtrer par zone d'agent"),
            OpenApiParameter("delivery_point_id", int, description="Filtrer par point de livraison"),
        ],
    )
    def get(self, request):
        from sales.models import Sale, SaleItem

        qs = Sale.objects.exclude(status="annulee")

        start = request.query_params.get("start")
        if start:
            d, err = _parse_date(start, "start")
            if err:
                return Response(err, status=status.HTTP_400_BAD_REQUEST)
            qs = qs.filter(created_at__date__gte=d)

        end = request.query_params.get("end")
        if end:
            d, err = _parse_date(end, "end")
            if err:
                return Response(err, status=status.HTTP_400_BAD_REQUEST)
            qs = qs.filter(created_at__date__lte=d)

        agent_id = request.query_params.get("agent_id")
        if agent_id:
            qs = qs.filter(agent_id=agent_id)

        client_id = request.query_params.get("client_id")
        if client_id:
            qs = qs.filter(client_id=client_id)

        drink_id = request.query_params.get("drink_id")
        if drink_id:
            qs = qs.filter(items__drink_id=drink_id).distinct()

        zone = request.query_params.get("zone")
        if zone:
            qs = qs.filter(agent__zone__icontains=zone)

        dp_id = request.query_params.get("delivery_point_id")
        if dp_id:
            qs = qs.filter(delivery_point_id=dp_id)

        agg = qs.aggregate(
            count=Count("id"),
            revenue=Coalesce(Sum("total"), 0, output_field=DecimalField()),
            collected=Coalesce(Sum("amount_paid"), 0, output_field=DecimalField()),
            direct=Count("id", filter=Q(type="directe")),
            deliveries=Count("id", filter=Q(type="livraison")),
            delivered=Count("id", filter=Q(status="livree")),
        )

        items_agg = (
            SaleItem.objects.filter(sale__in=qs)
            .values("drink__name", "drink_id")
            .annotate(qty=Sum("quantity"), amount=Coalesce(Sum("line_total"), 0, output_field=DecimalField()))
            .order_by("-qty")
        )

        return Response({
            "sales_count": agg["count"],
            "revenue": agg["revenue"],
            "collected": agg["collected"],
            "remaining": agg["revenue"] - agg["collected"],
            "breakdown": {
                "direct": agg["direct"],
                "deliveries": agg["deliveries"],
                "delivered": agg["delivered"],
            },
            "items": [
                {"drink_id": r["drink_id"], "drink_name": r["drink__name"],
                 "quantity": r["qty"], "amount": r["amount"]}
                for r in items_agg
            ],
        })
