from datetime import timedelta
from decimal import Decimal

from django.core import mail
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from apps.usuario.fichas import crear_ficha
from apps.usuario.models import Paciente

from . import ausencias, cobranza, facturas, precios, services
from .models import AceptacionAusencias, Cobro, ConfiguracionAgenda, Turno
from .tests import AgendaBaseTestCase


class AusenciasTests(AgendaBaseTestCase):
    def setUp(self):
        super().setUp()
        self.config = ConfiguracionAgenda.para(self.psicologo)
        self.config.ausencia_horas, self.config.ausencia_porcentaje, self.config.cancelacion_horas = 24, 50, 2
        self.config.save()
        self.client.force_login(self.user_psicologo)

    def aceptar(self, dias=30):
        registro = ausencias.aceptar(self.psicologo, self.paciente)
        AceptacionAusencias.objects.filter(pk=registro.pk).update(aceptado_en=timezone.now() - timedelta(days=dias))

    def turno(self, horas):
        inicio = timezone.now() + timedelta(hours=horas)
        turno = Turno.objects.create(
            psicologo=self.psicologo, paciente=self.paciente, inicio=inicio, fin=inicio + timedelta(minutes=50),
            monto_sesion=30000,
        )
        return Turno.objects.get(pk=turno.pk)

    def deuda(self):
        return cobranza.deuda_de(self.psicologo, self.paciente)

    def test_faltar_suma_la_mitad(self):
        self.aceptar()
        turno = self.turno(-5)
        respuesta = self.client.post(reverse("agenda:turno_asistencia", args=[turno.pk]), {"estado": "AUSENTE"}, follow=True)
        self.assertContains(respuesta, "Sumamos $15.000 a lo que debe")
        self.assertEqual(self.deuda(), 15000)
        self.assertEqual(cobranza.deudores(self.psicologo)[0]["sesiones"], 1)
        # Si se marco por error, vuelve a ser una sesion normal.
        turno.refresh_from_db()
        services.marcar_asistencia(turno, estado="REALIZADO")
        self.assertEqual(self.deuda(), 30000)

    def test_sin_aceptar_antes_no_se_cobra(self):
        services.marcar_asistencia(self.turno(-5), estado="AUSENTE")
        ausencias.aceptar(self.psicologo, self.paciente)  # recien ahora
        services.marcar_asistencia(self.turno(-3), estado="AUSENTE")
        self.assertEqual(self.deuda(), 0)

    def test_si_cambia_la_regla_hay_que_aceptar_de_nuevo(self):
        self.aceptar()
        self.client.post(reverse("agenda:reglas"), {"accion": "ausencias", "ausencia_horas": 24, "ausencia_porcentaje": 100})
        self.assertTrue(ausencias.falta_aceptar(self.psicologo, self.paciente))
        services.marcar_asistencia(self.turno(-5), estado="AUSENTE")
        self.assertEqual(self.deuda(), 0)

    def test_cancelar_tarde_y_a_tiempo(self):
        self.aceptar()
        a_tiempo, tarde = self.turno(48), self.turno(5)
        self.client.force_login(self.user_paciente)
        self.assertContains(self.client.get(reverse("agenda:mis_turnos")), "se cobran $15.000", count=1)
        for turno in (a_tiempo, tarde):
            self.client.post(reverse("agenda:turno_cancelar_paciente", args=[turno.pk]))
            turno.refresh_from_db()
            self.assertEqual(turno.estado, "CANCELADO")
        self.assertIsNone(a_tiempo.cargo_ausencia)
        self.assertEqual(tarde.cargo_ausencia, 15000)
        self.assertIn("se cobran $15.000", mail.outbox[-1].body)
        self.assertEqual(self.deuda(), 15000)
        self.assertContains(self.client.get(reverse("agenda:mis_turnos")), "debés $15.000")
        cobranza.registrar_pago_del_paciente(self.psicologo, self.paciente, medio="EFECTIVO", monto=Decimal(15000))
        self.assertEqual(self.deuda(), 0)

    def test_si_cancela_el_psicologo_no_se_cobra(self):
        self.aceptar()
        turno = services.cancelar_turno(self.turno(5), por=Turno.POR_PSICOLOGO)
        self.assertIsNone(turno.cargo_ausencia)
        self.assertEqual(self.deuda(), 0)

    def test_aviso_tarde_por_chat(self):
        self.aceptar()
        lejos, cerca = self.turno(48), self.turno(5)
        self.assertContains(self.client.get(reverse("agenda:agenda")), "Avisó tarde: cancelar y cobrar", count=1)
        for turno in (lejos, cerca):
            self.client.post(reverse("agenda:cancelo_tarde", args=[turno.pk]))
            turno.refresh_from_db()
        self.assertEqual((lejos.estado, cerca.estado), ("CONFIRMADO", "CANCELADO"))
        self.assertEqual(self.deuda(), 15000)
        self.client.force_login(self.user_otro_psicologo)
        self.assertEqual(self.client.post(reverse("agenda:no_cobrar_ausencia", args=[cerca.pk])).status_code, 404)
        self.client.force_login(self.user_psicologo)
        self.assertContains(self.client.get(reverse("agenda:cuenta", args=[self.paciente.pk])), "por la ausencia")
        self.client.post(reverse("agenda:no_cobrar_ausencia", args=[cerca.pk]))
        self.assertEqual(self.deuda(), 0)

    def test_si_ya_habia_pagado_se_devuelve_el_resto(self):
        self.aceptar()
        turno = self.turno(-5)
        cobranza.registrar_pago_externo(turno, medio="EFECTIVO")
        services.marcar_asistencia(turno, estado="AUSENTE")
        self.assertContains(self.client.get(reverse("agenda:agenda")), "devolvé $15.000")
        self.client.post(reverse("agenda:turno_devuelto", args=[turno.pk]))
        turno = Turno.objects.get(pk=turno.pk)
        self.assertEqual((turno.monto_pagado, turno.saldo), (15000, 0))
        self.assertEqual(Cobro.objects.get(devuelto_en__isnull=False).monto, 15000)
        self.assertFalse(cobranza.pagos_a_devolver(self.psicologo).exists())
        with self.assertRaises(ValidationError):
            precios.cambiar_monto(turno, 100)
        self.assertTrue(facturas.se_puede_facturar(turno))
        ausencias.no_cobrar(turno)
        self.assertTrue(cobranza.pagos_a_devolver(self.psicologo).exists())

    def test_el_paciente_acepta_antes_de_reservar(self):
        self.client.force_login(self.user_paciente)
        reservar = reverse("agenda:reservar", args=[self.psicologo.pk])
        aceptar = reverse("agenda:aceptar_ausencias", args=[self.psicologo.pk])
        self.assertRedirects(self.client.get(reservar), aceptar)
        self.assertRedirects(self.client.post(reservar, {"inicio": "x"}), aceptar)
        self.assertContains(self.client.get(aceptar), "con menos de 24 horas de anticipación, se cobra el 50%")
        self.client.post(aceptar, {"horas": 24, "porcentaje": 10})
        self.assertFalse(AceptacionAusencias.objects.exists())
        self.assertRedirects(self.client.post(aceptar, {"horas": 24, "porcentaje": 50}), reservar)
        self.assertIn("50%", AceptacionAusencias.objects.get().texto)
        self.client.force_login(self.user_otro_paciente)
        self.assertEqual(self.client.get(aceptar).status_code, 404)

    def test_sin_regla_no_cambia_nada(self):
        ConfiguracionAgenda.objects.update(ausencia_porcentaje=0)
        services.marcar_asistencia(self.turno(-5), estado="AUSENTE")
        self.assertEqual(self.deuda(), 0)
        self.assertNotContains(self.client.get(reverse("agenda:cuenta", args=[self.paciente.pk])), "Tu regla")
        self.client.force_login(self.user_paciente)
        self.assertEqual(self.client.get(reverse("agenda:reservar", args=[self.psicologo.pk])).status_code, 200)

    def test_sin_cuenta_lo_anota_el_psicologo(self):
        url = reverse("agenda:ausencias_acordada", args=[self.paciente.pk])
        self.client.post(url)
        self.assertFalse(AceptacionAusencias.objects.exists())  # tiene cuenta: la acepta el
        ficha = crear_ficha(self.psicologo, Paciente(nombres="Rita Sin Cuenta")).id_paciente
        self.assertContains(self.client.get(reverse("agenda:cuenta", args=[ficha.pk])), "Ya lo acordamos en persona")
        self.client.post(reverse("agenda:ausencias_acordada", args=[ficha.pk]))
        self.assertEqual(AceptacionAusencias.objects.get(paciente=ficha).aceptado_por, "PSICOLOGO")
