import logging
import smtplib
from email.mime.image import MIMEImage
from pathlib import Path

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

from apps.avisos.services import avisar_email


logger = logging.getLogger(__name__)

EMAIL_LOGO_CID = "menteclara-logo"


def _logo_path():
    return Path(settings.BASE_DIR) / "static" / "images" / "MenteClara_sinFondo.png"


def _attach_logo(message):
    logo_path = _logo_path()
    if not logo_path.exists():
        return

    logo = MIMEImage(logo_path.read_bytes())
    logo.add_header("Content-ID", f"<{EMAIL_LOGO_CID}>")
    logo.add_header("Content-Disposition", "inline", filename=logo_path.name)
    message.attach(logo)


def send_branded_email(*, to_email, subject, heading, intro, body_lines, footer_note, cta_label=None, cta_url=None, notificar=True):
    if not to_email:
        return False

    if notificar:
        avisar_email(to_email, subject, cta_url)

    context = {
        "heading": heading,
        "intro": intro,
        "body_lines": body_lines,
        "footer_note": footer_note,
        "cta_label": cta_label,
        "cta_url": cta_url,
        "logo_cid": EMAIL_LOGO_CID,
    }
    text_body = "\n".join([heading, "", intro, "", *body_lines, "", footer_note])
    html_body = render_to_string("emails/branded_notification.html", context)

    try:
        message = EmailMultiAlternatives(
            subject=subject,
            body=text_body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[to_email],
        )
        message.attach_alternative(html_body, "text/html")
        _attach_logo(message)
        message.send(fail_silently=False)
        return True
    except smtplib.SMTPAuthenticationError:
        logger.error(
            "No se pudo autenticar el correo SMTP para %s. Si usas Gmail, configura "
            "PASSWORD_CORREO o EMAIL_HOST_PASSWORD con una contraseña de aplicación "
            "de Google, no con la contraseña normal de la cuenta.",
            settings.EMAIL_HOST_USER,
        )
        return False
    except Exception:
        logger.exception("No se pudo enviar el correo a %s", to_email)
        return False


def send_profile_submission_email(*, to_email, full_name, profile_type):
    return send_branded_email(
        to_email=to_email,
        subject=f"Recibimos tu solicitud en MenteClara, {full_name}",
        heading="Tu solicitud está siendo analizada",
        intro=f"Hola {full_name}, recibimos correctamente tu solicitud de {profile_type}.",
        body_lines=[
            "Nuestro equipo ya está revisando tus datos.",
            "En unos minutos se dará de alta tu perfil si todo está correcto.",
            "Te vamos a notificar por este mismo correo cuando el proceso esté aprobado.",
        ],
        footer_note="Gracias por elegir MenteClara.",
    )


def send_profile_approved_email(*, to_email, full_name, profile_type, login_url):
    return send_branded_email(
        to_email=to_email,
        subject=f"Tu perfil en MenteClara fue aprobado, {full_name}",
        heading="Tu perfil ya fue aprobado",
        intro=f"Hola {full_name}, tu solicitud de {profile_type} fue aprobada con éxito.",
        body_lines=[
            "Ya puedes ingresar a la plataforma con tu DNI y la contraseña que registraste.",
            "Tu espacio en MenteClara está listo para usarse.",
        ],
        footer_note="Si no reconoces esta solicitud, por favor responde a este correo.",
        cta_label="Ingresar al sistema",
        cta_url=login_url,
    )


def send_patient_request_email(*, to_email, psychologist_name, patient_name, review_url=None):
    return send_branded_email(
        to_email=to_email,
        subject=f"Tienes una nueva solicitud de paciente, {psychologist_name}",
        heading="Recibiste una nueva solicitud",
        intro=(
            f"Hola {psychologist_name}, el paciente {patient_name} quiere que seas su "
            "psicologo dentro de MenteClara."
        ),
        body_lines=[
            "Ya registramos la solicitud como pendiente.",
            "Ingresa a tu panel para revisarla y decidir si la apruebas o la rechazas.",
        ],
        footer_note="Gracias por formar parte de MenteClara.",
        cta_label="Revisar solicitudes" if review_url else None,
        cta_url=review_url,
    )


def send_patient_invitation_email(*, to_email, psychologist_name, invite_url, dias_vigencia):
    return send_branded_email(
        to_email=to_email,
        subject=f"{psychologist_name} te invita a MenteClara",
        heading="Te invitaron a MenteClara",
        intro=(
            f"{psychologist_name} te invitó a registrarte en MenteClara para "
            "acompañar tu proceso terapéutico."
        ),
        body_lines=[
            "Completá tus datos en pocos minutos: no hace falta esperar ninguna aprobación.",
            "Al terminar quedás vinculado con tu psicólogo/a y podés escribirle desde la plataforma.",
            f"El enlace es personal y vence en {dias_vigencia} días.",
        ],
        footer_note="Si no esperabas esta invitación, podés ignorar este correo.",
        cta_label="Crear mi cuenta",
        cta_url=invite_url,
    )


def send_profile_rejected_email(*, to_email, full_name, profile_type, motivo):
    return send_branded_email(
        to_email=to_email,
        subject=f"Novedades sobre tu solicitud en MenteClara, {full_name}",
        heading="No pudimos aprobar tu solicitud",
        intro=f"Hola {full_name}, revisamos tu solicitud de {profile_type} y por ahora no pudimos aprobarla.",
        body_lines=[
            f"Motivo: {motivo}",
            "Si corregís lo indicado podés enviar una nueva solicitud con el mismo DNI y email.",
        ],
        footer_note="Si tenés dudas, respondé a este correo y te ayudamos.",
    )


def send_unread_message_email(*, to_email, recipient_name, sender_name, chat_url=None):
    # Por privacidad el correo nunca incluye el contenido del mensaje.
    return send_branded_email(
        to_email=to_email,
        subject=f"Tenés un mensaje nuevo de {sender_name}",
        heading="Tenés un mensaje nuevo",
        intro=f"Hola {recipient_name}, {sender_name} te escribió en MenteClara.",
        body_lines=[
            "Ingresá a la plataforma para leerlo y responder.",
            "Por tu privacidad no incluimos el contenido del mensaje en este correo.",
        ],
        footer_note="Te avisamos como máximo una vez cada 30 minutos por conversación.",
        cta_label="Abrir el chat" if chat_url else None,
        cta_url=chat_url,
        notificar=False,  # el chat notifica cada mensaje aparte (el mail esta limitado)
    )
