import csv
import json
import logging
import secrets
from collections import OrderedDict
from datetime import date, datetime, timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import TemplateView

from apps.usuario.invitaciones import PsicologoActivoRequiredMixin
from apps.usuario.models import Psicologo, PsicologoPaciente
from apps.usuario.views import PacienteRequiredMixin

from . import mercadopago as mp
from . import services
from .forms import (
    CobroForm,
    FranjaHorariaForm,
    PagoExternoForm,
    ReglasAgendaForm,
    TurnoPsicologoForm,
    ValorSesionForm,
)
from .models import ConfiguracionAgenda, FranjaHoraria, Turno

logger = logging.getLogger(__name__)


def _parse_mes(valor):
    """'2026-12' -> date(2026, 12, 1). Por defecto, el mes actual."""
    try:
        anio, mes = (int(x) for x in (valor or "").split("-"))
        return date(anio, mes, 1)
    except (TypeError, ValueError):
        hoy = timezone.localdate()
        return date(hoy.year, hoy.month, 1)


def _rango_mes(primero):
    siguiente = date(primero.year + (primero.month == 12), primero.month % 12 + 1, 1)
    return primero, siguiente


# =========================================================================
# Psicologo
# =========================================================================

class AgendaView(PsicologoActivoRequiredMixin, TemplateView):
    template_name = "agenda/agenda.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        psicologo = self.get_psicologo()
        services.liberar_reservas_vencidas()
        ahora = timezone.now()
        config = ConfiguracionAgenda.para(psicologo)

        proximos = (
            Turno.objects.select_related("paciente")
            .filter(psicologo=psicologo, inicio__gte=ahora - timedelta(hours=2))
            .exclude(estado=Turno.ESTADO_CANCELADO)
            .order_by("inicio")[:200]
        )
        por_dia = OrderedDict()
        for turno in proximos:
            por_dia.setdefault(timezone.localtime(turno.inicio).date(), []).append(turno)

        sin_marcar = (
            Turno.objects.select_related("paciente")
            .filter(psicologo=psicologo, estado=Turno.ESTADO_CONFIRMADO, inicio__lt=ahora)
            .order_by("-inicio")[:50]
        )
        a_devolver = Turno.objects.select_related("paciente").filter(
            psicologo=psicologo, estado=Turno.ESTADO_CANCELADO, pago_estado=Turno.PAGO_ONLINE
        )

        context.update(
            {
                "psicologo": psicologo,
                "config": config,
                "turnos_por_dia": list(por_dia.items()),
                "sin_marcar": sin_marcar,
                "a_devolver": a_devolver,
                "tiene_franjas": FranjaHoraria.objects.filter(psicologo=psicologo, activa=True).exists(),
                "medios_pago": Turno.MEDIO_CHOICES,
                "hoy": timezone.localdate(),
            }
        )
        return context


class DisponibilidadView(PsicologoActivoRequiredMixin, View):
    """Direccion vieja (Mis horarios y cobro): ahora cada cosa tiene su pantalla."""

    def get(self, request):
        return redirect("agenda:horarios")


class HorariosView(PsicologoActivoRequiredMixin, View):
    template_name = "agenda/horarios.html"

    def _render(self, request, franja_form):
        psicologo = self.get_psicologo()
        return render(
            request,
            self.template_name,
            {
                "psicologo": psicologo,
                "config": ConfiguracionAgenda.para(psicologo),
                "franja_form": franja_form,
                "franjas": FranjaHoraria.objects.filter(psicologo=psicologo, activa=True),
            },
        )

    def get(self, request):
        return self._render(request, FranjaHorariaForm(psicologo=self.get_psicologo()))

    def post(self, request):
        franja_form = FranjaHorariaForm(request.POST, psicologo=self.get_psicologo())
        if franja_form.is_valid():
            franja_form.save()
            messages.success(request, "Horario agregado.")
            return redirect("agenda:horarios")
        return self._render(request, franja_form)


class CobrosView(PsicologoActivoRequiredMixin, View):
    template_name = "agenda/cobros.html"

    def _render(self, request, valor_form=None, cobro_form=None):
        psicologo = self.get_psicologo()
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
            },
        )

    def get(self, request):
        return self._render(request)

    def post(self, request):
        psicologo = self.get_psicologo()
        if request.POST.get("accion") == "valor":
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


class ReglasAgendaView(PsicologoActivoRequiredMixin, View):
    template_name = "agenda/reglas.html"

    def _render(self, request, form):
        return render(request, self.template_name, {"psicologo": self.get_psicologo(), "form": form})

    def get(self, request):
        return self._render(request, ReglasAgendaForm(instance=ConfiguracionAgenda.para(self.get_psicologo())))

    def post(self, request):
        form = ReglasAgendaForm(request.POST, instance=ConfiguracionAgenda.para(self.get_psicologo()))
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
        initial = {}
        vinculo = request.GET.get("vinculo", "")
        if vinculo.isdigit():
            initial["vinculo"] = int(vinculo)
        form = TurnoPsicologoForm(psicologo=psicologo, initial=initial)
        return render(request, self.template_name, {"form": form, "psicologo": psicologo})

    def post(self, request):
        psicologo = self.get_psicologo()
        form = TurnoPsicologoForm(request.POST, psicologo=psicologo)
        if form.is_valid():
            try:
                services.reservar_turno(
                    psicologo=psicologo,
                    paciente=form.cleaned_data["vinculo"].id_paciente,
                    inicio=form.get_inicio(),
                    reservado_por=Turno.POR_PSICOLOGO,
                    modalidad=form.cleaned_data["modalidad"],
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Turno agendado. Le avisamos al paciente por mail.")
                return redirect("agenda:agenda")
        return render(request, self.template_name, {"form": form, "psicologo": psicologo})


class _TurnoPsicologoAccionView(PsicologoActivoRequiredMixin, View):
    def get_turno(self, pk):
        return get_object_or_404(Turno.objects.select_related("paciente", "psicologo"), pk=pk, psicologo=self.get_psicologo())


class TurnoCancelarPsicologoView(_TurnoPsicologoAccionView):
    def post(self, request, pk):
        turno = self.get_turno(pk)
        try:
            services.cancelar_turno(turno, por=Turno.POR_PSICOLOGO, motivo=request.POST.get("motivo", ""))
            messages.success(request, "Turno cancelado. Le avisamos al paciente por mail.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("agenda:agenda")


class TurnoAsistenciaView(_TurnoPsicologoAccionView):
    def post(self, request, pk):
        turno = self.get_turno(pk)
        estado = request.POST.get("estado", "")
        try:
            services.marcar_asistencia(turno, estado=estado)
            messages.success(request, "Asistencia registrada.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("agenda:agenda")


class TurnoPagoExternoView(_TurnoPsicologoAccionView):
    def post(self, request, pk):
        turno = self.get_turno(pk)
        form = PagoExternoForm(request.POST)
        try:
            if not form.is_valid():
                raise ValidationError("Elegí cómo te pagó.")
            services.registrar_pago_externo(turno, medio=form.cleaned_data["medio"])
            messages.success(request, "Pago registrado.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("agenda:agenda")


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
                            v.id_paciente.dni,
                            v.nro_afiliado,
                            v.plan_cobertura,
                            len(fila["fechas"]),
                            ", ".join(f"{f:%d/%m}" for f in fila["fechas"]),
                        ]
                    )
            return response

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
        turnos = Turno.objects.filter(
            psicologo=vinculo.id_psicologo,
            paciente=vinculo.id_paciente,
            estado=Turno.ESTADO_REALIZADO,
            inicio__date__gte=primero,
            inicio__date__lt=siguiente,
        ).order_by("inicio")
        return render(
            request,
            self.template_name,
            {
                "vinculo": vinculo,
                "psicologo": vinculo.id_psicologo,
                "paciente": vinculo.id_paciente,
                "mes": primero,
                "turnos": turnos,
                "emitida": timezone.localdate(),
            },
        )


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
        turnos = Turno.objects.select_related("psicologo").filter(paciente=paciente) if paciente else Turno.objects.none()
        proximos = list(turnos.filter(inicio__gte=ahora).exclude(estado=Turno.ESTADO_CANCELADO).order_by("inicio"))
        for turno in proximos:
            turno.cancelable = turno.puede_cancelar_paciente(ahora)
        pasados = turnos.filter(Q(inicio__lt=ahora) | Q(estado=Turno.ESTADO_CANCELADO)).order_by("-inicio")[:30]
        vinculos = (
            PsicologoPaciente.objects.select_related("id_psicologo")
            .filter(id_paciente=paciente, id_estado__dsc_estado__iexact="ACTIVO", id_estado__flg_activo=True)
            if paciente
            else []
        )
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
                "dias": dias,
                "semana": semana,
                "hay_mas": (semana + 1) * self.DIAS_POR_PAGINA <= config.dias_a_futuro,
                "precio": precio,
                "monto_online": config.monto_a_cobrar(precio),
                "sesiones_restantes": services.sesiones_restantes(vinculo),
            },
        )

    def post(self, request, psicologo_pk):
        paciente, psicologo, vinculo = self._get_contexto(request, psicologo_pk)
        if vinculo is None:
            raise Http404
        try:
            inicio = datetime.fromisoformat(request.POST.get("inicio", ""))
            if timezone.is_naive(inicio):
                inicio = timezone.make_aware(inicio, timezone.get_current_timezone())
        except ValueError:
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
