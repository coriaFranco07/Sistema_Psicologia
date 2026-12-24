"""Cargar sesiones que ya se hicieron, sin avisarle al paciente."""

from datetime import timedelta
from decimal import Decimal

from django.core import mail
from django.urls import reverse
from django.utils import timezone

from . import cobranza
from .models import Turno
from .tests import AgendaBaseTestCase


class SesionesPasadasTests(AgendaBaseTestCase):
    url = property(lambda self: reverse("agenda:sesion_pasada"))

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user_psicologo)
        self.hoy = timezone.localdate()

    def cargar(self, dias, **cambios):
        datos = {"vinculo": self.vinculo.pk, "fecha": (self.hoy - timedelta(days=dias)).isoformat(), "hora": "10:00",
                 "modalidad": "VIRTUAL", "estado": "REALIZADO", "monto": "", "medio": "", "repetir": "", "hasta": ""}
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.url, {**datos, **cambios})

    def test_una_sesion_sin_avisar(self):
        self.assertRedirects(self.cargar(10), reverse("agenda:historial"))
        turno = Turno.objects.get()
        self.assertEqual((turno.estado, turno.monto_sesion, turno.saldo), ("REALIZADO", 30000, 30000))
        self.assertEqual(mail.outbox, [])
        self.assertEqual(cobranza.deuda_de(self.psicologo, self.paciente), 30000)

    def test_semanales_pagadas_con_fecha_de_cada_sesion(self):
        self.cargar(24)
        self.cargar(31, repetir="1", monto="18000", medio="EFECTIVO", hasta=(self.hoy - timedelta(days=8)).isoformat())
        cargadas = Turno.objects.filter(monto_sesion=18000).order_by("inicio")
        # 31, (24 ya estaba), 17 y 10 dias atras.
        self.assertEqual([(self.hoy - timezone.localtime(t.inicio).date()).days for t in cargadas], [31, 17, 10])
        for turno in cargadas:
            self.assertEqual(turno.saldo, 0)
            self.assertEqual(turno.cobros.get().fecha, timezone.localtime(turno.inicio).date())
        self.assertEqual(mail.outbox, [])

    def test_sin_fecha_final_llega_hasta_hoy(self):
        self.cargar(14, repetir="1", hora="00:05")
        self.assertIn(Turno.objects.count(), (2, 3))  # hoy a las 00:05 ya paso, salvo que recien empiece el dia

    def test_no_acepta_futuros_repetidos_ni_ajenos(self):
        self.assertContains(self.cargar(-1), "todavía no terminó")
        self.cargar(5)
        self.assertContains(self.cargar(5, hora="10:20"), "Ya tenés un turno")
        self.assertContains(self.cargar(2000, repetir="1"), "por vez")
        self.assertEqual(self.cargar(6, repetir="1", hasta=(self.hoy - timedelta(days=9)).isoformat()).status_code, 200)
        self.assertEqual(Turno.objects.count(), 1)
        self.client.force_login(self.user_otro_psicologo)
        self.assertEqual(self.cargar(7).status_code, 200)
        self.client.force_login(self.user_paciente)
        self.assertEqual(self.cargar(7).status_code, 403)
        self.assertEqual(Turno.objects.count(), 1)

    def test_una_ausencia_no_se_debe(self):
        self.cargar(5, estado="AUSENTE", monto="20000")
        self.assertEqual(cobranza.deuda_de(self.psicologo, self.paciente), Decimal("0"))
        self.assertContains(self.client.get(self.url, {"vinculo": self.vinculo.pk}), "selected")
