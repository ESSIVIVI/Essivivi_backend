from django.urls import path

from .views import (
    AgentActivityView,
    AgentDeactivateView,
    AgentDetailView,
    AgentListView,
    AgentLocationsView,
    AgentMeCommissionsView,
    AgentMeLocationView,
    AgentMeServiceStatusView,
    AgentMeStatsView,
    AgentPayHistoryView,
    AgentPayoutsView,
    AgentPerformanceView,
    AgentTrackView,
)

urlpatterns = [
    # -----------------------------------------------------------------------
    # Routes "me" — AVANT les routes paramétrées pour éviter la collision
    # -----------------------------------------------------------------------
    path("agents/me/service-status", AgentMeServiceStatusView.as_view(), name="agent-me-service-status"),
    path("agents/me/location", AgentMeLocationView.as_view(), name="agent-me-location"),
    path("agents/me/stats", AgentMeStatsView.as_view(), name="agent-me-stats"),
    path("agents/me/commissions", AgentMeCommissionsView.as_view(), name="agent-me-commissions"),

    # -----------------------------------------------------------------------
    # Suivi global (admin/gestionnaire)
    # -----------------------------------------------------------------------
    path("agents/locations", AgentLocationsView.as_view(), name="agent-locations"),

    # -----------------------------------------------------------------------
    # CRUD et détails par ID
    # -----------------------------------------------------------------------
    path("agents", AgentListView.as_view(), name="agent-list"),
    path("agents/<int:pk>", AgentDetailView.as_view(), name="agent-detail"),
    path("agents/<int:pk>/deactivate", AgentDeactivateView.as_view(), name="agent-deactivate"),
    path("agents/<int:pk>/performance", AgentPerformanceView.as_view(), name="agent-performance"),
    path("agents/<int:pk>/activity", AgentActivityView.as_view(), name="agent-activity"),
    path("agents/<int:pk>/payouts", AgentPayoutsView.as_view(), name="agent-payouts"),
    path("agents/<int:pk>/pay-history", AgentPayHistoryView.as_view(), name="agent-pay-history"),
    path("agents/<int:pk>/track", AgentTrackView.as_view(), name="agent-track"),
]
