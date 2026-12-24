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
    psicologo, paciente = turno.psicologo, turno.paciente
    inicio = timezone.localtime(turno.inicio)
    if turno.pago_estado == turno.PAGO_ONLINE:
        medio = "Mercado Pago"
    else:
        medio = turno.get_medio_pago_externo_display()
    parcial = turno.pago_estado == turno.PAGO_ONLINE and turno.monto_sesion and turno.monto_online < turno.monto_sesion
    doc = Documento("Recibo de pago", subtitulo=f"N.º {turno.pk:06d}", etiqueta="Seña" if parcial else "Pagado")
    doc.datos(
        [
            ("Recibido de", paciente.nombres),
            ("DNI", _dni(paciente.dni_contacto)),
            ("Medio de pago", medio),
            ("Profesional", psicologo.nombres),
            ("CUIL", psicologo.cuil),
            ("Matrícula", psicologo.matricula_texto.replace("Matrícula ", "")),
        ]
    )
    filas = [
        [
            f"{'Seña de la sesión' if parcial else 'Sesión'} del {inicio:%d/%m/%Y} a las {inicio:%H:%M} h",
            turno.get_modalidad_display(),
            _pesos(turno.monto_pagado) if turno.monto_pagado is not None else "Sin monto cargado",
        ]
    ]
    doc.tabla(["Concepto", "Modalidad", "Importe"], filas, anchos=[52, 22, 26])
    if parcial:
        doc.parrafo(f"Valor de la sesión: {_pesos(turno.monto_sesion)}. Resta abonar {_pesos(turno.monto_sesion - turno.monto_online)}.")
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
