"""
Consumers WebSocket pour le tracking temps réel des agents.

Protocole :

  Agent → serveur (ws://…/ws/location/)
    { "type": "location", "latitude": 6.137, "longitude": 1.212, "accuracy_m": 5.0 }

  Serveur → admin/gestionnaire (ws://…/ws/tracking/)
    { "type": "agent.location", "agent_id": 3, "agent_name": "Jean Dupont",
      "latitude": 6.137, "longitude": 1.212, "availability": "occupe",
      "last_seen": "2026-12-08T10:00:00Z" }

  Serveur → client (ws://…/ws/tracking/order/<sale_id>/)
    même format, uniquement l'agent assigné à la commande du client
"""

import json
from datetime import timezone as dt_timezone

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.utils import timezone


# ---------------------------------------------------------------------------
# Authentification JWT depuis les query params (les WS ne supportent pas
# l'en-tête Authorization facilement depuis le navigateur)
# ---------------------------------------------------------------------------
async def _authenticate(scope):
    """Retourne l'utilisateur authentifié ou None."""
    from urllib.parse import parse_qs
    from rest_framework_simplejwt.tokens import AccessToken
    from rest_framework_simplejwt.exceptions import TokenError
    from accounts.models import User

    qs = parse_qs(scope.get("query_string", b"").decode())
    token_list = qs.get("token", [])
    if not token_list:
        return None

    try:
        validated = AccessToken(token_list[0])
        user = await database_sync_to_async(
            User.objects.select_related("role").get
        )(pk=validated["user_id"], is_active=True)
        return user
    except (TokenError, User.DoesNotExist, KeyError):
        return None


# ---------------------------------------------------------------------------
# Consumer : agent envoie sa position
# ws://…/ws/location/?token=<jwt>
# ---------------------------------------------------------------------------
class AgentLocationConsumer(AsyncWebsocketConsumer):

    async def connect(self):
        self.user = await _authenticate(self.scope)
        if not self.user or self.user.role.code != "agent":
            await self.close(code=4001)
            return

        self.agent = await self._get_agent()
        if not self.agent:
            await self.close(code=4001)
            return

        # Groupe propre à cet agent (pour recevoir des messages du serveur plus tard)
        self.agent_group = f"agent_{self.agent.user_id}"
        await self.channel_layer.group_add(self.agent_group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if hasattr(self, "agent_group"):
            await self.channel_layer.group_discard(self.agent_group, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        try:
            data = json.loads(text_data)
        except (json.JSONDecodeError, TypeError):
            await self.send(json.dumps({"error": "JSON invalide."}))
            return

        if data.get("type") != "location":
            await self.send(json.dumps({"error": "Type de message inconnu."}))
            return

        lat = data.get("latitude")
        lng = data.get("longitude")
        acc = data.get("accuracy_m")

        if lat is None or lng is None:
            await self.send(json.dumps({"error": "latitude et longitude sont requis."}))
            return

        if not (-90 <= float(lat) <= 90) or not (-180 <= float(lng) <= 180):
            await self.send(json.dumps({"error": "Coordonnées invalides."}))
            return

        # Persister + diffuser
        now = await self._save_location(lat, lng, acc)

        payload = {
            "type": "agent.location",
            "agent_id": self.agent.user_id,
            "agent_name": self.user.get_full_name(),
            "availability": self.agent.availability,
            "latitude": float(lat),
            "longitude": float(lng),
            "last_seen": now.isoformat(),
        }

        # Diffuser aux admins/gestionnaires
        await self.channel_layer.group_send("tracking_admins", {
            "type": "forward_message",
            "payload": payload,
        })

        # Diffuser aux clients qui attendent cet agent
        await self.channel_layer.group_send(
            f"tracking_agent_{self.agent.user_id}",
            {"type": "forward_message", "payload": payload},
        )

        await self.send(json.dumps({"type": "ack", "last_seen": now.isoformat()}))

    # --- DB helpers ---

    @database_sync_to_async
    def _get_agent(self):
        from agents.models import Agent
        try:
            return Agent.objects.select_related("user").get(user=self.user)
        except Agent.DoesNotExist:
            return None

    @database_sync_to_async
    def _save_location(self, lat, lng, acc):
        from agents.models import Agent, AgentLocation
        now = timezone.now()
        AgentLocation.objects.create(
            agent=self.agent,
            latitude=lat,
            longitude=lng,
            accuracy_m=acc,
        )
        Agent.objects.filter(pk=self.agent.user_id).update(
            last_lat=lat,
            last_lng=lng,
            last_seen=now,
        )
        self.agent.last_lat = lat
        self.agent.last_lng = lng
        return now


# ---------------------------------------------------------------------------
# Consumer : admin/gestionnaire suit tous les agents
# ws://…/ws/tracking/?token=<jwt>
# ---------------------------------------------------------------------------
class AdminTrackingConsumer(AsyncWebsocketConsumer):

    async def connect(self):
        self.user = await _authenticate(self.scope)
        if not self.user or self.user.role.code not in ("admin", "gestionnaire"):
            await self.close(code=4001)
            return

        await self.channel_layer.group_add("tracking_admins", self.channel_name)
        await self.accept()

        # Envoyer immédiatement les dernières positions connues
        positions = await self._get_all_positions()
        await self.send(json.dumps({"type": "initial", "agents": positions}))

    async def disconnect(self, code):
        await self.channel_layer.group_discard("tracking_admins", self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        # Pas de messages entrants attendus côté admin
        pass

    async def forward_message(self, event):
        """Appelé par channel_layer.group_send — relaie au WebSocket client."""
        await self.send(json.dumps(event["payload"]))

    @database_sync_to_async
    def _get_all_positions(self):
        from agents.models import Agent
        agents = Agent.objects.select_related("user").exclude(last_lat__isnull=True)
        return [
            {
                "agent_id": a.user_id,
                "agent_name": a.user.get_full_name(),
                "availability": a.availability,
                "latitude": float(a.last_lat),
                "longitude": float(a.last_lng),
                "last_seen": a.last_seen.isoformat() if a.last_seen else None,
            }
            for a in agents
        ]


# ---------------------------------------------------------------------------
# Consumer : client suit l'agent assigné à sa commande
# ws://…/ws/tracking/order/<sale_id>/?token=<jwt>
# ---------------------------------------------------------------------------
class ClientTrackingConsumer(AsyncWebsocketConsumer):

    async def connect(self):
        self.user = await _authenticate(self.scope)
        if not self.user or self.user.role.code != "client":
            await self.close(code=4001)
            return

        self.sale_id = self.scope["url_route"]["kwargs"].get("sale_id")
        if not self.sale_id:
            await self.close(code=4002)
            return

        # Vérifier que la commande appartient bien à ce client
        ok, agent_id = await self._check_sale()
        if not ok:
            await self.close(code=4003)
            return

        self.agent_id = agent_id
        self.group_name = f"tracking_agent_{agent_id}"
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()

        # Envoyer immédiatement la dernière position de l'agent
        position = await self._get_agent_position(agent_id)
        if position:
            await self.send(json.dumps({"type": "initial", "agent": position}))

    async def disconnect(self, code):
        if hasattr(self, "group_name"):
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        pass

    async def forward_message(self, event):
        await self.send(json.dumps(event["payload"]))

    @database_sync_to_async
    def _check_sale(self):
        from sales.models import Sale
        from clients.models import Client
        try:
            client = Client.objects.get(user=self.user)
            sale = Sale.objects.get(
                pk=self.sale_id,
                client=client,
                type=Sale.Type.LIVRAISON,
                status=Sale.Status.ACCEPTEE,
            )
            if sale.agent_id is None:
                return False, None
            return True, sale.agent_id
        except (Client.DoesNotExist, Sale.DoesNotExist):
            return False, None

    @database_sync_to_async
    def _get_agent_position(self, agent_id):
        from agents.models import Agent
        try:
            a = Agent.objects.select_related("user").get(pk=agent_id)
            if a.last_lat is None:
                return None
            return {
                "agent_id": a.user_id,
                "agent_name": a.user.get_full_name(),
                "availability": a.availability,
                "latitude": float(a.last_lat),
                "longitude": float(a.last_lng),
                "last_seen": a.last_seen.isoformat() if a.last_seen else None,
            }
        except Agent.DoesNotExist:
            return None
