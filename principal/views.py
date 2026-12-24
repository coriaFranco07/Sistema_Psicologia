from datetime import timedelta

from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.auth.views import LoginView
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.generic import RedirectView, TemplateView

from apps.agenda.models import Turno
from apps.clinica.models import Evaluacion, SolicitudCopia
from apps.usuario.models import (
    Paciente,
    Psicologo,
    PsicologoOficina,
    PsicologoPaciente,
    PsicologoPacientePendiente,
)

from .forms import LoginForm
from .auth_utils import get_panel_role_for_user


def get_logged_psicologo_for_user(user):
    if not user or not user.is_authenticated:
        return None

    username = str(user.username).strip()
    if not username.isdigit():
        return None

    return Psicologo.objects.filter(dni=int(username)).first()


def get_proximos_turnos(turnos):
    return (
        turnos.con_personas()
        .select_related("psicologo")
        .filter(estado__in=Turno.ESTADOS_ACTIVOS, fin__gte=timezone.now())
        .order_by("inicio")
    )


class StyledLoginView(LoginView):
    template_name = "registration/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = False

    def get_success_url(self):
        user = self.request.user
        panel_role = get_panel_role_for_user(user)

        # El que ya tenia cuenta entra para aceptar la invitacion de un psicologo.
        siguiente = self.get_redirect_url()
        if siguiente.startswith("/invitacion/"):
            return siguiente
        if panel_role == "admin":
            return reverse_lazy("panel_admin")
        if panel_role == "psicologo":
            return reverse_lazy("panel_psicologo")
        if panel_role == "paciente":
            return reverse_lazy("panel_paciente")
        return super().get_success_url()

    def form_valid(self, form):
        response = super().form_valid(form)
        if form.cleaned_data.get("remember_me"):
            self.request.session.set_expiry(60 * 60 * 24 * 30)
        else:
            self.request.session.set_expiry(0)
        return response


class AppInicioView(RedirectView):
    """Pantalla de arranque de la app instalada: el panel si hay sesion, si no el login."""

    def get_redirect_url(self, *args, **kwargs):
        destinos = {"admin": "panel_admin", "psicologo": "panel_psicologo", "paciente": "panel_paciente"}
        usuario = self.request.user
        rol = get_panel_role_for_user(usuario) if usuario.is_authenticated else None
        return reverse(destinos.get(rol, "login"))


class PanelAdminView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    template_name = "panel_admin.html"

    def test_func(self):
        return get_panel_role_for_user(self.request.user) == "admin"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["total_pacientes_pendientes_psicologos"] = (
            PsicologoPacientePendiente.objects.filter(
                id_estado__dsc_estado__iexact=PsicologoPacientePendiente.ESTADO_PENDIENTE
            ).count()
        )
        return context


class PanelPsicologoView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    template_name = "psicologo/panel_psicologo.html"

    def test_func(self):
        return get_panel_role_for_user(self.request.user) == "psicologo"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        psicologo = get_logged_psicologo_for_user(self.request.user)
        solicitudes_pendientes = PsicologoPacientePendiente.objects.none()
        pacientes_activos = PsicologoPaciente.objects.none()
        proximos_turnos = Turno.objects.none()
        turnos_semana = Turno.objects.none()
        consultorios = PsicologoOficina.objects.none()

        if psicologo is not None:
            solicitudes_pendientes = (
                PsicologoPacientePendiente.objects.select_related(
                    "id_paciente",
                    "id_estado",
                )
                .filter(
                    id_psicologo=psicologo,
                    id_estado__dsc_estado__iexact=PsicologoPacientePendiente.ESTADO_PENDIENTE,
                )
                .order_by("-fecha_hora", "id_paciente__nombres")
            )
            pacientes_activos = (
                PsicologoPaciente.objects.select_related("id_paciente", "id_estado")
                .filter(
                    id_psicologo=psicologo,
                    id_estado__dsc_estado__iexact="ACTIVO",
                    id_estado__flg_activo=True,
                )
                .order_by("-fecha_inicio", "id_paciente__nombres")
            )
            proximos_turnos = get_proximos_turnos(Turno.objects.filter(psicologo=psicologo))
            hoy = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
            lunes = hoy - timedelta(days=hoy.weekday())
            turnos_semana = Turno.objects.filter(
                psicologo=psicologo,
                inicio__gte=lunes,
                inicio__lt=lunes + timedelta(days=7),
            ).exclude(estado=Turno.ESTADO_CANCELADO)
            consultorios = PsicologoOficina.objects.filter(
                id_psicologo=psicologo,
                id_estado__dsc_estado__iexact="ACTIVO",
                id_estado__flg_activo=True,
            )

        context["total_pacientes_pendientes"] = solicitudes_pendientes.count()
        context["total_pacientes_activos"] = pacientes_activos.count()
        context["pacientes_pendientes_recientes"] = list(solicitudes_pendientes[:3])
        context["notificaciones_pendientes"] = list(solicitudes_pendientes[:5])
        context["proximos_turnos"] = list(proximos_turnos[:4])
        context["total_turnos_semana"] = turnos_semana.count()
        context["total_consultorios"] = consultorios.count()
        context["evaluaciones_alerta"] = [
            evaluacion
            for evaluacion in Evaluacion.objects.select_related("paciente").filter(
                psicologo=psicologo, completada_en__isnull=False, vista_en__isnull=True
            )
            if evaluacion.alerta
        ]
        context["copias_pendientes"] = SolicitudCopia.objects.select_related("historia__paciente").filter(
            historia__psicologo=psicologo, entregada_en__isnull=True
        )
        return context


class PanelPacienteView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    template_name = "paciente/panel_paciente.html"

    def test_func(self):
        return get_panel_role_for_user(self.request.user) == "paciente"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        username = str(self.request.user.username).strip()
        paciente = Paciente.objects.filter(dni=int(username)).first() if username.isdigit() else None
        proximos_turnos = Turno.objects.none()
        psicologos_vinculados = PsicologoPaciente.objects.none()

        if paciente is not None:
            proximos_turnos = get_proximos_turnos(Turno.objects.de_paciente(paciente))
            psicologos_vinculados = PsicologoPaciente.objects.filter(
                id_paciente=paciente,
                id_estado__dsc_estado__iexact="ACTIVO",
                id_estado__flg_activo=True,
            )

        proximos = list(proximos_turnos[:4])
        context["vinculos"] = list(psicologos_vinculados.select_related("id_psicologo"))
        context["total_psicologos_vinculados"] = len(context["vinculos"])
        context["total_proximos_turnos"] = proximos_turnos.count()
        context["proximos_turnos"] = proximos
        context["proximo_turno"] = proximos[0] if proximos else None
        context["turnos_sin_pagar"] = [turno for turno in proximos if turno.pago_pendiente_vigente]
        context["falta_contacto"] = paciente is not None and not paciente.emergencia_telefono
        return context
