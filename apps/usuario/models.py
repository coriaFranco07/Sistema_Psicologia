import secrets
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import (
    FileExtensionValidator,
    MaxValueValidator,
    MinValueValidator,
)
from django.db import models
from django.templatetags.static import static
from django.utils import timezone

from apps.parametro.models import (
    CicloVida,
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


MAX_SIZE_MB = 5
CICLO_VIDA_POR_EDAD = (
    (11, "INFANCIA"),
    (18, "ADOLESCENCIA"),
    (40, "ADULTEZ INICIAL"),
    (60, "ADULTEZ MADURA"),
)


def validate_photo_size(file_obj):
    if not file_obj:
        return

    max_size = MAX_SIZE_MB * 1024 * 1024
    if file_obj.size > max_size:
        raise ValidationError(f"La foto no puede superar los {MAX_SIZE_MB} MB.")


def calculate_age_from_birth_date(fch_nacimiento, today=None):
    if not fch_nacimiento:
        return None

    today = today or date.today()
    return today.year - fch_nacimiento.year - (
        (today.month, today.day) < (fch_nacimiento.month, fch_nacimiento.day)
    )


class EstadoSolicitudMixin:
    ESTADO_PENDIENTE = "PENDIENTE"
    ESTADO_APROBADO = "APROBADO"
    ESTADO_RECHAZADO = "RECHAZADO"
    ESTADOS_BLOQUEANTES = (
        ESTADO_PENDIENTE,
        ESTADO_APROBADO,
    )
    ESTADOS = (
        (ESTADO_PENDIENTE, "Pendiente"),
        (ESTADO_APROBADO, "Aprobado"),
        (ESTADO_RECHAZADO, "Rechazado"),
    )

    @classmethod
    def get_estado_queryset(cls):
        return Estado.objects.filter(
            dsc_estado__in=[codigo for codigo, _ in cls.ESTADOS],
            flg_activo=True,
        )

    @classmethod
    def normalize_estado_codigo(cls, value):
        if isinstance(value, Estado):
            return (value.dsc_estado or "").strip().upper()
        if value is None:
            return ""
        return str(value).strip().upper()

    @classmethod
    def get_estado_catalogo(cls, value):
        codigo = cls.normalize_estado_codigo(value)
        if not codigo:
            return None
        return (
            cls.get_estado_queryset()
            .filter(dsc_estado__iexact=codigo)
            .order_by("id_estado")
            .first()
        )

    @classmethod
    def require_estado_catalogo(cls, value):
        codigo = cls.normalize_estado_codigo(value)
        estado = cls.get_estado_catalogo(codigo)
        if estado is None:
            raise ValidationError(
                f"No existe un estado {codigo} configurado."
            )
        return estado

    @property
    def estado(self):
        if not getattr(self, "id_estado_id", None):
            return ""
        if hasattr(self, "id_estado") and self.id_estado is not None:
            return self.normalize_estado_codigo(self.id_estado)
        return ""

    @estado.setter
    def estado(self, value):
        if value in (None, ""):
            raise ValidationError("El estado es obligatorio.")
        self.id_estado = self.require_estado_catalogo(value)

    def get_estado_display(self):
        return dict(self.ESTADOS).get(self.estado, str(getattr(self, "id_estado", "") or ""))


class UsuarioBase(models.Model):
    nombres = models.CharField(max_length=100)
    email = models.EmailField(max_length=50, unique=True)
    dni = models.PositiveBigIntegerField(
        unique=True,
        validators=[MinValueValidator(1_000_000), MaxValueValidator(99_999_999)],
    )
    cuil = models.PositiveBigIntegerField(
        unique=True,
        null=True,
        blank=True,
        validators=[MinValueValidator(10_000_000_000), MaxValueValidator(99_999_999_999)],
    )
    fch_nacimiento = models.DateField(verbose_name="Fecha de nacimiento")
    foto = models.FileField(
        upload_to="personas/fotos/",
        null=True,
        blank=True,
        validators=[
            FileExtensionValidator(["jpg", "jpeg", "png", "webp"]),
            validate_photo_size,
        ],
    )
    sobre_mi = models.TextField(
        blank=True,
        default="",
        verbose_name="Sobre mí",
        help_text="Descripción sobre la persona.",
    )
    id_estado = models.ForeignKey(
        Estado,
        on_delete=models.RESTRICT,
        related_name="%(class)ss",
        verbose_name="Estado",
    )
    fch_creacion = models.DateTimeField(auto_now_add=True)
    fch_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True
        ordering = ("nombres", "dni")

    def clean(self):
        super().clean()
        if self.cuil:
            cuil = str(self.cuil)
            dni = str(self.dni).zfill(8)
            if len(cuil) != 11:
                raise ValidationError({"cuil": "El CUIL debe tener 11 dígitos."})
            if cuil[2:10] != dni:
                raise ValidationError(
                    {"cuil": "Los dígitos centrales del CUIL deben coincidir con el DNI."}
                )

    def __str__(self):
        return f"{self.nombres} - DNI {self.dni}"

    @property
    def edad(self):
        return calculate_age_from_birth_date(self.fch_nacimiento)

    @property
    def foto_url(self):
        if self.foto:
            return self.foto.url
        return static("images/foto_usuario_default.png")

    @property
    def datos_personales_rel(self):
        try:
            return self.datos_personales
        except Exception:
            return None


class MatriculaMixin(models.Model):
    """Matricula profesional: numero y provincia (o Nacion) que la otorgo."""

    matricula_nro = models.CharField(
        max_length=20,
        blank=True,
        default="",
        verbose_name="Número de matrícula",
        help_text="Tal como figura en tu credencial del colegio profesional.",
    )
    matricula_provincia = models.ForeignKey(
        Provincia,
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Provincia de la matrícula",
        help_text="La jurisdicción que te matriculó.",
    )

    class Meta:
        abstract = True

    @property
    def matricula_texto(self):
        if not self.matricula_nro:
            return ""
        provincia = f" ({self.matricula_provincia.dsc_provincia.title()})" if self.matricula_provincia_id else ""
        return f"Matrícula {self.matricula_nro}{provincia}"


class AceptacionTerminosMixin(models.Model):
    """Deja constancia de que version de los terminos acepto y cuando."""

    terminos_version = models.CharField(max_length=20, blank=True, default="", editable=False)
    terminos_aceptados_en = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        abstract = True


class Psicologo(MatriculaMixin, AceptacionTerminosMixin, UsuarioBase):
    # El alta rapida no la pide (ver altas.py).
    fch_nacimiento = models.DateField(null=True, verbose_name="Fecha de nacimiento")
    verificado = models.BooleanField(
        default=True,
        editable=False,
        verbose_name="Aparece en el buscador",
        help_text="Un administrador reviso su titulo y su identidad.",
    )
    matricula_verificada_en = models.DateTimeField(null=True, blank=True, editable=False)
    titulo = models.FileField(
        upload_to="psicologos/titulos/",
        default="",
        verbose_name="Titulo",
        validators=[FileExtensionValidator(["pdf"])],
    )
    valor_sesion_base = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        verbose_name="Valor de la sesion",
        help_text="Precio de tu sesion individual. Si lo dejas vacio no se muestra precio en tu perfil.",
    )
    atiende_particular = models.BooleanField(
        default=True,
        verbose_name="Atiendo de forma particular",
    )
    acepta_reintegro = models.BooleanField(
        default=False,
        verbose_name="Doy factura o recibo para reintegro",
        help_text="El paciente paga la sesion y despues pide el reintegro a su prepaga.",
    )
    # Lo ven los pacientes en el buscador y habilita Parejas y familias en el menu.
    atiende_parejas = models.BooleanField(default=False, verbose_name="Atiendo parejas")
    atiende_familias = models.BooleanField(default=False, verbose_name="Atiendo familias")
    obras_sociales = models.ManyToManyField(
        ObraSocial,
        blank=True,
        related_name="psicologos",
        verbose_name="Obras sociales y prepagas que acepto",
    )

    class Meta(UsuarioBase.Meta):
        verbose_name = "Psicologo"
        verbose_name_plural = "Psicologos"

    @property
    def atiende_a(self):
        """"Personas, parejas y familias", segun lo que eligio en su perfil."""
        extra = [n for n, si in (("parejas", self.atiende_parejas), ("familias", self.atiende_familias)) if si]
        return " y ".join(filter(None, [", ".join(["Personas", *extra[:-1]]), *extra[-1:]]))

    def __init__(self, *args, **kwargs):
        self._pending_id_rama = kwargs.pop("id_rama", None)
        super().__init__(*args, **kwargs)

    @staticmethod
    def get_default_rama_estado():
        return Estado.objects.filter(dsc_estado__iexact="ACTIVO", flg_activo=True).first()

    def get_ramas_activas(self):
        if not self.pk:
            return []

        ramas_prefetch = getattr(self, "ramas_activas", None)
        if ramas_prefetch is not None:
            return ramas_prefetch

        return list(
            self.ramas.select_related("id_rama", "id_estado")
            .filter(id_estado__dsc_estado__iexact="ACTIVO", id_estado__flg_activo=True)
            .order_by("id_psico_rama")
        )

    @property
    def rama_principal_rel(self):
        if not self.pk:
            return None

        ramas = self.get_ramas_activas()
        if ramas:
            return ramas[0]

        return (
            self.ramas.select_related("id_rama", "id_estado")
            .order_by("id_psico_rama")
            .first()
        )

    @property
    def id_rama(self):
        rama_principal = self.rama_principal_rel
        return rama_principal.id_rama if rama_principal else None

    @id_rama.setter
    def id_rama(self, value):
        self._pending_id_rama = value

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)

        if self._pending_id_rama is None:
            return

        rama_relacion = self.ramas.order_by("id_psico_rama").first()

        rama = self._pending_id_rama

        if rama is None:
            return

        if isinstance(rama, int):
            rama = Rama.objects.get(pk=rama)

        estado = (
            rama_relacion.id_estado
            if rama_relacion is not None
            else self.get_default_rama_estado()
        )

        if rama_relacion is None and estado is None:
            self._pending_id_rama = None
            return

        if rama_relacion is None:
            PsicologoRama.objects.create(
                id_psicologo=self,
                id_rama=rama,
                id_estado=estado,
            )
        else:
            rama_relacion.id_rama = rama
            rama_relacion.id_estado = estado
            rama_relacion.save(update_fields=["id_rama", "id_estado"])

        if hasattr(self, "ramas_activas"):
            delattr(self, "ramas_activas")

        self._pending_id_rama = None


class PsicologoRama(models.Model):
    id_psico_rama = models.AutoField(primary_key=True, db_column="id_psico_rama")
    id_psicologo = models.ForeignKey(
        Psicologo,
        on_delete=models.CASCADE,
        related_name="ramas",
        verbose_name="Psicologo",
    )
    id_rama = models.ForeignKey(
        Rama,
        on_delete=models.RESTRICT,
        related_name="psicologo_ramas",
        verbose_name="Rama",
    )
    id_estado = models.ForeignKey(
        Estado,
        on_delete=models.RESTRICT,
        related_name="psicologo_ramas",
        verbose_name="Estado",
    )

    class Meta:
        verbose_name = "Rama del psicologo"
        verbose_name_plural = "Ramas de los psicologos"
        constraints = [
            models.UniqueConstraint(
                fields=("id_psicologo", "id_rama"),
                name="uniq_psicologo_rama",
            )
        ]

    def __str__(self):
        return f"{self.id_psicologo.nombres} - {self.id_rama.dsc_rama}"


class PsicologoPendiente(MatriculaMixin, AceptacionTerminosMixin, EstadoSolicitudMixin, models.Model):


    nombres = models.CharField(max_length=100)
    email = models.EmailField(max_length=50)
    dni = models.PositiveBigIntegerField(
        validators=[MinValueValidator(1_000_000), MaxValueValidator(99_999_999)]
    )
    cuil = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(10_000_000_000), MaxValueValidator(99_999_999_999)],
    )
    fch_nacimiento = models.DateField(null=True, verbose_name="Fecha de nacimiento")
    foto = models.FileField(
        upload_to="personas/fotos/",
        null=True,
        blank=True,
        validators=[
            FileExtensionValidator(["jpg", "jpeg", "png", "webp"]),
            validate_photo_size,
        ],
    )
    titulo = models.FileField(
        upload_to="psicologos/titulos/",
        verbose_name="Titulo",
        validators=[FileExtensionValidator(["pdf"])],
    )
    # Para que el administrador verifique quien manda la solicitud: solo las ve el staff.
    dni_frente = models.FileField(
        upload_to="psicologos/identidad/",
        blank=True,
        verbose_name="Foto del DNI, frente",
        validators=[FileExtensionValidator(["jpg", "jpeg", "png", "webp"]), validate_photo_size],
    )
    dni_dorso = models.FileField(
        upload_to="psicologos/identidad/",
        blank=True,
        verbose_name="Foto del DNI, dorso",
        validators=[FileExtensionValidator(["jpg", "jpeg", "png", "webp"]), validate_photo_size],
    )
    foto_identidad = models.FileField(
        upload_to="psicologos/identidad/",
        blank=True,
        verbose_name="Foto para verificar tu identidad",
        validators=[FileExtensionValidator(["jpg", "jpeg", "png", "webp"]), validate_photo_size],
    )
    sobre_mi = models.TextField(
        blank=True,
        default="",
        verbose_name="Sobre mí",
        help_text="Descripción breve del enfoque, experiencia y forma de trabajo del psicólogo.",
    )
    telefono = models.CharField(max_length=25, default="")
    domicilio = models.CharField(max_length=200, default="")
    id_sexo = models.ForeignKey(Sexo, on_delete=models.RESTRICT, null=True, verbose_name="Sexo")
    id_std_civil = models.ForeignKey(
        TipoCivil,
        on_delete=models.RESTRICT, null=True,
        verbose_name="Estado civil",
    )
    id_pais = models.ForeignKey(Pais, on_delete=models.RESTRICT, null=True, verbose_name="Pais")
    id_provincia = models.ForeignKey(
        Provincia,
        on_delete=models.RESTRICT, null=True,
        verbose_name="Provincia",
    )
    id_localidad = models.ForeignKey(
        Localidad,
        on_delete=models.RESTRICT, null=True,
        verbose_name="Localidad",
    )
    id_zona = models.ForeignKey(Zona, on_delete=models.RESTRICT, null=True, verbose_name="Zona")
    password_hash = models.CharField(max_length=128)
    id_estado = models.ForeignKey(
        Estado,
        on_delete=models.RESTRICT,
        related_name="psicologos_pendientes",
        verbose_name="Estado",
    )
    observacion_rechazo = models.TextField(blank=True, default="")
    psicologo = models.OneToOneField(
        Psicologo,
        on_delete=models.SET_NULL,
        related_name="solicitud_origen",
        null=True,
        blank=True,
    )
    fch_creacion = models.DateTimeField(auto_now_add=True)
    fch_actualizacion = models.DateTimeField(auto_now=True)
    fch_resolucion = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-fch_creacion",)
        verbose_name = "Psicologo pendiente"
        verbose_name_plural = "Psicologos pendientes"

    def __init__(self, *args, **kwargs):
        self._pending_ramas = kwargs.pop("ramas_seleccionadas", None)
        rama_inicial = kwargs.pop("id_rama", None)
        if rama_inicial is not None and self._pending_ramas is None:
            self._pending_ramas = self.normalize_rama_ids([rama_inicial])
        super().__init__(*args, **kwargs)

    def __str__(self):
        return f"{self.nombres} - DNI {self.dni} ({self.get_estado_display()})"
    
    @property
    def edad(self):
        return calculate_age_from_birth_date(self.fch_nacimiento)

    @property
    def foto_url(self):
        if self.foto:
            return self.foto.url
        return static("images/foto_usuario_default.png")

    @staticmethod
    def normalize_rama_ids(ramas):
        if ramas is None:
            return None

        rama_ids = []
        vistos = set()
        for rama in ramas:
            rama_id = rama.pk if isinstance(rama, Rama) else int(rama)
            if rama_id in vistos:
                continue
            vistos.add(rama_id)
            rama_ids.append(rama_id)
        return rama_ids

    def set_ramas_pendientes(self, ramas):
        self._pending_ramas = self.normalize_rama_ids(ramas)

    def get_ramas_pendientes(self):
        if not self.pk:
            if self._pending_ramas is None:
                return []
            ramas_map = Rama.objects.in_bulk(self._pending_ramas)
            return [ramas_map[rama_id] for rama_id in self._pending_ramas if rama_id in ramas_map]

        relaciones_prefetch = getattr(self, "ramas_pendientes_prefetch", None)
        if relaciones_prefetch is not None:
            return [relacion.id_rama for relacion in relaciones_prefetch]

        return [
            relacion.id_rama
            for relacion in self.ramas_pendientes.select_related("id_rama").order_by(
                "id_psico_pend_rama"
            )
        ]

    @property
    def id_rama(self):
        ramas = self.get_ramas_pendientes()
        return ramas[0] if ramas else None

    @id_rama.setter
    def id_rama(self, value):
        self.set_ramas_pendientes([value] if value else [])

    @property
    def ramas_descripcion(self):
        ramas = self.get_ramas_pendientes()
        if not ramas:
            return "-"
        return ", ".join(rama.dsc_rama for rama in ramas)

    def sync_pending_ramas(self):
        if self._pending_ramas is None or not self.pk:
            return

        self._pending_ramas = self.normalize_rama_ids(self._pending_ramas)
        self.ramas_pendientes.all().delete()
        if self._pending_ramas:
            PsicologoPendienteRama.objects.bulk_create(
                [
                    PsicologoPendienteRama(
                        id_psicologo_pendiente=self,
                        id_rama_id=rama_id,
                    )
                    for rama_id in self._pending_ramas
                ]
            )

        if hasattr(self, "ramas_pendientes_prefetch"):
            delattr(self, "ramas_pendientes_prefetch")

        self._pending_ramas = None

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self.sync_pending_ramas()


class PsicologoPendienteRama(models.Model):
    id_psico_pend_rama = models.AutoField(primary_key=True, db_column="id_psico_pend_rama")
    id_psicologo_pendiente = models.ForeignKey(
        PsicologoPendiente,
        on_delete=models.CASCADE,
        related_name="ramas_pendientes",
        verbose_name="Solicitud de psicologo",
    )
    id_rama = models.ForeignKey(
        Rama,
        on_delete=models.RESTRICT,
        related_name="psicologo_pendiente_ramas",
        verbose_name="Rama",
    )

    class Meta:
        verbose_name = "Rama seleccionada en solicitud"
        verbose_name_plural = "Ramas seleccionadas en solicitudes"
        constraints = [
            models.UniqueConstraint(
                fields=("id_psicologo_pendiente", "id_rama"),
                name="uniq_psicologo_pendiente_rama",
            )
        ]

    def __str__(self):
        return f"{self.id_psicologo_pendiente.nombres} - {self.id_rama.dsc_rama}"


class Paciente(UsuarioBase):
    """Un paciente con cuenta, o la ficha que cargo su psicologo ("sin cuenta").

    La ficha sin cuenta no tiene DNI (que es el usuario de acceso). Lo que escribio
    el psicologo va en los campos contacto_*, que no son unicos: asi no choca con
    la cuenta de otra persona ni revela que existe. Al registrarse con la invitacion,
    la cuenta se une a la ficha (ver fichas.py).
    """

    # Obligatorios para el que se registra (blank=False), vacios en la ficha sin cuenta.
    email = models.EmailField(max_length=50, unique=True, null=True)
    dni = models.PositiveBigIntegerField(
        unique=True,
        null=True,
        validators=[MinValueValidator(1_000_000), MaxValueValidator(99_999_999)],
    )
    fch_nacimiento = models.DateField(null=True, verbose_name="Fecha de nacimiento")
    contacto_telefono = models.CharField(max_length=25, blank=True, default="", verbose_name="Teléfono")
    contacto_email = models.EmailField(max_length=50, blank=True, default="", verbose_name="Email")
    contacto_dni = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1_000_000), MaxValueValidator(99_999_999)],
        verbose_name="DNI",
    )
    id_ocupacion = models.ForeignKey(
        Ocupacion,
        on_delete=models.RESTRICT,
        null=True,
        related_name="pacientes",
        verbose_name="Ocupacion",
    )
    id_ciclo_vida = models.ForeignKey(
        CicloVida,
        on_delete=models.RESTRICT,
        null=True,
        related_name="pacientes",
        verbose_name="Ciclo de vida",
    )
    id_grado_estudio = models.ForeignKey(
        GradoEstudio,
        on_delete=models.RESTRICT,
        null=True,
        related_name="pacientes",
        verbose_name="Grado de estudio",
    )
    emergencia_nombre = models.CharField(max_length=100, blank=True, default="", verbose_name="Nombre y apellido")
    emergencia_relacion = models.CharField(
        max_length=40, blank=True, default="", verbose_name="Relación", help_text="Ej: madre, pareja, amigo."
    )
    emergencia_telefono = models.CharField(max_length=25, blank=True, default="", verbose_name="Teléfono")
    responsable_nombre = models.CharField(max_length=100, blank=True, default="", verbose_name="Nombre y apellido")
    responsable_dni = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1_000_000), MaxValueValidator(99_999_999)],
        verbose_name="DNI",
    )
    responsable_relacion = models.CharField(
        max_length=40, blank=True, default="", verbose_name="Relación", help_text="Ej: madre, padre, tutor."
    )
    responsable_telefono = models.CharField(max_length=25, blank=True, default="", verbose_name="Teléfono")

    class Meta(UsuarioBase.Meta):
        verbose_name = "Paciente"
        verbose_name_plural = "Pacientes"

    def __str__(self):
        return f"{self.nombres} (sin cuenta)" if self.sin_cuenta else super().__str__()

    @property
    def sin_cuenta(self):
        return self.dni is None

    @property
    def dni_contacto(self):
        return self.dni or self.contacto_dni

    @property
    def email_contacto(self):
        return self.email or self.contacto_email

    @property
    def telefono_contacto(self):
        datos = self.datos_personales_rel
        return (datos.telefono if datos else "") or self.contacto_telefono

    @property
    def es_menor(self):
        return self.edad is not None and self.edad < 18

    @property
    def contacto_incompleto(self):
        falta_emergencia = not (self.emergencia_nombre and self.emergencia_telefono)
        falta_responsable = self.es_menor and not (self.responsable_nombre and self.responsable_telefono)
        return falta_emergencia or falta_responsable

    @classmethod
    def get_ciclo_vida_descripcion_by_age(cls, edad):
        if edad is None or edad < 0:
            return None

        for edad_maxima, descripcion in CICLO_VIDA_POR_EDAD:
            if edad < edad_maxima:
                return descripcion
        return "VEJEZ"

    def assign_ciclo_vida_from_birth_date(self):
        descripcion = self.get_ciclo_vida_descripcion_by_age(self.edad)
        if not descripcion:
            return None

        ciclo_vida = (
            CicloVida.objects.filter(dsc_ciclo_vida__iexact=descripcion, flg_activo=True)
            .order_by("id_ciclo_vida")
            .first()
        )
        if ciclo_vida is None:
            raise ValidationError(
                {
                    "fch_nacimiento": (
                        f"No existe un ciclo de vida activo configurado para '{descripcion}'."
                    )
                }
            )

        self.id_ciclo_vida = ciclo_vida
        return ciclo_vida

    def clean(self):
        super().clean()
        if self.fch_nacimiento:
            self.assign_ciclo_vida_from_birth_date()

    def save(self, *args, **kwargs):
        if self.fch_nacimiento:
            self.assign_ciclo_vida_from_birth_date()
        super().save(*args, **kwargs)


class PacientePendiente(AceptacionTerminosMixin, EstadoSolicitudMixin, models.Model):
    nombres = models.CharField(max_length=100)
    email = models.EmailField(max_length=50)
    dni = models.PositiveBigIntegerField(
        validators=[MinValueValidator(1_000_000), MaxValueValidator(99_999_999)]
    )
    cuil = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(10_000_000_000), MaxValueValidator(99_999_999_999)],
    )
    fch_nacimiento = models.DateField(verbose_name="Fecha de nacimiento")
    foto = models.FileField(
        upload_to="personas/fotos/",
        null=True,
        blank=True,
        validators=[
            FileExtensionValidator(["jpg", "jpeg", "png", "webp"]),
            validate_photo_size,
        ],
    )
    sobre_mi = models.TextField(
        blank=True,
        default="",
        verbose_name="Sobre mí",
        help_text="Descripción sobre la persona.",
    )
    id_ocupacion = models.ForeignKey(
        Ocupacion,
        on_delete=models.RESTRICT,
        related_name="pacientes_pendientes",
        verbose_name="Ocupacion",
    )
    id_ciclo_vida = models.ForeignKey(
        CicloVida,
        on_delete=models.RESTRICT,
        related_name="pacientes_pendientes",
        verbose_name="Ciclo de vida",
        null=True,
        blank=True,
    )
    id_grado_estudio = models.ForeignKey(
        GradoEstudio,
        on_delete=models.RESTRICT,
        related_name="pacientes_pendientes",
        verbose_name="Grado de estudio",
    )
    telefono = models.CharField(max_length=25)
    domicilio = models.CharField(max_length=200)
    id_sexo = models.ForeignKey(Sexo, on_delete=models.RESTRICT, verbose_name="Sexo")
    id_std_civil = models.ForeignKey(
        TipoCivil,
        on_delete=models.RESTRICT,
        verbose_name="Estado civil",
    )
    id_pais = models.ForeignKey(Pais, on_delete=models.RESTRICT, verbose_name="Pais")
    id_provincia = models.ForeignKey(
        Provincia,
        on_delete=models.RESTRICT,
        verbose_name="Provincia",
    )
    id_localidad = models.ForeignKey(
        Localidad,
        on_delete=models.RESTRICT,
        verbose_name="Localidad",
    )
    id_zona = models.ForeignKey(Zona, on_delete=models.RESTRICT, verbose_name="Zona")
    password_hash = models.CharField(max_length=128)
    id_estado = models.ForeignKey(
        Estado,
        on_delete=models.RESTRICT,
        related_name="pacientes_pendientes_estado",
        verbose_name="Estado",
    )
    observacion_rechazo = models.TextField(blank=True, default="")
    paciente = models.OneToOneField(
        Paciente,
        on_delete=models.SET_NULL,
        related_name="solicitud_origen",
        null=True,
        blank=True,
    )
    fch_creacion = models.DateTimeField(auto_now_add=True)
    fch_actualizacion = models.DateTimeField(auto_now=True)
    fch_resolucion = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-fch_creacion",)
        verbose_name = "Paciente pendiente"
        verbose_name_plural = "Pacientes pendientes"

    def __str__(self):
        return f"{self.nombres} - DNI {self.dni} ({self.get_estado_display()})"
    
    @property
    def edad(self):
        return calculate_age_from_birth_date(self.fch_nacimiento)

    @property
    def foto_url(self):
        if self.foto:
            return self.foto.url
        return static("images/foto_usuario_default.png")

    def assign_ciclo_vida_from_birth_date(self):
        descripcion = Paciente.get_ciclo_vida_descripcion_by_age(self.edad)
        if not descripcion:
            return None

        ciclo_vida = (
            CicloVida.objects.filter(dsc_ciclo_vida__iexact=descripcion, flg_activo=True)
            .order_by("id_ciclo_vida")
            .first()
        )
        if ciclo_vida is None:
            raise ValidationError(
                {
                    "fch_nacimiento": (
                        f"No existe un ciclo de vida activo configurado para '{descripcion}'."
                    )
                }
            )

        self.id_ciclo_vida = ciclo_vida
        return ciclo_vida

    def clean(self):
        super().clean()
        if self.fch_nacimiento:
            self.assign_ciclo_vida_from_birth_date()

    def save(self, *args, **kwargs):
        if self.fch_nacimiento:
            self.assign_ciclo_vida_from_birth_date()
        super().save(*args, **kwargs)


class PsicologoPaciente(models.Model):
    id_psicologo_paciente = models.AutoField(
        primary_key=True,
        db_column="id_psicologo_paciente",
    )
    id_psicologo = models.ForeignKey(
        Psicologo,
        on_delete=models.CASCADE,
        related_name="psicologo_pacientes",
        verbose_name="Psicologo",
    )
    id_paciente = models.ForeignKey(
        Paciente,
        on_delete=models.CASCADE,
        related_name="psicologo_pacientes",
        verbose_name="Paciente",
    )
    fecha_inicio = models.DateTimeField(
        default=timezone.now,
        verbose_name="Fecha inicio",
    )
    fecha_fin = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Fecha fin",
    )
    id_estado = models.ForeignKey(
        Estado,
        on_delete=models.RESTRICT,
        related_name="psicologo_pacientes",
        verbose_name="Estado",
    )

    MODALIDAD_PARTICULAR = "PARTICULAR"
    MODALIDAD_REINTEGRO = "REINTEGRO"
    MODALIDAD_OBRA_SOCIAL = "OBRA_SOCIAL"
    MODALIDAD_PAGO_CHOICES = (
        (MODALIDAD_PARTICULAR, "Particular"),
        (MODALIDAD_REINTEGRO, "Particular con reintegro"),
        (MODALIDAD_OBRA_SOCIAL, "Obra social / prepaga"),
    )
    modalidad_pago = models.CharField(
        max_length=12,
        choices=MODALIDAD_PAGO_CHOICES,
        default=MODALIDAD_PARTICULAR,
        verbose_name="Modalidad de pago",
    )
    obra_social = models.ForeignKey(
        ObraSocial,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="vinculos",
        verbose_name="Obra social / prepaga",
    )
    nro_afiliado = models.CharField(max_length=40, blank=True, default="", verbose_name="Numero de afiliado")
    plan_cobertura = models.CharField(max_length=60, blank=True, default="", verbose_name="Plan")
    coseguro = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        verbose_name="Coseguro por sesion",
        help_text="Lo que paga el paciente en cada sesion, si corresponde.",
    )
    precio_sesion = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        verbose_name="Precio de la sesión para este paciente",
        help_text="Dejalo vacío para cobrarle tu valor general.",
    )
    sesiones_autorizadas = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Sesiones autorizadas",
        help_text="Cantidad de sesiones que autorizo la obra social para el periodo.",
    )
    sesiones_desde = models.DateField(
        null=True,
        blank=True,
        verbose_name="Autorizadas desde",
        help_text="Desde que fecha se cuentan las sesiones autorizadas.",
    )

    @property
    def es_obra_social(self):
        return self.modalidad_pago == self.MODALIDAD_OBRA_SOCIAL

    class Meta:
        ordering = ("-fecha_inicio", "id_psicologo_paciente")
        verbose_name = "Psicologo paciente"
        verbose_name_plural = "Psicologos pacientes"
        constraints = [
            models.UniqueConstraint(
                fields=("id_psicologo", "id_paciente"),
                name="uniq_psicologo_paciente",
            )
        ]

    def __str__(self):
        return (
            f"{self.id_psicologo.nombres} - {self.id_paciente.nombres} "
            f"({self.id_estado})"
        )


class PsicologoPacientePendiente(EstadoSolicitudMixin, models.Model):


    id_psicologo_paciente_pendiente = models.AutoField(
        primary_key=True,
        db_column="id_psicologo_paciente_pendiente",
    )
    id_psicologo = models.ForeignKey(
        Psicologo,
        on_delete=models.CASCADE,
        related_name="psicologo_paciente_pendientes",
        verbose_name="Psicologo",
    )
    id_paciente = models.ForeignKey(
        Paciente,
        on_delete=models.CASCADE,
        related_name="psicologo_paciente_pendientes",
        verbose_name="Paciente",
    )
    fecha_hora = models.DateTimeField(
        default=timezone.now,
        verbose_name="Fecha y hora",
    )
    id_estado = models.ForeignKey(
        Estado,
        on_delete=models.RESTRICT,
        related_name="psicologo_paciente_pendientes",
        verbose_name="Estado",
    )

    class Meta:
        ordering = ("-fecha_hora", "id_psicologo_paciente_pendiente")
        verbose_name = "Psicologo paciente pendiente"
        verbose_name_plural = "Psicologos pacientes pendientes"

    def __str__(self):
        return (
            f"{self.id_psicologo.nombres} - {self.id_paciente.nombres} "
            f"({self.get_estado_display()})"
        )

    @classmethod
    def get_bloqueantes_queryset(cls, *, psicologo, paciente, exclude_pk=None):
        queryset = cls.objects.filter(
            id_psicologo=psicologo,
            id_paciente=paciente,
            id_estado__dsc_estado__in=cls.ESTADOS_BLOQUEANTES,
        )
        if exclude_pk is not None:
            queryset = queryset.exclude(pk=exclude_pk)
        return queryset

def sync_psicologo_paciente_activo(*, psicologo, paciente, fecha_inicio=None):
    estado_activo = (
        Estado.objects.filter(dsc_estado__iexact="ACTIVO", flg_activo=True)
        .order_by("id_estado")
        .first()
    )
    if estado_activo is None:
        raise ValidationError(
            "No existe un estado ACTIVO configurado para registrar el vinculo."
        )

    fecha_inicio = fecha_inicio or timezone.now()
    relacion, created = PsicologoPaciente.objects.get_or_create(
        id_psicologo=psicologo,
        id_paciente=paciente,
        defaults={
            "fecha_inicio": fecha_inicio,
            "fecha_fin": None,
            "id_estado": estado_activo,
        },
    )

    if created:
        return relacion

    update_fields = []
    if relacion.id_estado_id != estado_activo.pk:
        relacion.id_estado = estado_activo
        update_fields.append("id_estado")
    if relacion.fecha_inicio != fecha_inicio:
        relacion.fecha_inicio = fecha_inicio
        update_fields.append("fecha_inicio")
    if relacion.fecha_fin is not None:
        relacion.fecha_fin = None
        update_fields.append("fecha_fin")

    if update_fields:
        relacion.save(update_fields=update_fields)

    return relacion


class PsicologoOficina(models.Model):
    id_psicologo = models.ForeignKey(
        Psicologo,
        on_delete=models.CASCADE,
        related_name="oficinas",
        verbose_name="Psicologo",
    )
    domicilio = models.CharField(max_length=200, verbose_name="Domicilio")
    telefono = models.CharField(max_length=25, verbose_name="Teléfono")
    id_pais = models.ForeignKey(Pais, on_delete=models.RESTRICT, verbose_name="Pais")
    id_provincia = models.ForeignKey(
        Provincia,
        on_delete=models.RESTRICT,
        verbose_name="Provincia",
    )
    id_localidad = models.ForeignKey(
        Localidad,
        on_delete=models.RESTRICT,
        verbose_name="Localidad",
    )
    id_zona = models.ForeignKey(Zona, on_delete=models.RESTRICT, verbose_name="Zona")
    id_estado = models.ForeignKey(
        Estado,
        on_delete=models.RESTRICT,
        related_name="psicologo_oficina",
        verbose_name="Estado",
    )

    class Meta:
        verbose_name = "Oficina del psicólogo"
        verbose_name_plural = "Oficinas de los psicólogos"

    def __str__(self):
        return f"{self.id_psicologo.nombres} - {self.domicilio}"

    @property
    def direccion(self):
        """Como se le muestra al paciente donde es la sesion."""
        return f"{self.domicilio}, {self.id_localidad.dsc_localidad}"

    @property
    def activa(self):
        return self.id_estado.dsc_estado.strip().upper() != "INACTIVO"

    @classmethod
    def activas_de(cls, psicologo):
        return (
            cls.objects.select_related("id_localidad", "id_estado")
            .filter(id_psicologo=psicologo)
            .exclude(id_estado__dsc_estado__iexact="INACTIVO")
            .order_by("domicilio")
        )
    


class PsicologoIdioma(models.Model):
    id_psicologo = models.ForeignKey(
        Psicologo,
        on_delete=models.CASCADE,
        related_name="idiomas",
        verbose_name="Psicologo",
    )
    id_idioma = models.ForeignKey(
        Idioma,
        on_delete=models.RESTRICT,
        verbose_name="Idioma",
    )
    id_estado = models.ForeignKey(
        Estado,
        on_delete=models.RESTRICT,
        related_name="psicologo_idioma",
        verbose_name="Estado",
    )

    class Meta:
        verbose_name = "Idioma del psicólogo"
        verbose_name_plural = "Idiomas de los psicólogos"

    def __str__(self):
        return f"{self.id_psicologo.nombres} - {self.id_idioma.dsc_idioma}"


class Grupo(models.Model):
    """Una pareja o familia que se atiende junta. Cada persona conserva su ficha y su historia.
    En pantalla nunca se dice "grupo" (ver apps/agenda/grupos.py)."""

    PAREJA, FAMILIA = "PAREJA", "FAMILIA"
    TIPO_CHOICES = ((PAREJA, "Pareja"), (FAMILIA, "Familia"))
    PARTES, UNO = "PARTES", "UNO"
    PAGO_CHOICES = ((PARTES, "Entre todos, en partes iguales"), (UNO, "Una sola persona"))

    psicologo = models.ForeignKey(Psicologo, on_delete=models.CASCADE, related_name="grupos")
    tipo = models.CharField(max_length=8, choices=TIPO_CHOICES, default=PAREJA, verbose_name="¿Qué son?")
    nombre = models.CharField(
        max_length=80, blank=True, default="", verbose_name="Nombre", help_text="Lo ves solo vos. Ej: Familia Pérez.",
    )
    duracion_minutos = models.PositiveSmallIntegerField(
        default=90, validators=[MinValueValidator(30), MaxValueValidator(180)], verbose_name="Duración (minutos)"
    )
    precio_sesion = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0"))], verbose_name="Precio de la sesión ($)",
        help_text="El total, no lo que paga cada uno.",
    )
    forma_pago = models.CharField(max_length=6, choices=PAGO_CHOICES, default=PARTES, verbose_name="¿Quién paga?")
    pagador = models.ForeignKey(
        Paciente, on_delete=models.SET_NULL, null=True, blank=True, related_name="grupos_que_paga", verbose_name="Paga"
    )
    creado_en = models.DateTimeField(default=timezone.now, editable=False)
    cerrado_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-creado_en", "-pk")
        verbose_name = "pareja o familia"
        verbose_name_plural = "parejas y familias"

    def __str__(self):
        return self.nombre_visible

    @property
    def activo(self):
        return self.cerrado_en is None

    @property
    def personas(self):
        """Los que estan hoy o, si ya se cerro, todos los que estuvieron (usa el prefetch)."""
        miembros = sorted(self.miembros.all(), key=lambda m: m.pk)
        return list(dict.fromkeys(m.paciente for m in miembros if m.hasta is None or not self.activo))

    @property
    def quienes(self):
        *primeros, ultimo = [p.nombres for p in self.personas] or [""]
        return f"{', '.join(primeros)} y {ultimo}" if primeros else ultimo

    @property
    def nombre_visible(self):
        return self.nombre or self.quienes


class GrupoMiembro(models.Model):
    grupo = models.ForeignKey(Grupo, on_delete=models.CASCADE, related_name="miembros")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="grupos")
    desde = models.DateTimeField(default=timezone.now)
    hasta = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "integrante"
        verbose_name_plural = "integrantes"
        constraints = [
            models.UniqueConstraint(
                fields=("grupo", "paciente"), condition=models.Q(hasta__isnull=True), name="uniq_miembro_activo"
            )
        ]


class InvitacionPaciente(models.Model):
    """Invitacion por link que un psicologo le manda a un paciente.

    El paciente que se registra con el link queda dado de alta (sin pasar por la
    aprobacion de un administrador) y vinculado de inmediato al psicologo que
    invito. El token es secreto, de un solo uso y vence a los pocos dias.
    """

    DIAS_VIGENCIA = 7

    id_invitacion = models.AutoField(primary_key=True, db_column="id_invitacion")
    id_psicologo = models.ForeignKey(
        Psicologo,
        on_delete=models.CASCADE,
        related_name="invitaciones_pacientes",
        verbose_name="Psicologo",
    )
    token = models.CharField(max_length=64, unique=True, editable=False)
    email_destino = models.EmailField(
        max_length=254,
        blank=True,
        default="",
        verbose_name="Email del paciente",
        help_text="Opcional. Si lo completas, se le envia la invitacion por email.",
    )
    fch_creacion = models.DateTimeField(auto_now_add=True)
    fch_expira = models.DateTimeField()
    fch_uso = models.DateTimeField(null=True, blank=True)
    revocada = models.BooleanField(default=False)
    paciente = models.ForeignKey(
        Paciente,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invitaciones_usadas",
    )
    ficha = models.ForeignKey(
        Paciente,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="invitaciones",
        verbose_name="Ficha sin cuenta a la que se une",
    )

    class Meta:
        db_table = "invitacion_paciente"
        ordering = ("-fch_creacion",)
        verbose_name = "invitacion de paciente"
        verbose_name_plural = "invitaciones de pacientes"

    def __str__(self):
        return f"Invitacion de {self.id_psicologo} ({self.estado})"

    @classmethod
    def crear(cls, *, psicologo, email_destino="", dias=None, ficha=None):
        return cls.objects.create(
            id_psicologo=psicologo,
            token=secrets.token_urlsafe(32),
            email_destino=(email_destino or "").strip(),
            ficha=ficha,
            fch_expira=timezone.now() + timedelta(days=dias or cls.DIAS_VIGENCIA),
        )

    @classmethod
    def vigente_por_token(cls, token):
        invitacion = (
            cls.objects.select_related("id_psicologo", "id_psicologo__id_estado", "ficha")
            .filter(token=token)
            .first()
        )
        if invitacion is None or not invitacion.esta_vigente:
            return None
        return invitacion

    @property
    def esta_vigente(self):
        if self.revocada or self.fch_uso is not None:
            return False
        if self.fch_expira <= timezone.now():
            return False
        if self.ficha is not None and not self.ficha.sin_cuenta:
            return False
        estado = self.id_psicologo.id_estado
        return bool(estado and estado.dsc_estado.upper() == "ACTIVO" and estado.flg_activo)

    @property
    def estado(self):
        if self.fch_uso is not None:
            return "Usada"
        if self.revocada:
            return "Revocada"
        if self.fch_expira <= timezone.now():
            return "Vencida"
        return "Pendiente"

    def marcar_usada(self, paciente):
        """Consume la invitacion de forma atomica. False si ya la uso otro."""
        actualizadas = type(self).objects.filter(
            pk=self.pk, fch_uso__isnull=True, revocada=False
        ).update(fch_uso=timezone.now(), paciente=paciente)
        return actualizadas == 1
