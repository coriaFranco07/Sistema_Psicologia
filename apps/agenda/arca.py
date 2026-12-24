"""Cliente minimo de los web services de ARCA (WSAA + WSFEv1), sin dependencias extra.

Modelo: MenteClara tiene UN certificado y cada psicologo autoriza a ese CUIT desde el
Administrador de Relaciones de ARCA. Las facturas salen a nombre del psicologo.
Basado en el Manual para el desarrollador WSFEv1 V. 4.8 (RG 4291 y RG 5616).

Configuracion (variables de entorno): ARCA_CERT y ARCA_KEY (rutas a los .pem), ARCA_CUIT
y ARCA_PRODUCCION. Con ARCA_PRODUCCION en false las facturas son de prueba.
"""

import base64
import logging
import os
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import Encoding, load_pem_private_key
from cryptography.hazmat.primitives.serialization.pkcs7 import PKCS7Options, PKCS7SignatureBuilder
from django.conf import settings
from django.utils import timezone

from .crypto import decrypt, encrypt
from .models import TicketArca

logger = logging.getLogger(__name__)

NS = "http://ar.gov.afip.dif.FEV1/"
FACTURA_C, NOTA_CREDITO_C = 11, 13
DOC_CUIT, DOC_DNI, DOC_SIN_IDENTIFICAR = 80, 96, 99
SERVICIOS = 2
SIN_DATOS = 602


class ArcaError(Exception):
    """ARCA respondio que no. El mensaje se le puede mostrar al psicologo."""

    def __init__(self, mensaje, codigos=()):
        super().__init__(mensaje)
        self.codigos = set(codigos)


class ArcaSinRespuesta(ArcaError):
    """No se sabe si el pedido se proceso: hay que consultar antes de repetirlo."""


def esta_configurado():
    return bool(settings.ARCA_CUIT and all(ruta and os.path.isfile(ruta) for ruta in (settings.ARCA_CERT, settings.ARCA_KEY)))


def _urls():
    if settings.ARCA_PRODUCCION:
        return "https://wsaa.afip.gov.ar/ws/services/LoginCms", "https://servicios1.afip.gov.ar/wsfev1/service.asmx"
    return "https://wsaahomo.afip.gov.ar/ws/services/LoginCms", "https://wswhomo.afip.gov.ar/wsfev1/service.asmx"


def _post(url, cuerpo, accion, timeout=30):
    """Punto unico de salida a ARCA, para mockear en los tests. Devuelve el XML."""
    contexto = ssl.create_default_context()
    # El servidor de produccion usa claves DH cortas que OpenSSL 3 rechaza ("dh key too
    # small"). Se acepta solo aca; el certificado del servidor se sigue validando.
    contexto.set_ciphers("DEFAULT:@SECLEVEL=1")
    request = urllib.request.Request(
        url, data=cuerpo.encode("utf-8"), headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{accion}"'}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=contexto) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        return exc.read()  # los errores SOAP vienen con HTTP 500 y el detalle adentro
    except OSError as exc:
        logger.warning("No se pudo contactar a ARCA: %s", exc)
        raise ArcaSinRespuesta("ARCA no responde. Probá de nuevo en unos minutos.") from exc


def _sobre(cuerpo):
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>{cuerpo}</soap:Body></soap:Envelope>'
    )


def _leer(xml):
    try:
        return ElementTree.fromstring(xml)
    except ElementTree.ParseError as exc:
        raise ArcaSinRespuesta("ARCA respondió algo que no se entiende. Probá de nuevo en unos minutos.") from exc


# --- WSAA: ticket de acceso (dura 12 horas y sirve para todos los psicologos) -----

def _firmar(pedido):
    certificado = x509.load_pem_x509_certificate(Path(settings.ARCA_CERT).read_bytes())
    clave = load_pem_private_key(Path(settings.ARCA_KEY).read_bytes(), password=None)
    firmado = (
        PKCS7SignatureBuilder()
        .set_data(pedido.encode("utf-8"))
        .add_signer(certificado, clave, hashes.SHA256())
        .sign(Encoding.DER, [PKCS7Options.Binary])
    )
    return base64.b64encode(firmado).decode("ascii")


def _ticket_guardado():
    ticket = TicketArca.objects.filter(
        produccion=settings.ARCA_PRODUCCION, vence_en__gt=timezone.now() + timedelta(minutes=5)
    ).first()
    if ticket is None:
        return None
    token, firma = decrypt(ticket.token_cifrado), decrypt(ticket.firma_cifrada)
    return (token, firma) if token and firma else None


def _credenciales():
    guardado = _ticket_guardado()
    if guardado:
        return guardado
    ahora = timezone.localtime().replace(microsecond=0)
    pedido = (
        '<?xml version="1.0" encoding="UTF-8"?><loginTicketRequest version="1.0"><header>'
        f"<uniqueId>{int(time.time())}</uniqueId>"
        f"<generationTime>{(ahora - timedelta(minutes=10)).isoformat()}</generationTime>"
        f"<expirationTime>{(ahora + timedelta(minutes=10)).isoformat()}</expirationTime>"
        "</header><service>wsfe</service></loginTicketRequest>"
    )
    cuerpo = _sobre(
        f'<loginCms xmlns="http://wsaa.view.sua.dvadac.desein.afip.gov"><in0>{_firmar(pedido)}</in0></loginCms>'
    )
    respuesta = _leer(_post(_urls()[0], cuerpo, ""))
    retorno = next((n.text for n in respuesta.iter() if n.tag.endswith("loginCmsReturn")), None)
    if not retorno:
        # Otro proceso pudo pedirlo recien: ARCA no da dos a la vez.
        guardado = _ticket_guardado()
        if guardado:
            return guardado
        falla = next((n.text for n in respuesta.iter() if n.tag.endswith("faultstring")), "")
        logger.error("WSAA rechazo el pedido: %s", falla)
        raise ArcaError("MenteClara no pudo identificarse en ARCA. Avisanos si sigue pasando.")
    datos = _leer(retorno.encode("utf-8"))
    token, firma, vence = (datos.findtext(f".//{campo}") for campo in ("token", "sign", "expirationTime"))
    TicketArca.objects.update_or_create(
        produccion=settings.ARCA_PRODUCCION,
        defaults={"token_cifrado": encrypt(token), "firma_cifrada": encrypt(firma), "vence_en": datetime.fromisoformat(vence)},
    )
    return token, firma


# --- WSFEv1 ---------------------------------------------------------------------

def _xml(datos):
    """dict -> XML, respetando el orden (ARCA lo exige)."""
    partes = []
    for campo, valor in datos.items():
        if valor is None:
            continue
        partes.append(f"<{campo}>{_xml(valor) if isinstance(valor, dict) else escape(str(valor))}</{campo}>")
    return "".join(partes)


def _hijo(nodo, *camino):
    for paso in camino:
        nodo = nodo.find(f"{{{NS}}}{paso}") if nodo is not None else None
    return nodo


def _valor(nodo, *camino):
    encontrado = _hijo(nodo, *camino)
    return (encontrado.text or "").strip() if encontrado is not None else ""


def _mensajes(nodo, etiqueta):
    return [(int(_valor(n, "Code") or 0), _valor(n, "Msg")) for n in nodo.iter(f"{{{NS}}}{etiqueta}")]


def _llamar(metodo, cuit, datos):
    token, firma = _credenciales()
    cuerpo = _xml({metodo: {"Auth": {"Token": token, "Sign": firma, "Cuit": cuit}, **datos}})
    cuerpo = cuerpo.replace(f"<{metodo}>", f'<{metodo} xmlns="{NS}">', 1)
    raiz = _leer(_post(_urls()[1], _sobre(cuerpo), f"{NS}{metodo}"))
    resultado = next(raiz.iter(f"{{{NS}}}{metodo}Result"), None)
    if resultado is None:
        raise ArcaSinRespuesta("ARCA tuvo un problema interno. Probá de nuevo en unos minutos.")
    return resultado


def _controlar_errores(resultado):
    errores = _mensajes(resultado, "Err")
    if not errores:
        return
    codigos = {codigo for codigo, _ in errores}
    if codigos & {500, 501, 502}:
        raise ArcaSinRespuesta("ARCA tuvo un problema interno. Probá de nuevo en unos minutos.")
    if codigos & {600, 601}:
        raise ArcaError("ARCA dice que todavía no autorizaste a MenteClara a facturar con tu CUIT.", codigos)
    raise ArcaError(" ".join(f"{mensaje} (código {codigo})" for codigo, mensaje in errores), codigos)


def ultimo_numero(cuit, punto_venta, tipo):
    resultado = _llamar("FECompUltimoAutorizado", cuit, {"PtoVta": punto_venta, "CbteTipo": tipo})
    _controlar_errores(resultado)
    numero = _valor(resultado, "CbteNro")
    if not numero.isdigit():
        raise ArcaSinRespuesta("ARCA no informó el último número. Probá de nuevo en unos minutos.")
    return int(numero)


def _fecha(valor):
    return datetime.strptime(valor, "%Y%m%d").date()


def solicitar_cae(factura):
    """Devuelve (cae, vencimiento). Lanza ArcaError si la rechazo."""
    importe = f"{factura.importe:.2f}"
    asociada = factura.asociada
    detalle = {
        "Concepto": SERVICIOS,
        "DocTipo": factura.receptor_doc_tipo,
        "DocNro": factura.receptor_doc_nro,
        "CbteDesde": factura.numero,
        "CbteHasta": factura.numero,
        "CbteFch": f"{factura.fecha:%Y%m%d}",
        # Clase C: todo va en el neto, sin IVA.
        "ImpTotal": importe,
        "ImpTotConc": "0",
        "ImpNeto": importe,
        "ImpOpEx": "0",
        "ImpTrib": "0",
        "ImpIVA": "0",
        "FchServDesde": f"{factura.servicio_fecha:%Y%m%d}",
        "FchServHasta": f"{factura.servicio_fecha:%Y%m%d}",
        "FchVtoPago": f"{factura.fecha:%Y%m%d}",
        "MonId": "PES",
        "MonCotiz": "1",
        "CondicionIVAReceptorId": factura.receptor_condicion_iva,
        "CbtesAsoc": {
            "CbteAsoc": {
                "Tipo": asociada.tipo,
                "PtoVta": asociada.punto_venta,
                "Nro": asociada.numero,
                "Cuit": asociada.cuit,
                "CbteFch": f"{asociada.fecha:%Y%m%d}",
            }
        }
        if asociada
        else None,
    }
    resultado = _llamar(
        "FECAESolicitar",
        factura.cuit,
        {
            "FeCAEReq": {
                "FeCabReq": {"CantReg": 1, "PtoVta": factura.punto_venta, "CbteTipo": factura.tipo},
                "FeDetReq": {"FECAEDetRequest": detalle},
            }
        },
    )
    respuesta = _hijo(resultado, "FeDetResp", "FECAEDetResponse")
    cae = _valor(respuesta, "CAE")
    if _valor(respuesta, "Resultado") == "A" and cae:
        return cae, _fecha(_valor(respuesta, "CAEFchVto"))
    _controlar_errores(resultado)
    motivos = _mensajes(resultado, "Obs")
    if not motivos and _valor(respuesta, "Resultado") != "R":
        raise ArcaSinRespuesta("ARCA no confirmó la factura. Probá de nuevo en unos minutos.")
    raise ArcaError(
        " ".join(f"{mensaje} (código {codigo})" for codigo, mensaje in motivos) or "ARCA rechazó la factura sin decir por qué.",
        {codigo for codigo, _ in motivos},
    )


def consultar(factura):
    """Lo que ARCA tiene con ese numero, o None si no existe."""
    resultado = _llamar(
        "FECompConsultar",
        factura.cuit,
        {"FeCompConsReq": {"CbteTipo": factura.tipo, "CbteNro": factura.numero, "PtoVta": factura.punto_venta}},
    )
    datos = _hijo(resultado, "ResultGet")
    if datos is None or not _valor(datos, "CodAutorizacion"):
        try:
            _controlar_errores(resultado)
        except ArcaSinRespuesta:
            raise
        except ArcaError as exc:
            if SIN_DATOS not in exc.codigos:
                raise
        return None
    return {
        "cae": _valor(datos, "CodAutorizacion"),
        "vence": _fecha(_valor(datos, "FchVto")),
        "importe": _valor(datos, "ImpTotal"),
        "doc_nro": int(_valor(datos, "DocNro") or 0),
        "fecha": _fecha(_valor(datos, "CbteFch")),
    }
