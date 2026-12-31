# app/services/email.py
"""
Service d'envoi d'emails via SMTP (compatible Mailpit en dev, SMTP réel en prod)
"""
import logging
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional

import aiosmtplib
from jinja2 import Environment, BaseLoader

from app.core.config import settings

logger = logging.getLogger(__name__)


# ── Templates HTML ────────────────────────────────────────────────────────────

_INSCRIPTION_GRATUITE = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <!-- Header -->
        <tr>
          <td style="background:#E05017;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.85);font-size:14px;">Plateforme Digitale de la Société Civile</p>
          </td>
        </tr>
        <!-- Body -->
        <tr>
          <td style="padding:40px;">
            <h2 style="margin:0 0 12px;color:#1a1a1a;font-size:20px;">Inscription confirmée ✓</h2>
            <p style="margin:0 0 24px;color:#555;font-size:15px;line-height:1.6;">
              Bonjour <strong>{{ participant_name }}</strong>,<br><br>
              Votre inscription à la formation <strong>« {{ formation_title }} »</strong> a bien été enregistrée.
            </p>

            <!-- Formation card -->
            <table width="100%" cellpadding="0" cellspacing="0" style="background:#fff8f5;border:1px solid #fde8dc;border-radius:8px;margin-bottom:24px;">
              <tr><td style="padding:20px;">
                <p style="margin:0 0 8px;font-size:13px;color:#888;text-transform:uppercase;letter-spacing:.5px;">Formation</p>
                <p style="margin:0;font-size:17px;font-weight:700;color:#1a1a1a;">{{ formation_title }}</p>
                {% if start_date %}
                <p style="margin:8px 0 0;font-size:14px;color:#555;">📅 {{ start_date }}</p>
                {% endif %}
                {% if location %}
                <p style="margin:4px 0 0;font-size:14px;color:#555;">📍 {{ location }}</p>
                {% endif %}
                {% if trainer %}
                <p style="margin:4px 0 0;font-size:14px;color:#555;">👤 Formateur : {{ trainer }}</p>
                {% endif %}
              </td></tr>
            </table>

            <p style="margin:0 0 24px;color:#555;font-size:14px;line-height:1.6;">
              Un certificat vous sera délivré à la fin de la formation.
              Vous recevrez un email de confirmation avec votre code de certificat.
            </p>

            <!-- CTA -->
            <table cellpadding="0" cellspacing="0" style="margin-bottom:32px;">
              <tr><td style="background:#E05017;border-radius:6px;">
                <a href="{{ formation_url }}" style="display:inline-block;padding:12px 28px;color:#ffffff;font-size:14px;font-weight:700;text-decoration:none;">
                  Voir la formation →
                </a>
              </td></tr>
            </table>

            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              Cet email a été envoyé à {{ participant_email }}.<br>
              © {{ year }} PdoC — Plateforme Digitale de la Société Civile
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""

_PAIEMENT_CONFIRME = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr>
          <td style="background:#E05017;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.85);font-size:14px;">Plateforme Digitale de la Société Civile</p>
          </td>
        </tr>
        <tr>
          <td style="padding:40px;">
            <h2 style="margin:0 0 12px;color:#1a1a1a;font-size:20px;">Paiement reçu ✓</h2>
            <p style="margin:0 0 24px;color:#555;font-size:15px;line-height:1.6;">
              Bonjour <strong>{{ participant_name }}</strong>,<br><br>
              Votre paiement pour la formation <strong>« {{ formation_title }} »</strong> a été confirmé.
            </p>

            <table width="100%" cellpadding="0" cellspacing="0" style="background:#fff8f5;border:1px solid #fde8dc;border-radius:8px;margin-bottom:24px;">
              <tr><td style="padding:20px;">
                <p style="margin:0 0 8px;font-size:13px;color:#888;text-transform:uppercase;letter-spacing:.5px;">Reçu de paiement</p>
                <p style="margin:0;font-size:17px;font-weight:700;color:#1a1a1a;">{{ formation_title }}</p>
                <p style="margin:8px 0 0;font-size:15px;color:#E05017;font-weight:700;">{{ amount }} FCFA</p>
                {% if payment_date %}
                <p style="margin:6px 0 0;font-size:13px;color:#888;">Date : {{ payment_date }}</p>
                {% endif %}
                {% if transaction_id %}
                <p style="margin:4px 0 0;font-size:12px;color:#aaa;">Réf. : {{ transaction_id }}</p>
                {% endif %}
              </td></tr>
            </table>

            <table cellpadding="0" cellspacing="0" style="margin-bottom:32px;">
              <tr><td style="background:#E05017;border-radius:6px;">
                <a href="{{ formation_url }}" style="display:inline-block;padding:12px 28px;color:#ffffff;font-size:14px;font-weight:700;text-decoration:none;">
                  Accéder à la formation →
                </a>
              </td></tr>
            </table>

            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              Cet email a été envoyé à {{ participant_email }}.<br>
              © {{ year }} PdoC
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""

_CERTIFICAT_EMIS = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr>
          <td style="background:#2A591D;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.85);font-size:14px;">Certificat de réussite</p>
          </td>
        </tr>
        <tr>
          <td style="padding:40px;">
            <h2 style="margin:0 0 12px;color:#1a1a1a;font-size:20px;">Félicitations 🎓</h2>
            <p style="margin:0 0 24px;color:#555;font-size:15px;line-height:1.6;">
              Bonjour <strong>{{ participant_name }}</strong>,<br><br>
              Vous avez complété la formation <strong>« {{ formation_title }} »</strong>. Votre certificat est disponible.
            </p>

            <table width="100%" cellpadding="0" cellspacing="0" style="background:#f0fdf4;border:1px solid #bbf7d0;border-radius:8px;margin-bottom:24px;">
              <tr><td style="padding:20px;text-align:center;">
                <p style="margin:0 0 8px;font-size:13px;color:#888;">Code de votre certificat</p>
                <p style="margin:0;font-size:28px;font-weight:700;color:#2A591D;letter-spacing:4px;font-family:monospace;">{{ cert_code }}</p>
                <p style="margin:8px 0 0;font-size:12px;color:#6b7280;">Utilisez ce code pour vérifier l'authenticité de votre certificat</p>
              </td></tr>
            </table>

            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              Cet email a été envoyé à {{ participant_email }}.<br>
              © {{ year }} PdoC
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""


# ── Email sender ──────────────────────────────────────────────────────────────

_jinja = Environment(loader=BaseLoader())


def _render(template_str: str, **context) -> str:
    from datetime import datetime
    context.setdefault("year", datetime.now().year)
    return _jinja.from_string(template_str).render(**context)


async def _send(
    to: str | list[str],
    subject: str,
    html: str,
    reply_to: Optional[str] = None,
) -> None:
    """Envoie un email via SMTP async. Ne lève pas d'exception (log seulement).

    `to` accepte une adresse ou une liste d'adresses (notifications internes
    envoyées à plusieurs administrateurs). `reply_to` permet de répondre
    directement depuis sa boîte mail à l'expéditeur du message.
    """
    destinataires = [a.strip() for a in (to if isinstance(to, list) else [to]) if a and a.strip()]
    if not destinataires:
        logger.warning("Aucun destinataire — email non envoyé | %s", subject)
        return
    to = ", ".join(destinataires)
    if not settings.SMTP_HOST:
        logger.warning("SMTP_HOST non configuré — email non envoyé à %s", to)
        return
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = settings.SMTP_FROM
        msg["To"] = to
        if reply_to:
            msg["Reply-To"] = reply_to
        msg.attach(MIMEText(html, "html", "utf-8"))

        await aiosmtplib.send(
            msg,
            recipients=destinataires,
            hostname=settings.SMTP_HOST,
            port=settings.SMTP_PORT,
            username=settings.SMTP_USER or None,
            password=settings.SMTP_PASSWORD or None,
            use_tls=settings.SMTP_TLS,
            start_tls=settings.SMTP_STARTTLS,
            validate_certs=False,
        )
        logger.info("Email envoyé → %s | %s", to, subject)
    except Exception as exc:
        logger.error("Erreur envoi email → %s : %s", to, exc)


# ── Public API ────────────────────────────────────────────────────────────────

async def send_inscription_confirmation(
    *,
    participant_name: str,
    participant_email: str,
    formation_title: str,
    formation_slug: str,
    start_date: Optional[str] = None,
    location: Optional[str] = None,
    trainer: Optional[str] = None,
) -> None:
    frontend_url = settings.FRONTEND_URL.rstrip("/")
    html = _render(
        _INSCRIPTION_GRATUITE,
        participant_name=participant_name,
        participant_email=participant_email,
        formation_title=formation_title,
        start_date=start_date,
        location=location,
        trainer=trainer,
        formation_url=f"{frontend_url}/formations/{formation_slug}",
    )
    await _send(
        to=participant_email,
        subject=f"Inscription confirmée — {formation_title}",
        html=html,
    )


async def send_paiement_confirme(
    *,
    participant_name: str,
    participant_email: str,
    formation_title: str,
    formation_slug: str,
    amount: float,
    transaction_id: Optional[str] = None,
    payment_date: Optional[str] = None,
) -> None:
    frontend_url = settings.FRONTEND_URL.rstrip("/")
    html = _render(
        _PAIEMENT_CONFIRME,
        participant_name=participant_name,
        participant_email=participant_email,
        formation_title=formation_title,
        amount=f"{amount:,.0f}".replace(",", " "),
        transaction_id=transaction_id,
        payment_date=payment_date,
        formation_url=f"{frontend_url}/formations/{formation_slug}",
    )
    await _send(
        to=participant_email,
        subject=f"Paiement confirmé — {formation_title}",
        html=html,
    )


async def send_certificat_emis(
    *,
    participant_name: str,
    participant_email: str,
    formation_title: str,
    cert_code: str,
) -> None:
    html = _render(
        _CERTIFICAT_EMIS,
        participant_name=participant_name,
        participant_email=participant_email,
        formation_title=formation_title,
        cert_code=cert_code,
    )
    await _send(
        to=participant_email,
        subject=f"Votre certificat PdoC — {formation_title}",
        html=html,
    )


_MERCI_DON = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <!-- Header vert -->
        <tr>
          <td style="background:#2A591D;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.80);font-size:14px;">Plateforme Digitale de la Société Civile</p>
          </td>
        </tr>
        <!-- Body -->
        <tr>
          <td style="padding:40px;">
            <h2 style="margin:0 0 12px;color:#1a1a1a;font-size:22px;">Merci pour votre don ❤️</h2>
            <p style="margin:0 0 24px;color:#555;font-size:15px;line-height:1.6;">
              Bonjour <strong>{{ donor_name }}</strong>,<br><br>
              Nous avons bien reçu votre don et vous en remercions chaleureusement.
              Votre générosité contribue directement au renforcement des organisations de la société civile en Côte d'Ivoire.
            </p>

            <!-- Reçu -->
            <table width="100%" cellpadding="0" cellspacing="0" style="background:#f0fdf4;border:1px solid #bbf7d0;border-radius:8px;margin-bottom:28px;">
              <tr><td style="padding:24px;">
                <p style="margin:0 0 6px;font-size:12px;color:#6b7280;text-transform:uppercase;letter-spacing:.5px;">Reçu de don</p>
                <p style="margin:0;font-size:28px;font-weight:700;color:#2A591D;">{{ amount }} FCFA</p>
                {% if transaction_id %}
                <p style="margin:10px 0 0;font-size:12px;color:#9ca3af;">Référence : {{ transaction_id }}</p>
                {% endif %}
                <p style="margin:4px 0 0;font-size:12px;color:#9ca3af;">Date : {{ don_date }}</p>
              </td></tr>
            </table>

            <!-- Ce que votre don permet -->
            <p style="margin:0 0 12px;color:#1a1a1a;font-size:15px;font-weight:700;">Votre don permet de :</p>
            <ul style="margin:0 0 24px;padding-left:20px;color:#555;font-size:14px;line-height:1.9;">
              <li>Renforcer les capacités des OSC membres du CRASC</li>
              <li>Financer des formations professionnelles pour les acteurs de la société civile</li>
              <li>Soutenir les actions de plaidoyer et de défense des droits</li>
              <li>Favoriser le réseautage entre les organisations</li>
            </ul>

            <!-- CTA -->
            <table cellpadding="0" cellspacing="0" style="margin-bottom:32px;">
              <tr><td style="background:#2A591D;border-radius:6px;">
                <a href="{{ site_url }}" style="display:inline-block;padding:12px 28px;color:#ffffff;font-size:14px;font-weight:700;text-decoration:none;">
                  Visiter la plateforme →
                </a>
              </td></tr>
            </table>

            <p style="margin:0 0 12px;color:#555;font-size:14px;line-height:1.6;">
              Si vous avez des questions, contactez-nous à <a href="mailto:pdoc@plateforme-osci.org" style="color:#E05017;">pdoc@plateforme-osci.org</a>.
            </p>

            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              Cet email a été envoyé à {{ donor_email }}.<br>
              © {{ year }} PdoC — Plateforme Digitale de la Société Civile
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""


_RESET_PASSWORD = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <!-- Header -->
        <tr>
          <td style="background:#E05017;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.85);font-size:14px;">Plateforme Digitale de la Société Civile</p>
          </td>
        </tr>
        <!-- Body -->
        <tr>
          <td style="padding:40px;">
            <h2 style="margin:0 0 12px;color:#1a1a1a;font-size:20px;">Réinitialisation de mot de passe</h2>
            <p style="margin:0 0 24px;color:#555;font-size:15px;line-height:1.6;">
              Bonjour <strong>{{ user_name }}</strong>,<br><br>
              Vous avez demandé la réinitialisation de votre mot de passe. Cliquez sur le bouton ci-dessous pour choisir un nouveau mot de passe.
            </p>
            <p style="margin:0 0 24px;color:#555;font-size:14px;line-height:1.6;">
              Ce lien est valable pendant <strong>1 heure</strong>. Si vous n'avez pas fait cette demande, ignorez cet email.
            </p>

            <!-- CTA -->
            <table cellpadding="0" cellspacing="0" style="margin-bottom:32px;">
              <tr><td style="background:#E05017;border-radius:6px;">
                <a href="{{ reset_url }}" style="display:inline-block;padding:12px 28px;color:#ffffff;font-size:14px;font-weight:700;text-decoration:none;">
                  Réinitialiser mon mot de passe →
                </a>
              </td></tr>
            </table>

            <p style="margin:0 0 16px;color:#888;font-size:12px;">
              Si le bouton ne fonctionne pas, copiez ce lien dans votre navigateur :<br>
              <a href="{{ reset_url }}" style="color:#E05017;word-break:break-all;">{{ reset_url }}</a>
            </p>

            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              Cet email a été envoyé à {{ user_email }}.<br>
              © {{ year }} PdoC — Plateforme Digitale de la Société Civile
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""


async def send_merci_don(
    *,
    donor_name: str,
    donor_email: str,
    montant: int,
    transaction_id: Optional[str] = None,
    don_date: Optional[str] = None,
) -> None:
    from datetime import datetime
    html = _render(
        _MERCI_DON,
        donor_name=donor_name,
        donor_email=donor_email,
        amount=f"{montant:,}".replace(",", " "),
        transaction_id=transaction_id,
        don_date=don_date or datetime.now().strftime("%d/%m/%Y"),
        site_url=settings.FRONTEND_URL.rstrip("/"),
    )
    await _send(
        to=donor_email,
        subject="Merci pour votre don — PdoC",
        html=html,
    )


_CONTACT_ACCUSE = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr>
          <td style="background:#E05017;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.85);font-size:14px;">Plateforme Digitale de la Société Civile</p>
          </td>
        </tr>
        <tr>
          <td style="padding:40px;">
            <h2 style="margin:0 0 12px;color:#1a1a1a;font-size:20px;">Votre message a bien été reçu ✓</h2>
            <p style="margin:0 0 24px;color:#555;font-size:15px;line-height:1.6;">
              Bonjour <strong>{{ prenom_nom }}</strong>,<br><br>
              Nous avons bien reçu votre message concernant <strong>« {{ motif }} »</strong> et nous vous en remercions.
              Notre équipe vous répondra dans les plus brefs délais.
            </p>
            <table width="100%" cellpadding="0" cellspacing="0" style="background:#fff8f5;border:1px solid #fde8dc;border-radius:8px;margin-bottom:24px;">
              <tr><td style="padding:20px;">
                <p style="margin:0 0 6px;font-size:12px;color:#888;text-transform:uppercase;letter-spacing:.5px;">Récapitulatif</p>
                <p style="margin:4px 0;font-size:14px;color:#555;"><strong>Motif :</strong> {{ motif }}</p>
                {% if categorie %}<p style="margin:4px 0;font-size:14px;color:#555;"><strong>Catégorie :</strong> {{ categorie }}</p>{% endif %}
                {% if message_extrait %}<p style="margin:8px 0 0;font-size:14px;color:#555;font-style:italic;">« {{ message_extrait }} »</p>{% endif %}
              </td></tr>
            </table>
            <p style="margin:0 0 24px;color:#555;font-size:14px;line-height:1.6;">
              Pour toute urgence, vous pouvez nous joindre directement à
              <a href="mailto:pdoc@plateforme-osci.org" style="color:#E05017;">pdoc@plateforme-osci.org</a>
              ou au <strong>05 05 56 57 41</strong>.
            </p>
            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              Cet email a été envoyé à {{ email }}.<br>
              © {{ year }} PdoC — Plateforme Digitale de la Société Civile
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""

_CONTACT_NOTIF_ADMIN = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr>
          <td style="background:#2A591D;padding:24px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:20px;font-weight:700;">Nouveau message de contact</h1>
          </td>
        </tr>
        <tr>
          <td style="padding:32px 40px;">
            <table width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #e5e7eb;border-radius:8px;overflow:hidden;margin-bottom:24px;">
              <tr style="background:#f9fafb;border-bottom:1px solid #e5e7eb;">
                <td style="padding:10px 16px;font-size:12px;font-weight:700;color:#6b7280;width:40%;">Champ</td>
                <td style="padding:10px 16px;font-size:12px;font-weight:700;color:#6b7280;">Valeur</td>
              </tr>
              <tr style="border-bottom:1px solid #f3f4f6;">
                <td style="padding:10px 16px;font-size:13px;color:#6b7280;">Nom complet</td>
                <td style="padding:10px 16px;font-size:13px;font-weight:600;color:#111827;">{{ prenom_nom }}</td>
              </tr>
              <tr style="border-bottom:1px solid #f3f4f6;background:#fafafa;">
                <td style="padding:10px 16px;font-size:13px;color:#6b7280;">Email</td>
                <td style="padding:10px 16px;font-size:13px;color:#111827;"><a href="mailto:{{ email }}" style="color:#E05017;">{{ email }}</a></td>
              </tr>
              {% if contact %}
              <tr style="border-bottom:1px solid #f3f4f6;">
                <td style="padding:10px 16px;font-size:13px;color:#6b7280;">Contact</td>
                <td style="padding:10px 16px;font-size:13px;color:#111827;">{{ contact }}</td>
              </tr>
              {% endif %}
              {% if categorie %}
              <tr style="border-bottom:1px solid #f3f4f6;background:#fafafa;">
                <td style="padding:10px 16px;font-size:13px;color:#6b7280;">Catégorie</td>
                <td style="padding:10px 16px;font-size:13px;color:#111827;">{{ categorie }}</td>
              </tr>
              {% endif %}
              {% if fonction %}
              <tr style="border-bottom:1px solid #f3f4f6;">
                <td style="padding:10px 16px;font-size:13px;color:#6b7280;">Fonction</td>
                <td style="padding:10px 16px;font-size:13px;color:#111827;">{{ fonction }}</td>
              </tr>
              {% endif %}
              {% if pays %}
              <tr style="border-bottom:1px solid #f3f4f6;background:#fafafa;">
                <td style="padding:10px 16px;font-size:13px;color:#6b7280;">Pays / Résidence</td>
                <td style="padding:10px 16px;font-size:13px;color:#111827;">{{ pays }}{% if lieu_residence %} — {{ lieu_residence }}{% endif %}</td>
              </tr>
              {% endif %}
              <tr style="border-bottom:1px solid #f3f4f6;">
                <td style="padding:10px 16px;font-size:13px;color:#6b7280;">Motif</td>
                <td style="padding:10px 16px;font-size:13px;font-weight:700;color:#E05017;">{{ motif }}</td>
              </tr>
            </table>
            {% if message %}
            <p style="margin:0 0 8px;font-size:13px;font-weight:700;color:#374151;">Message :</p>
            <p style="margin:0 0 24px;font-size:14px;color:#555;background:#f9fafb;border-left:3px solid #E05017;padding:12px 16px;border-radius:4px;line-height:1.7;white-space:pre-wrap;">{{ message }}</p>
            {% endif %}
            <table cellpadding="0" cellspacing="0">
              <tr><td style="background:#2A591D;border-radius:6px;">
                <a href="{{ backoffice_url }}" style="display:inline-block;padding:10px 24px;color:#ffffff;font-size:13px;font-weight:700;text-decoration:none;">
                  Voir dans le backoffice →
                </a>
              </td></tr>
            </table>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""


async def send_contact_accuse(
    *,
    nom: str,
    prenoms: str,
    email: str,
    motif: str,
    categorie: Optional[str] = None,
    message: Optional[str] = None,
) -> None:
    prenom_nom = f"{prenoms} {nom}"
    message_extrait = (message[:120] + "…") if message and len(message) > 120 else message
    html = _render(
        _CONTACT_ACCUSE,
        prenom_nom=prenom_nom,
        email=email,
        motif=motif,
        categorie=categorie or "",
        message_extrait=message_extrait or "",
    )
    await _send(
        to=email,
        subject=f"Votre message a bien été reçu — PdoC",
        html=html,
    )


async def send_contact_notif_admin(
    *,
    nom: str,
    prenoms: str,
    email: str,
    motif: str,
    categorie: Optional[str] = None,
    fonction: Optional[str] = None,
    contact: Optional[str] = None,
    pays: Optional[str] = None,
    lieu_residence: Optional[str] = None,
    message: Optional[str] = None,
    destinataires: Optional[list[str]] = None,
) -> None:
    """Notifie l'équipe PdoC d'un nouveau message de contact.

    `destinataires` : boîtes mails des administrateurs (configurables dans le
    backoffice). Sans liste fournie, on retombe sur ADMIN_EMAIL — l'ancien
    envoi vers SMTP_FROM (noreply@…) n'arrivait dans aucune boîte réelle.
    """
    frontend_url = settings.FRONTEND_URL.rstrip("/")
    html = _render(
        _CONTACT_NOTIF_ADMIN,
        prenom_nom=f"{prenoms} {nom}",
        email=email,
        motif=motif,
        categorie=categorie or "",
        fonction=fonction or "",
        contact=contact or "",
        pays=pays or "",
        lieu_residence=lieu_residence or "",
        message=message or "",
        backoffice_url=f"{frontend_url}/admin/contact",
    )
    await _send(
        to=destinataires or [settings.ADMIN_EMAIL],
        subject=f"[Contact] Nouveau message — {motif} — {prenoms} {nom}",
        html=html,
        # Répondre à l'email ouvre directement une réponse vers l'expéditeur
        reply_to=email,
    )



# ── Réponse de l'équipe à un message de contact ───────────────────────────────

_CONTACT_REPONSE = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr>
          <td style="background:#E05017;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.85);font-size:14px;">Plateforme Digitale de la Société Civile</p>
          </td>
        </tr>
        <tr>
          <td style="padding:40px;">
            <h2 style="margin:0 0 12px;color:#1a1a1a;font-size:20px;">Réponse à votre message</h2>
            <p style="margin:0 0 24px;color:#555;font-size:15px;line-height:1.6;">
              Bonjour <strong>{{ prenom_nom }}</strong>,<br><br>
              Suite à votre message{% if motif %} concernant « {{ motif }} »{% endif %}, voici notre réponse :
            </p>

            <p style="margin:0 0 28px;font-size:15px;color:#333;background:#f9fafb;border-left:3px solid #E05017;padding:16px 18px;border-radius:4px;line-height:1.7;white-space:pre-wrap;">{{ reponse }}</p>

            {% if message_initial %}
            <p style="margin:0 0 8px;font-size:12px;font-weight:700;color:#9ca3af;text-transform:uppercase;letter-spacing:.5px;">Votre message initial</p>
            <p style="margin:0 0 28px;font-size:13px;color:#6b7280;background:#fafafa;border:1px solid #f0f0f0;padding:12px 16px;border-radius:4px;line-height:1.6;white-space:pre-wrap;">{{ message_initial }}</p>
            {% endif %}

            <p style="margin:0 0 24px;color:#555;font-size:14px;line-height:1.6;">
              Vous pouvez répondre directement à cet email si vous avez besoin de précisions.
            </p>

            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              {% if auteur %}Réponse envoyée par {{ auteur }} — équipe PdoC.<br>{% endif %}
              © {{ year }} PdoC — Plateforme Digitale de la Société Civile
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""


async def send_contact_reponse(
    *,
    nom: str,
    prenoms: str,
    email: str,
    motif: Optional[str],
    reponse: str,
    message_initial: Optional[str] = None,
    auteur: Optional[str] = None,
    reply_to: Optional[str] = None,
) -> None:
    """Envoie à l'usager la réponse rédigée depuis le backoffice."""
    html = _render(
        _CONTACT_REPONSE,
        prenom_nom=f"{prenoms} {nom}",
        motif=motif or "",
        reponse=reponse,
        message_initial=message_initial or "",
        auteur=auteur or "",
    )
    await _send(
        to=email,
        subject=f"Réponse à votre message — PdoC",
        html=html,
        reply_to=reply_to or settings.ADMIN_EMAIL,
    )



# ── Message groupé envoyé depuis le back-office ───────────────────────────────

_MESSAGE_GROUPE = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr>
          <td style="background:#E05017;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.85);font-size:14px;">Plateforme Digitale de la Société Civile</p>
          </td>
        </tr>
        <tr>
          <td style="padding:40px;">
            <h2 style="margin:0 0 12px;color:#1a1a1a;font-size:20px;">{{ objet | e }}</h2>
            {% if nom_destinataire %}
            <p style="margin:0 0 18px;color:#555;font-size:15px;">Bonjour <strong>{{ nom_destinataire | e }}</strong>,</p>
            {% endif %}

            <div style="margin:0 0 28px;font-size:15px;color:#333;line-height:1.7;white-space:pre-wrap;">{{ message | e }}</div>

            {% if lien %}
            <table cellpadding="0" cellspacing="0" style="margin-bottom:28px;">
              <tr><td style="background:#E05017;border-radius:6px;">
                <a href="{{ lien }}" style="display:inline-block;padding:12px 28px;color:#ffffff;font-size:14px;font-weight:700;text-decoration:none;">
                  En savoir plus →
                </a>
              </td></tr>
            </table>
            {% endif %}

            {% if pieces_jointes %}
            <div style="margin:0 0 28px;border:1px solid #e5e7eb;border-radius:8px;padding:16px;">
              <p style="margin:0 0 10px;color:#1a1a1a;font-size:14px;font-weight:700;">
                Pièce{{ 's' if pieces_jointes|length > 1 else '' }} jointe{{ 's' if pieces_jointes|length > 1 else '' }}
              </p>
              {% for piece in pieces_jointes %}
              <p style="margin:0 0 6px;font-size:14px;">
                <a href="{{ piece.url }}" style="color:#E05017;text-decoration:none;font-weight:600;">{{ piece.nom | e }}</a>
                <span style="color:#999;font-size:12px;"> — {{ piece.taille }}</span>
              </p>
              {% endfor %}
            </div>
            {% endif %}

            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              {% if auteur %}Message envoyé par {{ auteur | e }} — équipe PdoC.<br>{% endif %}
              © {{ year }} PdoC — Plateforme Digitale de la Société Civile
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""


def _taille_lisible(octets: int) -> str:
    if octets >= 1024 * 1024:
        return f"{octets / (1024 * 1024):.1f} Mo".replace(".", ",")
    return f"{max(1, octets // 1024)} Ko"


async def send_message_groupe(
    *,
    destinataire: str,
    objet: str,
    message: str,
    nom_destinataire: Optional[str] = None,
    lien: Optional[str] = None,
    auteur: Optional[str] = None,
    pieces_jointes: Optional[list] = None,
) -> None:
    """
    Message adressé à une sélection de destinataires depuis le back-office.

    Les pièces jointes ne voyagent pas dans l'email : elles sont proposées en
    téléchargement, ce qui évite de dégrader la réputation d'expédition de la
    plateforme avec des fichiers lourds envoyés en nombre.
    """
    pieces = [
        {"nom": p.get("nom") or "Document", "url": p.get("url") or "",
         "taille": _taille_lisible(int(p.get("taille") or 0))}
        for p in (pieces_jointes or [])
        if p.get("url")
    ]
    html = _render(
        _MESSAGE_GROUPE,
        objet=objet,
        message=message,
        nom_destinataire=nom_destinataire or "",
        lien=lien or "",
        auteur=auteur or "",
        pieces_jointes=pieces,
    )
    await _send(to=destinataire, subject=objet, html=html, reply_to=settings.ADMIN_EMAIL)


_CRASC_CONTACT_NOTIF = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr>
          <td style="background:#2A591D;padding:28px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:20px;font-weight:700;">Message via le site PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.80);font-size:14px;">Contact CRASC — {{ crasc_name }}</p>
          </td>
        </tr>
        <tr>
          <td style="padding:32px 40px;">
            <p style="margin:0 0 20px;color:#555;font-size:15px;line-height:1.6;">
              Un message a été envoyé au <strong>{{ crasc_name }}</strong> via la plateforme PdoC.
            </p>
            <table width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #e5e7eb;border-radius:8px;overflow:hidden;margin-bottom:24px;">
              <tr style="background:#f9fafb;">
                <td style="padding:10px 16px;font-size:12px;font-weight:700;color:#6b7280;width:35%;">Champ</td>
                <td style="padding:10px 16px;font-size:12px;font-weight:700;color:#6b7280;">Valeur</td>
              </tr>
              <tr style="border-top:1px solid #f3f4f6;">
                <td style="padding:10px 16px;font-size:13px;color:#6b7280;">Nom</td>
                <td style="padding:10px 16px;font-size:13px;font-weight:600;color:#111827;">{{ nom }}</td>
              </tr>
              <tr style="border-top:1px solid #f3f4f6;background:#fafafa;">
                <td style="padding:10px 16px;font-size:13px;color:#6b7280;">Email</td>
                <td style="padding:10px 16px;font-size:13px;color:#111827;"><a href="mailto:{{ email }}" style="color:#E05017;">{{ email }}</a></td>
              </tr>
              {% if telephone %}
              <tr style="border-top:1px solid #f3f4f6;">
                <td style="padding:10px 16px;font-size:13px;color:#6b7280;">Téléphone</td>
                <td style="padding:10px 16px;font-size:13px;color:#111827;">{{ telephone }}</td>
              </tr>
              {% endif %}
              <tr style="border-top:1px solid #f3f4f6;background:#fafafa;">
                <td style="padding:10px 16px;font-size:13px;color:#6b7280;">Objet</td>
                <td style="padding:10px 16px;font-size:13px;font-weight:700;color:#2A591D;">{{ objet }}</td>
              </tr>
            </table>
            <p style="margin:0 0 8px;font-size:13px;font-weight:700;color:#374151;">Message :</p>
            <p style="margin:0 0 24px;font-size:14px;color:#555;background:#f9fafb;border-left:3px solid #2A591D;padding:12px 16px;border-radius:4px;line-height:1.7;white-space:pre-wrap;">{{ message }}</p>
            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              © {{ year }} PdoC — Plateforme Digitale de la Société Civile
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""

_CRASC_CONTACT_ACCUSE = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr>
          <td style="background:#2A591D;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.85);font-size:14px;">Plateforme Digitale de la Société Civile</p>
          </td>
        </tr>
        <tr>
          <td style="padding:40px;">
            <h2 style="margin:0 0 12px;color:#1a1a1a;font-size:20px;">Votre message a bien été transmis ✓</h2>
            <p style="margin:0 0 24px;color:#555;font-size:15px;line-height:1.6;">
              Bonjour <strong>{{ nom }}</strong>,<br><br>
              Votre message concernant <strong>« {{ objet }} »</strong> a bien été transmis au <strong>{{ crasc_name }}</strong>.
              L'équipe vous répondra dans les plus brefs délais.
            </p>
            <table width="100%" cellpadding="0" cellspacing="0" style="background:#f0fdf4;border:1px solid #bbf7d0;border-radius:8px;margin-bottom:24px;">
              <tr><td style="padding:20px;">
                <p style="margin:0 0 6px;font-size:12px;color:#6b7280;text-transform:uppercase;letter-spacing:.5px;">Récapitulatif</p>
                <p style="margin:4px 0;font-size:14px;color:#555;"><strong>Objet :</strong> {{ objet }}</p>
                <p style="margin:4px 0;font-size:14px;color:#555;font-style:italic;">« {{ message_extrait }} »</p>
              </td></tr>
            </table>
            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              Cet email a été envoyé à {{ email }}.<br>
              © {{ year }} PdoC — Plateforme Digitale de la Société Civile
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""


async def send_crasc_contact(
    *,
    nom: str,
    email: str,
    telephone: Optional[str] = None,
    objet: str,
    message: str,
    crasc_name: str,
    email_pca: Optional[str] = None,
) -> None:
    """Envoie le message au PDOC et au PCA du CRASC, + accusé à l'expéditeur."""
    PDOC_EMAIL = "pdoc@plateforme-osci.org"

    html_notif = _render(
        _CRASC_CONTACT_NOTIF,
        nom=nom,
        email=email,
        telephone=telephone or "",
        objet=objet,
        message=message,
        crasc_name=crasc_name,
    )
    subject_notif = f"[Contact CRASC] {objet} — {nom}"

    # 1. PDOC (toujours)
    await _send(to=PDOC_EMAIL, subject=subject_notif, html=html_notif)

    # 2. PCA (si renseigné)
    if email_pca:
        await _send(to=email_pca, subject=subject_notif, html=html_notif)

    # 3. Accusé de réception à l'expéditeur
    message_extrait = (message[:120] + "…") if len(message) > 120 else message
    html_accuse = _render(
        _CRASC_CONTACT_ACCUSE,
        nom=nom,
        email=email,
        objet=objet,
        message_extrait=message_extrait,
        crasc_name=crasc_name,
    )
    await _send(
        to=email,
        subject=f"Votre message au {crasc_name} a bien été transmis — PdoC",
        html=html_accuse,
    )


async def send_reset_password(
    *,
    user_name: str,
    user_email: str,
    token: str,
) -> None:
    frontend_url = settings.FRONTEND_URL.rstrip("/")
    reset_url = f"{frontend_url}/auth/reset-password?token={token}"
    html = _render(
        _RESET_PASSWORD,
        user_name=user_name,
        user_email=user_email,
        reset_url=reset_url,
    )
    await _send(
        to=user_email,
        subject="Réinitialisation de votre mot de passe PdoC",
        html=html,
    )


_WELCOME_OSC = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr>
          <td style="background:#2a591d;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.85);font-size:14px;">Plateforme Digitale de la Société Civile</p>
          </td>
        </tr>
        <tr>
          <td style="padding:40px;">
            <p style="margin:0 0 24px;color:#333;font-size:15px;line-height:1.7;">
              Chers responsables d'OSC, veuillez mettre à jour les informations de votre organisation à l'aide de l'identifiant (email) et du mot de passe ci-dessous.
            </p>

            <!-- Identifiants -->
            <table width="100%" cellpadding="0" cellspacing="0" style="background:#f0f7ee;border:1px solid #c6dfc0;border-radius:8px;margin-bottom:28px;">
              <tr><td style="padding:24px;">
                <p style="margin:0 0 16px;font-size:13px;color:#2a591d;text-transform:uppercase;letter-spacing:.5px;font-weight:700;">Vos identifiants de connexion</p>
                <table width="100%" cellpadding="0" cellspacing="0">
                  <tr><td style="padding:8px 0;border-bottom:1px solid #c6dfc0;">
                    <p style="margin:0;font-size:13px;color:#666;">Identifiant (email)</p>
                    <p style="margin:4px 0 0;font-size:15px;font-weight:700;color:#1a1a1a;">{{ username }}</p>
                  </td></tr>
                  <tr><td style="padding:8px 0;">
                    <p style="margin:0;font-size:13px;color:#666;">Mot de passe</p>
                    <p style="margin:4px 0 0;font-size:15px;font-weight:700;color:#1a1a1a;letter-spacing:1px;">{{ password }}</p>
                  </td></tr>
                </table>
              </td></tr>
            </table>

            <p style="margin:0 0 20px;color:#555;font-size:14px;line-height:1.6;">
              Nous vous recommandons de modifier votre mot de passe après la première connexion.
            </p>

            <!-- Bouton de connexion -->
            <table cellpadding="0" cellspacing="0" style="margin-bottom:28px;">
              <tr><td style="background:#2a591d;border-radius:6px;">
                <a href="{{ login_url }}" style="display:inline-block;padding:14px 32px;color:#ffffff;font-size:15px;font-weight:700;text-decoration:none;">
                  Accéder à mon espace OSC →
                </a>
              </td></tr>
            </table>

            <p style="margin:0 0 16px;color:#888;font-size:12px;">
              Si le bouton ne fonctionne pas, copiez ce lien dans votre navigateur :<br>
              <a href="{{ login_url }}" style="color:#2a591d;word-break:break-all;">{{ login_url }}</a>
            </p>
            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              Cet email a été envoyé à {{ user_email }}.<br>
              © {{ year }} PdoC — Plateforme Digitale de la Société Civile
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""


async def send_welcome_osc(
    *,
    user_name: str,
    user_email: str,
    osc_name: str,
    token: str,
    username: str,
    password: str,
) -> None:
    frontend_url = settings.FRONTEND_URL.rstrip("/")
    login_url = f"{frontend_url}/admin/login"
    html = _render(
        _WELCOME_OSC,
        user_name=user_name,
        user_email=user_email,
        osc_name=osc_name,
        login_url=login_url,
        username=username,
        password=password,
    )
    await _send(
        to=user_email,
        subject=f"Votre compte PdoC — {osc_name}",
        html=html,
    )

# ── Paiement manuel Wave / Orange Money ──────────────────────────────────────

_INSTRUCTIONS_PAIEMENT_MANUEL = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr>
          <td style="background:#E05017;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.85);font-size:14px;">Plateforme Digitale de la Société Civile</p>
          </td>
        </tr>
        <tr>
          <td style="padding:40px;">
            <h2 style="margin:0 0 12px;color:#1a1a1a;font-size:20px;">Instructions de paiement</h2>
            <p style="margin:0 0 24px;color:#555;font-size:15px;line-height:1.6;">
              Bonjour <strong>{{ participant_name }}</strong>,<br><br>
              Votre inscription à la formation <strong>« {{ formation_title }} »</strong> est en attente de paiement.
              Pour confirmer votre place, effectuez un paiement de <strong>{{ montant }} FCFA</strong> via Wave ou Orange Money,
              puis soumettez votre code de transaction.
            </p>
            <table width="100%" cellpadding="0" cellspacing="0" style="background:#fff8f5;border:1px solid #fde8dc;border-radius:8px;margin-bottom:24px;">
              <tr><td style="padding:24px;">
                <p style="margin:0 0 16px;font-size:13px;color:#888;text-transform:uppercase;letter-spacing:.5px;">Informations de paiement</p>
                <table width="100%" cellpadding="0" cellspacing="0">
                  <tr><td style="padding:8px 0;border-bottom:1px solid #fde8dc;">
                    <p style="margin:0;font-size:14px;color:#555;">Wave</p>
                    <p style="margin:4px 0 0;font-size:16px;font-weight:700;color:#1a1a1a;">{{ wave_number }}</p>
                  </td></tr>
                  <tr><td style="padding:8px 0;border-bottom:1px solid #fde8dc;">
                    <p style="margin:0;font-size:14px;color:#555;">Orange Money</p>
                    <p style="margin:4px 0 0;font-size:16px;font-weight:700;color:#1a1a1a;">{{ orange_money_number }}</p>
                  </td></tr>
                  <tr><td style="padding:8px 0;border-bottom:1px solid #fde8dc;">
                    <p style="margin:0;font-size:14px;color:#555;">Montant</p>
                    <p style="margin:4px 0 0;font-size:20px;font-weight:700;color:#E05017;">{{ montant }} FCFA</p>
                  </td></tr>
                  <tr><td style="padding:8px 0;">
                    <p style="margin:0;font-size:14px;color:#555;">Formation</p>
                    <p style="margin:4px 0 0;font-size:15px;font-weight:600;color:#1a1a1a;">{{ formation_title }}</p>
                  </td></tr>
                </table>
              </td></tr>
            </table>
            <table cellpadding="0" cellspacing="0" style="margin-bottom:24px;">
              <tr><td style="background:#E05017;border-radius:6px;">
                <a href="{{ formation_url }}#paiement" style="display:inline-block;padding:12px 28px;color:#ffffff;font-size:14px;font-weight:700;text-decoration:none;">
                  Confirmer mon paiement →
                </a>
              </td></tr>
            </table>
            <p style="margin:0 0 24px;color:#555;font-size:14px;line-height:1.6;">
              Après avoir effectué le paiement, revenez sur la page de la formation et soumettez votre code de transaction dans la section <strong>« Confirmer mon paiement »</strong>.
            </p>
            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              Cet email a été envoyé à {{ participant_email }}.<br>
              © {{ year }} PdoC — Plateforme Digitale de la Société Civile
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""


async def send_instructions_paiement_manuel(
    *,
    participant_name: str,
    participant_email: str,
    formation_title: str,
    formation_slug: str,
    montant: float,
    inscription_id: int,
) -> None:
    frontend_url = settings.FRONTEND_URL.rstrip("/")
    html = _render(
        _INSTRUCTIONS_PAIEMENT_MANUEL,
        participant_name=participant_name,
        participant_email=participant_email,
        formation_title=formation_title,
        montant=f"{montant:,.0f}".replace(",", " "),
        wave_number=settings.WAVE_NUMBER,
        orange_money_number=settings.ORANGE_MONEY_NUMBER,
        formation_url=f"{frontend_url}/formations/{formation_slug}",
    )
    await _send(
        to=participant_email,
        subject=f"Instructions de paiement — {formation_title}",
        html=html,
    )


_INSTRUCTIONS_DON_MANUEL = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr>
          <td style="background:#2a591d;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.80);font-size:14px;">Plateforme Digitale de la Société Civile</p>
          </td>
        </tr>
        <tr>
          <td style="padding:40px;">
            <h2 style="margin:0 0 12px;color:#1a1a1a;font-size:20px;">Instructions de paiement — Don PdoC</h2>
            <p style="margin:0 0 24px;color:#555;font-size:15px;line-height:1.6;">
              Bonjour <strong>{{ donor_name }}</strong>,<br><br>
              Merci pour votre générosité ! Pour finaliser votre don de <strong>{{ montant }} FCFA</strong>,
              effectuez un paiement via Wave ou Orange Money aux numéros ci-dessous.
            </p>
            <table width="100%" cellpadding="0" cellspacing="0" style="background:#f0fdf4;border:1px solid #bbf7d0;border-radius:8px;margin-bottom:24px;">
              <tr><td style="padding:24px;">
                <p style="margin:0 0 16px;font-size:13px;color:#6b7280;text-transform:uppercase;letter-spacing:.5px;">Informations de paiement</p>
                <table width="100%" cellpadding="0" cellspacing="0">
                  <tr><td style="padding:8px 0;border-bottom:1px solid #bbf7d0;">
                    <p style="margin:0;font-size:14px;color:#555;">Wave</p>
                    <p style="margin:4px 0 0;font-size:16px;font-weight:700;color:#1a1a1a;">{{ wave_number }}</p>
                  </td></tr>
                  <tr><td style="padding:8px 0;border-bottom:1px solid #bbf7d0;">
                    <p style="margin:0;font-size:14px;color:#555;">Orange Money</p>
                    <p style="margin:4px 0 0;font-size:16px;font-weight:700;color:#1a1a1a;">{{ orange_money_number }}</p>
                  </td></tr>
                  <tr><td style="padding:8px 0;">
                    <p style="margin:0;font-size:14px;color:#555;">Montant du don</p>
                    <p style="margin:4px 0 0;font-size:20px;font-weight:700;color:#2a591d;">{{ montant }} FCFA</p>
                  </td></tr>
                </table>
              </td></tr>
            </table>
            <table cellpadding="0" cellspacing="0" style="margin-bottom:24px;">
              <tr><td style="background:#2a591d;border-radius:6px;">
                <a href="{{ don_url }}#confirmer" style="display:inline-block;padding:12px 28px;color:#ffffff;font-size:14px;font-weight:700;text-decoration:none;">
                  Soumettre mon code de transaction →
                </a>
              </td></tr>
            </table>
            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              Cet email a été envoyé à {{ donor_email }}.<br>
              © {{ year }} PdoC — Plateforme Digitale de la Société Civile
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""


async def send_don_instructions(
    *,
    donor_name: str,
    donor_email: str,
    montant: int,
    don_id: int,
) -> None:
    frontend_url = settings.FRONTEND_URL.rstrip("/")
    html = _render(
        _INSTRUCTIONS_DON_MANUEL,
        donor_name=donor_name,
        donor_email=donor_email,
        montant=f"{montant:,}".replace(",", " "),
        wave_number=settings.WAVE_NUMBER,
        orange_money_number=settings.ORANGE_MONEY_NUMBER,
        don_url=f"{frontend_url}/faire-un-don",
    )
    await _send(
        to=donor_email,
        subject="Instructions de paiement — Don PdoC",
        html=html,
    )


async def send_don_soumis_admin(
    *,
    donor_name: str,
    donor_email: str,
    montant: int,
    transaction_id: str,
    don_id: int,
) -> None:
    frontend_url = settings.FRONTEND_URL.rstrip("/")
    html = _render(
        """<!DOCTYPE html><html lang="fr"><head><meta charset="UTF-8"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr><td style="background:#E05017;padding:24px 40px;text-align:center;">
          <h1 style="margin:0;color:#ffffff;font-size:18px;font-weight:700;">Nouveau don en attente de validation</h1>
        </td></tr>
        <tr><td style="padding:32px 40px;">
          <table width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #e5e7eb;border-radius:8px;overflow:hidden;margin-bottom:24px;">
            <tr style="background:#f9fafb;"><td style="padding:10px 16px;font-size:12px;font-weight:700;color:#6b7280;width:40%;">Champ</td><td style="padding:10px 16px;font-size:12px;font-weight:700;color:#6b7280;">Valeur</td></tr>
            <tr style="border-top:1px solid #f3f4f6;"><td style="padding:10px 16px;font-size:13px;color:#6b7280;">Donateur</td><td style="padding:10px 16px;font-size:13px;font-weight:600;color:#111827;">{{ donor_name }}</td></tr>
            <tr style="border-top:1px solid #f3f4f6;background:#fafafa;"><td style="padding:10px 16px;font-size:13px;color:#6b7280;">Email</td><td style="padding:10px 16px;font-size:13px;color:#111827;"><a href="mailto:{{ donor_email }}" style="color:#E05017;">{{ donor_email }}</a></td></tr>
            <tr style="border-top:1px solid #f3f4f6;"><td style="padding:10px 16px;font-size:13px;color:#6b7280;">Montant</td><td style="padding:10px 16px;font-size:15px;font-weight:700;color:#E05017;">{{ montant }} FCFA</td></tr>
            <tr style="border-top:1px solid #f3f4f6;background:#fafafa;"><td style="padding:10px 16px;font-size:13px;color:#6b7280;">Transaction</td><td style="padding:10px 16px;font-size:13px;font-weight:600;color:#111827;font-family:monospace;">{{ transaction_id }}</td></tr>
            <tr style="border-top:1px solid #f3f4f6;"><td style="padding:10px 16px;font-size:13px;color:#6b7280;">Don ID</td><td style="padding:10px 16px;font-size:13px;color:#111827;">#{{ don_id }}</td></tr>
          </table>
          <table cellpadding="0" cellspacing="0"><tr><td style="background:#2a591d;border-radius:6px;">
            <a href="{{ admin_url }}" style="display:inline-block;padding:10px 24px;color:#ffffff;font-size:13px;font-weight:700;text-decoration:none;">Valider dans le backoffice →</a>
          </td></tr></table>
        </td></tr>
      </table>
    </td></tr>
  </table>
</body></html>""",
        donor_name=donor_name,
        donor_email=donor_email,
        montant=f"{montant:,}".replace(",", " "),
        transaction_id=transaction_id,
        don_id=don_id,
        admin_url=f"{frontend_url}/admin/dons",
    )
    await _send(
        to=settings.ADMIN_EMAIL,
        subject=f"[Don] Nouveau don en attente — {donor_name} — {montant} FCFA",
        html=html,
    )


_PAIEMENT_REJETE = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr>
          <td style="background:#dc2626;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.85);font-size:14px;">Plateforme Digitale de la Société Civile</p>
          </td>
        </tr>
        <tr>
          <td style="padding:40px;">
            <h2 style="margin:0 0 12px;color:#1a1a1a;font-size:20px;">Paiement non validé</h2>
            <p style="margin:0 0 24px;color:#555;font-size:15px;line-height:1.6;">
              Bonjour <strong>{{ participant_name }}</strong>,<br><br>
              Nous n'avons pas pu valider votre paiement pour la formation <strong>« {{ formation_title }} »</strong>.
            </p>
            {% if raison %}
            <table width="100%" cellpadding="0" cellspacing="0" style="background:#fef2f2;border:1px solid #fecaca;border-radius:8px;margin-bottom:24px;">
              <tr><td style="padding:20px;">
                <p style="margin:0 0 6px;font-size:12px;color:#dc2626;text-transform:uppercase;letter-spacing:.5px;">Motif</p>
                <p style="margin:0;font-size:14px;color:#555;">{{ raison }}</p>
              </td></tr>
            </table>
            {% endif %}
            <p style="margin:0 0 24px;color:#555;font-size:14px;line-height:1.6;">
              Si vous avez effectué un paiement, contactez-nous à
              <a href="mailto:pdoc@plateforme-osci.org" style="color:#E05017;">pdoc@plateforme-osci.org</a>
              en indiquant votre code de transaction.
            </p>
            <table cellpadding="0" cellspacing="0" style="margin-bottom:32px;">
              <tr><td style="background:#E05017;border-radius:6px;">
                <a href="{{ formation_url }}#paiement" style="display:inline-block;padding:12px 28px;color:#ffffff;font-size:14px;font-weight:700;text-decoration:none;">
                  Réessayer le paiement →
                </a>
              </td></tr>
            </table>
            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              Cet email a été envoyé à {{ participant_email }}.<br>
              © {{ year }} PdoC — Plateforme Digitale de la Société Civile
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""


async def send_paiement_rejete(
    *,
    participant_name: str,
    participant_email: str,
    formation_title: str,
    formation_slug: str,
    raison: Optional[str] = None,
) -> None:
    frontend_url = settings.FRONTEND_URL.rstrip("/")
    html = _render(
        _PAIEMENT_REJETE,
        participant_name=participant_name,
        participant_email=participant_email,
        formation_title=formation_title,
        raison=raison or "",
        formation_url=f"{frontend_url}/formations/{formation_slug}",
    )
    await _send(
        to=participant_email,
        subject=f"Paiement non validé — {formation_title}",
        html=html,
    )


# ── Actualité rejetée (au point focal communication) ──────────

_ACTUALITE_REJETEE = """
<!DOCTYPE html>
<html lang="fr">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f4f5;font-family:Arial,sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5;padding:40px 0;">
    <tr><td align="center">
      <table width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.08);">
        <tr>
          <td style="background:#dc2626;padding:32px 40px;text-align:center;">
            <h1 style="margin:0;color:#ffffff;font-size:24px;font-weight:700;">PdoC</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,.85);font-size:14px;">Plateforme Digitale de la Société Civile</p>
          </td>
        </tr>
        <tr>
          <td style="padding:40px;">
            <h2 style="margin:0 0 12px;color:#1a1a1a;font-size:20px;">Actualité non validée</h2>
            <p style="margin:0 0 24px;color:#555;font-size:15px;line-height:1.6;">
              Bonjour,<br><br>
              L'actualité <strong>« {{ titre | e }} »</strong>{% if osc %} de {{ osc | e }}{% endif %}
              n'a pas été validée{% if crasc %} par le {{ crasc | e }}{% endif %}. Vous la trouverez ci-dessous
              pour la corriger et la soumettre à nouveau.
            </p>
            {% if motifs or motif %}
            <table width="100%" cellpadding="0" cellspacing="0" style="background:#fef2f2;border:1px solid #fecaca;border-radius:8px;margin-bottom:24px;">
              <tr><td style="padding:20px;">
                <p style="margin:0 0 6px;font-size:12px;color:#dc2626;text-transform:uppercase;letter-spacing:.5px;">{% if motifs and motifs|length > 1 %}Motifs du rejet{% else %}Motif du rejet{% endif %}</p>
                {% if motifs %}
                <ul style="margin:0;padding-left:18px;font-size:14px;color:#555;line-height:1.7;">
                  {% for libelle in motifs %}<li>{{ libelle | e }}</li>{% endfor %}
                </ul>
                {% elif motif %}
                <p style="margin:0;font-size:14px;color:#555;white-space:pre-wrap;">{{ motif | e }}</p>
                {% endif %}
              </td></tr>
            </table>
            {% endif %}
            <table width="100%" cellpadding="0" cellspacing="0" style="background:#f9fafb;border:1px solid #e5e7eb;border-radius:8px;margin-bottom:24px;">
              <tr><td style="padding:20px;">
                <p style="margin:0 0 6px;font-size:12px;color:#6b7280;text-transform:uppercase;letter-spacing:.5px;">Article rejeté</p>
                <p style="margin:0 0 12px;font-size:16px;font-weight:700;color:#1a1a1a;">{{ titre | e }}</p>
                <p style="margin:0;font-size:14px;color:#374151;line-height:1.6;white-space:pre-wrap;">{{ contenu | e }}</p>
              </td></tr>
            </table>
            <p style="margin:0;color:#999;font-size:12px;border-top:1px solid #eee;padding-top:20px;">
              Cet email a été envoyé à {{ destinataire | e }}.<br>
              © {{ year }} PdoC — Plateforme Digitale de la Société Civile
            </p>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""


def _html_en_texte(contenu: str) -> str:
    """Texte brut d'un contenu de l'éditeur (HTML) : paragraphes et sauts de ligne conservés."""
    import html as _html
    import re
    texte = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", contenu)
    texte = re.sub(r"(?i)<br\s*/?>", "\n", texte)
    texte = re.sub(r"(?i)</li>", "\n", texte)
    texte = re.sub(r"(?i)</(p|div|ul|ol|h[1-6]|blockquote)>", "\n\n", texte)
    texte = re.sub(r"(?i)<li[^>]*>", "• ", texte)
    texte = re.sub(r"<[^>]+>", "", texte)
    texte = _html.unescape(texte).replace("\xa0", " ")
    return re.sub(r"\n{3,}", "\n\n", texte).strip()


async def send_actualite_rejetee(
    *,
    destinataire: str,
    titre: str,
    contenu: str,
    motif: Optional[str] = None,
    motifs: Optional[list] = None,
    crasc: Optional[str] = None,
    osc: Optional[str] = None,
) -> None:
    """`motifs` : libellés des cases cochées par le point focal lors du rejet."""
    html = _render(
        _ACTUALITE_REJETEE,
        destinataire=destinataire,
        titre=titre,
        contenu=_html_en_texte(contenu),
        motif=motif or "",
        motifs=motifs or [],
        crasc=crasc,
        osc=osc,
    )
    await _send(to=destinataire, subject=f"Actualité non validée — {titre}", html=html)
