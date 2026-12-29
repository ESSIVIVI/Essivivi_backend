from django.urls import path

from .payment_views import (
    CreditListView,
    OrderPaymentDeclareView,
    PaymentConfirmView,
    PaymentListView,
    PaymentRejectView,
    SaleCreditGrantView,
    SalePaymentsView,
)
from .receipt_views import (
    ReceiptListView,
    ReceiptPdfView,
    SaleReceiptIssueView,
)
from .views import (
    DeliveryMineView,
    OrderAssignView,
    OrderCancelView,
    OrderDetailView,
    OrderDeliverView,
    OrderDeliveryFailedView,
    OrderForceDeliverView,
    OrderListCreateView,
    OrderQueueView,
    SaleDetailView,
    SaleDirectCreateView,
    SaleListView,
)

urlpatterns = [
    # -----------------------------------------------------------------------
    # Ventes directes
    # -----------------------------------------------------------------------
    path("sales/direct", SaleDirectCreateView.as_view(), name="sale-direct-create"),
    path("sales", SaleListView.as_view(), name="sale-list"),
    path("sales/<int:pk>", SaleDetailView.as_view(), name="sale-detail"),
    path("sales/<int:pk>/payments", SalePaymentsView.as_view(), name="sale-payments"),
    path("sales/<int:pk>/credit", SaleCreditGrantView.as_view(), name="sale-credit-grant"),
    path("sales/<int:pk>/receipts", SaleReceiptIssueView.as_view(), name="sale-receipt-issue"),

    # -----------------------------------------------------------------------
    # Reçus
    # -----------------------------------------------------------------------
    path("receipts", ReceiptListView.as_view(), name="receipt-list"),
    path("receipts/<int:pk>/pdf", ReceiptPdfView.as_view(), name="receipt-pdf"),

    # -----------------------------------------------------------------------
    # Commandes — routes statiques AVANT les routes paramétrées
    # -----------------------------------------------------------------------
    path("orders/queue", OrderQueueView.as_view(), name="order-queue"),
    path("orders", OrderListCreateView.as_view(), name="order-list-create"),
    path("orders/<int:pk>", OrderDetailView.as_view(), name="order-detail"),
    path("orders/<int:pk>/payments", OrderPaymentDeclareView.as_view(), name="order-payment-declare"),
    path("orders/<int:pk>/assign", OrderAssignView.as_view(), name="order-assign"),
    path("orders/<int:pk>/cancel", OrderCancelView.as_view(), name="order-cancel"),
    path("orders/<int:pk>/deliver", OrderDeliverView.as_view(), name="order-deliver"),
    path("orders/<int:pk>/delivery-failed", OrderDeliveryFailedView.as_view(), name="order-delivery-failed"),
    path("orders/<int:pk>/force-deliver", OrderForceDeliverView.as_view(), name="order-force-deliver"),

    # -----------------------------------------------------------------------
    # Paiements
    # -----------------------------------------------------------------------
    path("payments", PaymentListView.as_view(), name="payment-list"),
    path("payments/<int:pk>/confirm", PaymentConfirmView.as_view(), name="payment-confirm"),
    path("payments/<int:pk>/reject", PaymentRejectView.as_view(), name="payment-reject"),

    # -----------------------------------------------------------------------
    # Crédit
    # -----------------------------------------------------------------------
    path("credits", CreditListView.as_view(), name="credit-list"),

    # -----------------------------------------------------------------------
    # Livraisons (vue agent)
    # -----------------------------------------------------------------------
    path("deliveries/mine", DeliveryMineView.as_view(), name="delivery-mine"),
]
