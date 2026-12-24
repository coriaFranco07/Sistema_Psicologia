"""PDF de la agenda: constancia de sesiones, recibo de pago y obras sociales."""

from django.utils import timezone
from django.utils.formats import date_format

from apps.core.pdf import Documento


def _dni(numero):
    return f"{numero:,}".replace(",", ".") if numero else ""


def _pesos(monto):
    return f"$ {monto:,.0f}".replace(",", ".")


def _mes(fecha):
    return date_format(fecha, "F \\d\\e Y")


def _firma(doc, psicologo):
    return doc.firma(psicologo.nombres, psicologo.matricula_texto or "Matrícula: ....................")


def constancia_pdf(vinculo, mes, turnos):
    psicologo, paciente = vinculo.id_psicologo, vinculo.id_paciente
    turnos = [(timezone.localtime(t.inicio), t) for t in turnos]
    doc = Documento("Constancia de sesiones", subtitulo=f"Período: {_mes(mes)}")
    doc.datos(
        [
            ("Paciente", paciente.nombres),
            ("DNI", _dni(paciente.dni_contacto)),
            ("Obra social", vinculo.obra_social.dsc_obra_social if vinculo.obra_social else ""),
            ("N.º de afiliado", vinculo.nro_afiliado),
            ("Profesional", psicologo.nombres),
            ("CUIL", psicologo.cuil),
            ("Matrícula", psicologo.matricula_texto.replace("Matrícula ", "")),
        ]
    )
    doc.parrafo(
        f"Se deja constancia de que {paciente.nombres} asistió a las siguientes sesiones de psicoterapia "
        f"durante {_mes(mes)}."
    )
    doc.tabla(
        ["#", "Fecha", "Hora", "Modalidad"],
        [[i, f"{inicio:%d/%m/%Y}", f"{inicio:%H:%M}", t.get_modalidad_display()] for i, (inicio, t) in enumerate(turnos, 1)],
        anchos=[8, 34, 24, 34],
        vacio="No hay sesiones registradas como realizadas en este período.",
    )
    doc.parrafo(f"Total de sesiones: {len(turnos)}.")
    doc.aviso(
        "Esta constancia no reemplaza la factura. Para pedir el reintegro, presentala junto con la factura del "
        "profesional, según lo que pida tu obra social o prepaga."
    )
    return _firma(doc, psicologo)


def recibo_pdf(turno):
    """`turno` es individual o la parte de un participante: nunca nombra a los demas."""
    psicologo, paciente = turno.psicologo, turno.paciente
    inicio = timezone.localtime(turno.inicio)
    pagos, parcial = turno.pagos, turno.saldo > 0
    numero = f"{turno.turno_id:06d}-{turno.pk}" if turno.es_parte else f"{turno.pk:06d}"
    doc = Documento("Recibo de pago", subtitulo=f"N.º {numero}", etiqueta="Pago parcial" if parcial else "Pagado")
    doc.datos(
        [
            ("Recibido de", paciente.nombres),
            ("DNI", _dni(paciente.dni_contacto)),
            ("Sesión", f"{inicio:%d/%m/%Y} a las {inicio:%H:%M} h, {turno.get_modalidad_display().lower()}"),
            ("Profesional", psicologo.nombres),
            ("CUIL", psicologo.cuil),
            ("Matrícula", psicologo.matricula_texto.replace("Matrícula ", "")),
        ]
    )
    filas = [
        [
            f"{pago.fecha:%d/%m/%Y}",
            pago.get_medio_display(),
            _pesos(pago.monto) if pago.monto else "Sin monto cargado",
        ]
        for pago in pagos
    ]
    if len(pagos) > 1:
        filas.append(["Total", "", _pesos(turno.monto_pagado)])
    doc.tabla(["Fecha de pago", "Medio de pago", "Importe"], filas, anchos=[34, 40, 26])
    if parcial:
        concepto = "Cobro por la ausencia" if turno.cargo_ausencia else "Tu parte de la sesión" if turno.es_parte else "Valor de la sesión"
        doc.parrafo(f"{concepto}: {_pesos(turno.a_cobrar)}. Resta abonar {_pesos(turno.saldo)}.")
    doc.aviso("Comprobante interno: no es válido como factura.")
    return _firma(doc, psicologo)


def resumen_obras_sociales_pdf(psicologo, mes, grupos):
    doc = Documento("Sesiones por obra social", subtitulo=_mes(mes).capitalize(), apaisado=True)
    total = sum(len(fila["fechas"]) for pacientes in grupos.values() for fila in pacientes.values())
    doc.datos(
        [
            ("Profesional", psicologo.nombres),
            ("Matrícula", psicologo.matricula_texto.replace("Matrícula ", "")),
            ("Total de sesiones", total),
        ]
    )
    for obra, pacientes in grupos.items():
        doc.seccion(obra)
        doc.tabla(
            ["Paciente", "DNI", "Afiliado", "Plan", "Sesiones", "Fechas"],
            [
                [
                    fila["vinculo"].id_paciente.nombres,
                    _dni(fila["vinculo"].id_paciente.dni_contacto),
                    fila["vinculo"].nro_afiliado,
                    fila["vinculo"].plan_cobertura,
                    len(fila["fechas"]),
                    ", ".join(f"{fecha:%d/%m}" for fecha in fila["fechas"]),
                ]
                for fila in pacientes.values()
            ],
            anchos=[30, 14, 18, 14, 10, 30],
        )
    if not grupos:
        doc.parrafo("No hay sesiones de obra social realizadas en este mes.", estilo="nota")
    return _firma(doc, psicologo)


def factura_pdf(factura):
    """Factura C o nota de credito C, con los datos de la RG 1415 y el QR obligatorio."""
    from . import facturas

    doc = Documento(
        factura.get_tipo_display(),
        subtitulo=f"N.º {factura.numero_completo}",
        etiqueta="PRUEBA, SIN VALIDEZ" if factura.prueba else "ORIGINAL",
        pie=f"Código {factura.tipo:03d}. Emitido desde MenteClara.",
    )
    doc.seccion("Emisor")
    doc.datos(
        [
            ("Nombre o razón social", factura.emisor_nombre),
            ("CUIT", factura.cuit),
            ("Condición frente al IVA", factura.emisor_condicion_iva),
            ("Domicilio comercial", factura.emisor_domicilio),
            ("Ingresos Brutos", factura.emisor_ingresos_brutos),
            ("Inicio de actividades", f"{factura.emisor_inicio_actividades:%d/%m/%Y}"),
        ]
    )
    doc.seccion("Comprobante")
    documento = "Sin identificar"
    if factura.receptor_doc_nro:
        etiqueta = "CUIT" if factura.receptor_doc_tipo == 80 else "DNI"
        documento = f"{etiqueta} {factura.receptor_doc_nro}"
    doc.datos(
        [
            ("Punto de venta", f"{factura.punto_venta:05d}"),
            ("Número", f"{factura.numero:08d}"),
            ("Fecha de emisión", f"{factura.fecha:%d/%m/%Y}"),
            ("Período facturado", f"{factura.servicio_fecha:%d/%m/%Y} al {factura.servicio_fecha:%d/%m/%Y}"),
            ("Vencimiento del pago", f"{factura.fecha:%d/%m/%Y}"),
            ("Anula a", f"Factura C {factura.asociada.numero_completo}" if factura.asociada else ""),
            ("Cliente", factura.receptor_nombre),
            ("Documento", documento),
            ("Condición frente al IVA", factura.get_receptor_condicion_iva_display()),
        ]
    )
    importe = f"$ {factura.importe:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    concepto = "ausencia a la sesión del" if factura.cuenta.cargo_ausencia else "sesión del"
    doc.tabla(
        ["Cantidad", "Descripción", "Precio unitario", "Subtotal"],
        [
            ["1", f"Honorarios profesionales, {concepto} {factura.servicio_fecha:%d/%m/%Y}", importe, importe],
            ["", "Total", "", importe],
        ],
        anchos=[12, 52, 18, 18],
    )
    doc.qr(
        facturas.url_qr(factura),
        f"CAE N.º {factura.cae}",
        f"Vencimiento del CAE: {factura.cae_vence:%d/%m/%Y}",
        "Comprobante autorizado por ARCA" if not factura.prueba else "Ambiente de pruebas: no es válido como factura.",
    )
    return doc
