from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from core.views import health

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
    path("api/v1/health/", health, name="health"),
    path("api/v1/", include("accounts.urls")),
    path("api/v1/", include("accounts.user_urls")),
    path("api/v1/", include("catalog.urls")),
    path("api/v1/", include("clients.urls")),
    path("api/v1/", include("agents.urls")),
    path("api/v1/", include("sales.urls")),
    path("api/v1/", include("core.urls")),
]
