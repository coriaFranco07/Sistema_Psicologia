"""Web Push (RFC 8030, 8291 y 8292) con `cryptography`, sin dependencias nuevas.

La clave VAPID se deriva de SECRET_KEY: no hay nada que configurar. Si cambia
SECRET_KEY, cada navegador se vuelve a suscribir solo la proxima vez que entra.
"""

import base64
import json
import os
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings

ORDEN_P256 = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551

# Solo se envia a los servicios de push de los navegadores: el endpoint lo manda
# el cliente y no puede servir para que el servidor llame a cualquier direccion.
SERVICIOS = ("fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com", "push.apple.com")


def b64(datos):
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode()


def desde_b64(texto):
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def endpoint_permitido(endpoint):
    partes = urlparse(endpoint)
    host = partes.hostname or ""
    return partes.scheme == "https" and any(host == s or host.endswith("." + s) for s in SERVICIOS)


def _derivar(largo, sal, info, material):
    return HKDF(algorithm=hashes.SHA256(), length=largo, salt=sal, info=info).derive(material)


def _clave_vapid():
    semilla = _derivar(48, b"menteclara", b"vapid", settings.SECRET_KEY.encode())
    return ec.derive_private_key(int.from_bytes(semilla, "big") % (ORDEN_P256 - 1) + 1, ec.SECP256R1())


def _punto(clave_publica):
    return clave_publica.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def clave_publica():
    return b64(_punto(_clave_vapid().public_key()))


def _autorizacion(endpoint):
    partes = urlparse(endpoint)
    contacto = settings.DEFAULT_FROM_EMAIL if "@" in (settings.DEFAULT_FROM_EMAIL or "") else "no-reply@menteclara.local"
    contacto = contacto.split("<")[-1].strip("> ")
    cabecera = b64(json.dumps({"typ": "JWT", "alg": "ES256"}).encode())
    datos = b64(json.dumps({
        "aud": f"{partes.scheme}://{partes.netloc}",
        "exp": int(time.time()) + 12 * 3600,
        "sub": f"mailto:{contacto}",
    }).encode())
    r, s = decode_dss_signature(_clave_vapid().sign(f"{cabecera}.{datos}".encode(), ec.ECDSA(hashes.SHA256())))
    firma = b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={cabecera}.{datos}.{firma}, k={clave_publica()}"


def cifrar(mensaje, p256dh, auth):
    """Cifrado aes128gcm: solo el navegador suscripto puede leer el aviso."""
    publica_navegador = desde_b64(p256dh)
    propia = ec.generate_private_key(ec.SECP256R1())
    compartido = propia.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), publica_navegador))
    punto = _punto(propia.public_key())
    ikm = _derivar(32, desde_b64(auth), b"WebPush: info\x00" + publica_navegador + punto, compartido)
    sal = os.urandom(16)
    clave = _derivar(16, sal, b"Content-Encoding: aes128gcm\x00", ikm)
    nonce = _derivar(12, sal, b"Content-Encoding: nonce\x00", ikm)
    cifrado = AESGCM(clave).encrypt(nonce, mensaje + b"\x02", None)
    return sal + struct.pack("!IB", 4096, len(punto)) + punto + cifrado


def enviar(endpoint, p256dh, auth, datos):
    """Manda un aviso. Devuelve False si la suscripcion ya no existe."""
    if not endpoint_permitido(endpoint):
        return False
    pedido = urllib.request.Request(
        endpoint,
        data=cifrar(json.dumps(datos).encode(), p256dh, auth),
        method="POST",
        headers={
            "Authorization": _autorizacion(endpoint),
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "TTL": "86400",
            "Urgency": "high",
        },
    )
    try:
        with urllib.request.urlopen(pedido, timeout=10):
            return True
    except urllib.error.HTTPError as error:
        if error.code in (404, 410):
            return False
        raise
