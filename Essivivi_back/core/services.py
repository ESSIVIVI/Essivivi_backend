"""
Services transversaux : notifications et journal d'activité.
Toutes les vues critiques appellent ces fonctions — elles ne lèvent jamais
d'exception pour ne pas bloquer la réponse principale.
"""
import logging

from django.utils import timezone

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Journal d'activité
# ---------------------------------------------------------------------------
def log_activity(user, action: str, entity_type: str = "", entity_id=None,
                 details: dict = None, request=None):
    """Écrit une ligne dans ActivityLog. Silencieux en cas d'erreur."""
    try:
        from core.models import ActivityLog
        ip = None
        if request:
            x_forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
            ip = x_forwarded.split(",")[0].strip() if x_forwarded else request.META.get("REMOTE_ADDR")

        ActivityLog.objects.create(
            user=user,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details=details or {},
            ip_address=ip,
        )
    except Exception as exc:
        logger.warning("log_activity failed: %s", exc)


# ---------------------------------------------------------------------------
# Notifications in-app
# ---------------------------------------------------------------------------
def notify(user, notif_type: str, title: str, body: str, data: dict = None):
    """Crée une notification en base et la pousse via WebSocket si possible."""
    try:
        from core.models import Notification
        notif = Notification.objects.create(
            user=user,
            type=notif_type,
            title=title,
            body=body,
            data=data or {},
        )
        _push_ws(user.pk, notif)
        return notif
    except Exception as exc:
        logger.warning("notify failed: %s", exc)
        return None


def _push_ws(user_id: int, notif):
    """Pousse la notification via le Channel Layer Redis (best-effort)."""
    try:
        from asgiref.sync import async_to_sync
        from channels.layers import get_channel_layer

        channel_layer = get_channel_layer()
        if not channel_layer:
            return

        payload = {
            "type": "notification",
            "id": notif.pk,
            "notif_type": notif.type,
            "title": notif.title,
            "body": notif.body,
            "data": notif.data,
            "created_at": notif.created_at.isoformat(),
        }
        async_to_sync(channel_layer.group_send)(
            f"user_{user_id}",
            {"type": "forward_message", "payload": payload},
        )
    except Exception as exc:
        logger.warning("_push_ws failed: %s", exc)


# ---------------------------------------------------------------------------
# Shortcuts métier
# ---------------------------------------------------------------------------
def notify_order_assigned(sale):
    """Notifie le client que sa commande a été acceptée et l'agent assigné."""
    try:
        agent_name = sale.agent.user.get_full_name() if sale.agent else "un agent"
        notify(
            sale.client.user,
            notif_type="order.assigned",
            title="Commande acceptée",
            body=f"Votre commande #{sale.pk} a été prise en charge par {agent_name}.",
            data={"sale_id": sale.pk},
        )
        if sale.agent:
            notify(
                sale.agent.user,
                notif_type="delivery.assigned",
                title="Nouvelle livraison",
                body=f"Une livraison vous a été attribuée (commande #{sale.pk}).",
                data={"sale_id": sale.pk},
            )
    except Exception as exc:
        logger.warning("notify_order_assigned failed: %s", exc)


def notify_payment_confirmed(sale, payment):
    """Notifie le client que son paiement a été confirmé."""
    try:
        notify(
            sale.client.user,
            notif_type="payment.confirmed",
            title="Paiement confirmé",
            body=f"Votre paiement de {payment.amount} FCFA pour la commande #{sale.pk} a été confirmé.",
            data={"sale_id": sale.pk, "payment_id": payment.pk},
        )
    except Exception as exc:
        logger.warning("notify_payment_confirmed failed: %s", exc)


def notify_order_delivered(sale):
    """Notifie le client que sa commande a été livrée."""
    try:
        notify(
            sale.client.user,
            notif_type="order.delivered",
            title="Commande livrée",
            body=f"Votre commande #{sale.pk} a été livrée avec succès.",
            data={"sale_id": sale.pk},
        )
    except Exception as exc:
        logger.warning("notify_order_delivered failed: %s", exc)


def notify_order_cancelled(sale):
    """Notifie le client que sa commande a été annulée."""
    try:
        notify(
            sale.client.user,
            notif_type="order.cancelled",
            title="Commande annulée",
            body=f"Votre commande #{sale.pk} a été annulée.",
            data={"sale_id": sale.pk},
        )
    except Exception as exc:
        logger.warning("notify_order_cancelled failed: %s", exc)
