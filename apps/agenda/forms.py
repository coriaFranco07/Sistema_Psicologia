from datetime import datetime, time, timedelta
from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.chat.services import validar_adjunto
from apps.usuario.models import Grupo, Paciente, Psicologo, PsicologoOficina, PsicologoPaciente

from .cobranza import pesos
from .facturas import cuit_valido
from .models import (
    MODALIDAD_CHOICES,
    MODALIDAD_PRESENCIAL,
    BloqueoAgenda,
    ConfiguracionAgenda,
    DatosFacturacion,
    Factura,
    FranjaHoraria,
    Turno,
)
from .transferencias import limpiar_destino


class ValorSesionForm(forms.ModelForm):
    """Precio de la sesion, editable desde Cobros."""

    class Meta:
        model = Psicologo
        fields = ["valor_sesion_base"]
        widgets = {
            "valor_sesion_base": forms.NumberInput(
                attrs={"class": "app-input", "min": "0", "step": "100", "placeholder": "Ej: 30000"}
            )
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["valor_sesion_base"].label = "Valor de la sesión"
        valor = self.initial.get("valor_sesion_base")
        if valor is not None and valor == int(valor):
            self.initial["valor_sesion_base"] = int(valor)


class AumentoForm(forms.Form):
    """Nuevo valor general desde un dia: en pesos o en porcentaje."""

    valor = forms.DecimalField(
        label="Precio nuevo ($)", required=False, min_value=Decimal("1"), max_digits=10, decimal_places=2,
        widget=forms.NumberInput(attrs={"placeholder": "Ej: 35000"}),
    )
    porcentaje = forms.DecimalField(
        label="O un porcentaje (%)", required=False, min_value=Decimal("0.1"), max_value=Decimal("1000"),
        max_digits=6, decimal_places=2, widget=forms.NumberInput(attrs={"placeholder": "Ej: 15"}),
        help_text="Redondeamos el resultado a $100.",
    )
    desde = forms.DateField(label="Desde el día", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    incluye_propios = forms.BooleanField(
        label="Aumentar en la misma proporción a los pacientes con precio propio", required=False, initial=True
    )

    def clean(self):
        cleaned = super().clean()
        if not self.errors and bool(cleaned.get("valor")) == bool(cleaned.get("porcentaje")):
            raise ValidationError("Cargá el precio nuevo o el porcentaje, uno de los dos.")
        return cleaned


class MontoTurnoForm(forms.Form):
    monto = forms.DecimalField(
        label="Precio de esta sesión ($)", min_value=0, max_digits=10, decimal_places=2,
        help_text="Cambia solo este turno. Poné 0 si no se cobra.",
    )


class DatosFacturacionForm(forms.ModelForm):
    class Meta:
        model = DatosFacturacion
        fields = [
            "cuit", "razon_social", "condicion_iva", "domicilio", "ingresos_brutos", "inicio_actividades", "punto_venta",
        ]
        widgets = {"inicio_actividades": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    cuit = forms.CharField(label="CUIT", max_length=20)

    def clean_cuit(self):
        return _limpiar_cuit(self.cleaned_data["cuit"])

    def clean_inicio_actividades(self):
        fecha = self.cleaned_data["inicio_actividades"]
        if fecha > timezone.localdate():
            raise forms.ValidationError("La fecha no puede ser futura.")
        return fecha


def _limpiar_cuit(texto):
    numero = "".join(c for c in str(texto) if c.isdigit())
    if not cuit_valido(numero):
        raise forms.ValidationError("Ese CUIT no es válido: revisá los 11 números.")
    return int(numero)


class FacturaForm(forms.Form):
    """A nombre de quien sale. Por defecto, el paciente como consumidor final."""

    nombre = forms.CharField(label="A nombre de", max_length=150)
    documento = forms.CharField(
        label="DNI o CUIT", required=False, max_length=20,
        help_text="Para un reintegro, suele hacer falta el DNI del paciente.",
    )
    condicion_iva = forms.TypedChoiceField(
        label="Condición frente al IVA", coerce=int, choices=Factura.CONDICION_CHOICES, initial=5
    )

    def clean_documento(self):
        numero = "".join(c for c in self.cleaned_data["documento"] if c.isdigit())
        if not numero:
            return 0
        if len(numero) > 8:
            return _limpiar_cuit(numero)
        if len(numero) < 6:
            raise forms.ValidationError("Revisá el documento: faltan números.")
        return int(numero)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("condicion_iva") not in (None, 5) and "documento" in cleaned and cleaned["documento"] < 10**10:
            self.add_error("documento", "Para esa condición frente al IVA hace falta el CUIT.")
        return cleaned


class ReglasAgendaForm(forms.ModelForm):
    """Duracion de la sesion, anticipacion, cancelacion y recordatorios."""

    class Meta:
        model = ConfiguracionAgenda
        fields = [
            "duracion_minutos",
            "anticipacion_horas",
            "dias_a_futuro",
            "cancelacion_horas",
            "recordatorio_horas",
        ]
        widgets = {
            name: forms.NumberInput(attrs={"class": "app-input", "min": "0"})
            for name in fields
        }


class AusenciasForm(forms.ModelForm):
    class Meta:
        model = ConfiguracionAgenda
        fields = ["ausencia_horas", "ausencia_porcentaje"]


class CuentaTransferenciaForm(forms.ModelForm):
    """Donde cobra por transferencia. Pide la contraseña para que nadie desvie los pagos."""

    clave = forms.CharField(
        label="Tu contraseña", strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "current-password"})
    )

    class Meta:
        model = ConfiguracionAgenda
        fields = ["transferencia_destino", "transferencia_titular"]

    # Mas largo que el campo: un CBU copiado puede venir con espacios.
    transferencia_destino = forms.CharField(
        label="Alias, CBU o CVU", required=False, max_length=40, help_text="Dejalo vacío para no ofrecer transferencia."
    )

    def __init__(self, *args, usuario, **kwargs):
        super().__init__(*args, **kwargs)
        self.usuario = usuario

    def clean_transferencia_destino(self):
        return limpiar_destino(self.cleaned_data["transferencia_destino"])

    def clean_clave(self):
        if not self.usuario.check_password(self.cleaned_data["clave"]):
            raise forms.ValidationError("Esa no es tu contraseña.")
        return ""

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("transferencia_destino") and not cleaned.get("transferencia_titular"):
            self.add_error("transferencia_titular", "Escribí el nombre que ve tu paciente en el banco.")
        return cleaned


class TransferenciaForm(forms.Form):
    monto = forms.DecimalField(label="Cuánto transferiste ($)", min_value=Decimal("0.01"), max_digits=10, decimal_places=2)
    comprobante = forms.FileField(
        label="Comprobante", required=False, help_text="PDF, JPG o PNG de hasta 10 MB. Solo lo ve tu psicólogo.",
        widget=forms.ClearableFileInput(attrs={"accept": ".pdf,.jpg,.jpeg,.png"}),
    )

    def clean_comprobante(self):
        archivo = self.cleaned_data["comprobante"]
        if archivo:
            validar_adjunto(archivo)
        return archivo


class WhatsAppForm(forms.ModelForm):
    class Meta:
        model = ConfiguracionAgenda
        fields = ["whatsapp_automatico"]


class LinkVideollamadaForm(forms.ModelForm):
    link_videollamada = forms.URLField(
        max_length=300,
        required=False,
        assume_scheme="https",
        label=ConfiguracionAgenda._meta.get_field("link_videollamada").verbose_name,
        help_text=ConfiguracionAgenda._meta.get_field("link_videollamada").help_text,
        widget=forms.URLInput(attrs={"placeholder": "https://meet.google.com/abc-defg-hij"}),
    )

    class Meta:
        model = ConfiguracionAgenda
        fields = ["link_videollamada"]


class BloqueoForm(forms.Form):
    """Dias completos o, si se cargan las horas, un rato de un solo dia."""

    fecha_desde = forms.DateField(label="Desde el día", widget=forms.DateInput(attrs={"type": "date"}))
    fecha_hasta = forms.DateField(
        label="Hasta el día", required=False, widget=forms.DateInput(attrs={"type": "date"}), help_text="Incluido."
    )
    hora_desde = forms.TimeField(label="Desde la hora", required=False, widget=forms.TimeInput(attrs={"type": "time"}))
    hora_hasta = forms.TimeField(label="Hasta la hora", required=False, widget=forms.TimeInput(attrs={"type": "time"}))
    motivo = forms.CharField(
        label="Motivo", required=False, max_length=80, widget=forms.TextInput(attrs={"placeholder": "Ej: vacaciones"}),
        help_text="Lo ves solo vos.",
    )

    def clean(self):
        datos = super().clean()
        desde, hasta = datos.get("fecha_desde"), datos.get("fecha_hasta") or datos.get("fecha_desde")
        h_desde, h_hasta = datos.get("hora_desde"), datos.get("hora_hasta")
        if not desde or "fecha_hasta" in self.errors:
            return datos
        if hasta < desde:
            self.add_error("fecha_hasta", "Tiene que ser igual o posterior al primer día.")
        elif hasta < timezone.localdate():
            self.add_error("fecha_desde", "Esas fechas ya pasaron.")
        if bool(h_desde) != bool(h_hasta):
            self.add_error("hora_hasta", "Cargá las dos horas o dejá las dos vacías.")
        elif h_desde and desde != hasta:
            self.add_error("fecha_hasta", "Con horas, el bloqueo es de un solo día.")
        elif h_desde and h_hasta <= h_desde:
            self.add_error("hora_hasta", "Tiene que ser posterior a la hora de inicio.")
        datos["fecha_hasta"] = hasta
        return datos

    def save(self, psicologo):
        datos, tz = self.cleaned_data, timezone.get_current_timezone()
        desde = datetime.combine(datos["fecha_desde"], datos["hora_desde"] or time.min)
        if datos["hora_hasta"]:
            hasta = datetime.combine(datos["fecha_hasta"], datos["hora_hasta"])
        else:
            hasta = datetime.combine(datos["fecha_hasta"] + timedelta(days=1), time.min)
        return BloqueoAgenda.objects.create(
            psicologo=psicologo,
            desde=timezone.make_aware(desde, tz),
            hasta=timezone.make_aware(hasta, tz),
            motivo=datos["motivo"],
        )


class CobroForm(forms.ModelForm):
    """Si se cobra online al reservar (sena o total) y que porcentaje."""

    class Meta:
        model = ConfiguracionAgenda
        fields = ["modo_cobro", "porcentaje_sena"]
        widgets = {
            "modo_cobro": forms.Select(attrs={"class": "app-select"}),
            "porcentaje_sena": forms.NumberInput(attrs={"class": "app-input", "min": "1", "max": "100"}),
        }

    def clean(self):
        cleaned = super().clean()
        modo = cleaned.get("modo_cobro")
        if modo and modo != ConfiguracionAgenda.COBRO_NINGUNO:
            if not self.instance.mp_conectado:
                self.add_error("modo_cobro", "Para cobrar online primero conectá tu cuenta de Mercado Pago.")
            elif not self.instance.psicologo.valor_sesion_base:
                self.add_error("modo_cobro", "Cargá el valor de tu sesión (más arriba, en esta misma pantalla) para poder cobrar online.")
        return cleaned


class SedeField(forms.ModelChoiceField):
    def label_from_instance(self, sede):
        return sede.direccion


def _sede_field(psicologo=None):
    return SedeField(
        queryset=PsicologoOficina.activas_de(psicologo) if psicologo else PsicologoOficina.objects.none(),
        label="Oficina",
        required=False,
        empty_label="Elegí la oficina",
        widget=forms.Select(attrs={"class": "app-select"}),
        help_text="Solo para sesiones presenciales.",
    )


def _validar_sede(form, cleaned):
    """Con sedes cargadas, una sesion presencial tiene que decir en cual es."""
    sedes = form.fields["sede"].queryset
    if cleaned.get("modalidad") != MODALIDAD_PRESENCIAL:
        cleaned["sede"] = None
    elif not cleaned.get("sede") and "sede" not in form.errors:
        opciones = list(sedes[:2])
        if len(opciones) == 1:
            cleaned["sede"] = opciones[0]
        elif opciones:
            form.add_error("sede", "Elegí en qué oficina es la sesión presencial.")
    return cleaned


class FranjaHorariaForm(forms.ModelForm):
    class Meta:
        model = FranjaHoraria
        fields = ["dia_semana", "hora_inicio", "hora_fin", "modalidad", "sede"]
        widgets = {
            "dia_semana": forms.Select(attrs={"class": "app-select"}),
            "hora_inicio": forms.TimeInput(attrs={"class": "app-input", "type": "time"}, format="%H:%M"),
            "hora_fin": forms.TimeInput(attrs={"class": "app-input", "type": "time"}, format="%H:%M"),
            "modalidad": forms.Select(attrs={"class": "app-select"}),
        }

    def __init__(self, *args, psicologo=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.psicologo = psicologo
        self.fields["sede"] = _sede_field(psicologo)

    def clean(self):
        cleaned = _validar_sede(self, super().clean())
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


class _FechaHoraMixin:
    def get_inicio(self):
        return timezone.make_aware(
            datetime.combine(self.cleaned_data["fecha"], self.cleaned_data["hora"]),
            timezone.get_current_timezone(),
        )


class TurnoPsicologoForm(_FechaHoraMixin, forms.Form):
    # El pk del vinculo o, si es una pareja o familia, "g" y el suyo. Queda como
    # {"paciente": ...} o {"grupo": ...}, que es lo que reciben los servicios.
    vinculo = forms.ChoiceField(label="Paciente", widget=forms.Select(attrs={"class": "app-select"}))
    fecha = forms.DateField(label="Fecha", widget=forms.DateInput(attrs={"class": "app-input", "type": "date"}))
    hora = forms.TimeField(label="Hora", widget=forms.TimeInput(attrs={"class": "app-input", "type": "time"}))
    modalidad = forms.ChoiceField(
        choices=MODALIDAD_CHOICES, label="Modalidad", widget=forms.Select(attrs={"class": "app-select"})
    )

    sede = _sede_field()

    repetir = forms.ChoiceField(
        choices=(("", "No, es un solo turno"), ("1", "Todas las semanas"), ("2", "Cada dos semanas")),
        label="¿Se repite?",
        required=False,
        widget=forms.Select(attrs={"class": "app-select"}),
    )
    cantidad = forms.IntegerField(
        label="Cantidad de turnos",
        required=False,
        min_value=2,
        max_value=52,
        widget=forms.NumberInput(attrs={"class": "app-input", "placeholder": "12"}),
        help_text="Solo si se repite. Las fechas ocupadas o bloqueadas se saltean.",
    )

    def __init__(self, *args, psicologo=None, **kwargs):
        super().__init__(*args, **kwargs)
        vinculos = (
            PsicologoPaciente.objects.select_related("id_paciente")
            .filter(
                id_psicologo=psicologo,
                id_estado__dsc_estado__iexact="ACTIVO",
                id_estado__flg_activo=True,
            )
            .order_by("id_paciente__nombres")
        )
        grupos = Grupo.objects.filter(psicologo=psicologo, cerrado_en__isnull=True).prefetch_related("miembros__paciente")
        self.elegibles = {str(v.pk): {"paciente": v.id_paciente} for v in vinculos}
        self.elegibles |= {f"g{g.pk}": {"grupo": g} for g in grupos}
        opciones = [("", "Elegí uno")] + [(str(v.pk), v.id_paciente.nombres) for v in vinculos]
        if grupos:
            self.fields["vinculo"].label = "¿Con quién?"
            opciones.append((
                "Parejas y familias",
                [(f"g{g.pk}", f"{g.nombre_visible} ({g.duracion_minutos} min, {pesos(g.precio_sesion)})") for g in grupos],
            ))
        self.fields["vinculo"].choices = opciones
        self.fields["sede"].queryset = PsicologoOficina.activas_de(psicologo)

    def clean_vinculo(self):
        return self.elegibles[self.cleaned_data["vinculo"]]

    def clean(self):
        return _validar_sede(self, super().clean())


class SesionPasadaForm(TurnoPsicologoForm):
    """Sesiones que ya se hicieron, para arrancar con la historia al dia."""

    cantidad = None
    estado = forms.ChoiceField(
        label="¿Cómo fue?", choices=((Turno.ESTADO_REALIZADO, "Se hizo"), (Turno.ESTADO_AUSENTE, "Faltó"))
    )
    monto = forms.DecimalField(
        label="Precio de cada sesión ($)", required=False, min_value=0, max_digits=10, decimal_places=2,
        help_text="Si lo dejás vacío usamos el precio actual.",
    )
    medio = forms.ChoiceField(
        label="¿Ya la pagó?", required=False, choices=(("", "Todavía no"), *((v, f"Sí, {t.lower()}") for v, t in Turno.MEDIO_CHOICES))
    )
    repetir = forms.ChoiceField(
        choices=(("", "No, fue una sola sesión"), ("1", "Todas las semanas"), ("2", "Cada dos semanas")),
        label="¿Se repitió?", required=False,
    )
    hasta = forms.DateField(
        label="Hasta el día", required=False, widget=forms.DateInput(attrs={"type": "date"}),
        help_text="Cargamos una sesión por fecha. Vacío es hasta hoy.",
    )

    field_order = ["vinculo", "fecha", "hora", "modalidad", "sede", "estado", "monto", "medio", "repetir", "hasta"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["fecha"].widget.attrs["max"] = timezone.localdate().isoformat()

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("repetir") and cleaned.get("hasta") and cleaned.get("fecha") and cleaned["hasta"] < cleaned["fecha"]:
            self.add_error("hasta", "Tiene que ser posterior a la primera sesión.")
        return cleaned


class TurnoEditarForm(_FechaHoraMixin, forms.Form):
    fecha = forms.DateField(label="Fecha", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    hora = forms.TimeField(label="Hora", widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"))
    modalidad = forms.ChoiceField(choices=MODALIDAD_CHOICES, label="Modalidad")
    sede = _sede_field()
    link_videollamada = forms.URLField(
        max_length=300,
        required=False,
        assume_scheme="https",
        label="Link de videollamada para este turno",
        help_text="Dejalo vacío para usar tu sala propia o el Meet automático.",
    )

    def __init__(self, *args, psicologo=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["sede"].queryset = PsicologoOficina.activas_de(psicologo)

    def clean(self):
        return _validar_sede(self, super().clean())


class PagoExternoForm(forms.Form):
    """Un pago por fuera del sistema. Sin monto es todo lo que falta; sin fecha es hoy."""

    monto = forms.DecimalField(label="Monto ($)", required=False, min_value=Decimal("0.01"), max_digits=10, decimal_places=2)
    medio = forms.ChoiceField(label="Cómo pagó", choices=Turno.MEDIO_CHOICES)
    fecha = forms.DateField(
        label="Fecha", required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
    )


class PartesForm(forms.Form):
    """Lo que paga cada uno en una sesion de pareja o familia."""

    def __init__(self, *args, partes, **kwargs):
        super().__init__(*args, **kwargs)
        for parte in partes:
            self.fields[str(parte.paciente_id)] = forms.DecimalField(
                label=f"{parte.paciente.nombres} ($)", min_value=0, max_digits=10, decimal_places=2,
                initial=f"{parte.monto:.2f}".removesuffix(".00"),
            )

    @property
    def montos(self):
        return {int(paciente): monto for paciente, monto in self.cleaned_data.items()}


class GrupoForm(forms.ModelForm):
    """Alta y edicion de una pareja o familia. Quienes son se elige solo al crearla."""

    integrantes = forms.ModelMultipleChoiceField(
        queryset=Paciente.objects.none(), label="¿Quiénes son?", widget=forms.CheckboxSelectMultiple,
        error_messages={"required": "Marcá quiénes son."},
    )
    acordado = forms.BooleanField(
        label="Todos saben que se van a atender juntos en MenteClara",
        error_messages={"required": "Antes de seguir, hablalo con todos."},
    )

    field_order = ["tipo", "integrantes", "nombre", "duracion_minutos", "precio_sesion", "forma_pago", "pagador", "acordado"]

    class Meta:
        model = Grupo
        fields = ("tipo", "nombre", "duracion_minutos", "precio_sesion", "forma_pago", "pagador")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        grupo = self.instance
        if grupo.pk:
            for campo in ("tipo", "integrantes", "acordado"):
                del self.fields[campo]
            pacientes = Paciente.objects.filter(pk__in=[p.pk for p in grupo.personas])
            self.initial["precio_sesion"] = f"{grupo.precio_sesion:.2f}".removesuffix(".00")
        else:
            pacientes = Paciente.objects.filter(
                psicologo_pacientes__id_psicologo=grupo.psicologo,
                psicologo_pacientes__id_estado__dsc_estado__iexact="ACTIVO",
                psicologo_pacientes__id_estado__flg_activo=True,
            ).distinct()
            self.fields["integrantes"].queryset = pacientes.order_by("nombres")
            self.fields["integrantes"].label_from_instance = lambda p: p.nombres
        self.fields["pagador"].queryset = pacientes.order_by("nombres")
        self.fields["pagador"].label_from_instance = lambda p: p.nombres
        self.fields["pagador"].empty_label = "Elegí quién"
        self.fields["pagador"].label = "¿Quién?"
