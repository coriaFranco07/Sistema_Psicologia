import csv
import json
import logging
import secrets
from collections import OrderedDict
from datetime import date, datetime, timedelta

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import TemplateView

from apps.clinica import services as clinica
from apps.usuario.invitaciones import PsicologoActivoRequiredMixin
from apps.usuario.models import Psicologo, PsicologoOficina, PsicologoPaciente
from apps.usuario.views import PacienteRequiredMixin

from . import google_meet
from . import mercadopago as mp
from . import services
from . import ausencias, calendario, cobranza, facturas, pdfs, precios, transferencias, whatsapp
from .forms import (
    AumentoForm,
    AusenciasForm,
    BloqueoForm,
    CobroForm,
    CuentaTransferenciaForm,
    FranjaHorariaForm,
    LinkVideollamadaForm,
    PagoExternoForm,
    ReglasAgendaForm,
    SesionPasadaForm,
    TurnoEditarForm,
    TurnoPsicologoForm,
    ValorSesionForm,
    WhatsAppForm,
)
from .models import BloqueoAgenda, ConfiguracionAgenda, FranjaHoraria, ParticipanteTurno, Turno
from .notificaciones import enviar_cambio_transferencia

logger = logging.getLogger(__name__)


def _parse_mes(valor):
    """'2026-12' -> date(2026, 12, 1). Por defecto, el mes actual."""
    try:
        anio, mes = (int(x) for x in (valor or "").split("-"))
        return date(anio, mes, 1)
    except (TypeError, ValueError):
        hoy = timezone.localdate()
        return date(hoy.year, hoy.month, 1)


def _aviso_mail(turno):
    if not turno.alguno_con_email:
        return ""
    return " Les avisamos por mail." if turno.grupo_id else " Le avisamos al paciente por mail."


def _elegido(request):
    """El paciente o la pareja que ya viene elegido desde otra pantalla."""
    vinculo, grupo = request.GET.get("vinculo", ""), request.GET.get("grupo", "")
    return {"vinculo": f"g{grupo}" if grupo.isdigit() else vinculo}


def _enteros(valores):
    return [int(v) for v in valores if v.isdigit()]


def _parse_inicio(request):
    try:
        inicio = datetime.fromisoformat(request.POST.get("inicio", ""))
    except ValueError:
        return None
    if timezone.is_naive(inicio):
        inicio = timezone.make_aware(inicio, timezone.get_current_timezone())
    return inicio


def _rango_mes(primero):
    siguiente = date(primero.year + (primero.month == 12), primero.month % 12 + 1, 1)
    return primero, siguiente


# =========================================================================
# Psicologo
# =========================================================================

FILTROS_HISTORIAL = (
    ("todas", "Todas", None),
    ("realizadas", "Realizadas", Q(estado=Turno.ESTADO_REALIZADO)),
    ("pendientes", "Sin marcar", Q(estado__in=Turno.ESTADOS_ACTIVOS)),
    ("ausentes", "Faltó", Q(estado=Turno.ESTADO_AUSENTE)),
    ("canceladas", "Canceladas", Q(estado=Turno.ESTADO_CANCELADO)),
)


def _historial(psicologo, ahora, filtro, pagina):
    """Turnos que ya terminaron o se cancelaron, con el filtro elegido."""
    cerrados = Turno.objects.con_personas().select_related("nota_clinica").filter(
        Q(fin__lte=ahora)
        | Q(estado__in=(Turno.ESTADO_REALIZADO, Turno.ESTADO_AUSENTE, Turno.ESTADO_CANCELADO)),
        psicologo=psicologo,
    )
    condiciones = {clave: condicion for clave, _, condicion in FILTROS_HISTORIAL}
    if filtro not in condiciones:
        filtro = "todas"
    filtrados = cerrados.filter(condiciones[filtro]) if condiciones[filtro] is not None else cerrados
    return {
        "historial": Paginator(filtrados.order_by("-inicio"), 10).get_page(pagina),
        "historial_filtro": filtro,
        "historial_filtros": [
            (clave, etiqueta, (cerrados.filter(condicion) if condicion is not None else cerrados).count())
            for clave, etiqueta, condicion in FILTROS_HISTORIAL
        ],
    }


class AgendaView(PsicologoActivoRequiredMixin, TemplateView):
    template_name = "agenda/agenda.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        psicologo = self.get_psicologo()
        services.liberar_reservas_vencidas()
        ahora = timezone.now()
        config = ConfiguracionAgenda.para(psicologo)

        proximos = (
            Turno.objects.con_personas()
            .select_related("psicologo__config_agenda", "sede__id_localidad")
            .prefetch_related("mensajes_whatsapp")
            .filter(psicologo=psicologo, estado__in=Turno.ESTADOS_ACTIVOS, fin__gt=ahora)
            .order_by("inicio")[:200]
        )
        por_dia = OrderedDict()
        for turno in proximos:
            turno.en_sesion = turno.inicio <= ahora and turno.estado == Turno.ESTADO_CONFIRMADO
            turno.whatsapp = next((m for m in turno.mensajes_whatsapp.all() if m.inicio == turno.inicio), None)
            turno.recordar = [] if turno.en_sesion else [
                (parte.paciente, link)
                for parte in turno.partes
                if not (parte.es_parte and parte.aviso_no_va_en)
                and (link := whatsapp.link_recordatorio(turno, parte.paciente))
            ]
            turno.cargo_tarde = None if turno.en_sesion else ausencias.cargo_por_cancelar(turno, ahora)
            turno.tarde = ausencias.avisaron_tarde(turno) if turno.grupo_id else []
            por_dia.setdefault(timezone.localtime(turno.inicio).date(), []).append(turno)

        sin_marcar = (
            Turno.objects.con_personas()
            .filter(psicologo=psicologo, estado=Turno.ESTADO_CONFIRMADO, fin__lte=ahora)
            .order_by("-inicio")[:50]
        )
        context.update(
            {
                "psicologo": psicologo,
                "config": config,
                "turnos_por_dia": list(por_dia.items()),
                "sin_marcar": sin_marcar,
                "sin_nota": clinica.sesiones_sin_nota(psicologo)[:20],
                "pocas_sesiones": services.pocas_sesiones(psicologo),
                "transferencias": transferencias.pendientes(psicologo).count(),
                "a_devolver": cobranza.pagos_a_devolver(psicologo),
                "tiene_franjas": FranjaHoraria.objects.filter(psicologo=psicologo, activa=True).exists(),
                "medios_pago": Turno.MEDIO_CHOICES,
                "hoy": timezone.localdate(),
            }
        )
        return context


class HistorialView(PsicologoActivoRequiredMixin, TemplateView):
    template_name = "agenda/historial.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        services.liberar_reservas_vencidas()
        context.update(
            _historial(
                self.get_psicologo(), timezone.now(),
                self.request.GET.get("historial", ""), self.request.GET.get("pagina"),
            )
        )
        context["medios_pago"] = Turno.MEDIO_CHOICES
        return context


class DisponibilidadView(PsicologoActivoRequiredMixin, View):
    """Direccion vieja (Mis horarios y cobro): ahora cada cosa tiene su pantalla."""

    def get(self, request):
        return redirect("agenda:horarios")


class HorariosView(PsicologoActivoRequiredMixin, View):
    template_name = "agenda/horarios.html"

    def _render(self, request, franja_form, bloqueo_form=None):
        psicologo = self.get_psicologo()
        return render(
            request,
            self.template_name,
            {
                "psicologo": psicologo,
                "config": ConfiguracionAgenda.para(psicologo),
                "franja_form": franja_form,
                "franjas": FranjaHoraria.objects.select_related("sede__id_localidad", "sede__id_estado").filter(
                    psicologo=psicologo, activa=True
                ),
                "tiene_sedes": PsicologoOficina.activas_de(psicologo).exists(),
                "bloqueo_form": bloqueo_form or BloqueoForm(),
                "bloqueos": BloqueoAgenda.objects.filter(psicologo=psicologo, hasta__gt=timezone.now()),
            },
        )

    def get(self, request):
        return self._render(request, FranjaHorariaForm(psicologo=self.get_psicologo()))

    def post(self, request):
        if request.POST.get("accion") == "bloquear":
            return self._bloquear(request)
        if request.POST.get("accion") == "feriados":
            creados = services.bloquear_feriados(self.get_psicologo())
            if creados:
                messages.success(request, f"Listo: bloqueamos {creados} feriados de los próximos 12 meses.")
            else:
                messages.info(request, "Ya tenías bloqueados todos los feriados de los próximos 12 meses.")
            return redirect("agenda:horarios")
        franja_form = FranjaHorariaForm(request.POST, psicologo=self.get_psicologo())
        if franja_form.is_valid():
            franja_form.save()
            messages.success(request, "Horario agregado.")
            return redirect("agenda:horarios")
        return self._render(request, franja_form)


    def _bloquear(self, request):
        psicologo = self.get_psicologo()
        form = BloqueoForm(request.POST)
        if not form.is_valid():
            return self._render(request, FranjaHorariaForm(psicologo=psicologo), form)
        afectados = services.turnos_en_bloqueo(form.save(psicologo)).count()
        messages.success(request, "Fechas bloqueadas: nadie va a poder reservar en ese período.")
        if afectados:
            messages.warning(
                request,
                f"Ojo: ya tenés {afectados} turno{'s' if afectados > 1 else ''} en esas fechas. Cambialo{'s' if afectados > 1 else ''} o cancelalo{'s' if afectados > 1 else ''} desde la agenda.",
            )
        return redirect("agenda:horarios")


class BloqueoEliminarView(PsicologoActivoRequiredMixin, View):
    def post(self, request, pk):
        get_object_or_404(BloqueoAgenda, pk=pk, psicologo=self.get_psicologo()).delete()
        messages.success(request, "Bloqueo eliminado. Esos horarios vuelven a estar disponibles.")
        return redirect("agenda:horarios")


class CobrosView(PsicologoActivoRequiredMixin, View):
    template_name = "agenda/cobros.html"

    def _render(self, request, valor_form=None, cobro_form=None, aumento_form=None, transferencia_form=None):
        psicologo = self.get_psicologo()
        precios.aplicar_aumentos(psicologo)
        config = ConfiguracionAgenda.para(psicologo)
        return render(
            request,
            self.template_name,
            {
                "psicologo": psicologo,
                "config": config,
                "mp_configurado": mp.esta_configurado(),
                "valor_form": valor_form or ValorSesionForm(instance=psicologo),
                "cobro_form": cobro_form or CobroForm(instance=config),
                "transferencia_form": transferencia_form or CuentaTransferenciaForm(
                    instance=config,
                    usuario=request.user,
                    initial={"transferencia_titular": config.transferencia_titular or psicologo.nombres},
                ),
                "aumento": precios.aumento_pendiente(psicologo),
                "aumento_form": aumento_form or AumentoForm(),
                "precios_propios": PsicologoPaciente.objects.select_related("id_paciente").filter(
                    id_psicologo=psicologo, id_estado__dsc_estado__iexact="ACTIVO", precio_sesion__isnull=False
                ).order_by("id_paciente__nombres"),
            },
        )

    def get(self, request):
        return self._render(request)

    def post(self, request):
        psicologo = self.get_psicologo()
        accion = request.POST.get("accion")
        if accion == "aumento":
            return self._aumento(request, psicologo)
        if accion == "transferencia":
            form = CuentaTransferenciaForm(
                request.POST, instance=ConfiguracionAgenda.para(psicologo), usuario=request.user
            )
            if not form.is_valid():
                return self._render(request, transferencia_form=form)
            cambio = {"transferencia_destino", "transferencia_titular"} & set(form.changed_data)
            config = form.save()
            if cambio:
                enviar_cambio_transferencia(config)
            messages.success(
                request,
                "Datos para transferencias guardados. Tus pacientes ya los ven en Mis turnos."
                if config.transferencia_destino
                else "Listo: ya no se ofrece pagar por transferencia.",
            )
            return redirect("agenda:cobros")
        if accion == "cancelar_aumento":
            cambiados = precios.cancelar_aumento(psicologo)
            aviso = f" {cambiados} turnos agendados volvieron al precio anterior." if cambiados else ""
            messages.success(request, f"Cancelaste el cambio de precio.{aviso}")
            return redirect("agenda:cobros")
        if accion == "valor":
            valor_form = ValorSesionForm(request.POST, instance=psicologo)
            if valor_form.is_valid():
                valor_form.save()
                messages.success(request, "Valor de la sesión guardado.")
                return redirect("agenda:cobros")
            return self._render(request, valor_form=valor_form)
        cobro_form = CobroForm(request.POST, instance=ConfiguracionAgenda.para(psicologo))
        if cobro_form.is_valid():
            cobro_form.save()
            messages.success(request, "Forma de cobro guardada.")
            return redirect("agenda:cobros")
        return self._render(request, cobro_form=cobro_form)

    def _aumento(self, request, psicologo):
        form = AumentoForm(request.POST)
        if form.is_valid():
            try:
                aumento, cambiados = precios.programar_aumento(psicologo, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                aviso = f" Ya lo pasamos a {cambiados} turnos agendados." if cambiados else ""
                messages.success(
                    request,
                    f"Tu sesión pasa a valer {cobranza.pesos(aumento.valor)} desde el {aumento.desde:%d/%m/%Y}.{aviso}",
                )
                return redirect("agenda:cobros")
        return self._render(request, aumento_form=form)


class ReglasAgendaView(PsicologoActivoRequiredMixin, View):
    template_name = "agenda/reglas.html"

    def _render(self, request, form=None, link_form=None, ausencias_form=None):
        config = ConfiguracionAgenda.para(self.get_psicologo())
        calendario_url = ""
        if config.calendario_token:
            calendario_url = services.absolute(reverse("agenda:calendario_ics", args=[config.calendario_token]))
        return render(
            request,
            self.template_name,
            {
                "psicologo": self.get_psicologo(),
                "form": form or ReglasAgendaForm(instance=config),
                "link_form": link_form or LinkVideollamadaForm(instance=config),
                "calendario_url": calendario_url,
                "config": config,
                "google_configurado": google_meet.esta_configurado(),
                "ausencias_form": ausencias_form or AusenciasForm(instance=config),
                "whatsapp_configurado": whatsapp.esta_configurado(),
                "whatsapp_form": WhatsAppForm(instance=config),
                "whatsapp_usados": whatsapp.usados_este_mes(config.psicologo),
                "whatsapp_cupo": settings.WHATSAPP_CUPO_MENSUAL,
            },
        )

    def get(self, request):
        return self._render(request)

    def post(self, request):
        config = ConfiguracionAgenda.para(self.get_psicologo())
        accion = request.POST.get("accion")
        if accion == "calendario":
            config.renovar_calendario()
            messages.success(request, "Creamos el link de tu calendario. Si tenías uno anterior, dejó de funcionar.")
            return redirect("agenda:reglas")
        if accion == "link":
            link_form = LinkVideollamadaForm(request.POST, instance=config)
            if link_form.is_valid():
                link_form.save()
                google_meet.sincronizar_pendientes(config.psicologo)
                messages.success(request, "Link de videollamada guardado.")
                return redirect("agenda:reglas")
            return self._render(request, link_form=link_form)
        if accion == "ausencias":
            ausencias_form = AusenciasForm(request.POST, instance=config)
            if not ausencias_form.is_valid():
                return self._render(request, ausencias_form=ausencias_form)
            ausencias_form.save()
            if not config.ausencia_porcentaje:
                aviso = "Listo: no se cobran las ausencias."
            elif ausencias_form.has_changed():
                aviso = "Regla guardada. Vale para cada paciente desde que la acepta."
            else:
                aviso = "La regla sigue igual."
            messages.success(request, aviso)
            return redirect("agenda:reglas")
        if accion == "whatsapp":
            if whatsapp.esta_configurado():
                activo = WhatsAppForm(request.POST, instance=config).save().whatsapp_automatico
                messages.success(request, f"Recordatorio por WhatsApp {'activado' if activo else 'desactivado'}.")
            return redirect("agenda:reglas")
        form = ReglasAgendaForm(request.POST, instance=config)
        if form.is_valid():
            form.save()
            messages.success(request, "Reglas de la agenda guardadas.")
            return redirect("agenda:reglas")
        return self._render(request, form)


class FranjaEliminarView(PsicologoActivoRequiredMixin, View):
    def post(self, request, pk):
        franja = get_object_or_404(FranjaHoraria, pk=pk, psicologo=self.get_psicologo())
        franja.activa = False
        franja.save(update_fields=["activa"])
        messages.success(request, "Horario eliminado. Los turnos ya reservados no se tocan.")
        return redirect("agenda:horarios")


class TurnoNuevoPsicologoView(PsicologoActivoRequiredMixin, View):
    template_name = "agenda/turno_nuevo.html"

    def get(self, request):
        psicologo = self.get_psicologo()
        form = TurnoPsicologoForm(psicologo=psicologo, initial=_elegido(request))
        return render(request, self.template_name, {"form": form, "psicologo": psicologo})

    def post(self, request):
        psicologo = self.get_psicologo()
        form = TurnoPsicologoForm(request.POST, psicologo=psicologo)
        if form.is_valid():
            datos = form.cleaned_data
            comunes = {
                "psicologo": psicologo,
                **datos["vinculo"],
                "inicio": form.get_inicio(),
                "modalidad": datos["modalidad"],
                "sede": datos["sede"],
            }
            try:
                if datos["repetir"]:
                    turnos, salteadas = services.reservar_serie(
                        cada_semanas=int(datos["repetir"]), cantidad=datos["cantidad"] or 12, **comunes
                    )
                    messages.success(request, f"Agendamos {len(turnos)} turnos.{_aviso_mail(turnos[0])}")
                    if salteadas:
                        fechas = ", ".join(f"{timezone.localtime(fecha):%d/%m}" for fecha, _ in salteadas)
                        messages.warning(request, f"No pudimos agendar estas fechas porque están ocupadas o bloqueadas: {fechas}.")
                else:
                    turno = services.reservar_turno(reservado_por=Turno.POR_PSICOLOGO, **comunes)
                    messages.success(request, f"Turno agendado.{_aviso_mail(turno)}")
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return redirect("agenda:agenda")
        return render(request, self.template_name, {"form": form, "psicologo": psicologo})


class SesionPasadaView(PsicologoActivoRequiredMixin, View):
    """Carga sesiones ya hechas. El paciente no recibe ningun aviso."""

    template_name = "agenda/sesion_pasada.html"

    def get(self, request):
        return self._render(request, SesionPasadaForm(psicologo=self.get_psicologo(), initial=_elegido(request)))

    def _render(self, request, form):
        return render(request, self.template_name, {"form": form})

    def post(self, request):
        psicologo = self.get_psicologo()
        form = SesionPasadaForm(request.POST, psicologo=psicologo)
        if not form.is_valid():
            return self._render(request, form)
        datos = form.cleaned_data
        try:
            turnos, salteadas = services.registrar_sesiones_pasadas(
                psicologo=psicologo, inicio=form.get_inicio(), **datos["vinculo"],
                cada_semanas=int(datos["repetir"] or 0),
                **{campo: datos[campo] for campo in ("estado", "modalidad", "sede", "monto", "medio", "hasta")},
            )
        except ValidationError as exc:
            form.add_error(None, exc)
            return self._render(request, form)
        cargadas = f"Cargamos {len(turnos)} sesiones." if len(turnos) > 1 else "Sesión cargada."
        messages.success(request, f"{cargadas} No le avisamos a nadie.")
        if salteadas:
            fechas = ", ".join(f"{timezone.localtime(f):%d/%m}" for f in salteadas)
            messages.warning(request, f"Salteamos estas fechas porque ya tenías un turno: {fechas}.")
        return redirect("agenda:historial")


class _TurnoPsicologoAccionView(PsicologoActivoRequiredMixin, View):
    def get_turno(self, pk):
        return get_object_or_404(
            Turno.objects.select_related("paciente", "psicologo", "grupo"), pk=pk, psicologo=self.get_psicologo()
        )


class _CuentaPsicologoView(_TurnoPsicologoAccionView):
    """Lo que se hace sobre lo que paga una persona. En las rutas "parte_..." es la parte de un
    participante de una sesion conjunta."""

    es_parte = False

    def get_cuenta(self, pk):
        if not self.es_parte:
            return self.get_turno(pk)
        return get_object_or_404(
            ParticipanteTurno.objects.select_related("paciente", "turno__psicologo", "turno__grupo"),
            pk=pk, turno__psicologo=self.get_psicologo(),
        )


class TurnoCancelarPsicologoView(_TurnoPsicologoAccionView):
    def post(self, request, pk):
        turno = self.get_turno(pk)
        motivo = request.POST.get("motivo", "")
        try:
            if request.POST.get("alcance") == "siguientes":
                cancelados = services.cancelar_serie_desde(turno, motivo=motivo)
                messages.success(request, f"Cancelamos {len(cancelados)} turnos.{_aviso_mail(turno)}")
                return redirect("agenda:agenda")
            services.cancelar_turno(turno, por=Turno.POR_PSICOLOGO, motivo=motivo)
            messages.success(request, f"Turno cancelado.{_aviso_mail(turno)}")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("agenda:agenda")


class TurnoEditarView(_TurnoPsicologoAccionView):
    """Cambia el dia, la hora, la modalidad o el link de un turno confirmado."""

    template_name = "agenda/turno_editar.html"

    def _turno_editable(self, pk):
        turno = self.get_turno(pk)
        if turno.estado != Turno.ESTADO_CONFIRMADO or not turno.es_futuro:
            return turno, False
        return turno, True

    def get(self, request, pk):
        turno, editable = self._turno_editable(pk)
        if not editable:
            messages.error(request, "Solo se puede cambiar un turno confirmado que todavía no pasó.")
            return redirect("agenda:agenda")
        inicio = timezone.localtime(turno.inicio)
        form = TurnoEditarForm(
            psicologo=turno.psicologo,
            initial={
                "fecha": inicio.date(),
                "hora": inicio.time(),
                "modalidad": turno.modalidad,
                "sede": turno.sede_id,
                "link_videollamada": turno.link_videollamada,
            }
        )
        return render(request, self.template_name, {"turno": turno, "form": form})

    def post(self, request, pk):
        turno, _ = self._turno_editable(pk)
        form = TurnoEditarForm(request.POST, psicologo=turno.psicologo)
        if form.is_valid():
            link, modalidad, inicio = form.cleaned_data["link_videollamada"], form.cleaned_data["modalidad"], form.get_inicio()
            sede = form.cleaned_data["sede"]
            cambia = (inicio, modalidad) != (turno.inicio, turno.modalidad) or (sede and sede.pk != turno.sede_id)
            link_anterior = turno.link_videollamada
            turno.link_videollamada = link
            try:
                if cambia:
                    services.reprogramar_turno(
                        turno, inicio=inicio, por=Turno.POR_PSICOLOGO, modalidad=modalidad, sede=sede
                    )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                if link != link_anterior:
                    turno.save(update_fields=["link_videollamada", "actualizado_en"])
                    google_meet.sincronizar(turno)
                messages.success(
                    request, f"Turno cambiado.{_aviso_mail(turno)}" if cambia else "Cambios guardados."
                )
                return redirect("agenda:agenda")
        return render(request, self.template_name, {"turno": self.get_turno(pk), "form": form})


class TurnoAsistenciaView(_TurnoPsicologoAccionView):
    def post(self, request, pk):
        turno = self.get_turno(pk)
        try:
            if turno.grupo_id:
                turno = services.marcar_asistencia(turno, vinieron=_enteros(request.POST.getlist("vino")))
            else:
                turno = services.marcar_asistencia(turno, estado=request.POST.get("estado", ""))
            cargo = sum(parte.cargo_ausencia or 0 for parte in turno.partes)
            messages.success(
                request,
                f"Asistencia registrada. Sumamos {cobranza.pesos(cargo)} a lo que debe, según tu regla de ausencias."
                if cargo
                else "Asistencia registrada.",
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            if (
                request.POST.get("anotar")
                and turno.estado == Turno.ESTADO_REALIZADO
                and (historia := clinica.historia_para(turno.psicologo, turno.paciente, turno.grupo)) is not None
            ):
                return redirect(f"{historia.url('nota_nueva')}?turno={turno.pk}&volver=agenda")
        return redirect("agenda:agenda")


class TurnoPagoExternoView(_CuentaPsicologoView):
    def post(self, request, pk):
        turno = self.get_cuenta(pk)
        form = PagoExternoForm(request.POST)
        try:
            if not form.is_valid():
                raise ValidationError("Revisá el monto y elegí cómo te pagó.")
            cobranza.registrar_pago_externo(turno, **form.cleaned_data)
            messages.success(request, "Pago registrado.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        volver = request.POST.get("volver")
        if volver == "cuenta":
            return redirect("agenda:cuenta", paciente_pk=turno.paciente_id)
        return redirect("agenda:historial" if volver == "historial" else "agenda:agenda")


class ResumenObrasSocialesView(PsicologoActivoRequiredMixin, View):
    """Sesiones realizadas en el mes por paciente de obra social, para presentar."""

    template_name = "agenda/resumen_obras_sociales.html"

    def get(self, request):
        psicologo = self.get_psicologo()
        primero, siguiente = _rango_mes(_parse_mes(request.GET.get("mes")))
        tz = timezone.get_current_timezone()
        desde = timezone.make_aware(datetime.combine(primero, datetime.min.time()), tz)
        hasta = timezone.make_aware(datetime.combine(siguiente, datetime.min.time()), tz)

        vinculos = {
            v.id_paciente_id: v
            for v in PsicologoPaciente.objects.select_related("obra_social", "id_paciente").filter(
                id_psicologo=psicologo, modalidad_pago=PsicologoPaciente.MODALIDAD_OBRA_SOCIAL
            )
        }
        turnos = (
            Turno.objects.select_related("paciente")
            .filter(
                psicologo=psicologo,
                estado=Turno.ESTADO_REALIZADO,
                inicio__gte=desde,
                inicio__lt=hasta,
                paciente_id__in=list(vinculos.keys()),
            )
            .order_by("inicio")
        )
        grupos = OrderedDict()
        for turno in turnos:
            vinculo = vinculos[turno.paciente_id]
            obra = vinculo.obra_social.dsc_obra_social if vinculo.obra_social else "Sin obra social"
            pacientes = grupos.setdefault(obra, OrderedDict())
            fila = pacientes.setdefault(turno.paciente_id, {"vinculo": vinculo, "fechas": []})
            fila["fechas"].append(timezone.localtime(turno.inicio))
        grupos = OrderedDict(sorted(grupos.items()))

        if request.GET.get("export") == "csv":
            response = HttpResponse(content_type="text/csv; charset=utf-8")
            response["Content-Disposition"] = f'attachment; filename="obras-sociales-{primero:%Y-%m}.csv"'
            response.write("\ufeff")  # BOM para que Excel respete los acentos
            writer = csv.writer(response, delimiter=";")
            writer.writerow(["Obra social", "Paciente", "DNI", "Afiliado", "Plan", "Sesiones", "Fechas"])
            for obra, pacientes in grupos.items():
                for fila in pacientes.values():
                    v = fila["vinculo"]
                    writer.writerow(
                        [
                            obra,
                            v.id_paciente.nombres,
                            v.id_paciente.dni_contacto or "",
                            v.nro_afiliado,
                            v.plan_cobertura,
                            len(fila["fechas"]),
                            ", ".join(f"{f:%d/%m}" for f in fila["fechas"]),
                        ]
                    )
            return response
        if request.GET.get("export") == "pdf":
            return pdfs.resumen_obras_sociales_pdf(psicologo, primero, grupos).respuesta(f"obras-sociales-{primero:%Y-%m}")

        return render(
            request,
            self.template_name,
            {
                "psicologo": psicologo,
                "mes": primero,
                "mes_anterior": (primero - timedelta(days=1)).replace(day=1),
                "mes_siguiente": siguiente,
                "grupos": grupos,
                "total_sesiones": turnos.count(),
            },
        )


class ConstanciaSesionesView(View):
    """Constancia imprimible de sesiones de un paciente en un mes (para reintegros).

    La pueden ver el psicologo del vinculo y el propio paciente.
    """

    template_name = "agenda/constancia.html"

    def get(self, request, vinculo_pk):
        if not request.user.is_authenticated:
            return redirect(f"{reverse('login')}?next={request.get_full_path()}")
        vinculo = get_object_or_404(
            PsicologoPaciente.objects.select_related("id_psicologo", "id_paciente", "obra_social"), pk=vinculo_pk
        )
        username = str(request.user.username)
        es_staff = request.user.is_staff or request.user.is_superuser
        es_dueno = username.isdigit() and int(username) in (vinculo.id_psicologo.dni, vinculo.id_paciente.dni)
        if not (es_staff or es_dueno):
            raise Http404

        primero, siguiente = _rango_mes(_parse_mes(request.GET.get("mes")))
        conjuntas = ParticipanteTurno.objects.filter(paciente=vinculo.id_paciente, asistio=True).values("turno")
        turnos = Turno.objects.filter(
            Q(paciente=vinculo.id_paciente) | Q(pk__in=conjuntas),
            psicologo=vinculo.id_psicologo,
            estado=Turno.ESTADO_REALIZADO,
            inicio__date__gte=primero,
            inicio__date__lt=siguiente,
        ).order_by("inicio")
        if request.GET.get("export") == "pdf":
            return pdfs.constancia_pdf(vinculo, primero, turnos).respuesta(
                f"constancia-{vinculo.id_paciente.nombres}-{primero:%Y-%m}"
            )
        return render(
            request,
            self.template_name,
            {
                "mes_anterior": (primero - timedelta(days=1)).replace(day=1),
                "mes_siguiente": siguiente,
                "es_paciente": username == str(vinculo.id_paciente.dni),
                "vinculo": vinculo,
                "psicologo": vinculo.id_psicologo,
                "paciente": vinculo.id_paciente,
                "mes": primero,
                "turnos": turnos,
                "emitida": timezone.localdate(),
            },
        )


class ReciboPagoView(View):
    """Comprobante de un pago registrado. Lo bajan el psicologo y quien pago."""

    es_parte = False

    def get(self, request, pk):
        if not request.user.is_authenticated:
            return redirect(f"{reverse('login')}?next={request.get_full_path()}")
        cuentas = (
            ParticipanteTurno.objects.select_related("turno__psicologo", "paciente")
            if self.es_parte
            else Turno.objects.select_related("psicologo", "paciente").filter(grupo__isnull=True)
        )
        turno = get_object_or_404(cuentas, pk=pk)
        username = str(request.user.username)
        if not username.isdigit() or int(username) not in (turno.psicologo.dni, turno.paciente.dni):
            raise Http404
        if not turno.tiene_pagos:
            raise Http404
        return pdfs.recibo_pdf(turno).respuesta(f"recibo-{timezone.localtime(turno.inicio):%Y-%m-%d}")


class CalendarioView(View):
    """Calendario para suscribirse desde Google Calendar o el celular. No pide
    sesion: el link lleva un codigo secreto y muestra solo iniciales."""

    def get(self, request, token):
        config = get_object_or_404(ConfiguracionAgenda.objects.select_related("psicologo"), calendario_token=token)
        response = HttpResponse(calendario.generar(config.psicologo), content_type="text/calendar; charset=utf-8")
        response["Content-Disposition"] = 'inline; filename="menteclara.ics"'
        response["Cache-Control"] = "private, max-age=600"
        response["X-Robots-Tag"] = "noindex"
        return response


# --- Mercado Pago (conexion de la cuenta del psicologo) ----------------------

def _mp_redirect_uri():
    return services.absolute(reverse("agenda:mp_callback"))


class MercadoPagoConectarView(PsicologoActivoRequiredMixin, View):
    def post(self, request):
        if not mp.esta_configurado():
            messages.error(request, "Mercado Pago todavía no está habilitado en el sistema.")
            return redirect("agenda:cobros")
        state = secrets.token_urlsafe(24)
        request.session["mp_oauth_state"] = state
        return redirect(mp.url_autorizacion(state=state, redirect_uri=_mp_redirect_uri()))


class MercadoPagoCallbackView(PsicologoActivoRequiredMixin, View):
    def get(self, request):
        state_esperado = request.session.pop("mp_oauth_state", None)
        code = request.GET.get("code", "")
        if not code or not state_esperado or request.GET.get("state") != state_esperado:
            messages.error(request, "No se pudo conectar Mercado Pago. Probá de nuevo.")
            return redirect("agenda:cobros")
        try:
            data = mp.canjear_codigo(code=code, redirect_uri=_mp_redirect_uri())
            config = ConfiguracionAgenda.para(self.get_psicologo())
            config.guardar_tokens_mp(
                access_token=data["access_token"],
                refresh_token=data.get("refresh_token", ""),
                user_id=data.get("user_id", ""),
                expires_in=data.get("expires_in"),
            )
            config.save()
        except (mp.MercadoPagoError, KeyError):
            messages.error(request, "Mercado Pago no confirmó la conexión. Probá de nuevo en unos minutos.")
            return redirect("agenda:cobros")
        messages.success(request, "¡Listo! Tu Mercado Pago quedó conectado. Ahora podés elegir cobrar una seña.")
        return redirect("agenda:cobros")


class MercadoPagoDesconectarView(PsicologoActivoRequiredMixin, View):
    def post(self, request):
        config = ConfiguracionAgenda.para(self.get_psicologo())
        config.desconectar_mp()
        config.save()
        messages.success(request, "Desconectaste Mercado Pago. Los turnos nuevos ya no se cobran online.")
        return redirect("agenda:cobros")


# --- Google Meet (conexion de la cuenta del psicologo) -----------------------

def _google_redirect_uri(request):
    """Tiene que coincidir con la URI cargada en Google Cloud."""
    path = reverse("agenda:google_callback")
    return services.absolute(path) if settings.SITE_URL else request.build_absolute_uri(path)


class GoogleConectarView(PsicologoActivoRequiredMixin, View):
    def post(self, request):
        if not google_meet.esta_configurado():
            messages.error(request, "Google Meet todavía no está habilitado en el sistema.")
            return redirect("agenda:reglas")
        state = secrets.token_urlsafe(24)
        request.session["google_oauth_state"] = state
        return redirect(google_meet.url_autorizacion(state=state, redirect_uri=_google_redirect_uri(request)))


class GoogleCallbackView(PsicologoActivoRequiredMixin, View):
    def get(self, request):
        state_esperado = request.session.pop("google_oauth_state", None)
        code = request.GET.get("code", "")
        if not code or not state_esperado or request.GET.get("state") != state_esperado:
            messages.error(request, "No se pudo conectar Google. Probá de nuevo.")
            return redirect("agenda:reglas")
        psicologo = self.get_psicologo()
        try:
            google_meet.conectar(
                ConfiguracionAgenda.para(psicologo), code=code, redirect_uri=_google_redirect_uri(request)
            )
        except (google_meet.GoogleError, KeyError):
            messages.error(
                request, "Google no confirmó la conexión. Probá de nuevo y aceptá el permiso de calendario."
            )
            return redirect("agenda:reglas")
        google_meet.sincronizar_pendientes(psicologo)
        messages.success(request, "¡Listo! Tus turnos virtuales van a tener su link de Meet.")
        return redirect("agenda:reglas")


class GoogleDesconectarView(PsicologoActivoRequiredMixin, View):
    def post(self, request):
        google_meet.desconectar(ConfiguracionAgenda.para(self.get_psicologo()))
        messages.success(request, "Desconectaste Google. Los turnos nuevos ya no generan link.")
        return redirect("agenda:reglas")


# =========================================================================
# Paciente
# =========================================================================

class MisTurnosView(PacienteRequiredMixin, TemplateView):
    template_name = "agenda/mis_turnos.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        paciente = self.get_logged_paciente()
        services.liberar_reservas_vencidas()
        ahora = timezone.now()
        turnos = Turno.objects.select_related("psicologo__config_agenda", "sede__id_localidad").prefetch_related("cobros").filter(paciente=paciente) if paciente else Turno.objects.none()
        # Las de pareja o familia: solo su parte y con quienes va.
        partes = ParticipanteTurno.objects.select_related(
            "turno__psicologo__config_agenda", "turno__sede__id_localidad", "turno__grupo"
        ).prefetch_related("cobros", "turno__participantes__paciente").filter(paciente=paciente)
        proximos = [
            *turnos.filter(inicio__gte=ahora).exclude(estado=Turno.ESTADO_CANCELADO),
            *partes.filter(turno__inicio__gte=ahora).exclude(turno__estado=Turno.ESTADO_CANCELADO),
        ]
        proximos.sort(key=lambda c: c.inicio)
        for turno in proximos:
            if turno.es_parte:
                tarde = ausencias.fuera_de_termino(turno.turno, ahora)
                turno.cargo_tarde = ausencias.cargo_por_faltar(turno) if tarde else None
                continue
            turno.cancelable = turno.puede_cancelar_paciente(ahora)
            turno.cargo_tarde = ausencias.cargo_por_cancelar(turno, ahora) if turno.cancelable else None
        pasados = [
            *turnos.filter(Q(inicio__lt=ahora) | Q(estado=Turno.ESTADO_CANCELADO)).order_by("-inicio")[:30],
            *partes.filter(Q(turno__inicio__lt=ahora) | Q(turno__estado=Turno.ESTADO_CANCELADO)).order_by("-turno__inicio")[:30],
        ]
        pasados = sorted(pasados, key=lambda c: c.inicio, reverse=True)[:30]
        vinculos = (
            PsicologoPaciente.objects.select_related("id_psicologo")
            .filter(id_paciente=paciente, id_estado__dsc_estado__iexact="ACTIVO", id_estado__flg_activo=True)
            if paciente
            else []
        )
        vinculos = list(vinculos)
        for vinculo in vinculos:
            vinculo.falta_aceptar = ausencias.falta_aceptar(vinculo.id_psicologo, paciente)
        facturas.agregar_facturas(proximos)
        pasados = facturas.agregar_facturas(pasados)
        pagos = []
        for config in transferencias.configuraciones_para(paciente) if paciente else ():
            maximo = cobranza.maximo_a_pagar(config.psicologo, paciente)
            if maximo:
                pagos.append({"psicologo": config.psicologo, "deuda": cobranza.deuda_de(config.psicologo, paciente)})
        context["pagos"] = pagos
        context.update({"proximos": proximos, "pasados": pasados, "vinculos": vinculos, "paciente": paciente})
        return context


class ReservarTurnoView(PacienteRequiredMixin, View):
    template_name = "agenda/reservar.html"
    DIAS_POR_PAGINA = 7

    def _get_contexto(self, request, psicologo_pk):
        paciente = self.get_logged_paciente()
        psicologo = get_object_or_404(Psicologo, pk=psicologo_pk)
        vinculo = services.vinculo_activo(psicologo, paciente) if paciente else None
        return paciente, psicologo, vinculo

    def get(self, request, psicologo_pk):
        paciente, psicologo, vinculo = self._get_contexto(request, psicologo_pk)
        if vinculo is None:
            messages.error(request, "Para reservar un turno primero tenés que estar vinculado con este psicólogo.")
            return redirect("usuario:psicologo_detail", pk=psicologo.pk)
        if ausencias.falta_aceptar(psicologo, paciente):
            return redirect("agenda:aceptar_ausencias", psicologo_pk=psicologo.pk)
        try:
            semana = max(int(request.GET.get("semana", 0)), 0)
        except ValueError:
            semana = 0
        config = ConfiguracionAgenda.para(psicologo)
        desde = timezone.localdate() + timedelta(days=semana * self.DIAS_POR_PAGINA)
        dias = services.horarios_disponibles(psicologo, desde=desde, dias=self.DIAS_POR_PAGINA)
        precio = services.precio_para(psicologo, vinculo)
        return render(
            request,
            self.template_name,
            {
                "psicologo": psicologo,
                "vinculo": vinculo,
                "config": config,
                "dias": services.horarios_con_sede(psicologo, dias),
                "semana": semana,
                "hay_mas": (semana + 1) * self.DIAS_POR_PAGINA <= config.dias_a_futuro,
                "precio": precio,
                "aumento": (
                    aumento if (aumento := precios.aumento_pendiente(psicologo)) and not vinculo.es_obra_social else None
                ),
                "precio_nuevo": precios.precio_para(psicologo, vinculo, aumento.desde) if aumento else None,
                "monto_online": config.monto_a_cobrar(precio),
                "sesiones_restantes": services.sesiones_restantes(vinculo),
            },
        )

    def post(self, request, psicologo_pk):
        paciente, psicologo, vinculo = self._get_contexto(request, psicologo_pk)
        if vinculo is None:
            raise Http404
        if ausencias.falta_aceptar(psicologo, paciente):
            return redirect("agenda:aceptar_ausencias", psicologo_pk=psicologo.pk)
        inicio = _parse_inicio(request)
        if inicio is None:
            return HttpResponseBadRequest("Horario inválido")
        try:
            turno = services.reservar_turno(
                psicologo=psicologo, paciente=paciente, inicio=inicio, reservado_por=Turno.POR_PACIENTE
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("agenda:reservar", psicologo_pk=psicologo.pk)

        if turno.estado == Turno.ESTADO_PENDIENTE_PAGO:
            try:
                return redirect(services.link_de_pago(turno))
            except (ValidationError, mp.MercadoPagoError):
                logger.exception("No se pudo generar el pago del turno %s", turno.pk)
                messages.error(
                    request,
                    "Reservamos tu horario pero no pudimos abrir Mercado Pago. Probá pagar desde Mis turnos en los próximos minutos.",
                )
                return redirect("agenda:mis_turnos")
        messages.success(request, "¡Turno confirmado! Te mandamos los datos por mail.")
        return redirect("agenda:mis_turnos")


class TurnoReprogramarPacienteView(PacienteRequiredMixin, View):
    """El paciente elige otro horario libre para un turno que ya tiene."""

    template_name = "agenda/reservar.html"
    DIAS_POR_PAGINA = ReservarTurnoView.DIAS_POR_PAGINA

    def _turno(self, pk):
        return get_object_or_404(
            Turno.objects.select_related("psicologo", "paciente"), pk=pk, paciente=self.get_logged_paciente()
        )

    def get(self, request, pk):
        turno = self._turno(pk)
        if turno.estado != Turno.ESTADO_CONFIRMADO or not turno.puede_cancelar_paciente():
            messages.error(request, "Este turno ya no se puede cambiar desde acá. Escribile a tu psicólogo por el chat.")
            return redirect("agenda:mis_turnos")
        semana = request.GET.get("semana", "0")
        semana = int(semana) if semana.isdigit() else 0
        config = ConfiguracionAgenda.para(turno.psicologo)
        return render(
            request,
            self.template_name,
            {
                "reprogramar": turno,
                "psicologo": turno.psicologo,
                "config": config,
                "dias": services.horarios_con_sede(
                    turno.psicologo,
                    services.horarios_disponibles(
                        turno.psicologo,
                        desde=timezone.localdate() + timedelta(days=semana * self.DIAS_POR_PAGINA),
                        dias=self.DIAS_POR_PAGINA,
                        excluir=turno,
                    ),
                ),
                "semana": semana,
                "hay_mas": (semana + 1) * self.DIAS_POR_PAGINA <= config.dias_a_futuro,
            },
        )

    def post(self, request, pk):
        turno = self._turno(pk)
        inicio = _parse_inicio(request)
        if inicio is None:
            return HttpResponseBadRequest("Horario inválido")
        try:
            services.reprogramar_turno(turno, inicio=inicio, por=Turno.POR_PACIENTE)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("agenda:turno_reprogramar", pk=pk)
        messages.success(request, "Listo, cambiamos tu turno. Le avisamos a tu psicólogo.")
        return redirect("agenda:mis_turnos")


class TurnoPagarView(PacienteRequiredMixin, View):
    def post(self, request, pk):
        turno = get_object_or_404(Turno, pk=pk, paciente=self.get_logged_paciente())
        try:
            return redirect(services.link_de_pago(turno))
        except (ValidationError, mp.MercadoPagoError):
            messages.error(request, "Este turno ya no tiene un pago pendiente o Mercado Pago no respondió.")
            return redirect("agenda:mis_turnos")


class TurnoCancelarPacienteView(PacienteRequiredMixin, View):
    def post(self, request, pk):
        turno = get_object_or_404(Turno, pk=pk, paciente=self.get_logged_paciente())
        try:
            services.cancelar_turno(turno, por=Turno.POR_PACIENTE, motivo=request.POST.get("motivo", ""))
            messages.success(request, "Turno cancelado. Le avisamos a tu psicólogo.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("agenda:mis_turnos")


class NoVaView(PacienteRequiredMixin, View):
    """En una sesion conjunta cada uno avisa si no puede ir. Se entera solo el psicologo."""

    va = False

    def post(self, request, pk):
        parte = get_object_or_404(ParticipanteTurno, pk=pk, paciente=self.get_logged_paciente())
        try:
            if self.va:
                services.deshacer_no_va(parte)
                messages.success(request, "Listo, le avisamos a tu psicólogo que vas.")
            else:
                services.avisar_no_va(parte)
                messages.success(request, "Listo, le avisamos a tu psicólogo que no podés ir.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("agenda:mis_turnos")


class PagoRetornoView(PacienteRequiredMixin, View):
    """Mercado Pago vuelve aca despues del pago (back_url)."""

    def get(self, request):
        turno_id = request.GET.get("turno", "")
        if not turno_id.isdigit():
            return redirect("agenda:mis_turnos")
        turno = get_object_or_404(Turno, pk=int(turno_id), paciente=self.get_logged_paciente())
        payment_id = request.GET.get("payment_id") or request.GET.get("collection_id")
        if payment_id and payment_id != "null":
            try:
                turno = services.verificar_pago(turno, payment_id)
            except mp.MercadoPagoError:
                pass
        if turno.estado == Turno.ESTADO_CONFIRMADO:
            messages.success(request, "¡Pago recibido! Tu turno está confirmado.")
        elif turno.pago_pendiente_vigente:
            messages.info(request, "Todavía no vemos el pago acreditado. Si ya pagaste, en unos minutos se confirma solo.")
        else:
            messages.error(request, "El pago no se completó y el horario se liberó. Podés reservar otro turno.")
        return redirect("agenda:mis_turnos")


@method_decorator(csrf_exempt, name="dispatch")
class WhatsAppWebhookView(View):
    """Meta avisa si el mensaje llego y si alguien respondio BAJA."""

    def get(self, request):
        clave = settings.WHATSAPP_VERIFY_TOKEN
        recibida = request.GET.get("hub.verify_token", "")
        if clave and request.GET.get("hub.mode") == "subscribe" and constant_time_compare(recibida, clave):
            return HttpResponse(request.GET.get("hub.challenge", ""), content_type="text/plain")
        return HttpResponse(status=403)

    def post(self, request):
        if not whatsapp.firma_valida(request.body, request.headers.get("X-Hub-Signature-256", "")):
            return HttpResponse(status=401)
        try:
            whatsapp.procesar_aviso(json.loads(request.body))
        except (ValueError, AttributeError, TypeError):
            logger.warning("Aviso de WhatsApp que no se entiende")
        return HttpResponse(status=200)


@method_decorator(csrf_exempt, name="dispatch")
class MercadoPagoWebhookView(View):
    """Notificaciones de Mercado Pago. Siempre responde 200 para que no reintente
    sin fin; el pago se valida consultando la API, no confiando en el aviso."""

    def post(self, request):
        turno_id = request.GET.get("turno", "")
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
        except ValueError:
            body = {}
        tipo = body.get("type") or body.get("topic") or request.GET.get("type") or request.GET.get("topic")
        data_id = (body.get("data") or {}).get("id") or request.GET.get("data.id") or request.GET.get("id")

        if tipo != "payment" or not data_id or not turno_id.isdigit():
            return HttpResponse(status=200)
        if not mp.firma_valida(
            x_signature=request.headers.get("x-signature", ""),
            x_request_id=request.headers.get("x-request-id", ""),
            data_id=request.GET.get("data.id") or data_id,
        ):
            logger.warning("Webhook de Mercado Pago con firma invalida (turno %s)", turno_id)
            return HttpResponse(status=401)

        turno = Turno.objects.filter(pk=int(turno_id)).select_related("psicologo", "paciente").first()
        if turno is not None:
            try:
                services.verificar_pago(turno, data_id)
            except mp.MercadoPagoError:
                return HttpResponse(status=500)  # que Mercado Pago reintente
        return HttpResponse(status=200)
