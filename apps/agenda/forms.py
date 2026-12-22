from datetime import datetime

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.usuario.models import Psicologo, PsicologoPaciente

from .models import MODALIDAD_CHOICES, ConfiguracionAgenda, FranjaHoraria, Turno


class ValorSesionForm(forms.ModelForm):
    """Precio de la sesion, editable desde Mis horarios y cobro."""

    class Meta:
        model = Psicologo
        fields = ["valor_sesion_base"]
        widgets = {
            "valor_sesion_base": forms.NumberInput(
                attrs={"class": "app-input", "min": "0", "step": "100", "placeholder": "Ej: 30000"}
            )
        }


class ConfiguracionAgendaForm(forms.ModelForm):
    class Meta:
        model = ConfiguracionAgenda
        fields = [
            "duracion_minutos",
            "anticipacion_horas",
            "dias_a_futuro",
            "cancelacion_horas",
            "recordatorio_horas",
            "modo_cobro",
            "porcentaje_sena",
        ]
        widgets = {
            name: forms.NumberInput(attrs={"class": "app-input", "min": "0"})
            for name in (
                "duracion_minutos",
                "anticipacion_horas",
                "dias_a_futuro",
                "cancelacion_horas",
                "recordatorio_horas",
                "porcentaje_sena",
            )
        }
        widgets["modo_cobro"] = forms.Select(attrs={"class": "app-select"})

    CAMPOS_COBRO = ("modo_cobro", "porcentaje_sena")

    def __init__(self, *args, seccion=None, **kwargs):
        """seccion='cobros' deja solo los campos de cobro; 'reglas', el resto; None, todos."""
        super().__init__(*args, **kwargs)
        if seccion == "cobros":
            for name in [n for n in self.fields if n not in self.CAMPOS_COBRO]:
                del self.fields[name]
        elif seccion == "reglas":
            for name in self.CAMPOS_COBRO:
                self.fields.pop(name, None)

    def clean(self):
        cleaned = super().clean()
        modo = cleaned.get("modo_cobro")
        if modo and modo != ConfiguracionAgenda.COBRO_NINGUNO:
            if not self.instance.mp_conectado:
                self.add_error("modo_cobro", "Para cobrar online primero conectá tu cuenta de Mercado Pago.")
            elif not self.instance.psicologo.valor_sesion_base:
                self.add_error("modo_cobro", "Cargá el valor de tu sesión (arriba, en Cobros) para poder cobrar online.")
        return cleaned


class FranjaHorariaForm(forms.ModelForm):
    class Meta:
        model = FranjaHoraria
        fields = ["dia_semana", "hora_inicio", "hora_fin", "modalidad"]
        widgets = {
            "dia_semana": forms.Select(attrs={"class": "app-select"}),
            "hora_inicio": forms.TimeInput(attrs={"class": "app-input", "type": "time"}, format="%H:%M"),
            "hora_fin": forms.TimeInput(attrs={"class": "app-input", "type": "time"}, format="%H:%M"),
            "modalidad": forms.Select(attrs={"class": "app-select"}),
        }

    def __init__(self, *args, psicologo=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.psicologo = psicologo

    def clean(self):
        cleaned = super().clean()
        dia, inicio, fin = cleaned.get("dia_semana"), cleaned.get("hora_inicio"), cleaned.get("hora_fin")
        if dia is not None and inicio and fin and self.psicologo is not None:
            if fin <= inicio:
                raise ValidationError("La hora de fin tiene que ser posterior a la de inicio.")
            superpuestas = FranjaHoraria.objects.filter(
                psicologo=self.psicologo, dia_semana=dia, activa=True, hora_inicio__lt=fin, hora_fin__gt=inicio
            )
            if self.instance.pk:
                superpuestas = superpuestas.exclude(pk=self.instance.pk)
            if superpuestas.exists():
                raise ValidationError("Se superpone con otra franja que ya tenés ese día.")
        return cleaned

    def save(self, commit=True):
        franja = super().save(commit=False)
        franja.psicologo = self.psicologo
        if commit:
            franja.save()
        return franja


class TurnoPsicologoForm(forms.Form):
    vinculo = forms.ModelChoiceField(
        queryset=PsicologoPaciente.objects.none(),
        label="Paciente",
        widget=forms.Select(attrs={"class": "app-select"}),
    )
    fecha = forms.DateField(label="Fecha", widget=forms.DateInput(attrs={"class": "app-input", "type": "date"}))
    hora = forms.TimeField(label="Hora", widget=forms.TimeInput(attrs={"class": "app-input", "type": "time"}))
    modalidad = forms.ChoiceField(
        choices=MODALIDAD_CHOICES, label="Modalidad", widget=forms.Select(attrs={"class": "app-select"})
    )

    def __init__(self, *args, psicologo=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vinculo"].queryset = (
            PsicologoPaciente.objects.select_related("id_paciente")
            .filter(
                id_psicologo=psicologo,
                id_estado__dsc_estado__iexact="ACTIVO",
                id_estado__flg_activo=True,
            )
            .order_by("id_paciente__nombres")
        )
        self.fields["vinculo"].label_from_instance = lambda vinculo: vinculo.id_paciente.nombres

    def get_inicio(self):
        return timezone.make_aware(
            datetime.combine(self.cleaned_data["fecha"], self.cleaned_data["hora"]),
            timezone.get_current_timezone(),
        )


class PagoExternoForm(forms.Form):
    medio = forms.ChoiceField(choices=Turno.MEDIO_CHOICES)
