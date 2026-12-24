"""Descarga de todos los datos del psicologo en un .zip.

Son sus pacientes y sus historias: tiene que poder llevarselos cuando quiera, en formatos
que se abren sin MenteClara (Excel, PDF y texto). Pide la contrasena otra vez porque es
todo junto, y queda anotado en el registro de accesos de cada historia.
"""

import os
import shutil
import tempfile
import zipfile

from django import forms
from django.db.models import Q
from django.http import FileResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.text import slugify
from django.views import View

from apps.agenda.models import AvisoTransferencia, Cobro, Factura, Turno
from apps.agenda.pdfs import factura_pdf
from apps.chat.models import ChatConversation
from apps.core import planillas
from apps.usuario.models import Grupo, Paciente, PsicologoPaciente

from . import pdfs, services
from .models import AccesoHistoria, Consentimiento, Evaluacion, HistoriaClinica
from .views import PsicologoClinicaMixin

LEEME = """Tus datos de MenteClara, descargados el {fecha}

datos.xlsx: pacientes, parejas y familias, turnos, cobros y notas de sesión, para abrir con Excel.
historias: la historia clínica de cada paciente en PDF.
historias-conjuntas: las de las parejas y familias, que van aparte.
consentimientos: los que aceptaron tus pacientes.
evaluaciones: los cuestionarios respondidos.
facturas: las facturas C y notas de crédito.
comprobantes: los que mandaron tus pacientes al transferirte.
chats: las conversaciones y los archivos que se mandaron.

Este archivo tiene información de salud. Guardalo en un lugar seguro y no lo mandes por mail
ni por WhatsApp.
"""


def _local(valor):
    return timezone.localtime(valor) if valor else None


def _pacientes(psicologo):
    return (
        Paciente.objects.filter(
            Q(psicologo_pacientes__id_psicologo=psicologo)
            | Q(turnos__psicologo=psicologo)
            | Q(historias_clinicas__psicologo=psicologo)
            | Q(grupos__grupo__psicologo=psicologo)
        )
        .select_related("datos_personales")
        .distinct()
        .order_by("nombres", "pk")
    )


def _hoja_pacientes(psicologo, pacientes):
    vinculos = {
        v.id_paciente_id: v
        for v in PsicologoPaciente.objects.select_related("obra_social", "id_estado")
        .filter(id_psicologo=psicologo)
        .order_by("fecha_inicio")
    }
    filas = [[
        "Paciente", "DNI", "Teléfono", "Email", "Nacimiento", "Estado", "Desde", "Modalidad de pago", "Precio propio",
        "Obra social", "Afiliado", "Plan", "Coseguro", "Sesiones autorizadas", "Contacto de emergencia",
        "Teléfono de emergencia", "Adulto responsable", "Teléfono del responsable",
    ]]
    for p in pacientes:
        v = vinculos.get(p.pk)
        filas.append([
            p.nombres, p.dni_contacto, p.telefono_contacto, p.email_contacto, p.fch_nacimiento,
            str(v.id_estado.dsc_estado).capitalize() if v else "", _local(v.fecha_inicio) if v else "",
            v.get_modalidad_pago_display() if v else "", v.precio_sesion if v else "",
            str(v.obra_social) if v and v.obra_social else "", v.nro_afiliado if v else "",
            v.plan_cobertura if v else "", v.coseguro if v else "", v.sesiones_autorizadas if v else "",
            p.emergencia_nombre, p.emergencia_telefono, p.responsable_nombre, p.responsable_telefono,
        ])
    return filas


def _hoja_grupos(psicologo):
    filas = [["Nombre", "Tipo", "Integrante", "Desde", "Hasta", "Minutos", "Precio de la sesión", "Quién paga"]]
    for g in Grupo.objects.filter(psicologo=psicologo).select_related("pagador").prefetch_related("miembros__paciente"):
        for m in g.miembros.all():
            filas.append([
                g.nombre_visible, g.get_tipo_display(), m.paciente.nombres, _local(m.desde), _local(m.hasta),
                g.duracion_minutos, g.precio_sesion, g.pagador.nombres if g.pagador else "Entre todos",
            ])
    return filas


def _hoja_turnos(psicologo):
    """En las sesiones conjuntas va una fila por persona, con su parte."""
    filas = [["Fecha", "Paciente", "Sesión", "Modalidad", "Estado", "Precio", "Cobro por ausencia", "Pagado", "Saldo", "Motivo de cancelación"]]
    for t in Turno.objects.filter(psicologo=psicologo).con_personas().order_by("inicio"):
        for c in t.partes:
            filas.append([
                _local(t.inicio), c.paciente.nombres, t.grupo.get_tipo_display() if t.grupo else "Individual",
                t.get_modalidad_display(), t.get_estado_display(), c.monto_sesion,
                c.cargo_ausencia, c.monto_pagado, c.saldo, t.motivo_cancelacion,
            ])
    return filas


def _hoja_cobros(psicologo):
    filas = [["Fecha del pago", "Paciente", "Sesión", "Monto", "Medio", "Devuelto el"]]
    for c in Cobro.objects.filter(turno__psicologo=psicologo).select_related("turno__paciente", "participacion__paciente"):
        filas.append([
            c.fecha, c.paciente.nombres, _local(c.turno.inicio), c.monto, c.get_medio_display(), _local(c.devuelto_en)
        ])
    return filas


def _hoja_notas(historias):
    filas = [["Sesión", "Paciente", "Versión", "Escrita el", "Nota", "Motivo de la corrección"]]
    for historia in historias:
        for nota in sorted(historia.notas.all(), key=lambda n: n.fecha):
            for version in sorted(nota.versiones.all(), key=lambda v: v.numero):
                filas.append([
                    _local(nota.fecha), historia.titular, version.numero, _local(version.creado_en),
                    version.texto, version.motivo_cambio,
                ])
    return filas


def _nombre(carpeta, paciente, detalle="", extension="pdf"):
    # El pk evita que dos pacientes con el mismo nombre se pisen.
    base = "-".join(filter(None, [slugify(paciente.nombres) or "paciente", str(paciente.pk), detalle]))
    return f"{carpeta}/{base}.{extension}"


def _comprobantes(z, psicologo):
    avisos = AvisoTransferencia.objects.filter(psicologo=psicologo).exclude(comprobante="").select_related("paciente")
    for aviso in avisos:
        extension = os.path.splitext(aviso.comprobante.name)[1].lstrip(".")
        nombre = _nombre("comprobantes", aviso.paciente, f"{_local(aviso.creado_en):%Y-%m-%d}-{aviso.pk}", extension)
        try:
            with aviso.comprobante.open("rb") as origen, z.open(nombre, "w") as destino:
                shutil.copyfileobj(origen, destino)
        except FileNotFoundError:
            continue


def _chats(z, psicologo):
    conversaciones = ChatConversation.objects.filter(id_psicologo=psicologo).select_related("id_paciente", "id_psicologo")
    for conversacion in conversaciones:
        lineas = []
        for mensaje in conversacion.messages.select_related("sender_user", "id_conversation").order_by("enviado_en"):
            texto = mensaje.contenido
            if mensaje.adjunto:
                archivo = f"{mensaje.pk}-{os.path.basename(mensaje.adjunto.name)}"
                carpeta = _nombre("chats", conversacion.id_paciente, extension="x")[:-2]
                try:
                    with mensaje.adjunto.open("rb") as origen, z.open(f"{carpeta}/{archivo}", "w") as destino:
                        shutil.copyfileobj(origen, destino)
                    texto = f"{texto} [archivo: {archivo}]".strip()
                except FileNotFoundError:
                    texto = f"{texto} [archivo que ya no está]".strip()
            lineas.append(f"[{_local(mensaje.enviado_en):%d/%m/%Y %H:%M}] {mensaje.sender_display_name}: {texto}")
        if lineas:
            z.writestr(_nombre("chats", conversacion.id_paciente, extension="txt"), "\r\n".join(lineas).encode("utf-8-sig"))


def armar_zip(psicologo, usuario):
    """Archivo temporal con todo. Si algo no se puede descifrar, falla entero."""
    pacientes = list(_pacientes(psicologo))
    historias = list(
        HistoriaClinica.objects.filter(psicologo=psicologo)
        .select_related("psicologo__matricula_provincia", "paciente", "grupo")
        .prefetch_related("notas__versiones")
        .order_by("paciente__nombres")
    )
    evaluaciones = {}
    for e in Evaluacion.objects.filter(psicologo=psicologo, completada_en__isnull=False).select_related("paciente", "psicologo"):
        evaluaciones.setdefault(e.paciente_id, []).append(e)
    salida = tempfile.SpooledTemporaryFile(max_size=20 * 1024 * 1024)
    try:
        with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("LEEME.txt", LEEME.format(fecha=f"{timezone.localtime():%d/%m/%Y}").replace("\n", "\r\n").encode("utf-8-sig"))
            z.writestr("datos.xlsx", planillas.escribir({
                "Pacientes": _hoja_pacientes(psicologo, pacientes),
                "Turnos": _hoja_turnos(psicologo),
                "Cobros": _hoja_cobros(psicologo),
                "Notas de sesión": _hoja_notas(historias),
                "Parejas y familias": _hoja_grupos(psicologo),
            }))
            for historia in historias:
                if historia.grupo_id:
                    nombre = f"historias-conjuntas/{slugify(historia.titular)[:80] or 'conjunta'}-{historia.grupo_id}.pdf"
                    z.writestr(nombre, pdfs.historia_conjunta_pdf(historia).bytes())
                    continue
                documento = pdfs.historia_pdf(
                    historia,
                    consentimiento=Consentimiento.vigente(psicologo, historia.paciente),
                    evaluaciones=evaluaciones.get(historia.paciente_id, ()),
                )
                z.writestr(_nombre("historias", historia.paciente), documento.bytes())
            for registro in Consentimiento.objects.filter(psicologo=psicologo).select_related("paciente"):
                z.writestr(
                    _nombre("consentimientos", registro.paciente, f"{_local(registro.aceptado_en):%Y-%m-%d}-{registro.pk}"),
                    pdfs.consentimiento_pdf(registro).bytes(),
                )
            for e in (e for lista in evaluaciones.values() for e in lista):
                detalle = f"{_local(e.completada_en):%Y-%m-%d}-{slugify(e.cuestionario.nombre)}-{e.pk}"
                z.writestr(_nombre("evaluaciones", e.paciente, detalle), pdfs.evaluacion_pdf(e).bytes())
            facturas = Factura.objects.filter(psicologo=psicologo, estado=Factura.APROBADA, prueba=False)
            for factura in facturas.select_related("asociada", "turno", "participacion"):
                z.writestr(f"facturas/{slugify(factura.get_tipo_display())}-{factura.numero_completo}.pdf", factura_pdf(factura).bytes())
            _comprobantes(z, psicologo)
            _chats(z, psicologo)
    except Exception:
        salida.close()
        raise
    for historia in historias:
        services.registrar_acceso(historia, usuario, AccesoHistoria.DESCARGAR)
    salida.seek(0)
    return salida


class DescargarTodoForm(forms.Form):
    clave = forms.CharField(
        label="Tu contraseña", strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "current-password"})
    )

    def __init__(self, *args, usuario, **kwargs):
        super().__init__(*args, **kwargs)
        self.usuario = usuario

    def clean_clave(self):
        if not self.usuario.check_password(self.cleaned_data["clave"]):
            raise forms.ValidationError("Esa no es tu contraseña.")
        return ""


class DescargarTodoView(PsicologoClinicaMixin, View):
    template_name = "clinica/descargar_todo.html"

    def get(self, request):
        return render(request, self.template_name, {"form": DescargarTodoForm(usuario=request.user)})

    def post(self, request):
        form = DescargarTodoForm(request.POST, usuario=request.user)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})
        archivo = armar_zip(self.get_psicologo(), request.user)
        response = FileResponse(
            archivo, as_attachment=True, filename=f"menteclara-{timezone.localdate():%Y-%m-%d}.zip", content_type="application/zip"
        )
        response["Cache-Control"] = "private, no-store"
        return response
