from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.agenda.models import MODALIDAD_CHOICES

from . import evaluaciones
from .models import Consentimiento, HistoriaClinica


class FichaClinicaForm(forms.ModelForm):
    class Meta:
        model = HistoriaClinica
        fields = list(HistoriaClinica.CAMPOS)
        widgets = {campo: forms.Textarea(attrs={"rows": 5}) for campo in HistoriaClinica.CAMPOS}


class NotaForm(forms.Form):
    fecha = forms.DateTimeField(
        label="Fecha y hora de la sesión",
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )
    modalidad = forms.ChoiceField(choices=MODALIDAD_CHOICES, label="Modalidad")
    texto = forms.CharField(
        label="Qué trabajaron en la sesión",
        max_length=50000,
        widget=forms.Textarea(attrs={"rows": 14, "autocomplete": "off"}),
    )


class NotaCorreccionForm(forms.Form):
    texto = forms.CharField(
        label="Nota corregida", max_length=50000, widget=forms.Textarea(attrs={"rows": 14, "autocomplete": "off"})
    )
    motivo = forms.CharField(
        label="Por qué la corregís", max_length=200, help_text="Queda guardado junto con la versión anterior."
    )


class PedirEvaluacionForm(forms.Form):
    tipo = forms.ChoiceField(choices=evaluaciones.CHOICES, label="Cuestionario")


class ConsentimientoForm(forms.ModelForm):
    acepto = forms.BooleanField(
        label="Leí el consentimiento, pude hacer preguntas y lo acepto.",
        error_messages={"required": "Marcá la casilla para aceptar el consentimiento."},
    )

    class Meta:
        model = Consentimiento
        fields = ["firmante_nombre", "firmante_dni", "responsable_relacion"]

    def __init__(self, *args, paciente, **kwargs):
        self.paciente = paciente
        if paciente.es_menor:
            inicial = {
                "firmante_nombre": paciente.responsable_nombre,
                "firmante_dni": paciente.responsable_dni,
                "responsable_relacion": paciente.responsable_relacion,
            }
        else:
            inicial = {"firmante_nombre": paciente.nombres, "firmante_dni": paciente.dni}
        super().__init__(*args, initial=inicial, **kwargs)
        self.fields["responsable_relacion"].required = paciente.es_menor

    def clean_firmante_dni(self):
        dni = self.cleaned_data["firmante_dni"]
        if not 1_000_000 <= dni <= 99_999_999:
            raise ValidationError("El DNI tiene que tener 7 u 8 números.")
        return dni

    def clean(self):
        datos = super().clean()
        dni, relacion = datos.get("firmante_dni"), datos.get("responsable_relacion")
        if dni and self.paciente.es_menor and dni == self.paciente.dni:
            self.add_error("firmante_dni", "Tiene que firmar el adulto responsable, con su DNI.")
        if dni and dni != self.paciente.dni and not relacion:
            self.add_error("responsable_relacion", "Si firma otra persona, indicá la relación con el paciente.")
        return datos


class EvaluacionForm(forms.Form):
    def __init__(self, *args, cuestionario, **kwargs):
        super().__init__(*args, **kwargs)
        self.cuestionario = cuestionario
        for i, pregunta in enumerate(cuestionario.preguntas):
            self.fields[f"p{i}"] = forms.TypedChoiceField(
                label=pregunta,
                choices=evaluaciones.OPCIONES,
                coerce=int,
                widget=forms.RadioSelect,
                error_messages={"required": "Falta responder esta pregunta."},
            )

    @property
    def respuestas(self):
        return [self.cleaned_data[f"p{i}"] for i in range(len(self.cuestionario.preguntas))]


def ahora_local():
    return timezone.localtime().replace(second=0, microsecond=0)
