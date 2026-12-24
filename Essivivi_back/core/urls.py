from django.urls import path

from .views_notifications import (
    DeviceRegisterView,
    ExpireOrdersJobView,
    NotificationListView,
    NotificationReadView,
)
from .views_settings import ActivityLogView, PlatformSettingView
from .views_stats import (
    DailyReportView,
    DashboardStatsView,
    MonthlyReportView,
    ReportView,
    SalesByPeriodView,
)

urlpatterns = [
    # Settings & activité
    path("settings", PlatformSettingView.as_view(), name="platform-settings"),
    path("activity-log", ActivityLogView.as_view(), name="activity-log"),

    # Stats & rapports
    path("stats/dashboard", DashboardStatsView.as_view(), name="stats-dashboard"),
    path("stats/sales-by-period", SalesByPeriodView.as_view(), name="stats-sales-by-period"),
    path("reports/daily", DailyReportView.as_view(), name="reports-daily"),
    path("reports/monthly", MonthlyReportView.as_view(), name="reports-monthly"),
    path("reports", ReportView.as_view(), name="reports"),

    # Notifications & devices
    path("devices", DeviceRegisterView.as_view(), name="device-register"),
    path("notifications", NotificationListView.as_view(), name="notification-list"),
    path("notifications/<int:pk>/read", NotificationReadView.as_view(), name="notification-read"),

    # Tâche planifiée interne
    path("internal/jobs/expire-orders", ExpireOrdersJobView.as_view(), name="job-expire-orders"),
]
