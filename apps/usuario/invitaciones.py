"""Invitacion de pacientes por link.

Flujo: el psicologo genera un link (y opcionalmente lo manda por email o
WhatsApp); el paciente se registra con ese link, queda dado de alta sin
aprobacion de un administrador y vinculado de inmediato a ese psicologo.
"""

from urllib.parse import quote

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.views import View

from apps.avisos.services import avisar_persona
from apps.agenda.whatsapp import normalizar_telefono
from apps.core.notifications import send_patient_invitation_email
from principal.auth_utils import get_panel_role_for_user

from .forms import DatosPersonalesSolicitudForm, PacientePendienteForm
from .models import InvitacionPaciente, Paciente, Psicologo, sync_psicologo_paciente_activo
from .views import PacienteCreateView, crear_paciente_desde_solicitud


class InvitacionForm(forms.Form):
    email = forms.EmailField(
        required=False,
        max_length=254,
        label="Email del paciente (opcional)",
        widget=forms.EmailInput(attrs={"placeholder": "paciente@email.com", "autocomplete": "off"}),
    )


class PsicologoActivoRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Solo un psicologo con perfil ACTIVO (el staff no invita en nombre de nadie)."""

    def get_psicologo(self):
        if not hasattr(self, "_psicologo"):
            user = self.request.user
            self._psicologo = None
            if str(user.username).isdigit() and get_panel_role_for_user(user) == "psicologo":
                self._psicologo = (
                    Psicologo.objects.select_related("id_estado")
                    .filter(dni=int(user.username))
                    .first()
                )
        return self._psicologo

    def test_func(self):
        psicologo = self.get_psicologo()
        if psicologo is None:
            return False
        estado = psicologo.id_estado
        return bool(estado and estado.dsc_estado.upper() == "ACTIVO" and estado.flg_activo)


def build_invite_url(request, invitacion):
    return request.build_absolute_uri(
        reverse("usuario:invitacion_registro", kwargs={"token": invitacion.token})
    )


def invitar(request, psicologo, *, email="", ficha=None):
    """Crea el link, lo manda por mail si hay direccion y deja el mensaje en pantalla."""
    invitacion = InvitacionPaciente.crear(psicologo=psicologo, email_destino=email, ficha=ficha)
    if not invitacion.email_destino:
        messages.success(request, "Link creado. Copialo o compartilo por WhatsApp.")
        return invitacion
    enviado = send_patient_invitation_email(
        to_email=invitacion.email_destino,
        psychologist_name=psicologo.nombres,
        invite_url=build_invite_url(request, invitacion),
        dias_vigencia=InvitacionPaciente.DIAS_VIGENCIA,
    )
    if enviado:
        messages.success(request, f"Invitación enviada a {invitacion.email_destino}.")
    else:
        messages.warning(request, "Creamos el link, pero no pudimos enviar el email. Copialo y mandalo vos.")
    return invitacion


class PsicologoInvitacionesView(PsicologoActivoRequiredMixin, View):
    template_name = "psicologo/invitaciones.html"

    def get_context(self, request, form):
        psicologo = self.get_psicologo()
        invitaciones = list(psicologo.invitaciones_pacientes.select_related("paciente", "ficha")[:30])
        nueva_id = request.GET.get("nueva")
        for invitacion in invitaciones:
            invitacion.url = build_invite_url(request, invitacion)
            numero = normalizar_telefono(invitacion.ficha.contacto_telefono) if invitacion.ficha else ""
            invitacion.whatsapp_url = f"https://wa.me/{numero}?text=" + quote(
                f"Hola! Te invito a registrarte en MenteClara para que trabajemos juntos: {invitacion.url}"
            )
            invitacion.es_nueva = nueva_id == str(invitacion.pk)
            invitacion.activa = invitacion.estado == "Pendiente"
        return {
            "form": form,
            "psicologo": psicologo,
            "invitaciones": invitaciones,
            "dias_vigencia": InvitacionPaciente.DIAS_VIGENCIA,
        }

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self.get_context(request, InvitacionForm()))

    def post(self, request, *args, **kwargs):
        form = InvitacionForm(request.POST)
        if not form.is_valid():
            return render(request, self.template_name, self.get_context(request, form))

        invitacion = invitar(request, self.get_psicologo(), email=form.cleaned_data["email"])
        return redirect(f"{reverse('usuario:psicologo_invitaciones')}?nueva={invitacion.pk}")


class PsicologoInvitacionRevocarView(PsicologoActivoRequiredMixin, View):
    def post(self, request, pk, *args, **kwargs):
        invitacion = get_object_or_404(
            InvitacionPaciente, pk=pk, id_psicologo=self.get_psicologo()
        )
        if invitacion.estado == "Pendiente":
            invitacion.revocada = True
            invitacion.save(update_fields=["revocada"])
            messages.success(request, "Invitación revocada: el link ya no funciona.")
        return redirect("usuario:psicologo_invitaciones")


class InvitacionInvalidaMixin:
    def render_invalida(self, request):
        return render(request, "paciente/invitacion_invalida.html", status=410)


class PacienteInvitacionRegistroView(InvitacionInvalidaMixin, PacienteCreateView):
    """Registro publico de un paciente a traves del link de un psicologo."""

    success_url = reverse_lazy("panel_paciente")

    def dispatch(self, request, *args, **kwargs):
        self.invitacion = InvitacionPaciente.vigente_por_token(kwargs["token"])
        if self.invitacion is None:
            return self.render_invalida(request)
        return super().dispatch(request, *args, **kwargs)

    def get_context(self, form, datos_form, paciente):
        context = super().get_context(form, datos_form, paciente)
        context["invitacion"] = self.invitacion
        context["psicologo_invitante"] = self.invitacion.id_psicologo
        context["cancel_url"] = reverse("home")
        return context

    def get(self, request, *args, **kwargs):
        ficha = self.invitacion.ficha
        form = PacientePendienteForm(
            initial={"email": self.invitacion.email_destino, "nombres": ficha.nombres if ficha else ""}
        )
        datos_form = DatosPersonalesSolicitudForm(
            initial={"telefono": ficha.contacto_telefono if ficha else ""}
        )
        return render(request, self.template_name, self.get_context(form, datos_form, None))

    def post(self, request, *args, **kwargs):
        form = PacientePendienteForm(request.POST, request.FILES)
        datos_form = DatosPersonalesSolicitudForm(request.POST)

        if not (form.is_valid() and datos_form.is_valid()):
            return render(request, self.template_name, self.get_context(form, datos_form, None))

        try:
            with transaction.atomic():
                solicitud = form.save(commit=False)
                for field_name, value in datos_form.cleaned_data.items():
                    setattr(solicitud, field_name, value)
                solicitud.save()
                paciente = crear_paciente_desde_solicitud(solicitud, ficha=self.invitacion.ficha)
                if not self.invitacion.marcar_usada(paciente):
                    # Otro registro consumio el link primero: deshacemos todo.
                    raise _InvitacionYaUsada()
                if self.invitacion.ficha is None:  # la ficha ya estaba vinculada
                    sync_psicologo_paciente_activo(
                        psicologo=self.invitacion.id_psicologo, paciente=paciente
                    )
        except _InvitacionYaUsada:
            return self.render_invalida(request)
        except IntegrityError:
            form.add_error(None, "Ya existe una cuenta con ese DNI, CUIL o email.")
            return render(request, self.template_name, self.get_context(form, datos_form, None))

        avisar_persona(
            self.invitacion.id_psicologo,
            f"{paciente.nombres} aceptó tu invitación",
            reverse("usuario:psicologo_paciente_list"),
        )
        user = get_user_model().objects.get(username=str(paciente.dni))
        login(request, user, backend="principal.auth_backends.ActiveProfileModelBackend")
        messages.success(
            request,
            f"¡Listo! Tu cuenta está creada y ya estás vinculado con {self.invitacion.id_psicologo.nombres}.",
        )
        return redirect(self.success_url)


class InvitacionAceptarView(InvitacionInvalidaMixin, LoginRequiredMixin, View):
    """Para el que ya tenia cuenta (por ejemplo, con otro psicologo): entra y acepta."""

    def dispatch(self, request, *args, **kwargs):
        self.invitacion = InvitacionPaciente.vigente_por_token(kwargs["token"])
        if self.invitacion is None:
            return self.render_invalida(request)
        return super().dispatch(request, *args, **kwargs)

    def get_cuenta(self):
        if get_panel_role_for_user(self.request.user) != "paciente":
            return None
        return Paciente.objects.filter(dni=int(self.request.user.username)).first()

    def _render(self, cuenta, error=""):
        return render(
            self.request,
            "paciente/invitacion_aceptar.html",
            {
                "psicologo": self.invitacion.id_psicologo, "cuenta": cuenta, "invitacion": self.invitacion,
                "ficha": self.invitacion.ficha, "error": error,
            },
        )

    def get(self, request, token):
        return self._render(self.get_cuenta())

    def post(self, request, token):
        from .fichas import aceptar_con_cuenta

        cuenta = self.get_cuenta()
        if cuenta is None:
            return self._render(None)
        try:
            if not aceptar_con_cuenta(self.invitacion, cuenta):
                return self.render_invalida(request)
        except ValidationError as exc:
            return self._render(cuenta, " ".join(exc.messages))
        avisar_persona(
            self.invitacion.id_psicologo,
            f"{cuenta.nombres} aceptó tu invitación",
            reverse("usuario:psicologo_paciente_list"),
        )
        messages.success(request, f"¡Listo! Ya estás vinculado con {self.invitacion.id_psicologo.nombres}.")
        return redirect("panel_paciente")


class _InvitacionYaUsada(Exception):
    pass
