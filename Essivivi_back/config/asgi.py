import os

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import AllowedHostsOriginValidator
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

# Initialise l'app Django (modèles, settings) avant d'importer les consumers
django_asgi_app = get_asgi_application()

from agents.routing import websocket_urlpatterns  # noqa: E402

application = ProtocolTypeRouter({
    # Requêtes HTTP classiques → Django
    "http": django_asgi_app,
    # Requêtes WebSocket → Channels
    "websocket": AllowedHostsOriginValidator(
        AuthMiddlewareStack(
            URLRouter(websocket_urlpatterns)
        )
    ),
})
