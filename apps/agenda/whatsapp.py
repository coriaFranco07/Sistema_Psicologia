"""Recordatorio por WhatsApp: arma el link wa.me y el psicologo lo manda desde su
telefono. El envio automatico necesita una cuenta de WhatsApp Business (Meta)."""

import re
from urllib.parse import quote

from django.utils import timezone


def normalizar_telefono(telefono):
    """Celular argentino -> 549 + area + numero. Devuelve "" si no se entiende."""
    numero = re.sub(r"\D", "", str(telefono or "")).lstrip("0")
    if numero.startswith("54"):
        numero = numero[2:].removeprefix("9").lstrip("0")
    if len(numero) == 12:
        # 0261 15 555 1234: el 15 va despues del codigo de area (2 a 4 numeros).
        for corte in (2, 3, 4):
            if numero[corte:corte + 2] == "15":
                numero = numero[:corte] + numero[corte + 2:]
                break
    return f"549{numero}" if len(numero) == 10 else ""


def link_recordatorio(turno):
    datos = getattr(turno.paciente, "datos_personales_rel", None)
    numero = normalizar_telefono(datos.telefono) if datos else ""
    if not numero or not turno.es_activo:
        return ""
    inicio = timezone.localtime(turno.inicio)
    nombre = (turno.paciente.nombres.split() or [""])[0].title()
    texto = f"Hola {nombre}! Te recuerdo nuestro encuentro del {inicio:%d/%m} a las {inicio:%H:%M} h."
    if turno.lugar:
        texto += f" Te espero en {turno.lugar}."
    if turno.link_sala:
        texto += f" Nos conectamos acá: {turno.link_sala}"
    texto += " Si no podés, avisame. ¡Gracias!"
    return f"https://wa.me/{numero}?text={quote(texto)}"
