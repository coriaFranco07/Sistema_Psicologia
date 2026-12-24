"""Agenda: horarios de atencion, turnos y cobro de sena.

Reglas principales
- El psicologo publica franjas semanales (ej: lunes de 9 a 13). El sistema
  las corta en turnos segun la duracion de su sesion.
- Solo un paciente con vinculo ACTIVO con ese psicologo puede reservar.
- Si el psicologo cobra online (sena o total) y conecto su Mercado Pago, el
  turno queda "pendiente de pago" unos minutos; si no se paga, se libera.
- La plata va directo a la cuenta de Mercado Pago del psicologo: el sistema
  nunca la toca.
"""

import os
import secrets
import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.usuario.models import Grupo, Paciente, Psicologo

from .crypto import decrypt, encrypt


MODALIDAD_VIRTUAL = "VIRTUAL"
MODALIDAD_PRESENCIAL = "PRESENCIAL"
MODALIDAD_CHOICES = (
    (MODALIDAD_VIRTUAL, "Virtual"),
    (MODALIDAD_PRESENCIAL, "Presencial"),
)

DIAS_SEMANA = (
    (0, "Lunes"),
    (1, "Martes"),
    (2, "Miércoles"),
    (3, "Jueves"),
    (4, "Viernes"),
    (5, "Sábado"),
    (6, "Domingo"),
)


class ConfiguracionAgenda(models.Model):
    COBRO_NINGUNO = "NINGUNO"
    COBRO_SENA = "SENA"
    COBRO_TOTAL = "TOTAL"
    COBRO_CHOICES = (
        (COBRO_NINGUNO, "No cobrar online (el paciente paga en la sesión)"),
        (COBRO_SENA, "Cobrar una seña al reservar"),
        (COBRO_TOTAL, "Cobrar la sesión completa al reservar"),
    )

    psicologo = models.OneToOneField(Psicologo, on_delete=models.CASCADE, related_name="config_agenda")
    duracion_minutos = models.PositiveSmallIntegerField(
        default=50,
        validators=[MinValueValidator(15), MaxValueValidator(180)],
        verbose_name="Duración de la sesión (minutos)",
    )
    anticipacion_horas = models.PositiveSmallIntegerField(
        default=12,
        validators=[MaxValueValidator(24 * 14)],
        verbose_name="Anticipación mínima para reservar (horas)",
        help_text="Ej: 12 = no se puede reservar un turno que empieza en menos de 12 horas.",
    )
    dias_a_futuro = models.PositiveSmallIntegerField(
        default=30,
        validators=[MinValueValidator(1), MaxValueValidator(180)],
        verbose_name="Hasta cuántos días adelante se puede reservar",
    )
    cancelacion_horas = models.PositiveSmallIntegerField(
        default=24,
        validators=[MaxValueValidator(24 * 14)],
        verbose_name="El paciente puede cancelar hasta (horas antes)",
    )
    recordatorio_horas = models.PositiveSmallIntegerField(
        default=24,
        validators=[MinValueValidator(1), MaxValueValidator(72)],
        verbose_name="Enviar recordatorio (horas antes)",
    )
    modo_cobro = models.CharField(
        max_length=8, choices=COBRO_CHOICES, default=COBRO_NINGUNO, verbose_name="Cobro al reservar"
    )
    porcentaje_sena = models.PositiveSmallIntegerField(
        default=50,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
        verbose_name="Porcentaje de la seña",
    )

    # Pago por transferencia (ver transferencias.py). Vacio: no lo ofrece.
    transferencia_destino = models.CharField(max_length=22, blank=True, default="", verbose_name="Alias, CBU o CVU")
    transferencia_titular = models.CharField(
        max_length=100, blank=True, default="", verbose_name="A nombre de quién está la cuenta"
    )

    # Cobro de ausencias (ver ausencias.py). Con 0 no se cobran.
    ausencia_porcentaje = models.PositiveSmallIntegerField(
        default=0,
        validators=[MaxValueValidator(100)],
        verbose_name="Porcentaje de la sesión que se cobra",
        help_text="Con 0 no se cobran las ausencias.",
    )
    ausencia_horas = models.PositiveSmallIntegerField(
        default=24,
        validators=[MinValueValidator(1), MaxValueValidator(24 * 14)],
        verbose_name="Si avisa con menos de (horas)",
    )

    link_videollamada = models.URLField(
        max_length=300,
        blank=True,
        default="",
        verbose_name="Link de tu sala de videollamada",
        help_text="Meet, Zoom u otra. Se lo mandamos al paciente en la confirmación y en el recordatorio de los turnos virtuales.",
    )
    whatsapp_automatico = models.BooleanField(
        default=False,
        verbose_name="Mandar el recordatorio por WhatsApp",
        help_text="Mis pacientes saben que les va a llegar y están de acuerdo.",
    )
    # Direccion secreta del calendario que se suscribe desde Google Calendar o el celular.
    calendario_token = models.CharField(max_length=60, null=True, blank=True, unique=True, editable=False)

    # Mercado Pago (OAuth): la cuenta es del psicologo. Los tokens se guardan cifrados.
    mp_user_id = models.CharField(max_length=40, blank=True, default="")
    mp_access_token_cifrado = models.TextField(blank=True, default="")
    mp_refresh_token_cifrado = models.TextField(blank=True, default="")
    mp_token_expira = models.DateTimeField(null=True, blank=True)
    mp_conectado_en = models.DateTimeField(null=True, blank=True)

    # Google (OAuth): para generar el link de Meet de cada turno virtual.
    google_access_token_cifrado = models.TextField(blank=True, default="")
    google_refresh_token_cifrado = models.TextField(blank=True, default="")
    google_token_expira = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "configuración de agenda"
        verbose_name_plural = "configuraciones de agenda"

    def __str__(self):
        return f"Agenda de {self.psicologo.nombres}"

    @classmethod
    def para(cls, psicologo):
        config, _ = cls.objects.get_or_create(psicologo=psicologo)
        return config

    @property
    def transferencia_es_cbu(self):
        return self.transferencia_destino.isdigit()

    def renovar_calendario(self):
        self.calendario_token = secrets.token_urlsafe(32)
        self.save(update_fields=["calendario_token"])

    # --- Google ---
    @property
    def google_access_token(self):
        return decrypt(self.google_access_token_cifrado)

    @property
    def google_refresh_token(self):
        return decrypt(self.google_refresh_token_cifrado)

    @property
    def google_conectado(self):
        return bool(self.google_refresh_token_cifrado)

    def guardar_tokens_google(self, *, access_token, refresh_token, expires_in):
        self.google_access_token_cifrado = encrypt(access_token)
        self.google_refresh_token_cifrado = encrypt(refresh_token)
        self.google_token_expira = timezone.now() + timedelta(seconds=int(expires_in or 3600))

    def desconectar_google(self):
        self.google_access_token_cifrado = ""
        self.google_refresh_token_cifrado = ""
        self.google_token_expira = None

    # --- Mercado Pago ---
    @property
    def mp_access_token(self):
        return decrypt(self.mp_access_token_cifrado)

    @property
    def mp_refresh_token(self):
        return decrypt(self.mp_refresh_token_cifrado)

    def guardar_tokens_mp(self, *, access_token, refresh_token, user_id, expires_in):
        self.mp_access_token_cifrado = encrypt(access_token)
        self.mp_refresh_token_cifrado = encrypt(refresh_token or "")
        self.mp_user_id = str(user_id or "")
        self.mp_token_expira = timezone.now() + timedelta(seconds=int(expires_in or 0)) if expires_in else None
        self.mp_conectado_en = timezone.now()

    def desconectar_mp(self):
        self.mp_user_id = ""
        self.mp_access_token_cifrado = ""
        self.mp_refresh_token_cifrado = ""
        self.mp_token_expira = None
        self.mp_conectado_en = None
        if self.modo_cobro != self.COBRO_NINGUNO:
            self.modo_cobro = self.COBRO_NINGUNO

    @property
    def mp_conectado(self):
        return bool(self.mp_access_token_cifrado)

    @property
    def cobra_online(self):
        return self.modo_cobro != self.COBRO_NINGUNO and self.mp_conectado

    def monto_a_cobrar(self, precio):
        """Monto que paga el paciente online al reservar (None = no se cobra online)."""
        if not self.cobra_online or not precio:
            return None
        precio = Decimal(precio)
        if self.modo_cobro == self.COBRO_TOTAL:
            return precio.quantize(Decimal("0.01"))
        return (precio * Decimal(self.porcentaje_sena) / Decimal(100)).quantize(Decimal("0.01"))


class FranjaHoraria(models.Model):
    psicologo = models.ForeignKey(Psicologo, on_delete=models.CASCADE, related_name="franjas_horarias")
    dia_semana = models.PositiveSmallIntegerField(choices=DIAS_SEMANA, verbose_name="Día")
    hora_inicio = models.TimeField(verbose_name="Desde")
    hora_fin = models.TimeField(verbose_name="Hasta")
    modalidad = models.CharField(
        max_length=10, choices=MODALIDAD_CHOICES, default=MODALIDAD_VIRTUAL, verbose_name="Modalidad"
    )
    activa = models.BooleanField(default=True)
    sede = models.ForeignKey(
        "usuario.PsicologoOficina", on_delete=models.SET_NULL, null=True, blank=True, related_name="franjas",
        verbose_name="Oficina",
    )

    class Meta:
        ordering = ("dia_semana", "hora_inicio")
        verbose_name = "franja horaria"
        verbose_name_plural = "franjas horarias"

    def __str__(self):
        return f"{self.get_dia_semana_display()} {self.hora_inicio:%H:%M}-{self.hora_fin:%H:%M}"

    def clean(self):
        super().clean()
        if self.hora_inicio and self.hora_fin and self.hora_fin <= self.hora_inicio:
            raise ValidationError({"hora_fin": "La hora de fin tiene que ser posterior a la de inicio."})


class BloqueoAgenda(models.Model):
    """Vacaciones, feriados o cualquier rato en el que no se atiende."""

    psicologo = models.ForeignKey(Psicologo, on_delete=models.CASCADE, related_name="bloqueos_agenda")
    desde = models.DateTimeField()
    hasta = models.DateTimeField()
    motivo = models.CharField(max_length=80, blank=True, default="")

    class Meta:
        ordering = ("desde",)
        verbose_name = "bloqueo de agenda"
        verbose_name_plural = "bloqueos de agenda"

    @property
    def dia_completo(self):
        desde, hasta = timezone.localtime(self.desde), timezone.localtime(self.hasta)
        return not (desde.hour or desde.minute or hasta.hour or hasta.minute)

    @property
    def ultimo_dia(self):
        """`hasta` no se incluye: un bloqueo de dia completo termina a las 00:00 del dia siguiente."""
        return timezone.localtime(self.hasta - timedelta(minutes=1)).date()


def _y(nombres):
    """Ana, Juan y Luz"""
    *primeros, ultimo = nombres or [""]
    return f"{', '.join(primeros)} y {ultimo}" if primeros else ultimo


class Cuenta:
    """Lo que paga una persona: su sesion individual (Turno) o su parte de una conjunta
    (ParticipanteTurno). Las dos tienen `paciente`, `estado`, `monto_sesion` y `cobros`."""

    es_parte = False

    @property
    def pagos(self):
        """Los cobros que valen, en orden (usa el prefetch si esta)."""
        return sorted((c for c in self.cobros.all() if c.devuelto_en is None), key=lambda c: (c.fecha, c.pk))

    @property
    def monto_pagado(self):
        return sum((c.monto for c in self.pagos), Decimal("0"))

    @property
    def a_cobrar(self):
        """El precio de la sesion o, si no se hizo, lo que se cobra por la ausencia."""
        if self.estado == Turno.ESTADO_CANCELADO:
            return self.cargo_ausencia or Decimal("0")
        if self.estado == Turno.ESTADO_AUSENTE and self.cargo_ausencia is not None:
            return self.cargo_ausencia
        return self.monto_sesion

    @property
    def saldo(self):
        """Lo que falta pagar de la sesion."""
        return max((self.a_cobrar or Decimal("0")) - self.monto_pagado, Decimal("0"))

    @property
    def es_deuda(self):
        """La sesion ya se hizo, o es una ausencia que se cobra, y falta pagarla."""
        return self.saldo > 0 and (self.estado == Turno.ESTADO_REALIZADO or bool(self.cargo_ausencia))

    @property
    def a_devolver(self):
        return self.monto_pagado - (self.a_cobrar or Decimal("0"))

    @property
    def puede_registrar_pago(self):
        if self.estado == Turno.ESTADO_PENDIENTE_PAGO:
            return False
        if self.estado == Turno.ESTADO_CANCELADO:
            return self.saldo > 0
        return self.saldo > 0 or (self.monto_sesion is None and not self.tiene_pagos)

    @property
    def facturado(self):
        return self.facturas.filter(tipo=11, prueba=not settings.ARCA_PRODUCCION).vigentes().exists()


class TurnoQuerySet(models.QuerySet):
    def de_paciente(self, paciente):
        """Las sesiones individuales y las conjuntas en las que participa."""
        conjuntas = ParticipanteTurno.objects.filter(paciente=paciente).values("turno")
        return self.filter(Q(paciente=paciente) | Q(pk__in=conjuntas))

    def con_personas(self):
        """Todo lo que hace falta para mostrar quienes son y que pagaron."""
        return self.select_related("paciente__datos_personales", "grupo").prefetch_related(
            "cobros", "participantes__cobros", "participantes__paciente__datos_personales"
        )


class Turno(Cuenta, models.Model):
    """Una sesion: de un paciente o, si es de pareja o familia, de un `grupo`."""

    ESTADO_PENDIENTE_PAGO = "PENDIENTE_PAGO"
    ESTADO_CONFIRMADO = "CONFIRMADO"
    ESTADO_CANCELADO = "CANCELADO"
    ESTADO_REALIZADO = "REALIZADO"
    ESTADO_AUSENTE = "AUSENTE"
    ESTADO_CHOICES = (
        (ESTADO_PENDIENTE_PAGO, "Pendiente de pago"),
        (ESTADO_CONFIRMADO, "Confirmado"),
        (ESTADO_CANCELADO, "Cancelado"),
        (ESTADO_REALIZADO, "Realizado"),
        (ESTADO_AUSENTE, "Ausente"),
    )
    ESTADOS_ACTIVOS = (ESTADO_PENDIENTE_PAGO, ESTADO_CONFIRMADO)

    PAGO_NO_APLICA = "NO_APLICA"
    PAGO_PENDIENTE = "PENDIENTE"
    PAGO_ONLINE = "PAGADO_ONLINE"
    PAGO_EXTERNO = "PAGADO_EXTERNO"
    PAGO_CHOICES = (
        (PAGO_NO_APLICA, "Sin registrar"),
        (PAGO_PENDIENTE, "Pago online pendiente"),
        (PAGO_ONLINE, "Pagado por Mercado Pago"),
        (PAGO_EXTERNO, "Pagado por fuera del sistema"),
    )

    MEDIO_CHOICES = (
        ("EFECTIVO", "Efectivo"),
        ("TRANSFERENCIA", "Transferencia"),
        ("OBRA_SOCIAL", "Obra social"),
        ("OTRO", "Otro"),
    )

    POR_PACIENTE = "PACIENTE"
    POR_PSICOLOGO = "PSICOLOGO"
    POR_SISTEMA = "SISTEMA"
    ACTOR_CHOICES = ((POR_PACIENTE, "Paciente"), (POR_PSICOLOGO, "Psicólogo"), (POR_SISTEMA, "Sistema"))

    MINUTOS_PARA_PAGAR = 30

    psicologo = models.ForeignKey(Psicologo, on_delete=models.CASCADE, related_name="turnos")
    # Uno de los dos, nunca ambos. En las conjuntas, quien paga que va en ParticipanteTurno.
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, null=True, blank=True, related_name="turnos")
    grupo = models.ForeignKey(Grupo, on_delete=models.PROTECT, null=True, blank=True, related_name="turnos")
    inicio = models.DateTimeField()
    fin = models.DateTimeField()
    modalidad = models.CharField(max_length=10, choices=MODALIDAD_CHOICES, default=MODALIDAD_VIRTUAL)
    estado = models.CharField(max_length=15, choices=ESTADO_CHOICES, default=ESTADO_CONFIRMADO)

    monto_sesion = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    monto_online = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True, help_text="Seña o total cobrado por Mercado Pago."
    )
    # Lo que se cobra por faltar o cancelar tarde: None si no corresponde, 0 si se perdono.
    cargo_ausencia = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    pago_estado = models.CharField(max_length=15, choices=PAGO_CHOICES, default=PAGO_NO_APLICA)
    medio_pago_externo = models.CharField(max_length=15, choices=MEDIO_CHOICES, blank=True, default="")
    vence_pago_en = models.DateTimeField(null=True, blank=True)
    mp_preference_id = models.CharField(max_length=80, blank=True, default="")
    mp_init_point = models.URLField(max_length=500, blank=True, default="")
    mp_payment_id = models.CharField(max_length=40, blank=True, default="")

    reservado_por = models.CharField(max_length=10, choices=ACTOR_CHOICES, default=POR_PACIENTE)
    cancelado_por = models.CharField(max_length=10, choices=ACTOR_CHOICES, blank=True, default="")
    motivo_cancelacion = models.CharField(max_length=200, blank=True, default="")
    # Los turnos fijos (semanales o quincenales) comparten la misma serie.
    serie = models.UUIDField(null=True, blank=True, db_index=True, editable=False)
    link_videollamada = models.URLField(max_length=300, blank=True, default="")
    # Meet generado automaticamente (ver google_meet.py).
    meet_link = models.URLField(max_length=300, blank=True, default="", editable=False)
    google_event_id = models.CharField(max_length=128, blank=True, default="", editable=False)
    sede = models.ForeignKey(
        "usuario.PsicologoOficina", on_delete=models.SET_NULL, null=True, blank=True, related_name="turnos",
        verbose_name="Oficina",
    )
    recordatorio_enviado_en = models.DateTimeField(null=True, blank=True)
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    objects = TurnoQuerySet.as_manager()

    class Meta:
        ordering = ("inicio",)
        verbose_name = "turno"
        verbose_name_plural = "turnos"
        constraints = [
            models.CheckConstraint(
                condition=Q(paciente__isnull=False, grupo__isnull=True) | Q(paciente__isnull=True, grupo__isnull=False),
                name="turno_de_paciente_o_grupo",
            ),
            # Un mismo horario no puede tener dos turnos vigentes del mismo psicologo.
            models.UniqueConstraint(
                fields=("psicologo", "inicio"),
                condition=~Q(estado="CANCELADO"),
                name="uniq_turno_vigente_por_horario",
            )
        ]
        indexes = [models.Index(fields=("estado", "inicio"))]

    def __str__(self):
        return f"{self.quienes} con {self.psicologo.nombres} - {timezone.localtime(self.inicio):%d/%m %H:%M}"

    @property
    def partes(self):
        """Una cuenta por persona: el mismo turno o cada participante de la sesion conjunta."""
        if self.grupo_id is None:
            return [self]
        partes = sorted(self.participantes.all(), key=lambda p: p.pk)
        for parte in partes:
            parte.turno = self  # sin otra consulta
        return partes

    @property
    def personas(self):
        return [parte.paciente for parte in self.partes]

    @property
    def quienes(self):
        """Los nombres de todos: es lo unico que un participante sabe de los demas."""
        return _y([p.nombres for p in self.personas])

    @property
    def nombre_visible(self):
        """Para el psicologo: el nombre que le puso a la pareja o familia, si tiene."""
        return self.paciente.nombres if self.grupo_id is None else self.grupo.nombre or self.quienes

    @property
    def tipo_sesion(self):
        return "sesión" if self.grupo_id is None else f"sesión de {self.grupo.get_tipo_display().lower()}"

    @property
    def iniciales(self):
        """Para lo que sale a Google o al telefono."""
        return _y(["".join(f"{parte[0].upper()}." for parte in p.nombres.split()[:3]) for p in self.personas])

    @property
    def con_cargo(self):
        """Hay una ausencia que se cobra."""
        return any(p.cargo_ausencia for p in self.partes)

    @property
    def alguno_con_email(self):
        return any(p.email_contacto for p in self.personas)

    @property
    def es_activo(self):
        return self.estado in self.ESTADOS_ACTIVOS

    @property
    def lugar(self):
        """Direccion de la sede, solo en sesiones presenciales."""
        if self.modalidad != MODALIDAD_PRESENCIAL or self.sede is None:
            return ""
        return self.sede.direccion

    @property
    def link_sala(self):
        """Link de la videollamada: el del turno, la sala propia del psicologo o el Meet generado."""
        if self.modalidad != MODALIDAD_VIRTUAL:
            return ""
        if self.link_videollamada:
            return self.link_videollamada
        config = getattr(self.psicologo, "config_agenda", None)
        return (config.link_videollamada if config else "") or self.meet_link

    @property
    def tiene_pagos(self):
        """Hay al menos un pago, aunque falte una parte (ver `saldo`)."""
        return self.pago_estado in (self.PAGO_ONLINE, self.PAGO_EXTERNO)

    # En una sesion conjunta, la suma de lo de cada uno: lo que a uno le sobra no cubre al otro.
    @property
    def a_cobrar(self):
        if self.grupo_id is None:
            return super().a_cobrar
        return sum((p.a_cobrar for p in self.partes), Decimal("0"))

    @property
    def saldo(self):
        return super().saldo if self.grupo_id is None else sum((p.saldo for p in self.partes), Decimal("0"))

    @property
    def es_deuda(self):
        return super().es_deuda if self.grupo_id is None else any(p.es_deuda for p in self.partes)

    @property
    def puede_registrar_pago(self):
        return self.grupo_id is None and super().puede_registrar_pago  # si es conjunta, a cada uno

    @property
    def es_futuro(self):
        return self.inicio > timezone.now()

    def puede_cancelar_paciente(self, ahora=None):
        ahora = ahora or timezone.now()
        if not self.es_activo or self.inicio <= ahora:
            return False
        if self.estado == self.ESTADO_PENDIENTE_PAGO:
            return True
        config = ConfiguracionAgenda.para(self.psicologo)
        return self.inicio - ahora >= timedelta(hours=config.cancelacion_horas)

    @property
    def pago_pendiente_vigente(self):
        return (
            self.estado == self.ESTADO_PENDIENTE_PAGO
            and self.vence_pago_en is not None
            and self.vence_pago_en > timezone.now()
        )


def _del_turno(nombre):
    return property(lambda self: getattr(self.turno, nombre))


class ParticipanteTurno(Cuenta, models.Model):
    """La parte de una persona en una sesion de pareja o familia."""

    es_parte = True

    turno = models.ForeignKey(Turno, on_delete=models.CASCADE, related_name="participantes")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="participaciones")
    monto = models.DecimalField(max_digits=10, decimal_places=2, default=0)  # 0 si paga otro
    cargo_ausencia = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    asistio = models.BooleanField(null=True)
    aviso_no_va_en = models.DateTimeField(null=True, blank=True)
    recordatorio_enviado_en = models.DateTimeField(null=True, blank=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("pk",)
        verbose_name = "participante"
        verbose_name_plural = "participantes"
        constraints = [models.UniqueConstraint(fields=("turno", "paciente"), name="uniq_participante_por_turno")]

    def __str__(self):
        return f"{self.paciente.nombres}: {self.turno}"

    for _nombre in (
        "psicologo", "psicologo_id", "grupo", "inicio", "fin", "modalidad", "sede", "lugar", "link_sala", "estado",
        "es_activo", "es_futuro", "serie", "pago_estado", "monto_online", "pago_pendiente_vigente", "tipo_sesion",
        "get_estado_display", "get_modalidad_display",
    ):
        locals()[_nombre] = _del_turno(_nombre)
    del _nombre

    @property
    def monto_sesion(self):
        return self.monto

    @property
    def tiene_pagos(self):
        return bool(self.pagos)

    @property
    def otros(self):
        """Con quienes comparte la sesion."""
        return _y([p.nombres for p in self.turno.personas if p.pk != self.paciente_id])


class Cobro(models.Model):
    """Un pago de una sesion. Puede haber varios: la seña online y el resto aparte."""

    MERCADO_PAGO = "MERCADO_PAGO"
    MEDIO_CHOICES = ((MERCADO_PAGO, "Mercado Pago"), *Turno.MEDIO_CHOICES)

    turno = models.ForeignKey(Turno, on_delete=models.CASCADE, related_name="cobros")
    # Quien pago, en las sesiones conjuntas.
    participacion = models.ForeignKey(
        ParticipanteTurno, on_delete=models.CASCADE, null=True, blank=True, related_name="cobros"
    )
    monto = models.DecimalField(max_digits=10, decimal_places=2)
    medio = models.CharField(max_length=15, choices=MEDIO_CHOICES)
    fecha = models.DateField()
    mp_payment_id = models.CharField(max_length=40, blank=True, default="")
    devuelto_en = models.DateTimeField(null=True, blank=True)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("fecha", "pk")
        verbose_name = "cobro"
        verbose_name_plural = "cobros"
        indexes = [models.Index(fields=("fecha",))]

    def __str__(self):
        return f"{self.get_medio_display()} {self.monto} ({self.fecha:%d/%m/%Y})"

    @property
    def paciente(self):
        return (self.participacion or self.turno).paciente


def ruta_comprobante(aviso, filename):
    """Nombre al azar: el original puede tener datos del paciente."""
    return f"transferencias/{uuid.uuid4().hex}{os.path.splitext(filename)[1].lower()}"


class AvisoTransferencia(models.Model):
    """El paciente dice que transfirio. No es un pago hasta que el psicologo confirma."""

    PENDIENTE = "PENDIENTE"
    CONFIRMADA = "CONFIRMADA"
    DESCARTADA = "DESCARTADA"
    ESTADO_CHOICES = ((PENDIENTE, "Falta confirmar"), (CONFIRMADA, "Confirmada"), (DESCARTADA, "No confirmada"))

    psicologo = models.ForeignKey(Psicologo, on_delete=models.CASCADE, related_name="transferencias")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="transferencias")
    monto = models.DecimalField(max_digits=10, decimal_places=2)
    comprobante = models.FileField(upload_to=ruta_comprobante, blank=True, max_length=200)
    estado = models.CharField(max_length=10, choices=ESTADO_CHOICES, default=PENDIENTE)
    creado_en = models.DateTimeField(auto_now_add=True)
    resuelto_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-creado_en",)
        verbose_name = "aviso de transferencia"
        verbose_name_plural = "avisos de transferencia"
        constraints = [
            models.UniqueConstraint(
                fields=("psicologo", "paciente"), condition=Q(estado="PENDIENTE"), name="uniq_transferencia_pendiente"
            )
        ]

    def __str__(self):
        return f"{self.monto} ({self.get_estado_display()})"


class AceptacionAusencias(models.Model):
    """El paciente acepto la regla de ausencias, con el texto que leyo (ver ausencias.py)."""

    psicologo = models.ForeignKey(Psicologo, on_delete=models.CASCADE, related_name="aceptaciones_ausencias")
    paciente = models.ForeignKey(Paciente, on_delete=models.CASCADE, related_name="aceptaciones_ausencias")
    horas = models.PositiveSmallIntegerField()
    porcentaje = models.PositiveSmallIntegerField()
    texto = models.TextField()
    aceptado_por = models.CharField(max_length=10, choices=Turno.ACTOR_CHOICES, default=Turno.POR_PACIENTE)
    aceptado_en = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("aceptado_en",)
        verbose_name = "aceptación de la regla de ausencias"
        verbose_name_plural = "aceptaciones de la regla de ausencias"

    def __str__(self):
        return f"{self.porcentaje}% con menos de {self.horas} h ({self.aceptado_en:%d/%m/%Y})"


class AumentoPrecio(models.Model):
    """Cambio del valor general de la sesion a partir de un dia (ver precios.py)."""

    psicologo = models.ForeignKey(Psicologo, on_delete=models.CASCADE, related_name="aumentos")
    desde = models.DateField()
    valor = models.DecimalField(max_digits=10, decimal_places=2)
    porcentaje = models.DecimalField(max_digits=9, decimal_places=2)
    incluye_propios = models.BooleanField(default=True)
    aplicado_en = models.DateTimeField(null=True, blank=True)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-desde", "-pk")
        verbose_name = "aumento de precio"
        verbose_name_plural = "aumentos de precio"
        constraints = [
            models.UniqueConstraint(
                fields=("psicologo",), condition=models.Q(aplicado_en__isnull=True), name="un_aumento_pendiente"
            )
        ]

    def __str__(self):
        return f"{self.psicologo}: {self.valor} desde el {self.desde:%d/%m/%Y}"


class MensajeWhatsApp(models.Model):
    """Recordatorio automatico por WhatsApp (ver whatsapp.py). No guarda el texto."""

    ENVIADO, ENTREGADO, LEIDO, FALLO = "ENVIADO", "ENTREGADO", "LEIDO", "FALLO"
    ESTADO_CHOICES = ((ENVIADO, "Enviado"), (ENTREGADO, "Entregado"), (LEIDO, "Leído"), (FALLO, "No llegó"))

    psicologo = models.ForeignKey(Psicologo, on_delete=models.CASCADE, related_name="mensajes_whatsapp")
    turno = models.ForeignKey(Turno, on_delete=models.CASCADE, related_name="mensajes_whatsapp")
    # Si el turno se cambia de dia, se vuelve a recordar.
    inicio = models.DateTimeField()
    telefono = models.CharField(max_length=20)
    estado = models.CharField(max_length=10, choices=ESTADO_CHOICES, default=ENVIADO)
    intentos = models.PositiveSmallIntegerField(default=0)
    wamid = models.CharField(max_length=200, blank=True, default="", db_index=True)
    creado_en = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        verbose_name = "mensaje de WhatsApp"
        verbose_name_plural = "mensajes de WhatsApp"
        indexes = [models.Index(fields=("psicologo", "creado_en"))]
        constraints = [models.UniqueConstraint(fields=("turno", "inicio", "telefono"), name="uniq_whatsapp_por_turno")]

    def __str__(self):
        return f"{self.turno} ({self.get_estado_display()})"


class BajaWhatsApp(models.Model):
    """Telefonos que respondieron BAJA: no se les escribe mas."""

    telefono = models.CharField(max_length=20, unique=True)
    creada_en = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        verbose_name = "baja de WhatsApp"
        verbose_name_plural = "bajas de WhatsApp"

    def __str__(self):
        return self.telefono


class DatosFacturacion(models.Model):
    """Lo que ARCA pide que figure en la factura del psicologo (ver facturas.py)."""

    MONOTRIBUTO, EXENTO = "MONOTRIBUTO", "EXENTO"
    IVA_CHOICES = ((MONOTRIBUTO, "Responsable Monotributo"), (EXENTO, "IVA Exento"))

    psicologo = models.OneToOneField(Psicologo, on_delete=models.CASCADE, related_name="datos_facturacion")
    cuit = models.PositiveBigIntegerField(verbose_name="CUIT")
    razon_social = models.CharField(max_length=150, verbose_name="Nombre y apellido o razón social")
    domicilio = models.CharField(max_length=200, verbose_name="Domicilio comercial")
    condicion_iva = models.CharField(
        max_length=12, choices=IVA_CHOICES, default=MONOTRIBUTO, verbose_name="Condición frente al IVA"
    )
    ingresos_brutos = models.CharField(
        max_length=40, verbose_name="Ingresos Brutos", help_text='El número de inscripción, o "Exento".'
    )
    inicio_actividades = models.DateField(verbose_name="Inicio de actividades")
    punto_venta = models.PositiveIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(99998)],
        verbose_name="Punto de venta",
        help_text="El que creaste en ARCA para web services. No sirve el de Comprobantes en línea.",
    )
    # Se completa cuando ARCA confirma que el psicologo nos autorizo.
    verificado_en = models.DateTimeField(null=True, blank=True, editable=False)
    verificado_produccion = models.BooleanField(default=False, editable=False)

    class Meta:
        verbose_name = "datos de facturación"
        verbose_name_plural = "datos de facturación"

    def __str__(self):
        return f"{self.razon_social} ({self.cuit})"

    @property
    def listo(self):
        return self.verificado_en is not None and self.verificado_produccion == settings.ARCA_PRODUCCION


class FacturaQuerySet(models.QuerySet):
    def vigentes(self):
        """Aprobadas o en curso, sin las anuladas con nota de credito."""
        anuladas = Factura.objects.filter(estado=Factura.APROBADA, asociada__isnull=False).values("asociada")
        return self.exclude(estado=Factura.RECHAZADA).exclude(pk__in=anuladas)


class Factura(models.Model):
    """Factura C o nota de credito C. Guarda una copia de los datos con los que salio."""

    PENDIENTE, APROBADA, RECHAZADA = "PENDIENTE", "APROBADA", "RECHAZADA"
    ESTADO_CHOICES = ((PENDIENTE, "Sin terminar"), (APROBADA, "Aprobada"), (RECHAZADA, "Rechazada"))
    TIPO_CHOICES = ((11, "Factura C"), (13, "Nota de crédito C"))
    CONDICION_CHOICES = (
        (5, "Consumidor final"),
        (6, "Responsable monotributo"),
        (1, "IVA responsable inscripto"),
        (4, "IVA sujeto exento"),
    )

    psicologo = models.ForeignKey(Psicologo, on_delete=models.PROTECT, related_name="facturas")
    turno = models.ForeignKey(Turno, on_delete=models.PROTECT, related_name="facturas")
    participacion = models.ForeignKey(
        ParticipanteTurno, on_delete=models.PROTECT, null=True, blank=True, related_name="facturas"
    )
    asociada = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="notas")
    prueba = models.BooleanField(default=False)
    estado = models.CharField(max_length=10, choices=ESTADO_CHOICES, default=PENDIENTE)
    error = models.CharField(max_length=1000, blank=True, default="")

    tipo = models.PositiveSmallIntegerField(choices=TIPO_CHOICES)
    cuit = models.PositiveBigIntegerField()
    punto_venta = models.PositiveIntegerField()
    numero = models.PositiveBigIntegerField(null=True, blank=True)
    fecha = models.DateField()
    servicio_fecha = models.DateField()
    importe = models.DecimalField(max_digits=10, decimal_places=2)
    cae = models.CharField(max_length=20, blank=True, default="")
    cae_vence = models.DateField(null=True, blank=True)

    emisor_nombre = models.CharField(max_length=150)
    emisor_domicilio = models.CharField(max_length=200)
    emisor_condicion_iva = models.CharField(max_length=40)
    emisor_ingresos_brutos = models.CharField(max_length=40)
    emisor_inicio_actividades = models.DateField()

    receptor_nombre = models.CharField(max_length=150)
    receptor_doc_tipo = models.PositiveSmallIntegerField()
    receptor_doc_nro = models.PositiveBigIntegerField(default=0)
    receptor_condicion_iva = models.PositiveSmallIntegerField(choices=CONDICION_CHOICES, default=5)

    intentada_en = models.DateTimeField()
    creada_en = models.DateTimeField(auto_now_add=True)

    objects = FacturaQuerySet.as_manager()

    class Meta:
        ordering = ("-creada_en", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=("prueba", "cuit", "punto_venta", "tipo", "numero"),
                condition=Q(estado="APROBADA"),
                name="uniq_factura_numero",
            )
        ]

    def __str__(self):
        return f"{self.get_tipo_display()} {self.numero_completo}"

    @property
    def cuenta(self):
        return self.participacion or self.turno

    @property
    def numero_completo(self):
        return f"{self.punto_venta:05d}-{self.numero:08d}" if self.numero else "sin número"

    @property
    def anulada(self):
        return any(nota.estado == self.APROBADA for nota in self.notas.all())


class TicketArca(models.Model):
    """El acceso de MenteClara a los servicios de ARCA. Dura 12 horas."""

    produccion = models.BooleanField(unique=True)
    token_cifrado = models.TextField()
    firma_cifrada = models.TextField()
    vence_en = models.DateTimeField()
