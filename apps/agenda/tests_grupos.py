"""Sesiones de pareja y familia."""

from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.urls import reverse

from apps.usuario.fichas import crear_ficha
from apps.usuario.models import Grupo, GrupoMiembro, InvitacionPaciente, Paciente, PsicologoPaciente

from .models import Turno
from .tests import AgendaBaseTestCase


class GrupoBase(AgendaBaseTestCase):
    """Marina y Juan son pareja y se atienden juntos con Laura: 90 minutos, $50.001."""

    def setUp(self):
        super().setUp()
        self.ana, self.juan = self.paciente, self.otro_paciente
        self.vinculo_juan = PsicologoPaciente.objects.create(
            id_psicologo=self.psicologo, id_paciente=self.juan, id_estado=self.activo
        )
        self.grupo = self.crear_grupo(self.ana, self.juan)
        self.client.force_login(self.user_psicologo)

    def crear_grupo(self, *personas, **datos):
        grupo = Grupo.objects.create(psicologo=self.psicologo, **{"precio_sesion": Decimal("50001"), **datos})
        for persona in personas:
            GrupoMiembro.objects.create(grupo=grupo, paciente=persona)
        return grupo


class ModeloTests(GrupoBase):
    def test_un_turno_es_de_un_paciente_o_de_un_grupo(self):
        datos = {"psicologo": self.psicologo, "inicio": self.lunes_9, "fin": self.lunes_9 + timedelta(minutes=50)}
        for quien in ({}, {"paciente": self.ana, "grupo": self.grupo}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                Turno.objects.create(**datos, **quien)

    def test_sin_nombre_se_muestra_quienes_son(self):
        self.assertEqual(self.grupo.nombre_visible, "Marina Paciente y Juan Sinvinculo")
        self.grupo.nombre = "Los Pérez"
        self.assertEqual(self.grupo.nombre_visible, "Los Pérez")


class InvitacionTests(GrupoBase):
    def test_uno_no_puede_aceptar_la_invitacion_del_otro(self):
        ficha = crear_ficha(self.psicologo, Paciente(nombres="Luz Pareja", contacto_telefono="3515551234")).id_paciente
        self.crear_grupo(self.ana, ficha)
        invitacion = InvitacionPaciente.crear(psicologo=self.psicologo, ficha=ficha)
        self.client.force_login(self.user_paciente)
        respuesta = self.client.post(reverse("usuario:invitacion_aceptar", args=[invitacion.token]))
        self.assertContains(respuesta, "Esta invitación es para otra persona")
        invitacion.refresh_from_db()
        self.assertTrue(invitacion.esta_vigente)
        self.assertTrue(Paciente.objects.filter(pk=ficha.pk).exists())
        # Al que corresponde el link le sigue sirviendo, y conserva su lugar en la pareja.
        PsicologoPaciente.objects.filter(pk=self.vinculo_juan.pk).delete()
        self.client.force_login(self.user_otro_paciente)
        self.client.post(reverse("usuario:invitacion_aceptar", args=[invitacion.token]))
        self.assertEqual(GrupoMiembro.objects.filter(paciente=self.juan, hasta__isnull=True).count(), 2)
        self.assertFalse(Paciente.objects.filter(pk=ficha.pk).exists())
