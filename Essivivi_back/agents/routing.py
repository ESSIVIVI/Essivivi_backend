from django.urls import path

from .consumers import AdminTrackingConsumer, AgentLocationConsumer, ClientTrackingConsumer

websocket_urlpatterns = [
    # Agent envoie sa position
    path("ws/location/", AgentLocationConsumer.as_asgi()),
    # Admin/gestionnaire suit tous les agents
    path("ws/tracking/", AdminTrackingConsumer.as_asgi()),
    # Client suit l'agent de sa commande
    path("ws/tracking/order/<int:sale_id>/", ClientTrackingConsumer.as_asgi()),
]
