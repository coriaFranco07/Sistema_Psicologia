"""Cliente minimo de Mercado Pago (sin dependencias extra).

Modelo: cada psicologo conecta SU cuenta por OAuth y el cobro se crea con su
access token, asi la plata se acredita directo en su cuenta. Nuestra
aplicacion (MP_CLIENT_ID / MP_CLIENT_SECRET) solo pide permiso para cobrar en
su nombre; no retiene dinero ni cobra comision.

Configuracion (variables de entorno):
- MP_CLIENT_ID, MP_CLIENT_SECRET: credenciales de la aplicacion creada en
  https://www.mercadopago.com.ar/developers/panel/app
- MP_WEBHOOK_SECRET: clave secreta de notificaciones (webhooks) de la app.
- SITE_URL: URL publica (https) del sistema; Mercado Pago necesita llegar a
  ella para los webhooks y para volver al sitio despues de pagar.
"""

import hashlib
import hmac
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings

logger = logging.getLogger(__name__)

API_BASE = "https://api.mercadopago.com"


class MercadoPagoError(Exception):
    pass


def esta_configurado():
    return bool(getattr(settings, "MP_CLIENT_ID", "") and getattr(settings, "MP_CLIENT_SECRET", ""))


def _request(method, path, *, token=None, payload=None, timeout=20):
    """Hace la llamada HTTP y devuelve el JSON. Punto unico para mockear en tests."""
    url = path if path.startswith("http") else API_BASE + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")[:500]
        logger.warning("Mercado Pago respondio %s en %s: %s", exc.code, path, body)
        raise MercadoPagoError(f"Mercado Pago respondio {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        logger.warning("No se pudo contactar a Mercado Pago (%s): %s", path, exc)
        raise MercadoPagoError("No se pudo contactar a Mercado Pago") from exc


# --- OAuth ---------------------------------------------------------------

def url_autorizacion(*, state, redirect_uri):
    params = urllib.parse.urlencode(
        {
            "client_id": settings.MP_CLIENT_ID,
            "response_type": "code",
            "platform_id": "mp",
            "state": state,
            "redirect_uri": redirect_uri,
        }
    )
    return f"{settings.MP_AUTH_URL}?{params}"


def canjear_codigo(*, code, redirect_uri):
    return _request(
        "POST",
        "/oauth/token",
        payload={
            "client_id": settings.MP_CLIENT_ID,
            "client_secret": settings.MP_CLIENT_SECRET,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        },
    )


def renovar_token(refresh_token):
    return _request(
        "POST",
        "/oauth/token",
        payload={
            "client_id": settings.MP_CLIENT_ID,
            "client_secret": settings.MP_CLIENT_SECRET,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
    )


# --- Cobros --------------------------------------------------------------

def crear_preferencia(*, access_token, titulo, monto, referencia, email_pagador, back_url, notification_url, vence_en):
    payload = {
        "items": [
            {
                "id": referencia,
                "title": titulo[:250],
                "quantity": 1,
                "currency_id": "ARS",
                "unit_price": float(monto),
            }
        ],
        "external_reference": referencia,
        "back_urls": {"success": back_url, "pending": back_url, "failure": back_url},
        "auto_return": "approved",
        "notification_url": notification_url,
        "expires": True,
        "expiration_date_to": vence_en.isoformat(timespec="milliseconds"),
        "statement_descriptor": "MENTECLARA",
    }
    if email_pagador:
        payload["payer"] = {"email": email_pagador}
    return _request("POST", "/checkout/preferences", token=access_token, payload=payload)


def obtener_pago(*, access_token, payment_id):
    return _request("GET", f"/v1/payments/{urllib.parse.quote(str(payment_id))}", token=access_token)


# --- Webhooks ------------------------------------------------------------

def firma_valida(*, x_signature, x_request_id, data_id):
    """Valida el header x-signature de Mercado Pago.

    Si no hay MP_WEBHOOK_SECRET configurado devuelve True: igual, el pago se
    verifica siempre consultando la API con el token del psicologo, nunca se
    confia en el contenido del webhook.
    """
    secret = getattr(settings, "MP_WEBHOOK_SECRET", "")
    if not secret:
        return True
    if not x_signature:
        return False
    partes = dict(
        item.split("=", 1) for item in x_signature.split(",") if "=" in item
    )
    ts, v1 = partes.get("ts", "").strip(), partes.get("v1", "").strip()
    if not ts or not v1:
        return False
    data_id = str(data_id or "")
    if data_id.isalnum():
        data_id = data_id.lower()
    manifest = f"id:{data_id};request-id:{x_request_id or ''};ts:{ts};"
    esperado = hmac.new(secret.encode("utf-8"), manifest.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, v1)
