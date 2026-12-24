"""PDF de la historia clinica, el consentimiento y las evaluaciones."""

from django.utils import timezone

from apps.core.pdf import Documento


def _fecha(valor, con_hora=True):
    return f"{timezone.localtime(valor):{'%d/%m/%Y %H:%M' if con_hora else '%d/%m/%Y'}}"


def _dni(numero):
    return f"{numero:,}".replace(",", ".") if numero else ""


def _quien(paciente):
    dni = _dni(paciente.dni_contacto)
    return f"{paciente.nombres}, DNI {dni}" if dni else paciente.nombres


def _datos_paciente(paciente):
    datos = getattr(paciente, "datos_personales_rel", None)
    emergencia = ""
    if paciente.emergencia_nombre:
        emergencia = f"{paciente.emergencia_nombre}, {paciente.emergencia_telefono}"
    responsable = ""
    if paciente.responsable_nombre:
        responsable = f"{paciente.responsable_nombre} ({paciente.responsable_relacion}), {paciente.responsable_telefono}"
    return [
        ("Paciente", paciente.nombres),
        ("DNI", _dni(paciente.dni_contacto)),
        ("Nacimiento", f"{paciente.fch_nacimiento:%d/%m/%Y} ({paciente.edad} años)" if paciente.fch_nacimiento else ""),
        ("Teléfono", paciente.telefono_contacto),
        ("Domicilio", datos.domicilio if datos else ""),
        ("Contacto de emergencia", emergencia),
        ("Adulto responsable", responsable),
    ]


def _firma(doc, psicologo):
    return doc.firma(psicologo.nombres, psicologo.matricula_texto or "Matrícula: ....................")


def _evolucion(doc, historia):
    doc.seccion("Evolución")
    notas = sorted(historia.notas.all(), key=lambda n: n.fecha)
    for nota in notas:
        version = nota.actual
        aclaracion = ""
        if version.numero > 1:
            aclaracion = f"Corregida el {_fecha(version.creado_en)}. Motivo: {version.motivo_cambio}"
        doc.entrada(
            f"Sesión del {_fecha(nota.fecha)}",
            nota.get_modalidad_display(),
            version.texto,
            nota=aclaracion,
        )
    if not notas:
        doc.parrafo("Todavía no hay notas de sesión.", estilo="nota")


def _ficha(doc, historia):
    doc.seccion("Ficha clínica")
    secciones = historia.secciones
    for titulo, texto in secciones:
        doc.subtitulo_texto(titulo, texto)
    if not secciones:
        doc.parrafo("Sin completar.", estilo="nota")


def historia_conjunta_pdf(historia):
    """La de una pareja o familia. La puede recibir cualquiera de ellos: de los demas dice solo el
    nombre, y nada de lo que hay en las historias individuales."""
    psicologo = historia.psicologo
    doc = Documento(
        "Historia clínica conjunta",
        subtitulo=f"Sesiones de {historia.grupo.get_tipo_display().lower()}",
        etiqueta="Confidencial",
        pie="Historia clínica confidencial (Ley 26.529).",
    )
    doc.datos(
        [
            ("Participaron", ", ".join(p.nombres for p in historia.personas)),
            ("Profesional", psicologo.nombres),
            ("Matrícula", psicologo.matricula_texto.replace("Matrícula ", "") or "Sin cargar"),
            ("Historia abierta", _fecha(historia.abierta_en, con_hora=False)),
            ("Alta", _fecha(historia.alta_en, con_hora=False) if historia.alta_en else ""),
        ]
    )
    _ficha(doc, historia)
    _evolucion(doc, historia)
    return _firma(doc, psicologo)


def historia_pdf(historia, *, consentimiento=None, evaluaciones=()):
    paciente, psicologo = historia.paciente, historia.psicologo
    doc = Documento(
        "Historia clínica",
        subtitulo=_quien(paciente),
        etiqueta="Confidencial",
        pie="Historia clínica confidencial (Ley 26.529).",
    )
    doc.datos(_datos_paciente(paciente))
    doc.datos(
        [
            ("Profesional", psicologo.nombres),
            ("Matrícula", psicologo.matricula_texto.replace("Matrícula ", "") or "Sin cargar"),
            ("Historia abierta", _fecha(historia.abierta_en, con_hora=False)),
            ("Alta", _fecha(historia.alta_en, con_hora=False) if historia.alta_en else ""),
            (
                "Consentimiento informado",
                f"Aceptado el {_fecha(consentimiento.aceptado_en, con_hora=False)}" if consentimiento else "",
            ),
        ]
    )
    if paciente.grupos.filter(grupo__psicologo=psicologo).exists():
        doc.parrafo("También participó de sesiones conjuntas, que tienen una historia aparte.", estilo="nota")
    _ficha(doc, historia)

    completadas = [e for e in evaluaciones if e.completada_en]
    if completadas:
        doc.seccion("Evaluaciones")
        doc.tabla(
            ["Fecha", "Cuestionario", "Puntaje", "Rango"],
            [
                [_fecha(e.completada_en, con_hora=False), e.get_tipo_display(), f"{e.puntaje} de {e.cuestionario.maximo}", e.interpretacion]
                for e in completadas
            ],
        )

    _evolucion(doc, historia)
    return _firma(doc, psicologo)


def consentimiento_pdf(registro):
    paciente = registro.paciente
    doc = Documento(
        "Consentimiento informado",
        subtitulo=f"{_quien(paciente)}{'. Sesiones conjuntas' if registro.grupo_id else ''}",
        etiqueta="Revocado" if registro.revocado_en else "Aceptado",
    )
    for bloque in registro.texto.split("\n\n"):
        titulo, _, texto = bloque.partition("\n")
        doc.subtitulo_texto(titulo, texto) if texto else doc.parrafo(titulo)
    doc.seccion("Aceptación")
    doc.datos(
        [
            ("Aceptó", registro.firmante_nombre),
            ("DNI", _dni(registro.firmante_dni)),
            ("Relación con el paciente", registro.responsable_relacion or "Es el paciente"),
            ("Fecha y hora", _fecha(registro.aceptado_en)),
            ("Versión del texto", registro.version),
            ("Revocado el", _fecha(registro.revocado_en) if registro.revocado_en else ""),
        ]
    )
    return doc.nota("Aceptado en forma electrónica por la persona indicada, con su cuenta de MenteClara.")


def consentimiento_papel_pdf(texto, paciente):
    """Sin aceptar: para firmar en papel, si la persona no tiene cuenta."""
    doc = Documento("Consentimiento informado", subtitulo="Sesiones conjuntas")
    for bloque in texto.split("\n\n"):
        titulo, _, cuerpo = bloque.partition("\n")
        doc.subtitulo_texto(titulo, cuerpo)
    doc.parrafo("Leí este consentimiento, pude hacer preguntas y lo acepto.")
    doc.parrafo("Si firma un adulto responsable, relación: ........................................    Fecha: ....../....../..........")
    return doc.firma(paciente.nombres, "Aclaración y DNI: ........................................")


def evaluacion_pdf(evaluacion):
    cuestionario = evaluacion.cuestionario
    doc = Documento(
        f"{cuestionario.nombre}: {cuestionario.tema.lower()}",
        subtitulo=_quien(evaluacion.paciente),
        etiqueta="Confidencial",
    )
    doc.datos(
        [
            ("Respondido", _fecha(evaluacion.completada_en)),
            ("Puntaje", f"{evaluacion.puntaje} de {cuestionario.maximo}"),
            ("Rango", evaluacion.interpretacion),
            ("Profesional", evaluacion.psicologo.nombres),
        ]
    )
    doc.seccion("Respuestas").parrafo(cuestionario.consigna)
    doc.tabla(["Pregunta", "Respuesta", "Puntos"], evaluacion.detalle, anchos=[60, 26, 9])
    doc.nota(cuestionario.nota)
    return doc.nota("Este resultado orienta el seguimiento y no reemplaza la evaluación del profesional.")
