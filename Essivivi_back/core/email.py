"""
Utilitaire d'envoi d'emails HTML pour ESSIVIVI.
Chaque email est envoyé avec un corps HTML + un fallback texte brut.
"""
from django.conf import settings
from django.core.mail import EmailMultiAlternatives


# ---------------------------------------------------------------------------
# Couleurs et constantes de la charte graphique ESSIVIVI
# ---------------------------------------------------------------------------
PRIMARY = "#1A73E8"       # bleu principal
PRIMARY_DARK = "#1557B0"  # bleu foncé (hover)
BG = "#F4F6F9"            # fond de page
CARD_BG = "#FFFFFF"       # fond de la carte
TEXT = "#1F2937"          # texte principal
TEXT_LIGHT = "#6B7280"    # texte secondaire
SUCCESS = "#10B981"       # vert succès
WARNING = "#F59E0B"       # orange avertissement


def _base_template(content_html: str, title: str) -> str:
    """Enveloppe HTML de base commune à tous les emails."""
    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{title}</title>
</head>
<body style="margin:0;padding:0;background-color:{BG};font-family:'Segoe UI',Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background-color:{BG};padding:40px 0;">
    <tr>
      <td align="center">
        <table width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;">

          <!-- HEADER -->
          <tr>
            <td align="center" style="background-color:{PRIMARY};border-radius:12px 12px 0 0;padding:32px 40px;">
              <h1 style="margin:0;color:#ffffff;font-size:28px;font-weight:700;letter-spacing:-0.5px;">
                ESSIVIVI
              </h1>
              <p style="margin:6px 0 0;color:rgba(255,255,255,0.85);font-size:13px;letter-spacing:1px;text-transform:uppercase;">
                Plateforme de gestion des boissons
              </p>
            </td>
          </tr>

          <!-- BODY -->
          <tr>
            <td style="background-color:{CARD_BG};padding:40px;border-left:1px solid #E5E7EB;border-right:1px solid #E5E7EB;">
              {content_html}
            </td>
          </tr>

          <!-- FOOTER -->
          <tr>
            <td align="center" style="background-color:#F9FAFB;border:1px solid #E5E7EB;border-top:none;border-radius:0 0 12px 12px;padding:24px 40px;">
              <p style="margin:0;color:{TEXT_LIGHT};font-size:12px;line-height:1.6;">
                Cet email a été envoyé automatiquement par ESSIVIVI-Sarl.<br>
                Si vous n'êtes pas concerné par ce message, ignorez-le.
              </p>
              <p style="margin:12px 0 0;color:{TEXT_LIGHT};font-size:12px;">
                © 2026 ESSIVIVI-Sarl. Tous droits réservés.
              </p>
            </td>
          </tr>

        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def _btn(label: str, url: str, color: str = PRIMARY) -> str:
    return f"""
<div style="text-align:center;margin:32px 0;">
  <a href="{url}"
     style="display:inline-block;background-color:{color};color:#ffffff;
            text-decoration:none;font-size:15px;font-weight:600;
            padding:14px 36px;border-radius:8px;letter-spacing:0.3px;">
    {label}
  </a>
</div>"""


def _code_block(code: str) -> str:
    return f"""
<div style="text-align:center;margin:32px 0;">
  <div style="display:inline-block;background-color:{BG};border:2px dashed {PRIMARY};
              border-radius:12px;padding:20px 48px;">
    <span style="font-size:36px;font-weight:700;color:{PRIMARY};letter-spacing:10px;">
      {code}
    </span>
  </div>
</div>"""


def _greeting(first_name: str) -> str:
    return f'<p style="margin:0 0 16px;color:{TEXT};font-size:16px;">Bonjour <strong>{first_name}</strong>,</p>'


def _paragraph(text: str) -> str:
    return f'<p style="margin:0 0 16px;color:{TEXT};font-size:15px;line-height:1.7;">{text}</p>'


def _alert(text: str, color: str = WARNING) -> str:
    return f"""
<div style="background-color:{color}15;border-left:4px solid {color};
            border-radius:4px;padding:14px 18px;margin:24px 0;">
  <p style="margin:0;color:{TEXT};font-size:14px;line-height:1.6;">{text}</p>
</div>"""


def _send(to: str, subject: str, html: str, text: str):
    msg = EmailMultiAlternatives(
        subject=subject,
        body=text,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[to],
    )
    msg.attach_alternative(html, "text/html")
    msg.send()


# ---------------------------------------------------------------------------
# 1. Vérification d'email (inscription client)
# ---------------------------------------------------------------------------
def send_email_verification(user_email: str, first_name: str, code: str):
    subject = "Vérifiez votre adresse e-mail — ESSIVIVI"
    content = (
        _greeting(first_name)
        + _paragraph("Merci de vous être inscrit sur ESSIVIVI. Pour activer votre compte, entrez le code ci-dessous dans l'application.")
        + _code_block(code)
        + _alert("⏱ Ce code est valable <strong>15 minutes</strong>. Ne le partagez avec personne.")
        + _paragraph(f'Si vous n\'avez pas créé de compte, ignorez cet email.')
    )
    html = _base_template(content, subject)
    text = (
        f"Bonjour {first_name},\n\n"
        f"Votre code de vérification ESSIVIVI : {code}\n"
        "Il est valable 15 minutes.\n"
    )
    _send(user_email, subject, html, text)


# ---------------------------------------------------------------------------
# 2. Invitation (gestionnaire / agent)
# ---------------------------------------------------------------------------
def send_invitation(email: str, first_name: str, role_name: str, link: str, ttl_hours: int):
    subject = f"Votre invitation ESSIVIVI — {role_name}"
    content = (
        _greeting(first_name)
        + _paragraph(f"Vous avez été invité(e) à rejoindre <strong>ESSIVIVI</strong> en tant que <strong>{role_name}</strong>.")
        + _paragraph("Cliquez sur le bouton ci-dessous pour créer votre compte. Ce lien est personnel et à usage unique.")
        + _btn("Accepter l'invitation", link)
        + _alert(f"⏱ Ce lien expire dans <strong>{ttl_hours} heures</strong>. Après expiration, demandez un nouveau lien à votre administrateur.")
    )
    html = _base_template(content, subject)
    text = (
        f"Bonjour {first_name},\n\n"
        f"Vous avez été invité(e) sur ESSIVIVI en tant que {role_name}.\n"
        f"Lien d'activation (valable {ttl_hours} h) : {link}\n"
    )
    _send(email, subject, html, text)


# ---------------------------------------------------------------------------
# 3. Code d'activation (clic sur le lien d'invitation)
# ---------------------------------------------------------------------------
def send_invitation_code(email: str, first_name: str, code: str):
    subject = "Votre code d'activation — ESSIVIVI"
    content = (
        _greeting(first_name)
        + _paragraph("Vous avez cliqué sur votre lien d'invitation. Entrez le code ci-dessous pour finaliser la création de votre compte.")
        + _code_block(code)
        + _alert("⏱ Ce code est valable <strong>15 minutes</strong> et ne peut être utilisé que <strong>3 fois</strong>.")
    )
    html = _base_template(content, subject)
    text = (
        f"Bonjour {first_name},\n\n"
        f"Votre code d'activation ESSIVIVI : {code}\n"
        "Valable 15 minutes, 3 essais maximum.\n"
    )
    _send(email, subject, html, text)


# ---------------------------------------------------------------------------
# 4. Réinitialisation du mot de passe (par l'admin)
# ---------------------------------------------------------------------------
def send_password_reset(email: str, first_name: str):
    subject = "Votre mot de passe a été réinitialisé — ESSIVIVI"
    content = (
        _greeting(first_name)
        + _paragraph("Un administrateur a réinitialisé votre mot de passe sur ESSIVIVI.")
        + _alert(
            "🔐 Connectez-vous dès que possible avec votre nouveau mot de passe et modifiez-le depuis votre profil.",
            SUCCESS,
        )
        + _paragraph("Si vous n'avez pas demandé cette action, contactez immédiatement votre administrateur.")
    )
    html = _base_template(content, subject)
    text = (
        f"Bonjour {first_name},\n\n"
        "Votre mot de passe ESSIVIVI a été réinitialisé par un administrateur.\n"
        "Connectez-vous et changez-le dès que possible.\n"
    )
    _send(email, subject, html, text)


# ---------------------------------------------------------------------------
# 5. Réinitialisation du 2FA (par l'admin)
# ---------------------------------------------------------------------------
def send_2fa_reset(email: str, first_name: str):
    subject = "Votre authentification 2FA a été réinitialisée — ESSIVIVI"
    content = (
        _greeting(first_name)
        + _paragraph("Un administrateur a réinitialisé votre authentification à deux facteurs (2FA) sur ESSIVIVI.")
        + _alert(
            "🔑 Reconnectez-vous et activez à nouveau le 2FA depuis votre profil pour sécuriser votre compte.",
            WARNING,
        )
        + _paragraph("Si vous n'avez pas demandé cette action, contactez immédiatement votre administrateur.")
    )
    html = _base_template(content, subject)
    text = (
        f"Bonjour {first_name},\n\n"
        "Votre 2FA ESSIVIVI a été réinitialisé par un administrateur.\n"
        "Reconnectez-vous et réactivez-le depuis votre profil.\n"
    )
    _send(email, subject, html, text)


# ---------------------------------------------------------------------------
# 6. Renvoi d'invitation
# ---------------------------------------------------------------------------
def send_invitation_resend(email: str, first_name: str, role_name: str, link: str, ttl_hours: int):
    subject = f"Nouveau lien d'invitation ESSIVIVI — {role_name}"
    content = (
        _greeting(first_name)
        + _paragraph("Un nouveau lien d'invitation vous a été envoyé. L'ancien lien n'est plus valide.")
        + _btn("Accepter l'invitation", link)
        + _alert(f"⏱ Ce lien expire dans <strong>{ttl_hours} heures</strong>.")
    )
    html = _base_template(content, subject)
    text = (
        f"Bonjour {first_name},\n\n"
        f"Nouveau lien d'invitation ESSIVIVI (valable {ttl_hours} h) : {link}\n"
    )
    _send(email, subject, html, text)


# ---------------------------------------------------------------------------
# 7. Mot de passe oublié — envoi du code
# ---------------------------------------------------------------------------
def send_password_forgot_code(email: str, first_name: str, code: str):
    subject = "Réinitialisation de votre mot de passe — ESSIVIVI"
    content = (
        _greeting(first_name)
        + _paragraph("Vous avez demandé la réinitialisation de votre mot de passe. Entrez le code ci-dessous dans l'application.")
        + _code_block(code)
        + _alert("⏱ Ce code est valable <strong>15 minutes</strong>. Si vous n'avez pas fait cette demande, ignorez cet email.")
    )
    html = _base_template(content, subject)
    text = (
        f"Bonjour {first_name},\n\n"
        f"Code de réinitialisation ESSIVIVI : {code}\n"
        "Valable 15 minutes.\n"
    )
    _send(email, subject, html, text)
