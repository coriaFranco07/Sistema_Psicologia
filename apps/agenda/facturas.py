"""Facturas C del psicologo: emitirlas, anularlas con nota de credito y retomarlas si ARCA
no contesto.

Una factura no se puede borrar ni repetir. Por eso se anota como PENDIENTE antes de pedirla:
si se corta la conexion, al reintentar primero se le pregunta a ARCA si ya la hizo.
"""

import base64
import json
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from . import arca
from .models import DatosFacturacion, Factura, Turno

CONSUMIDOR_FINAL = 5
ESPERA = timedelta(seconds=90)  # mas que lo que puede tardar un pedido en curso
URL_QR = "https://www.arca.gob.ar/fe/qr/?p="


def cuit_valido(numero):
    digitos = str(numero or "")
    if len(digitos) != 11 or not digitos.isdigit():
        return False
    suma = sum(int(d) * p for d, p in zip(digitos, (5, 4, 3, 2, 7, 6, 5, 4, 3, 2)))
    verificador = (11 - suma % 11) % 11
    return verificador != 10 and verificador == int(digitos[10])


def datos_de(psicologo):
    return DatosFacturacion.objects.filter(psicologo=psicologo).first()


def puede_facturar(psicologo):
    datos = datos_de(psicologo)
    return bool(arca.esta_configurado() and datos and datos.listo)


def del_ambiente():
    """Las de prueba y las de verdad no se mezclan."""
    return Factura.objects.filter(prueba=not settings.ARCA_PRODUCCION)


def agregar_facturas(cuentas):
    """Le pone a cada cuenta (Turno o participante) `factura`: la ultima C que no esta anulada ni
    rechazada."""
    cuentas = list(cuentas)
    turnos = [c.turno_id if c.es_parte else c.pk for c in cuentas]
    vigentes = {
        (f.turno_id, f.participacion_id): f
        for f in del_ambiente().filter(turno__in=turnos, tipo=arca.FACTURA_C).vigentes().order_by("pk")
    }
    for cuenta in cuentas:
        cuenta.factura = vigentes.get((cuenta.turno_id, cuenta.pk) if cuenta.es_parte else (cuenta.pk, None))
    return cuentas


def se_puede_facturar(turno):
    """Una sesion hecha, una ausencia que se cobra o un pago adelantado."""
    cobrable = turno.estado == Turno.ESTADO_REALIZADO or turno.cargo_ausencia or turno.tiene_pagos
    return bool(cobrable and turno.a_cobrar)


def probar_conexion(datos):
    """Confirma que el psicologo autorizo a MenteClara y que el punto de venta existe."""
    arca.ultimo_numero(datos.cuit, datos.punto_venta, arca.FACTURA_C)
    datos.verificado_en = timezone.now()
    datos.verificado_produccion = settings.ARCA_PRODUCCION
    datos.save(update_fields=["verificado_en", "verificado_produccion"])


def _reservar(psicologo, turno, **campos):
    """Crea la factura PENDIENTE. Una sola por vez para que los numeros no se pisen."""
    datos = DatosFacturacion.objects.select_for_update().filter(psicologo=psicologo).first()
    if not (arca.esta_configurado() and datos and datos.listo):
        raise ValidationError("Antes completá tus datos de facturación.")
    if del_ambiente().filter(psicologo=psicologo, estado=Factura.PENDIENTE).exists():
        raise ValidationError("Tenés una factura sin terminar. Entrá a Facturas y reintentala antes de hacer otra.")
    return Factura.objects.create(
        psicologo=psicologo,
        turno=turno.turno if turno.es_parte else turno,
        participacion=turno if turno.es_parte else None,
        prueba=not settings.ARCA_PRODUCCION,
        cuit=datos.cuit,
        punto_venta=datos.punto_venta,
        emisor_nombre=datos.razon_social,
        emisor_domicilio=datos.domicilio,
        emisor_condicion_iva=datos.get_condicion_iva_display(),
        emisor_ingresos_brutos=datos.ingresos_brutos,
        emisor_inicio_actividades=datos.inicio_actividades,
        fecha=timezone.localdate(),
        servicio_fecha=timezone.localtime(turno.inicio).date(),
        intentada_en=timezone.now(),
        **campos,
    )


def emitir(turno, *, nombre, doc_nro=0, condicion_iva=CONSUMIDOR_FINAL):
    """Factura C por el precio de la sesion o, en las conjuntas, por la parte de esa persona."""
    with transaction.atomic():
        turno = type(turno).objects.select_for_update().get(pk=turno.pk)
        if not turno.es_parte and turno.grupo_id:
            raise ValidationError("En una sesión conjunta se factura a cada persona su parte.")
        if not se_puede_facturar(turno):
            raise ValidationError("Se factura una sesión realizada o con un pago registrado, y con precio.")
        if turno.facturado:
            raise ValidationError("Esta sesión ya tiene factura.")
        if not doc_nro:
            doc_tipo = arca.DOC_SIN_IDENTIFICAR
        else:
            doc_tipo = arca.DOC_CUIT if len(str(doc_nro)) == 11 else arca.DOC_DNI
        factura = _reservar(
            turno.psicologo,
            turno,
            tipo=arca.FACTURA_C,
            importe=turno.a_cobrar,
            receptor_nombre=nombre,
            receptor_doc_tipo=doc_tipo,
            receptor_doc_nro=doc_nro or 0,
            receptor_condicion_iva=condicion_iva,
        )
    return _autorizar(factura)


def anular(factura):
    """Nota de credito C por el total."""
    with transaction.atomic():
        factura = Factura.objects.select_for_update().select_related("psicologo", "turno").get(pk=factura.pk)
        if factura.tipo != arca.FACTURA_C or factura.estado != Factura.APROBADA:
            raise ValidationError("Solo se anula una factura aprobada.")
        if factura.prueba == settings.ARCA_PRODUCCION:
            raise ValidationError("Esta factura es de otro ambiente.")
        if factura.notas.filter(estado=Factura.APROBADA).exists():
            raise ValidationError("Esta factura ya está anulada.")
        nota = _reservar(
            factura.psicologo,
            factura.cuenta,
            tipo=arca.NOTA_CREDITO_C,
            asociada=factura,
            importe=factura.importe,
            receptor_nombre=factura.receptor_nombre,
            receptor_doc_tipo=factura.receptor_doc_tipo,
            receptor_doc_nro=factura.receptor_doc_nro,
            receptor_condicion_iva=factura.receptor_condicion_iva,
        )
        # El credito sale del mismo CUIT y punto de venta que la factura.
        nota.cuit, nota.punto_venta = factura.cuit, factura.punto_venta
        nota.save(update_fields=["cuit", "punto_venta"])
    return _autorizar(nota)


def reintentar(factura):
    """Retoma una que quedo pendiente, sin riesgo de hacerla dos veces."""
    tomada = del_ambiente().filter(pk=factura.pk, estado=Factura.PENDIENTE, intentada_en__lt=timezone.now() - ESPERA)
    if not tomada.update(intentada_en=timezone.now()):
        raise ValidationError("Todavía se está procesando. Esperá dos minutos y probá de nuevo.")
    factura.refresh_from_db()
    if factura.numero:
        try:
            hecha = arca.consultar(factura)
        except arca.ArcaError as exc:
            raise ValidationError(str(exc)) from exc
        if hecha and _es_la_misma(factura, hecha):
            return _aprobar(factura, hecha["cae"], hecha["vence"])
        factura.numero = None
    return _autorizar(factura)


def _es_la_misma(factura, hecha):
    return (
        Decimal(hecha["importe"]) == factura.importe
        and hecha["doc_nro"] == factura.receptor_doc_nro
        and hecha["fecha"] == factura.fecha
    )


def _aprobar(factura, cae, vence):
    factura.cae, factura.cae_vence, factura.estado, factura.error = cae, vence, Factura.APROBADA, ""
    factura.save(update_fields=["cae", "cae_vence", "estado", "error"])
    return factura


def _autorizar(factura):
    """Fuera de una transaccion: el numero queda guardado antes de pedir el CAE."""
    try:
        numero = arca.ultimo_numero(factura.cuit, factura.punto_venta, factura.tipo) + 1
    except arca.ArcaError as exc:
        factura.delete()  # todavia no se pidio nada
        raise ValidationError(str(exc)) from exc
    factura.numero, factura.fecha = numero, timezone.localdate()
    factura.save(update_fields=["numero", "fecha"])
    try:
        cae, vence = arca.solicitar_cae(factura)
    except arca.ArcaSinRespuesta as exc:
        raise ValidationError(f"{exc} La dejamos pendiente en Facturas: reintentala desde ahí.") from exc
    except arca.ArcaError as exc:
        factura.estado, factura.error = Factura.RECHAZADA, str(exc)[:1000]
        factura.save(update_fields=["estado", "error"])
        raise ValidationError(f"ARCA no la aprobó: {exc}") from exc
    return _aprobar(factura, cae, vence)


def url_qr(factura):
    """El texto del QR obligatorio (especificacion version 1 de ARCA)."""
    importe = float(factura.importe)
    datos = {
        "ver": 1,
        "fecha": factura.fecha.isoformat(),
        "cuit": factura.cuit,
        "ptoVta": factura.punto_venta,
        "tipoCmp": factura.tipo,
        "nroCmp": factura.numero,
        "importe": int(importe) if importe.is_integer() else importe,
        "moneda": "PES",
        "ctz": 1,
        "tipoDocRec": factura.receptor_doc_tipo,
        "nroDocRec": factura.receptor_doc_nro,
        "tipoCodAut": "E",
        "codAut": int(factura.cae),
    }
    return URL_QR + base64.b64encode(json.dumps(datos, separators=(",", ":")).encode()).decode()
