from datetime import date
import re

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

from apps.parametro.models import (
    Estado,
    GradoEstudio,
    Localidad,
    ObraSocial,
    Ocupacion,
    Pais,
    Provincia,
    Rama,
    Sexo,
    TipoCivil,
    Zona,
)
from apps.parametro.models.idioma import Idioma

from .models import (
    MAX_SIZE_MB,
    Paciente,
    PacientePendiente,
    Psicologo,
    PsicologoIdioma,
    PsicologoOficina,
    PsicologoPaciente,
    PsicologoPacientePendiente,
    PsicologoPendiente,
    PsicologoRama,
    sync_psicologo_paciente_activo,
)


# Al cambiar los textos legales, subir esta version: queda guardada en cada registro nuevo.
TERMINOS_VERSION = "2026-12"

MATRICULA_FIELDS = ["matricula_nro", "matricula_provincia"]
MATRICULA_WIDGETS = {
    "matricula_nro": forms.TextInput(attrs={"class": "app-input", "placeholder": "Ej: 1234", "autocomplete": "off"}),
    "matricula_provincia": forms.Select(attrs={"class": "app-select"}),
}

USUARIO_BASE_FIELDS = ["nombres", "email", "dni", "cuil", "fch_nacimiento", "foto", "sobre_mi"]


def get_estado_activo():
    return Estado.objects.filter(dsc_estado__iexact="ACTIVO", flg_activo=True).first()


def get_estado_inactivo():
    return Estado.objects.filter(dsc_estado__iexact="INACTIVO", flg_activo=True).first()


class DatosPersonalesSolicitudForm(forms.Form):
    telefono = forms.CharField(
        max_length=25,
        widget=forms.TextInput(
            attrs={
                "class": "app-input",
                "placeholder": "Telefono o celular",
                "autocomplete": "off",
                "inputmode": "numeric",
                "spellcheck": "false",
            }
        ),
    )
    domicilio = forms.CharField(max_length=200, widget=forms.TextInput(attrs={"class": "app-input", "placeholder": "Domicilio"}))
    id_sexo = forms.ModelChoiceField(queryset=Sexo.objects.none(), label="Sexo", widget=forms.Select(attrs={"class": "app-select"}))
    id_std_civil = forms.ModelChoiceField(queryset=TipoCivil.objects.none(), label="Estado civil", widget=forms.Select(attrs={"class": "app-select"}))
    id_pais = forms.ModelChoiceField(queryset=Pais.objects.none(), label="Pais", widget=forms.Select(attrs={"class": "app-select"}))
    id_provincia = forms.ModelChoiceField(queryset=Provincia.objects.none(), label="Provincia", widget=forms.Select(attrs={"class": "app-select"}))
    id_localidad = forms.ModelChoiceField(queryset=Localidad.objects.none(), label="Localidad", widget=forms.Select(attrs={"class": "app-select"}))
    id_zona = forms.ModelChoiceField(queryset=Zona.objects.none(), label="Zona", widget=forms.Select(attrs={"class": "app-select"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["id_sexo"].queryset = Sexo.objects.filter(flg_activo=True).order_by("dsc_tipo")
        self.fields["id_std_civil"].queryset = TipoCivil.objects.filter(flg_activo=True).order_by("dsc_std_civil")
        self.fields["id_pais"].queryset = Pais.objects.filter(flg_activo=True).order_by("dsc_pais")
        self.fields["id_provincia"].queryset = Provincia.objects.filter(flg_activo=True).order_by("dsc_provincia")
        self.fields["id_localidad"].queryset = Localidad.objects.filter(flg_activo=True).order_by("dsc_localidad")
        self.fields["id_zona"].queryset = Zona.objects.filter(flg_activo=True).order_by("dsc_zona")


class ObservacionRechazoForm(forms.Form):
    observacion_rechazo = forms.CharField(
        label="Motivo del rechazo",
        widget=forms.Textarea(
            attrs={
                "class": "app-input",
                "rows": 5,
                "placeholder": "Escribe el motivo por el que se rechaza la solicitud.",
            }
        ),
    )

    def clean_observacion_rechazo(self):
        observacion = self.cleaned_data["observacion_rechazo"].strip()
        if not observacion:
            raise ValidationError("Debes indicar el motivo del rechazo.")
        return observacion


class UsuarioBaseForm(forms.ModelForm):
    password1 = forms.CharField(label="Contrasena", widget=forms.PasswordInput(attrs={"class": "app-input", "placeholder": "Ingresa una contrasena", "autocomplete": "new-password"}))
    password2 = forms.CharField(label="Confirmar contrasena", widget=forms.PasswordInput(attrs={"class": "app-input", "placeholder": "Repite la contrasena", "autocomplete": "new-password"}))

    class Meta:
        fields = USUARIO_BASE_FIELDS
        widgets = {
            "nombres": forms.TextInput(attrs={"class": "app-input", "placeholder": "Nombre completo"}),
            "email": forms.EmailInput(attrs={"class": "app-input", "placeholder": "Correo electronico"}),
            "dni": forms.NumberInput(attrs={"class": "app-input", "placeholder": "DNI"}),
            "cuil": forms.TextInput(attrs={"class": "app-input", "placeholder": "CUIL sin guiones"}),
            "fch_nacimiento": forms.DateInput(
                format="%Y-%m-%d",
                attrs={
                    "class": "app-input",
                    "type": "date",
                },
            ),
            "foto": forms.ClearableFileInput(attrs={"class": "app-input"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "fch_nacimiento" in self.fields:
            self.fields["fch_nacimiento"].input_formats = ["%Y-%m-%d"]
        self.original_username = str(self.instance.dni) if self.instance and self.instance.pk and self.instance.dni else None
        is_editing = bool(self.instance and self.instance.pk)
        self.fields["password1"].required = not is_editing
        self.fields["password2"].required = not is_editing
        if is_editing:
            help_text = "Deja estos campos vacios si no queres cambiar la contrasena."
            self.fields["password1"].help_text = help_text
            self.fields["password2"].help_text = help_text
        if "foto" not in self.fields:
            return
        self.fields["foto"].required = False
        self.fields["foto"].help_text = f"La foto es opcional: podes dejarla vacia. Si cargas una imagen, usa JPG, PNG o WEBP de hasta {MAX_SIZE_MB} MB."

    @staticmethod
    def get_default_estado():
        return get_estado_activo()

    def save(self, commit=True):
        usuario = super().save(commit=False)
        if hasattr(usuario, "id_estado_id") and (not usuario.pk or not usuario.id_estado_id):
            usuario.id_estado = self.get_default_estado()
        if commit:
            usuario.save()
            self.save_m2m()
        return usuario

    def clean_nombres(self):
        nombres = self.cleaned_data.get("nombres", "").strip()
        if not nombres:
            raise ValidationError("El nombre es obligatorio.")
        return nombres

    def clean_email(self):
        email = self.cleaned_data.get("email", "").strip().lower()
        model = self._meta.model
        queryset = model.objects.filter(email__iexact=email)
        if self.instance.pk:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise ValidationError("Ya existe un registro con este correo electronico.")
        return email

    def clean_dni(self):
        dni = self.cleaned_data.get("dni")
        if dni and not re.match(r"^\d{7,8}$", str(dni)):
            raise ValidationError("El DNI debe tener 7 u 8 digitos.")
        model = self._meta.model
        queryset = model.objects.filter(dni=dni)
        if self.instance.pk:
            queryset = queryset.exclude(pk=self.instance.pk)
        if dni and queryset.exists():
            raise ValidationError("Ya existe un registro con este DNI.")
        username = str(dni) if dni else ""
        if username:
            user_exists = get_user_model().objects.filter(username=username).exists()
            if user_exists and username != self.original_username:
                raise ValidationError("Ya existe un usuario de acceso con este DNI.")
        return dni

    def clean_cuil(self):
        cuil = self.cleaned_data.get("cuil")
        dni = self.cleaned_data.get("dni")
        if not cuil:
            return cuil
        cuil = str(cuil).strip()
        if not re.match(r"^\d{11}$", cuil):
            raise ValidationError("El CUIL debe tener 11 digitos sin guiones.")
        if dni and cuil[2:10] != str(dni).zfill(8):
            raise ValidationError("Los digitos centrales del CUIL deben coincidir con el DNI.")
        model = self._meta.model
        queryset = model.objects.filter(cuil=cuil)
        if self.instance.pk:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise ValidationError("Ya existe un registro con este CUIL.")
        return cuil

    def clean_fch_nacimiento(self):
        fch_nacimiento = self.cleaned_data.get("fch_nacimiento")
        if fch_nacimiento and fch_nacimiento > date.today():
            raise ValidationError("La fecha de nacimiento no puede ser posterior a hoy.")
        return fch_nacimiento

    def clean(self):
        cleaned_data = super().clean()
        password1 = cleaned_data.get("password1")
        password2 = cleaned_data.get("password2")
        if password1 or password2:
            if password1 != password2:
                self.add_error("password2", "Las contrasenas no coinciden.")
            else:
                try:
                    validate_password(password1)
                except ValidationError as error:
                    self.add_error("password1", error)
        if not self.instance.pk and self.get_default_estado() is None:
            raise ValidationError("No hay un estado ACTIVO configurado para crear el registro.")
        return cleaned_data

    def save_auth_user(self, usuario):
        password = self.cleaned_data.get("password1")
        username = str(usuario.dni)
        UserModel = get_user_model()
        user = None
        if self.original_username:
            user = UserModel.objects.filter(username=self.original_username).first()
        if user is None:
            user = UserModel.objects.filter(username=username).first()
        if user is None:
            if not password and self.instance.pk:
                return None
            user = UserModel(username=username)
        user.username = username
        user.email = usuario.email
        if hasattr(user, "first_name"):
            user.first_name = usuario.nombres[:150]
        if password:
            user.set_password(password)
        elif not user.pk:
            user.set_unusable_password()
        user.save()
        return user


class AceptaTerminosMixin(forms.Form):
    """Registro publico: exige aceptar los terminos y guarda version y fecha."""

    acepta_terminos = forms.BooleanField(
        label="Términos y privacidad",
        error_messages={"required": "Para registrarte tenés que aceptar los términos y la política de privacidad."},
    )

    def registrar_aceptacion(self, solicitud):
        solicitud.terminos_version = TERMINOS_VERSION
        solicitud.terminos_aceptados_en = timezone.now()


class MatriculaFormMixin:
    def preparar_matricula(self, *, requerida):
        self.fields["matricula_provincia"].queryset = Provincia.objects.filter(flg_activo=True).order_by("dsc_provincia")
        for nombre in MATRICULA_FIELDS:
            self.fields[nombre].required = requerida

    def clean_matricula_nro(self):
        numero = " ".join((self.cleaned_data.get("matricula_nro") or "").split())
        if numero and not re.search(r"\d", numero):
            raise ValidationError("Revisá el número de matrícula: tiene que incluir números.")
        return numero


class PsicologoForm(MatriculaFormMixin, UsuarioBaseForm):
    ramas = forms.ModelMultipleChoiceField(
        queryset=Rama.objects.none(),
        label="Ramas",
        widget=forms.CheckboxSelectMultiple,
        help_text="Marca todas las ramas activas que quieras mostrar en tu perfil profesional.",
    )

    class Meta(UsuarioBaseForm.Meta):
        model = Psicologo
        fields = USUARIO_BASE_FIELDS + ["titulo"] + MATRICULA_FIELDS
        widgets = {
            "sobre_mi": forms.Textarea(
                attrs={
                    "class": "app-textarea",
                    "rows": 5,
                    "placeholder": "Contá brevemente tu experiencia, enfoque terapéutico y forma de trabajo.",
                }
            ),
            **UsuarioBaseForm.Meta.widgets,
            **MATRICULA_WIDGETS,
            "titulo": forms.ClearableFileInput(
                attrs={"class": "app-input", "accept": "application/pdf,.pdf"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["ramas"].queryset = Rama.objects.filter(flg_activo=True).order_by("dsc_rama")
        if self.instance and self.instance.pk:
            self.fields["ramas"].initial = [
                rama.id_rama_id for rama in self.instance.get_ramas_activas()
            ]
        self.preparar_matricula(requerida=False)
        self.fields["titulo"].label = "Titulo"
        self.fields["titulo"].help_text = (
            "Adjunta el titulo profesional en formato PDF."
        )
        if self.instance.pk and not self.instance.verificado:
            # Alta rapida: el titulo se manda por "Aparecer en el buscador".
            del self.fields["titulo"]
            self.fields["ramas"].required = False
        self.fields["sobre_mi"].label = "Sobre mí"

    def sync_ramas(self, psicologo):
        if not psicologo.pk:
            return

        estado_activo = get_estado_activo()
        estado_inactivo = get_estado_inactivo()
        ramas_seleccionadas = {
            rama.pk for rama in self.cleaned_data.get("ramas", [])
        }
        ramas_existentes = {
            rama.id_rama_id: rama
            for rama in psicologo.ramas.select_related("id_estado").all()
        }

        for rama_id in ramas_seleccionadas:
            rama_relacion = ramas_existentes.get(rama_id)
            if rama_relacion is None:
                if estado_activo is None:
                    continue
                PsicologoRama.objects.create(
                    id_psicologo=psicologo,
                    id_rama_id=rama_id,
                    id_estado=estado_activo,
                )
                continue

            if estado_activo and rama_relacion.id_estado_id != estado_activo.pk:
                rama_relacion.id_estado = estado_activo
                rama_relacion.save(update_fields=["id_estado"])

        if estado_inactivo:
            for rama_id, rama_relacion in ramas_existentes.items():
                if rama_id in ramas_seleccionadas:
                    continue
                if rama_relacion.id_estado_id == estado_inactivo.pk:
                    continue
                rama_relacion.id_estado = estado_inactivo
                rama_relacion.save(update_fields=["id_estado"])

        if hasattr(psicologo, "ramas_activas"):
            delattr(psicologo, "ramas_activas")

    def save(self, commit=True):
        psicologo = super().save(commit=False)
        if set(MATRICULA_FIELDS) & set(self.changed_data):
            # Una matricula nueva hay que volver a verificarla.
            psicologo.matricula_verificada_en = None
        if commit:
            psicologo.save()
            self.sync_ramas(psicologo)
            self.save_m2m()
        return psicologo

        
FOTOS_IDENTIDAD = ("dni_frente", "dni_dorso", "foto_identidad")


class PsicologoPendienteForm(MatriculaFormMixin, AceptaTerminosMixin, UsuarioBaseForm):
    ramas = forms.ModelMultipleChoiceField(
        queryset=Rama.objects.none(),
        label="Ramas",
        widget=forms.CheckboxSelectMultiple,
        help_text="Marca todas las ramas en las que quieres ofrecer atencion profesional.",
    )

    class Meta(UsuarioBaseForm.Meta):
        model = PsicologoPendiente
        fields = USUARIO_BASE_FIELDS + ["titulo", *FOTOS_IDENTIDAD] + MATRICULA_FIELDS
        widgets = {
            **UsuarioBaseForm.Meta.widgets,
            **MATRICULA_WIDGETS,
            **{
                nombre: forms.FileInput(attrs={"class": "app-input", "accept": "image/jpeg,image/png,image/webp"})
                for nombre in FOTOS_IDENTIDAD
            },
            "titulo": forms.ClearableFileInput(
                attrs={"class": "app-input", "accept": "application/pdf,.pdf"}
            ),
            "sobre_mi": forms.Textarea(
                attrs={
                    "class": "app-textarea",
                    "rows": 5,
                    "placeholder": "Contá brevemente tu experiencia, enfoque terapéutico y forma de trabajo.",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        
        self.fields["ramas"].queryset = Rama.objects.filter(flg_activo=True).order_by("dsc_rama")
        if self.instance and self.instance.pk:
            self.fields["ramas"].initial = [
                rama.pk for rama in self.instance.get_ramas_pendientes()
            ]

        self.fields["titulo"].label = "Titulo"
        self.preparar_matricula(requerida=True)
        self.fields["titulo"].help_text = "Adjunta el titulo profesional en formato PDF. Es obligatorio para enviar la solicitud."
        self.fields["sobre_mi"].label = "Sobre mí"
        self.fields["foto"].help_text = "La foto es opcional: podes dejarla vacia. Es la que ven los pacientes en tu perfil."
        for nombre in FOTOS_IDENTIDAD:
            self.fields[nombre].required = True
        # En el celular abre la camara frontal; en la computadora se ignora.
        self.fields["foto_identidad"].widget.attrs["capture"] = "user"
        self.fields["dni_frente"].help_text = "Que se lean todos los datos, sin reflejos."
        self.fields["dni_dorso"].help_text = "Que se lean todos los datos, sin reflejos."
        self.fields["foto_identidad"].help_text = (
            "Una selfie tuya sosteniendo el DNI. No se muestra en tu perfil: solo la ve el administrador."
        )


    @staticmethod
    def get_active_solicitudes():
        return PsicologoPendiente.objects.exclude(
            id_estado__dsc_estado__iexact=PsicologoPendiente.ESTADO_RECHAZADO
        )

    def clean_email(self):
        email = self.cleaned_data.get("email", "").strip().lower()
        if Psicologo.objects.filter(email__iexact=email).exists():
            raise ValidationError("Ya existe un psicologo aprobado con este correo electronico.")
        if self.get_active_solicitudes().filter(email__iexact=email).exists():
            raise ValidationError("Ya existe una solicitud pendiente o aprobada con este correo electronico.")
        return email

    def clean_dni(self):
        dni = self.cleaned_data.get("dni")
        if dni and not re.match(r"^\d{7,8}$", str(dni)):
            raise ValidationError("El DNI debe tener 7 u 8 digitos.")
        if dni and Psicologo.objects.filter(dni=dni).exists():
            raise ValidationError("Ya existe un psicologo aprobado con este DNI.")
        if dni and self.get_active_solicitudes().filter(dni=dni).exists():
            raise ValidationError("Ya existe una solicitud pendiente o aprobada con este DNI.")
        username = str(dni) if dni else ""
        if username and get_user_model().objects.filter(username=username).exists():
            raise ValidationError("Ya existe un usuario de acceso con este DNI.")
        return dni

    def clean_cuil(self):
        cuil = self.cleaned_data.get("cuil")
        dni = self.cleaned_data.get("dni")
        if not cuil:
            return cuil
        cuil = str(cuil).strip()
        if not re.match(r"^\d{11}$", cuil):
            raise ValidationError("El CUIL debe tener 11 digitos sin guiones.")
        if dni and cuil[2:10] != str(dni).zfill(8):
            raise ValidationError("Los digitos centrales del CUIL deben coincidir con el DNI.")
        if Psicologo.objects.filter(cuil=cuil).exists():
            raise ValidationError("Ya existe un psicologo aprobado con este CUIL.")
        if self.get_active_solicitudes().filter(cuil=cuil).exists():
            raise ValidationError("Ya existe una solicitud pendiente o aprobada con este CUIL.")
        return cuil

    def save(self, commit=True):
        solicitud = super().save(commit=False)
        solicitud.password_hash = make_password(self.cleaned_data["password1"])
        solicitud.id_estado = PsicologoPendiente.require_estado_catalogo(
            PsicologoPendiente.ESTADO_PENDIENTE
        )
        self.registrar_aceptacion(solicitud)
        solicitud.set_ramas_pendientes(self.cleaned_data.get("ramas"))
        if commit:
            solicitud.save()
        return solicitud


class PacienteForm(UsuarioBaseForm):
    class Meta(UsuarioBaseForm.Meta):
        model = Paciente
        fields = USUARIO_BASE_FIELDS + ["id_ocupacion", "id_grado_estudio"]
        widgets = {
            **UsuarioBaseForm.Meta.widgets,
            "sobre_mi": forms.Textarea(attrs={"class": "app-textarea", "rows": 4}),
            "id_ocupacion": forms.Select(attrs={"class": "app-select"}),
            "id_grado_estudio": forms.Select(attrs={"class": "app-select"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["fch_nacimiento"].help_text = "Con esta fecha el sistema calcula automaticamente el ciclo de vida."
        self.fields["id_ocupacion"].queryset = Ocupacion.objects.filter(flg_activo=True).order_by("dsc_ocupacion")
        self.fields["id_grado_estudio"].queryset = GradoEstudio.objects.filter(flg_activo=True).order_by("dsc_grado_estudio")


class PacientePendienteForm(AceptaTerminosMixin, UsuarioBaseForm):
    class Meta(UsuarioBaseForm.Meta):
        model = PacientePendiente
        fields = USUARIO_BASE_FIELDS + ["id_ocupacion", "id_grado_estudio"]
        widgets = {
            **UsuarioBaseForm.Meta.widgets,
            "sobre_mi": forms.Textarea(attrs={"class": "app-textarea", "rows": 4}),
            "id_ocupacion": forms.Select(attrs={"class": "app-select"}),
            "id_grado_estudio": forms.Select(attrs={"class": "app-select"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["fch_nacimiento"].help_text = (
            "Con esta fecha el sistema calcula automaticamente el ciclo de vida."
        )
        self.fields["id_ocupacion"].queryset = Ocupacion.objects.filter(
            flg_activo=True
        ).order_by("dsc_ocupacion")
        self.fields["id_grado_estudio"].queryset = GradoEstudio.objects.filter(
            flg_activo=True
        ).order_by("dsc_grado_estudio")

    @staticmethod
    def get_active_solicitudes():
        return PacientePendiente.objects.exclude(
            id_estado__dsc_estado__iexact=PacientePendiente.ESTADO_RECHAZADO
        )

    def clean_email(self):
        email = self.cleaned_data.get("email", "").strip().lower()
        if Paciente.objects.filter(email__iexact=email).exists():
            raise ValidationError("Ya existe un paciente aprobado con este correo electronico.")
        if self.get_active_solicitudes().filter(email__iexact=email).exists():
            raise ValidationError("Ya existe una solicitud pendiente o aprobada con este correo electronico.")
        return email

    def clean_dni(self):
        dni = self.cleaned_data.get("dni")
        if dni and not re.match(r"^\d{7,8}$", str(dni)):
            raise ValidationError("El DNI debe tener 7 u 8 digitos.")
        if dni and Paciente.objects.filter(dni=dni).exists():
            raise ValidationError("Ya existe un paciente aprobado con este DNI.")
        if dni and self.get_active_solicitudes().filter(dni=dni).exists():
            raise ValidationError("Ya existe una solicitud pendiente o aprobada con este DNI.")
        username = str(dni) if dni else ""
        if username and get_user_model().objects.filter(username=username).exists():
            raise ValidationError("Ya existe un usuario de acceso con este DNI.")
        return dni

    def clean_cuil(self):
        cuil = self.cleaned_data.get("cuil")
        dni = self.cleaned_data.get("dni")
        if not cuil:
            return cuil
        cuil = str(cuil).strip()
        if not re.match(r"^\d{11}$", cuil):
            raise ValidationError("El CUIL debe tener 11 digitos sin guiones.")
        if dni and cuil[2:10] != str(dni).zfill(8):
            raise ValidationError("Los digitos centrales del CUIL deben coincidir con el DNI.")
        if Paciente.objects.filter(cuil=cuil).exists():
            raise ValidationError("Ya existe un paciente aprobado con este CUIL.")
        if self.get_active_solicitudes().filter(cuil=cuil).exists():
            raise ValidationError("Ya existe una solicitud pendiente o aprobada con este CUIL.")
        return cuil

    def save(self, commit=True):
        solicitud = super().save(commit=False)
        solicitud.password_hash = make_password(self.cleaned_data["password1"])
        solicitud.id_estado = PacientePendiente.require_estado_catalogo(
            PacientePendiente.ESTADO_PENDIENTE
        )
        self.registrar_aceptacion(solicitud)
        solicitud.assign_ciclo_vida_from_birth_date()
        if commit:
            solicitud.save()
        return solicitud


class PsicologoPacientePendienteForm(forms.ModelForm):
    class Meta:
        model = PsicologoPacientePendiente
        fields = ["id_psicologo", "id_paciente", "fecha_hora", "id_estado"]
        widgets = {
            "id_psicologo": forms.Select(attrs={"class": "app-select"}),
            "id_paciente": forms.Select(attrs={"class": "app-select"}),
            "fecha_hora": forms.DateTimeInput(
                format="%Y-%m-%dT%H:%M",
                attrs={
                    "class": "app-input",
                    "type": "datetime-local",
                },
            ),
            "id_estado": forms.Select(attrs={"class": "app-select"}),
        }

    def __init__(self, *args, user=None, psicologo=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.psicologo = psicologo
        self.is_psicologo_user = bool(
            self.psicologo
            and not (self.user and (self.user.is_staff or self.user.is_superuser))
        )

        self.fields["id_psicologo"].queryset = Psicologo.objects.order_by("nombres", "dni")
        self.fields["id_paciente"].queryset = Paciente.objects.filter(dni__isnull=False).order_by("nombres", "dni")
        self.fields["id_estado"].queryset = (
            PsicologoPacientePendiente.get_estado_queryset().order_by("dsc_estado")
        )
        self.fields["fecha_hora"].input_formats = ["%Y-%m-%dT%H:%M"]
        self.fields["fecha_hora"].help_text = (
            "Indica la fecha y hora en la que se genero la solicitud."
        )
        self.fields["id_estado"].help_text = (
            "La solicitud puede estar pendiente, aprobada o rechazada."
        )

        if self.instance and self.instance.pk and self.instance.id_psicologo_id:
            self.fields["id_psicologo"].queryset = Psicologo.objects.filter(
                pk=self.instance.id_psicologo_id
            )
            self.fields["id_psicologo"].initial = self.instance.id_psicologo
            self.fields["id_psicologo"].disabled = True
        elif self.is_psicologo_user:
            self.fields["id_psicologo"].queryset = Psicologo.objects.filter(
                pk=self.psicologo.pk
            )
            self.fields["id_psicologo"].initial = self.psicologo
            self.fields["id_psicologo"].disabled = True
            if not (self.instance and self.instance.pk):
                self.fields["id_estado"].required = False
                self.fields["id_estado"].widget = forms.HiddenInput()
                self.fields["id_estado"].initial = (
                    PsicologoPacientePendiente.get_estado_catalogo(
                        PsicologoPacientePendiente.ESTADO_PENDIENTE
                    )
                )

    def clean(self):
        cleaned_data = super().clean()

        if self.instance and self.instance.pk and self.fields["id_psicologo"].disabled:
            psicologo = self.instance.id_psicologo
        elif self.fields["id_psicologo"].disabled:
            psicologo = self.psicologo
        else:
            psicologo = cleaned_data.get("id_psicologo")

        if psicologo is None:
            self.add_error("id_psicologo", "Debes seleccionar un psicologo.")

        paciente = cleaned_data.get("id_paciente")
        if paciente is None:
            self.add_error("id_paciente", "Debes seleccionar un paciente.")

        estado = cleaned_data.get("id_estado")
        if not estado:
            estado = PsicologoPacientePendiente.get_estado_catalogo(
                PsicologoPacientePendiente.ESTADO_PENDIENTE
            )
            if estado is None:
                raise ValidationError(
                    "No existe un estado PENDIENTE configurado para las solicitudes."
                )
            cleaned_data["id_estado"] = estado

        estado_codigo = PsicologoPacientePendiente.normalize_estado_codigo(estado)

        if psicologo and paciente:
            queryset = PsicologoPacientePendiente.get_bloqueantes_queryset(
                psicologo=psicologo,
                paciente=paciente,
                exclude_pk=self.instance.pk or None,
            )
            solicitud_bloqueante = queryset.exists()
            vinculo_activo = PsicologoPaciente.objects.filter(
                id_psicologo=psicologo,
                id_paciente=paciente,
                id_estado__dsc_estado__iexact="ACTIVO",
                id_estado__flg_activo=True,
            ).exists()
            should_block = (
                estado_codigo in PsicologoPacientePendiente.ESTADOS_BLOQUEANTES
                and (solicitud_bloqueante or vinculo_activo)
            )
            if should_block:
                raise ValidationError(
                    "Ya existe una solicitud pendiente o aprobada registrada entre este psicologo y este paciente."
                )

        return cleaned_data

    def save(self, commit=True):
        relacion = super().save(commit=False)
        if self.fields["id_psicologo"].disabled:
            if self.instance and self.instance.pk:
                relacion.id_psicologo = self.instance.id_psicologo
            elif self.psicologo:
                relacion.id_psicologo = self.psicologo
        if self.is_psicologo_user and not (self.instance and self.instance.pk):
            relacion.id_estado = PsicologoPacientePendiente.require_estado_catalogo(
                PsicologoPacientePendiente.ESTADO_PENDIENTE
            )
        if commit:
            with transaction.atomic():
                relacion.save()
                if relacion.estado == PsicologoPacientePendiente.ESTADO_APROBADO:
                    sync_psicologo_paciente_activo(
                        psicologo=relacion.id_psicologo,
                        paciente=relacion.id_paciente,
                        fecha_inicio=timezone.now(),
                    )
                self.save_m2m()
        return relacion


class PsicologoOficinaForm(forms.ModelForm):
    class Meta:
        model = PsicologoOficina
        fields = ["id_psicologo", "domicilio", "telefono", "id_pais", "id_provincia", "id_localidad", "id_zona", "id_estado"]
        widgets = {
            "id_psicologo": forms.Select(attrs={"class": "app-select"}),
            "domicilio": forms.TextInput(attrs={"class": "app-input", "placeholder": "Ej: San Martín 1234, piso 2"}),
            "telefono": forms.TextInput(attrs={"class": "app-input", "placeholder": "Telefono de contacto"}),
            "id_pais": forms.Select(attrs={"class": "app-select"}),
            "id_provincia": forms.Select(attrs={"class": "app-select"}),
            "id_localidad": forms.Select(attrs={"class": "app-select"}),
            "id_zona": forms.Select(attrs={"class": "app-select"}),
            "id_estado": forms.Select(attrs={"class": "app-select"}),
        }

    def __init__(self, *args, user=None, psicologo=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.psicologo = psicologo
        self.is_psicologo_user = bool(self.psicologo and not (self.user and (self.user.is_staff or self.user.is_superuser)))
        self.fields["id_psicologo"].queryset = Psicologo.objects.order_by("nombres", "dni")
        self.fields["id_pais"].queryset = Pais.objects.filter(flg_activo=True).order_by("dsc_pais")
        self.fields["id_provincia"].queryset = Provincia.objects.filter(flg_activo=True).order_by("dsc_provincia")
        self.fields["id_localidad"].queryset = Localidad.objects.filter(flg_activo=True).order_by("dsc_localidad")
        self.fields["id_zona"].queryset = Zona.objects.filter(flg_activo=True).order_by("dsc_zona")
        self.fields["id_estado"].queryset = Estado.objects.filter(flg_activo=True).order_by("dsc_estado")

        if self.instance and self.instance.pk and self.instance.id_psicologo_id:
            self.fields["id_psicologo"].queryset = Psicologo.objects.filter(
                pk=self.instance.id_psicologo_id
            )
            self.fields["id_psicologo"].initial = self.instance.id_psicologo
            self.fields["id_psicologo"].disabled = True

        elif self.is_psicologo_user:
            self.fields["id_psicologo"].queryset = Psicologo.objects.filter(
                pk=self.psicologo.pk
            )
            self.fields["id_psicologo"].initial = self.psicologo
            self.fields["id_psicologo"].disabled = True
            self.fields["id_estado"].required = False
            self.fields["id_estado"].widget = forms.HiddenInput()
            self.fields["id_estado"].initial = get_estado_activo()

        if self.is_psicologo_user:
            self.fields["id_psicologo"].widget = forms.HiddenInput()

    def save(self, commit=True):
        oficina = super().save(commit=False)
        if self.fields["id_psicologo"].disabled:
            if self.instance and self.instance.pk:
                oficina.id_psicologo = self.instance.id_psicologo
            elif self.psicologo:
                oficina.id_psicologo = self.psicologo
        if self.is_psicologo_user:
            oficina.id_estado = get_estado_activo()
        if commit:
            oficina.save()
            self.save_m2m()
        return oficina


class PsicologoRamaForm(forms.ModelForm):
    class Meta:
        model = PsicologoRama
        fields = ["id_psicologo", "id_rama", "id_estado"]
        widgets = {
            "id_psicologo": forms.Select(attrs={"class": "app-select"}),
            "id_rama": forms.Select(attrs={"class": "app-select"}),
            "id_estado": forms.Select(attrs={"class": "app-select"}),
        }

    def __init__(self, *args, user=None, psicologo=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.psicologo = psicologo
        self.is_psicologo_user = bool(
            self.psicologo and not (self.user and (self.user.is_staff or self.user.is_superuser))
        )

        self.fields["id_psicologo"].queryset = Psicologo.objects.order_by("nombres", "dni")
        self.fields["id_rama"].queryset = Rama.objects.filter(flg_activo=True).order_by("dsc_rama")
        self.fields["id_estado"].queryset = Estado.objects.filter(flg_activo=True).order_by("dsc_estado")

        if self.instance and self.instance.pk and self.instance.id_psicologo_id:
            self.fields["id_psicologo"].queryset = Psicologo.objects.filter(
                pk=self.instance.id_psicologo_id
            )
            self.fields["id_psicologo"].initial = self.instance.id_psicologo
            self.fields["id_psicologo"].disabled = True

        elif self.is_psicologo_user:
            self.fields["id_psicologo"].queryset = Psicologo.objects.filter(
                pk=self.psicologo.pk
            )
            self.fields["id_psicologo"].initial = self.psicologo
            self.fields["id_psicologo"].disabled = True

        if self.is_psicologo_user:
            self.fields["id_estado"].required = False
            self.fields["id_estado"].widget = forms.HiddenInput()
            self.fields["id_estado"].initial = (
                self.instance.id_estado if self.instance and self.instance.pk else get_estado_activo()
            )

        if self.is_psicologo_user:
            self.fields["id_psicologo"].widget = forms.HiddenInput()

    def clean(self):
        cleaned_data = super().clean()
        if self.instance and self.instance.pk and self.fields["id_psicologo"].disabled:
            psicologo = self.instance.id_psicologo
        elif self.fields["id_psicologo"].disabled:
            psicologo = self.psicologo
        else:
            psicologo = cleaned_data.get("id_psicologo")

        rama = cleaned_data.get("id_rama")

        if psicologo and rama:
            queryset = PsicologoRama.objects.filter(id_psicologo=psicologo, id_rama=rama)
            if self.instance.pk:
                queryset = queryset.exclude(pk=self.instance.pk)
            if queryset.exists():
                raise ValidationError("Esta rama ya esta cargada para el psicologo.")

        return cleaned_data

    def save(self, commit=True):
        psicologo_rama = super().save(commit=False)
        if self.fields["id_psicologo"].disabled:
            if self.instance and self.instance.pk:
                psicologo_rama.id_psicologo = self.instance.id_psicologo
            elif self.psicologo:
                psicologo_rama.id_psicologo = self.psicologo
        if self.is_psicologo_user:
            psicologo_rama.id_estado = get_estado_activo()
        if commit:
            psicologo_rama.save()
            self.save_m2m()
        return psicologo_rama


class PsicologoIdiomaForm(forms.ModelForm):
    class Meta:
        model = PsicologoIdioma
        fields = ["id_psicologo", "id_idioma", "id_estado"]
        widgets = {
            "id_psicologo": forms.Select(attrs={"class": "app-select"}),
            "id_idioma": forms.Select(attrs={"class": "app-select"}),
            "id_estado": forms.Select(attrs={"class": "app-select"}),
        }

    def __init__(self, *args, user=None, psicologo=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.psicologo = psicologo
        self.is_psicologo_user = bool(
            self.psicologo and not (
                self.user and (self.user.is_staff or self.user.is_superuser)
            )
        )

        self.fields["id_psicologo"].queryset = Psicologo.objects.order_by("nombres", "dni")
        self.fields["id_idioma"].queryset = Idioma.objects.filter(
            flg_activo=True
        ).order_by("dsc_idioma")
        self.fields["id_estado"].queryset = Estado.objects.filter(
            flg_activo=True
        ).order_by("dsc_estado")

        if self.instance and self.instance.pk and self.instance.id_psicologo_id:
            self.fields["id_psicologo"].queryset = Psicologo.objects.filter(
                pk=self.instance.id_psicologo_id
            )
            self.fields["id_psicologo"].initial = self.instance.id_psicologo
            self.fields["id_psicologo"].disabled = True

        elif self.is_psicologo_user:
            self.fields["id_psicologo"].queryset = Psicologo.objects.filter(
                pk=self.psicologo.pk
            )
            self.fields["id_psicologo"].initial = self.psicologo
            self.fields["id_psicologo"].disabled = True
            self.fields["id_estado"].required = False
            self.fields["id_estado"].widget = forms.HiddenInput()
            self.fields["id_estado"].initial = get_estado_activo()

        if self.is_psicologo_user:
            self.fields["id_psicologo"].widget = forms.HiddenInput()

    def clean(self):
        cleaned_data = super().clean()

        if self.instance and self.instance.pk and self.fields["id_psicologo"].disabled:
            psicologo = self.instance.id_psicologo
        elif self.fields["id_psicologo"].disabled:
            psicologo = self.psicologo
        else:
            psicologo = cleaned_data.get("id_psicologo")

        idioma = cleaned_data.get("id_idioma")

        if psicologo and idioma:
            queryset = PsicologoIdioma.objects.filter(
                id_psicologo=psicologo,
                id_idioma=idioma,
            )

            if self.instance.pk:
                queryset = queryset.exclude(pk=self.instance.pk)

            if queryset.exists():
                raise ValidationError("Este idioma ya esta cargado para el psicologo.")

        return cleaned_data

    def save(self, commit=True):
        idioma = super().save(commit=False)

        if self.fields["id_psicologo"].disabled:
            if self.instance and self.instance.pk:
                idioma.id_psicologo = self.instance.id_psicologo
            elif self.psicologo:
                idioma.id_psicologo = self.psicologo

        if self.is_psicologo_user:
            idioma.id_estado = get_estado_activo()

        if commit:
            idioma.save()
            self.save_m2m()

        return idioma


class PsicologoSobreMiForm(forms.ModelForm):
    class Meta:
        model = Psicologo
        fields = ["sobre_mi", "atiende_parejas", "atiende_familias"]
        widgets = {
            "sobre_mi": forms.Textarea(
                attrs={
                    "class": "about-input",
                    "rows": 10,
                    "placeholder": "Contá quién sos, tu experiencia, tu enfoque terapéutico, cómo trabajás y qué puede esperar una persona en sesión con vos.",
                }
            )
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["sobre_mi"].label = "Sobre mí"
        self.fields["sobre_mi"].required = False



class PacienteSobreMiForm(forms.ModelForm):
    class Meta:
        model = Paciente
        fields = ["sobre_mi"]
        widgets = {
            "sobre_mi": forms.Textarea(
                attrs={
                    "class": "about-input",
                    "rows": 10,
                    "placeholder": "Contá quién sos, tu experiencia, qué te llevó a buscar terapia, qué esperas de las sesiones y cualquier otra información que quieras compartir para que el psicólogo pueda conocerte mejor.",
                }
            )
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["sobre_mi"].label = "Sobre mí"
        self.fields["sobre_mi"].required = False


class PsicologoAtencionForm(forms.ModelForm):
    """Precio base de la sesion."""

    class Meta:
        model = Psicologo
        fields = ["valor_sesion_base"]
        widgets = {
            "valor_sesion_base": forms.NumberInput(
                attrs={"class": "app-input", "min": "0", "step": "100", "placeholder": "Ej: 30000"}
            ),
        }


class PsicologoCoberturaForm(forms.ModelForm):
    """Como cobra el psicologo: particular, reintegro y obras sociales que acepta."""

    class Meta:
        model = Psicologo
        fields = ["atiende_particular", "acepta_reintegro", "obras_sociales"]
        widgets = {"obras_sociales": forms.CheckboxSelectMultiple}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["obras_sociales"].queryset = ObraSocial.objects.filter(flg_activo=True).order_by(
            "dsc_obra_social"
        )
        self.fields["obras_sociales"].required = False

    def clean(self):
        cleaned = super().clean()
        if not (
            cleaned.get("atiende_particular")
            or cleaned.get("acepta_reintegro")
            or cleaned.get("obras_sociales")
        ):
            raise ValidationError("Elegí al menos una forma de atención: particular, reintegro u obra social.")
        return cleaned


class VinculoCoberturaForm(forms.ModelForm):
    """Modalidad de pago y cobertura de un paciente puntual."""

    class Meta:
        model = PsicologoPaciente
        fields = [
            "modalidad_pago",
            "obra_social",
            "nro_afiliado",
            "plan_cobertura",
            "coseguro",
            "precio_sesion",
            "sesiones_autorizadas",
            "sesiones_desde",
        ]
        widgets = {
            "modalidad_pago": forms.Select(attrs={"class": "app-select"}),
            "obra_social": forms.Select(attrs={"class": "app-select"}),
            "nro_afiliado": forms.TextInput(attrs={"class": "app-input"}),
            "plan_cobertura": forms.TextInput(attrs={"class": "app-input", "placeholder": "Ej: 310"}),
            "coseguro": forms.NumberInput(attrs={"class": "app-input", "min": "0", "step": "100"}),
            "precio_sesion": forms.NumberInput(attrs={"class": "app-input", "min": "0", "step": "any"}),
            "sesiones_autorizadas": forms.NumberInput(attrs={"class": "app-input", "min": "0"}),
            "sesiones_desde": forms.DateInput(attrs={"class": "app-input", "type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Solo las que atiende el psicologo, mas la ya guardada en este paciente
        # (aunque la haya dejado de atender) para no perder el dato al editar.
        self.fields["obra_social"].queryset = (
            ObraSocial.objects.filter(
                models.Q(flg_activo=True, psicologos=self.instance.id_psicologo_id)
                | models.Q(pk=self.instance.obra_social_id)
            )
            .distinct()
            .order_by("dsc_obra_social")
        )
        self.fields["obra_social"].empty_label = "Elegí una obra social"
        valor = self.instance.id_psicologo.valor_sesion_base
        if valor:
            self.fields["precio_sesion"].widget.attrs["placeholder"] = f"{valor:.0f}"

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("modalidad_pago") == PsicologoPaciente.MODALIDAD_OBRA_SOCIAL:
            if not cleaned.get("obra_social"):
                self.add_error("obra_social", "Indicá la obra social del paciente.")
            cleaned["precio_sesion"] = None
        else:
            # Los datos de cobertura solo aplican a pacientes de obra social.
            for campo in ("obra_social", "coseguro", "sesiones_autorizadas", "sesiones_desde"):
                cleaned[campo] = None
            cleaned["nro_afiliado"] = cleaned["plan_cobertura"] = ""
        return cleaned


class PacienteContactoForm(forms.ModelForm):
    """Contacto de emergencia y, si es menor, adulto responsable."""

    EMERGENCIA = ("emergencia_nombre", "emergencia_relacion", "emergencia_telefono")
    RESPONSABLE = ("responsable_nombre", "responsable_dni", "responsable_relacion", "responsable_telefono")

    class Meta:
        model = Paciente
        fields = [
            "emergencia_nombre",
            "emergencia_relacion",
            "emergencia_telefono",
            "responsable_nombre",
            "responsable_dni",
            "responsable_relacion",
            "responsable_telefono",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for nombre in ("emergencia_telefono", "responsable_telefono"):
            self.fields[nombre].widget.attrs.update({"inputmode": "tel", "placeholder": "Ej: 261 555 1234"})
        for nombre in ("emergencia_nombre", "emergencia_telefono"):
            self.fields[nombre].required = True
        if self.instance.es_menor:
            for nombre in self.RESPONSABLE:
                self.fields[nombre].required = True

    @property
    def campos_emergencia(self):
        return [self[nombre] for nombre in self.EMERGENCIA]

    @property
    def campos_responsable(self):
        return [self[nombre] for nombre in self.RESPONSABLE]

    def _clean_telefono(self, nombre):
        telefono = (self.cleaned_data.get(nombre) or "").strip()
        if telefono and not 6 <= len(re.sub(r"\D", "", telefono)) <= 15:
            raise ValidationError("Revisá el teléfono: tiene que tener entre 6 y 15 números.")
        return telefono

    def clean_emergencia_telefono(self):
        return self._clean_telefono("emergencia_telefono")

    def clean_responsable_telefono(self):
        return self._clean_telefono("responsable_telefono")
