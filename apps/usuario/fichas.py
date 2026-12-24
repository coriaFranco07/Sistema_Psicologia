"""Pacientes sin cuenta.

El psicologo carga nombre y telefono y ya usa agenda, historia y cobros. Si despues
el paciente acepta la invitacion, su cuenta se une a esa ficha sin duplicarla:
- si se registra, la misma ficha se completa con sus datos (ver invitaciones.py);
- si ya tenia cuenta, `unir_ficha` pasa todo lo cargado a esa cuenta.
"""

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View

from apps.core.views import get_estado_activo

from .invitaciones import PsicologoActivoRequiredMixin, invitar
from .models import GrupoMiembro, InvitacionPaciente, Paciente, PsicologoPaciente, sync_psicologo_paciente_activo

CAMPOS_COBERTURA = (
    "modalidad_pago", "obra_social", "nro_afiliado", "plan_cobertura", "coseguro", "precio_sesion",
    "sesiones_autorizadas", "sesiones_desde",
)
CAMPOS_CONTACTO = (
    "emergencia_nombre", "emergencia_relacion", "emergencia_telefono",
    "responsable_nombre", "responsable_dni", "responsable_relacion", "responsable_telefono",
)


class FichaPacienteForm(forms.ModelForm):
    class Meta:
        model = Paciente
        fields = ("nombres", "contacto_telefono", "contacto_email", "contacto_dni")
        labels = {"nombres": "Nombre y apellido"}
        help_texts = {
            "contacto_telefono": "Con código de área. Sirve para mandarle el recordatorio por WhatsApp.",
            "contacto_email": "Si lo cargás, le llegan las confirmaciones y los recordatorios.",
            "contacto_dni": "Solo para recibos, constancias y obras sociales.",
        }
        widgets = {
            "nombres": forms.TextInput(attrs={"autocomplete": "off", "autofocus": True}),
            "contacto_telefono": forms.TextInput(attrs={"type": "tel", "autocomplete": "off", "placeholder": "351 555 1234"}),
            "contacto_email": forms.EmailInput(attrs={"autocomplete": "off"}),
            "contacto_dni": forms.NumberInput(attrs={"placeholder": "Sin puntos"}),
        }

    def __init__(self, *args, psicologo, **kwargs):
        super().__init__(*args, **kwargs)
        self.psicologo = psicologo
        self.fields["contacto_telefono"].required = True

    def clean_nombres(self):
        return " ".join(self.cleaned_data["nombres"].split())

    def clean_contacto_telefono(self):
        telefono = self.cleaned_data["contacto_telefono"].strip()
        if sum(c.isdigit() for c in telefono) < 6:
            raise ValidationError("Revisá el teléfono: le faltan números.")
        return telefono

    def clean(self):
        datos = super().clean()
        # Solo se compara con los pacientes propios: nunca se avisa que alguien ya esta en el sistema.
        propios = Paciente.objects.filter(
            psicologo_pacientes__id_psicologo=self.psicologo,
            psicologo_pacientes__id_estado__dsc_estado__iexact="ACTIVO",
        ).exclude(pk=self.instance.pk)
        dni = datos.get("contacto_dni")
        if dni:
            repetido = next((p for p in propios if p.dni_contacto == dni), None)
            if repetido:
                self.add_error("contacto_dni", f"Ya tenés a {repetido.nombres} con ese DNI.")
        nombres, telefono = datos.get("nombres"), datos.get("contacto_telefono")
        if nombres and telefono:
            # Un telefono solo no alcanza: puede ser el de la madre de dos hermanos.
            for otro in propios.filter(nombres__iexact=nombres).select_related("datos_personales"):
                if solo_numeros(otro.telefono_contacto) == solo_numeros(telefono):
                    raise ValidationError(f"Ya tenés a {otro.nombres} con ese teléfono en Mis pacientes.")
        return datos


def solo_numeros(texto):
    return "".join(c for c in str(texto or "") if c.isdigit())


@transaction.atomic
def crear_ficha(psicologo, ficha):
    """Guarda una ficha nueva (Paciente sin DNI) y la vincula al psicologo."""
    estado = get_estado_activo()
    if estado is None:
        raise ValidationError("No hay un estado ACTIVO configurado.")
    ficha.id_estado = estado
    ficha.save()
    return sync_psicologo_paciente_activo(psicologo=psicologo, paciente=ficha)


# --- Pantallas del psicologo --------------------------------------------------

class FichaNuevaView(PsicologoActivoRequiredMixin, View):
    template_name = "paciente/ficha_form.html"

    def get(self, request):
        return render(request, self.template_name, {"form": FichaPacienteForm(psicologo=self.get_psicologo())})

    def post(self, request):
        psicologo = self.get_psicologo()
        form = FichaPacienteForm(request.POST, psicologo=psicologo)
        if form.is_valid():
            try:
                vinculo = crear_ficha(psicologo, form.save(commit=False))
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(
                    request, f"Agregaste a {vinculo.id_paciente.nombres}. Ya podés agendarle turnos y escribir su historia."
                )
                if "agendar" in request.POST:
                    return redirect(f"{reverse('agenda:turno_nuevo')}?vinculo={vinculo.pk}")
                return redirect("usuario:psicologo_paciente_list")
        return render(request, self.template_name, {"form": form})


class _FichaPropiaView(PsicologoActivoRequiredMixin, View):
    """Solo fichas sin cuenta con vinculo activo: con cuenta, los datos son del paciente."""

    def get_ficha(self, pk):
        vinculo = get_object_or_404(
            PsicologoPaciente.objects.select_related("id_paciente"),
            id_paciente_id=pk,
            id_paciente__dni__isnull=True,
            id_psicologo=self.get_psicologo(),
            id_estado__dsc_estado__iexact="ACTIVO",
            id_estado__flg_activo=True,
        )
        return vinculo.id_paciente


class FichaEditarView(_FichaPropiaView):
    template_name = "paciente/ficha_form.html"

    def get(self, request, pk):
        ficha = self.get_ficha(pk)
        form = FichaPacienteForm(instance=ficha, psicologo=self.get_psicologo())
        return render(request, self.template_name, {"form": form, "ficha": ficha})

    def post(self, request, pk):
        ficha = self.get_ficha(pk)
        form = FichaPacienteForm(request.POST, instance=ficha, psicologo=self.get_psicologo())
        if form.is_valid():
            form.save()
            messages.success(request, "Datos guardados.")
            return redirect("usuario:paciente_detail", pk=pk)
        return render(request, self.template_name, {"form": form, "ficha": ficha})


class FichaInvitarView(_FichaPropiaView):
    """Un link personal que une la cuenta nueva a esta ficha."""

    def post(self, request, pk):
        ficha = self.get_ficha(pk)
        # Un solo link vivo por ficha.
        ficha.invitaciones.filter(fch_uso__isnull=True).update(revocada=True)
        invitacion = invitar(request, self.get_psicologo(), email=ficha.contacto_email, ficha=ficha)
        return redirect(f"{reverse('usuario:psicologo_invitaciones')}?nueva={invitacion.pk}")


# --- Union de la ficha con una cuenta que ya existia ----------------------------

@transaction.atomic
def unir_ficha(ficha, cuenta):
    """Pasa todo lo cargado en la ficha a la cuenta del paciente y borra la ficha."""
    from apps.clinica.services import unir_historias

    if not ficha.sin_cuenta or cuenta.sin_cuenta:
        raise ValidationError("Solo se puede unir una ficha sin cuenta con una cuenta.")

    for vinculo in ficha.psicologo_pacientes.select_related("id_psicologo"):
        _unir_vinculo(vinculo, cuenta)
    unir_historias(ficha, cuenta)

    # El resto (turnos, pagos, invitaciones y lo que se agregue despues) solo cambia de paciente.
    for relacion in Paciente._meta.related_objects:
        if relacion.one_to_many:
            relacion.related_model._base_manager.filter(**{relacion.field.name: ficha}).update(
                **{relacion.field.name: cuenta}
            )

    completar = [c for c in CAMPOS_CONTACTO if getattr(ficha, c) and not getattr(cuenta, c)]
    for campo in completar:
        setattr(cuenta, campo, getattr(ficha, campo))
    if completar:
        cuenta.save(update_fields=[*completar, "fch_actualizacion"])
    ficha.delete()
    return cuenta


def _unir_vinculo(vinculo, cuenta):
    existente = PsicologoPaciente.objects.filter(id_psicologo=vinculo.id_psicologo, id_paciente=cuenta).first()
    if existente is None:
        vinculo.id_paciente = cuenta
        vinculo.save(update_fields=["id_paciente"])
        return
    # Ya habian trabajado juntos: queda un solo vinculo, activo, con la cobertura mas nueva.
    if vinculo.modalidad_pago != PsicologoPaciente.MODALIDAD_PARTICULAR or existente.fecha_fin is not None:
        for campo in CAMPOS_COBERTURA:
            setattr(existente, campo, getattr(vinculo, campo))
    existente.id_estado = vinculo.id_estado
    existente.fecha_inicio = min(existente.fecha_inicio, vinculo.fecha_inicio)
    existente.fecha_fin = vinculo.fecha_fin
    existente.save()
    vinculo.delete()


def validar_misma_persona(ficha, cuenta):
    """Dos personas pueden compartir el celular: que una no se quede con la historia de la otra."""
    if ficha.contacto_dni and ficha.contacto_dni != cuenta.dni:
        raise ValidationError(
            "El DNI de esta invitación no es el de tu cuenta. Si es para otra persona, cerrá tu sesión y que la abra "
            "desde la suya. Si es para vos, pedile a tu psicólogo que revise el DNI que cargó."
        )
    if GrupoMiembro.objects.filter(paciente=cuenta, grupo__in=ficha.grupos.values("grupo")).exists():
        raise ValidationError(
            "Esta invitación es para otra persona. Cerrá tu sesión y abrila desde la cuenta que corresponde."
        )


def aceptar_con_cuenta(invitacion, cuenta):
    """Une la invitacion (y su ficha, si tiene) a una cuenta que ya existia.
    Devuelve False si el link ya se uso; ValidationError si es de otra persona."""
    with transaction.atomic():
        # Antes de marcarla usada, asi el link le sigue sirviendo a quien corresponde.
        if invitacion.ficha is not None:
            validar_misma_persona(invitacion.ficha, cuenta)
        if not invitacion.marcar_usada(cuenta):
            return False
        psicologo = invitacion.id_psicologo
        if invitacion.ficha is not None:
            unir_ficha(invitacion.ficha, cuenta)
        activo = PsicologoPaciente.objects.filter(
            id_psicologo=psicologo, id_paciente=cuenta, id_estado__dsc_estado__iexact="ACTIVO"
        ).exists()
        if not activo:
            sync_psicologo_paciente_activo(psicologo=psicologo, paciente=cuenta)
    return True
