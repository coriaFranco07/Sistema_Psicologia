"""Alta rapida del psicologo y verificacion para aparecer en el buscador.

Con unos pocos datos el psicologo entra en el momento y usa agenda, historia y cobros con
sus propios pacientes. El titulo, el DNI y la selfie se piden solo si quiere que lo
encuentren pacientes nuevos: hasta que un administrador los aprueba, `verificado` es False.
"""

from django import forms
from django.contrib import messages
from django.contrib.auth import login
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View

from apps.avisos.services import avisar_admins
from apps.core.notifications import send_branded_email
from apps.core.views import get_estado_activo
from apps.parametro.models import Rama

from .forms import (
    FOTOS_IDENTIDAD,
    MATRICULA_FIELDS,
    AceptaTerminosMixin,
    MatriculaFormMixin,
    PsicologoPendienteForm,
    UsuarioBaseForm,
)
from .invitaciones import PsicologoActivoRequiredMixin
from .models import Psicologo, PsicologoPendiente, PsicologoRama

BACKEND = "principal.auth_backends.ActiveProfileModelBackend"


class AltaPsicologoForm(MatriculaFormMixin, AceptaTerminosMixin, UsuarioBaseForm):
    class Meta(UsuarioBaseForm.Meta):
        model = Psicologo
        fields = ["nombres", "email", "dni", *MATRICULA_FIELDS]
        labels = {"nombres": "Nombre y apellido", "email": "Correo electrónico", "dni": "DNI"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.preparar_matricula(requerida=True)
        self.fields["dni"].help_text = "Con tu DNI entrás al sistema."
        self.fields["password1"].label = "Contraseña"
        self.fields["password2"].label = "Repetí la contraseña"
        for nombre, campo in self.fields.items():
            if nombre != "acepta_terminos":
                campo.widget.attrs["class"] = "login-input"
        self.order_fields([*self.Meta.fields, "password1", "password2", "acepta_terminos"])

    def _sin_solicitud(self, campo, valor):
        if valor and PsicologoPendienteForm.get_active_solicitudes().filter(**{campo: valor}).exists():
            self.add_error(campo.split("__")[0], "Ya hay una solicitud en revisión con este dato.")

    def clean(self):
        cleaned = super().clean()
        self._sin_solicitud("email__iexact", cleaned.get("email"))
        self._sin_solicitud("dni", cleaned.get("dni"))
        return cleaned

    @transaction.atomic
    def save(self):
        psicologo = super().save(commit=False)
        psicologo.verificado = False
        self.registrar_aceptacion(psicologo)
        psicologo.save()
        self.usuario = self.save_auth_user(psicologo)
        return psicologo


class AltaPsicologoView(View):
    """Registro publico: al terminar ya queda adentro."""

    template_name = "psicologo/alta.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect("app_inicio")
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        return render(request, self.template_name, {"form": AltaPsicologoForm()})

    def post(self, request):
        form = AltaPsicologoForm(request.POST)
        if form.is_valid():
            try:
                psicologo = form.save()
            except IntegrityError:
                form.add_error(None, "Ya existe una cuenta con ese DNI o correo.")
            else:
                login(request, form.usuario, backend=BACKEND)
                self._avisar(psicologo)
                messages.success(request, "¡Listo! Tu cuenta ya funciona. Empezá cargando un paciente o tus horarios.")
                return redirect("panel_psicologo")
        return render(request, self.template_name, {"form": form})

    def _avisar(self, psicologo):
        send_branded_email(
            to_email=psicologo.email,
            subject=f"Tu cuenta en MenteClara ya está activa, {psicologo.nombres}",
            heading="Tu cuenta ya está activa",
            intro=f"Hola {psicologo.nombres}, ya podés usar la agenda, las historias clínicas y los cobros.",
            body_lines=[
                "Entrás con tu DNI y la contraseña que elegiste.",
                "Para que pacientes nuevos te encuentren en el buscador, verificá tu identidad y tu título desde tu panel.",
            ],
            footer_note="Si no creaste esta cuenta, respondé este correo y la damos de baja.",
        )
        avisar_admins("Se registró un psicólogo", reverse("usuario:psicologo_detail", args=[psicologo.pk]))


class VerificacionForm(MatriculaFormMixin, forms.ModelForm):
    ramas = forms.ModelMultipleChoiceField(
        queryset=Rama.objects.none(), label="Ramas en las que atendés", widget=forms.CheckboxSelectMultiple
    )

    class Meta:
        model = PsicologoPendiente
        fields = ["titulo", *FOTOS_IDENTIDAD, *MATRICULA_FIELDS, "sobre_mi", "foto"]
        labels = {
            "titulo": "Título en PDF",
            "dni_frente": "Foto del DNI, frente",
            "dni_dorso": "Foto del DNI, dorso",
            "foto_identidad": "Selfie sosteniendo el DNI",
            "sobre_mi": "Sobre vos",
            "foto": "Foto de perfil",
        }
        help_texts = {
            "dni_frente": "Que se lean todos los datos, sin reflejos.",
            "dni_dorso": "Que se lean todos los datos, sin reflejos.",
            "foto_identidad": "No se muestra en tu perfil.",
            "sobre_mi": "Tu experiencia y tu forma de trabajar. Lo ven los pacientes.",
            "foto": "La ven los pacientes.",
        }
        widgets = {
            "titulo": forms.FileInput(attrs={"accept": "application/pdf,.pdf"}),
            "foto": forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}),
            "sobre_mi": forms.Textarea(attrs={"rows": 4}),
            **{n: forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}) for n in FOTOS_IDENTIDAD},
        }

    def __init__(self, *args, psicologo, **kwargs):
        super().__init__(*args, **kwargs)
        self.psicologo = psicologo
        self.preparar_matricula(requerida=True)
        self.fields["ramas"].queryset = Rama.objects.filter(flg_activo=True).order_by("dsc_rama")
        for nombre in FOTOS_IDENTIDAD:
            self.fields[nombre].required = True
        self.fields["foto_identidad"].widget.attrs["capture"] = "user"
        self.fields["foto"].required = False
        self.initial.setdefault("ramas", [r.id_rama_id for r in psicologo.get_ramas_activas()])
        for nombre in (*MATRICULA_FIELDS, "sobre_mi"):
            self.initial[nombre] = self.initial.get(nombre) or getattr(psicologo, nombre)
        self.order_fields(["titulo", *FOTOS_IDENTIDAD, *MATRICULA_FIELDS, "ramas", "sobre_mi", "foto"])

    @transaction.atomic
    def save(self):
        solicitud, psicologo = super().save(commit=False), self.psicologo
        for campo in ("nombres", "email", "dni", "cuil", "fch_nacimiento"):
            setattr(solicitud, campo, getattr(psicologo, campo))
        solicitud.psicologo = psicologo
        solicitud.id_estado = PsicologoPendiente.require_estado_catalogo(PsicologoPendiente.ESTADO_PENDIENTE)
        solicitud.observacion_rechazo, solicitud.fch_resolucion = "", None
        solicitud.set_ramas_pendientes(self.cleaned_data["ramas"])
        solicitud.save()
        return solicitud


class VerificacionView(PsicologoActivoRequiredMixin, View):
    """Lo que hace falta para aparecer en el buscador de pacientes."""

    template_name = "psicologo/verificacion.html"

    def _solicitud(self):
        return PsicologoPendiente.objects.select_related("id_estado").filter(psicologo=self.get_psicologo()).first()

    def _render(self, request, solicitud, form):
        return render(request, self.template_name, {"psicologo": self.get_psicologo(), "solicitud": solicitud, "form": form})

    def get(self, request):
        solicitud = self._solicitud()
        form = None
        if not self.get_psicologo().verificado and (
            solicitud is None or solicitud.estado == PsicologoPendiente.ESTADO_RECHAZADO
        ):
            form = VerificacionForm(instance=solicitud, psicologo=self.get_psicologo())
        return self._render(request, solicitud, form)

    def post(self, request):
        psicologo, solicitud = self.get_psicologo(), self._solicitud()
        if psicologo.verificado or (solicitud and solicitud.estado != PsicologoPendiente.ESTADO_RECHAZADO):
            messages.info(request, "Ya recibimos tus datos.")
            return redirect("usuario:verificacion")
        form = VerificacionForm(request.POST, request.FILES, instance=solicitud, psicologo=psicologo)
        if not form.is_valid():
            return self._render(request, solicitud, form)
        solicitud = form.save()
        avisar_admins(
            "Un psicólogo pidió aparecer en el buscador",
            reverse("usuario:psicologo_pendiente_detail", args=[solicitud.pk]),
        )
        messages.success(request, "Recibimos tus datos. Te avisamos por mail cuando los revisemos.")
        return redirect("usuario:verificacion")


@transaction.atomic
def aprobar_verificacion(solicitud):
    """Pasa al perfil lo que mando y lo muestra en el buscador."""
    psicologo, activo = solicitud.psicologo, get_estado_activo()
    psicologo.titulo = solicitud.titulo
    psicologo.sobre_mi = solicitud.sobre_mi or psicologo.sobre_mi
    psicologo.foto = solicitud.foto or psicologo.foto
    psicologo.matricula_nro = solicitud.matricula_nro
    psicologo.matricula_provincia = solicitud.matricula_provincia
    psicologo.matricula_verificada_en = timezone.now()
    psicologo.verificado = True
    psicologo.save()
    for rama in solicitud.get_ramas_pendientes():
        PsicologoRama.objects.update_or_create(
            id_psicologo=psicologo, id_rama=rama, defaults={"id_estado": activo}
        )
    solicitud.id_estado = PsicologoPendiente.require_estado_catalogo(PsicologoPendiente.ESTADO_APROBADO)
    solicitud.fch_resolucion = timezone.now()
    solicitud.save(update_fields=["id_estado", "fch_resolucion", "fch_actualizacion"])
    return psicologo


def avisar_verificacion_aprobada(request, psicologo):
    send_branded_email(
        to_email=psicologo.email,
        subject=f"Ya aparecés en el buscador de MenteClara, {psicologo.nombres}",
        heading="Ya aparecés en el buscador",
        intro=f"Hola {psicologo.nombres}, verificamos tu identidad y tu título.",
        body_lines=[
            "Desde ahora los pacientes te pueden encontrar y mandarte una solicitud.",
            "Para que te encuentren por zona, cargá tu oficina.",
        ],
        footer_note="Gracias por formar parte de MenteClara.",
        cta_label="Ver mi perfil",
        cta_url=request.build_absolute_uri(reverse("usuario:psicologo_mi_perfil")),
    )
