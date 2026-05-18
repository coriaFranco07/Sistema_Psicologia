from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.auth.views import LoginView
from django.urls import reverse_lazy
from django.views.generic import TemplateView

from apps.usuario.models import Psicologo, PsicologoPaciente, PsicologoPacientePendiente

from .forms import LoginForm
from .auth_utils import get_panel_role_for_user


def get_logged_psicologo_for_user(user):
    if not user or not user.is_authenticated:
        return None

    username = str(user.username).strip()
    if not username.isdigit():
        return None

    return Psicologo.objects.filter(dni=int(username)).first()


class StyledLoginView(LoginView):
    template_name = "registration/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = False

    def get_success_url(self):
        user = self.request.user
        panel_role = get_panel_role_for_user(user)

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

        context["total_pacientes_pendientes"] = solicitudes_pendientes.count()
        context["total_pacientes_activos"] = pacientes_activos.count()
        context["pacientes_pendientes_recientes"] = list(solicitudes_pendientes[:3])
        context["notificaciones_pendientes"] = list(solicitudes_pendientes[:5])
        return context


class PanelPacienteView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    template_name = "paciente/panel_paciente.html"

    def test_func(self):
        return get_panel_role_for_user(self.request.user) == "paciente"
