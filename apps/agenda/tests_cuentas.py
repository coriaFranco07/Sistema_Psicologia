"""Quien me debe, pagos parciales y total cobrado del mes."""

from datetime import timedelta
from decimal import Decimal
from importlib import import_module
from unittest import mock

from django.apps import apps
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from . import cobranza, services
from .models import Cobro, Turno
from .tests import AgendaBaseTestCase


class CuentasBase(AgendaBaseTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user_psicologo)

    def sesion(self, dias, monto="30000", estado=Turno.ESTADO_REALIZADO, paciente=None, **extra):
        inicio = timezone.now() - timedelta(days=dias)
        return Turno.objects.create(
            psicologo=self.psicologo, paciente=paciente or self.paciente, inicio=inicio,
            fin=inicio + timedelta(minutes=50), estado=estado, monto_sesion=monto and Decimal(monto), **extra
        )

    def deuda(self):
        return cobranza.deuda_de(self.psicologo, self.paciente)


class DeudaTests(CuentasBase):
    def test_solo_deben_las_sesiones_realizadas_con_saldo(self):
        self.sesion(20)
        self.sesion(13, "28000")
        self.sesion(6, estado=Turno.ESTADO_AUSENTE)
        self.sesion(5, estado=Turno.ESTADO_CANCELADO)
        self.sesion(4, None)
        self.sesion(3, "10000", paciente=self.otro_paciente)
        filas = cobranza.deudores(self.psicologo)
        self.assertEqual([(f["paciente"], f["deuda"], f["sesiones"]) for f in filas], [
            (self.paciente, Decimal("58000"), 2), (self.otro_paciente, Decimal("10000"), 1),
        ])
        self.assertEqual(cobranza.deudores(self.otro_psicologo), [])
        pagina = self.client.get(reverse("agenda:cuentas"))
        self.assertContains(pagina, "$68.000")
        self.assertContains(pagina, "$58.000")

    def test_un_pago_parcial_deja_el_resto_como_deuda(self):
        turno = self.sesion(3)
        self.client.post(reverse("agenda:turno_pago_externo", args=[turno.pk]), {"medio": "EFECTIVO", "monto": "12000"})
        self.assertEqual(self.deuda(), Decimal("18000"))
        self.assertContains(self.client.get(reverse("agenda:historial")), "Pagó $12.000 de $30.000")
        self.client.post(reverse("agenda:turno_pago_externo", args=[turno.pk]), {"medio": "TRANSFERENCIA", "monto": "18000"})
        self.assertEqual(self.deuda(), 0)
        turno = Turno.objects.get(pk=turno.pk)
        self.assertEqual((turno.saldo, turno.medio_pago_externo, turno.cobros.count()), (0, "TRANSFERENCIA", 2))
        recibo = self.client.get(reverse("agenda:recibo", args=[turno.pk]))
        self.assertTrue(recibo.content.startswith(b"%PDF-"))

    def test_no_se_puede_pagar_de_mas_ni_dos_veces(self):
        turno = self.sesion(3)
        with self.assertRaisesMessage(ValidationError, "faltan $30.000"):
            services.registrar_pago_externo(turno, medio="EFECTIVO", monto=Decimal("30001"))
        services.registrar_pago_externo(turno, medio="EFECTIVO")
        with self.assertRaisesMessage(ValidationError, "ya está paga"):
            services.registrar_pago_externo(turno, medio="EFECTIVO")
        with self.assertRaisesMessage(ValidationError, "futura"):
            services.registrar_pago_externo(
                self.sesion(2), medio="EFECTIVO", fecha=timezone.localdate() + timedelta(days=1)
            )

    def test_una_sesion_sin_precio_toma_lo_que_pago(self):
        turno = self.sesion(3, None)
        with self.assertRaisesMessage(ValidationError, "no tiene precio"):
            services.registrar_pago_externo(turno, medio="EFECTIVO")
        services.registrar_pago_externo(turno, medio="EFECTIVO", monto=Decimal("25000"))
        turno = Turno.objects.get(pk=turno.pk)
        self.assertEqual((turno.monto_sesion, turno.saldo), (Decimal("25000"), 0))

    def test_la_sena_online_y_el_resto_despues(self):
        self.conectar_mp()
        turno = services.reservar_turno(
            psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9, reservado_por=Turno.POR_PACIENTE
        )
        with self.assertRaisesMessage(ValidationError, "esperando el pago"):
            services.registrar_pago_externo(turno, medio="EFECTIVO")
        pago = {"external_reference": f"turno-{turno.pk}", "status": "approved", "transaction_amount": float(turno.monto_online)}
        with mock.patch("apps.agenda.services.mp.obtener_pago", return_value=pago):
            services.verificar_pago(turno, "555")
            services.verificar_pago(turno, "555")  # el webhook puede llegar dos veces
        turno = Turno.objects.get(pk=turno.pk)
        self.assertEqual(turno.cobros.count(), 1)
        self.assertEqual(turno.saldo, turno.monto_sesion - turno.monto_online)
        services.registrar_pago_externo(turno, medio="EFECTIVO")
        turno = Turno.objects.get(pk=turno.pk)
        # El pago online no se pisa: si se cancela, hay que devolverlo.
        self.assertEqual((turno.saldo, turno.pago_estado), (0, Turno.PAGO_ONLINE))

    def test_un_turno_cancelado_se_devuelve_y_deja_de_contar(self):
        turno = self.sesion(-3, estado=Turno.ESTADO_CONFIRMADO)
        services.registrar_pago_externo(turno, medio="EFECTIVO")
        services.cancelar_turno(turno, por=Turno.POR_PSICOLOGO)
        self.assertContains(self.client.get(reverse("agenda:agenda")), "Ya lo devolví")
        self.client.post(reverse("agenda:turno_devuelto", args=[turno.pk]))
        self.assertNotContains(self.client.get(reverse("agenda:agenda")), "Ya lo devolví")
        self.assertContains(self.client.get(reverse("agenda:cuentas")), "No registraste pagos")


class CuentaPacienteTests(CuentasBase):
    def pagar(self, monto, **extra):
        return self.client.post(
            reverse("agenda:cuenta", args=[self.paciente.pk]), {"monto": monto, "medio": "TRANSFERENCIA", **extra}
        )

    def test_un_pago_cubre_de_la_mas_vieja_a_la_mas_nueva(self):
        vieja, nueva = self.sesion(20), self.sesion(6)
        futura = self.sesion(-5, estado=Turno.ESTADO_CONFIRMADO)
        self.assertRedirects(self.pagar("45000"), reverse("agenda:cuenta", args=[self.paciente.pk]))
        self.assertEqual([Turno.objects.get(pk=t.pk).saldo for t in (vieja, nueva)], [0, Decimal("15000")])
        self.pagar("20000")
        self.assertEqual(Turno.objects.get(pk=futura.pk).saldo, Decimal("25000"))
        self.assertEqual(self.deuda(), 0)

    def test_si_sobra_no_guarda_nada(self):
        self.sesion(6)
        self.assertContains(self.pagar("30001"), "hay $30.000")
        self.assertFalse(Cobro.objects.exists())
        self.assertEqual(self.pagar("").status_code, 200)
        self.assertEqual(self.pagar("-5").status_code, 200)
        self.assertFalse(Cobro.objects.exists())

    def test_borrar_un_pago_mal_cargado(self):
        turno = self.sesion(6)
        cobro = services.registrar_pago_externo(turno, medio="EFECTIVO")
        online = Cobro.objects.create(turno=turno, monto=1, medio=Cobro.MERCADO_PAGO, fecha=timezone.localdate())
        self.client.post(reverse("agenda:cobro_borrar", args=[online.pk]))
        self.assertTrue(Cobro.objects.filter(pk=online.pk).exists())
        online.delete()
        self.client.post(reverse("agenda:cobro_borrar", args=[cobro.pk]))
        turno.refresh_from_db()
        self.assertEqual((turno.pago_estado, self.deuda()), (Turno.PAGO_NO_APLICA, Decimal("30000")))

    def test_sigue_visible_si_termino_el_vinculo(self):
        self.sesion(6)
        self.vinculo.delete()
        self.assertContains(self.client.get(reverse("agenda:cuenta", args=[self.paciente.pk])), "$30.000")

    def test_cada_psicologo_ve_solo_lo_suyo(self):
        turno = self.sesion(6)
        cobro = services.registrar_pago_externo(turno, medio="EFECTIVO")
        for usuario in (self.user_otro_psicologo, self.user_paciente):
            self.client.force_login(usuario)
            self.assertIn(self.client.get(reverse("agenda:cuenta", args=[self.paciente.pk])).status_code, (403, 404))
            self.assertIn(self.client.post(reverse("agenda:cobro_borrar", args=[cobro.pk])).status_code, (403, 404))
        self.assertEqual(self.client.get(reverse("agenda:cuentas")).status_code, 403)


class MesTests(CuentasBase):
    def test_total_cobrado_por_fecha_de_pago(self):
        hoy = timezone.localdate()
        mes_pasado = hoy.replace(day=1) - timedelta(days=1)
        services.registrar_pago_externo(self.sesion(60), medio="EFECTIVO", fecha=mes_pasado)
        services.registrar_pago_externo(self.sesion(59), medio="TRANSFERENCIA", monto=Decimal("7500.50"))
        pagina = self.client.get(reverse("agenda:cuentas"))
        self.assertEqual(pagina.context["total_cobrado"], Decimal("7500.50"))
        self.assertContains(pagina, "Transferencia: $7.500,50")
        pagina = self.client.get(reverse("agenda:cuentas"), {"mes": f"{mes_pasado:%Y-%m}"})
        self.assertEqual(pagina.context["total_cobrado"], Decimal("30000"))


class MigracionTests(CuentasBase):
    def test_los_pagos_anteriores_pasan_a_cobros(self):
        online = self.sesion(5, pago_estado="PAGADO_ONLINE", monto_online=Decimal("9000"), mp_payment_id="1")
        pisado = self.sesion(
            6, pago_estado="PAGADO_EXTERNO", medio_pago_externo="EFECTIVO", monto_online=Decimal("9000"), mp_payment_id="2"
        )
        externo = self.sesion(7, pago_estado="PAGADO_EXTERNO", medio_pago_externo="OBRA_SOCIAL")
        sin_precio = self.sesion(8, None, pago_estado="PAGADO_EXTERNO", medio_pago_externo="EFECTIVO")
        nada = self.sesion(9, monto_online=Decimal("9000"), pago_estado="PENDIENTE")
        import_module("apps.agenda.migrations.0007_cobros_anteriores").crear_cobros(apps, None)
        montos = lambda t: [(c.medio, c.monto) for c in t.cobros.all()]  # noqa: E731
        self.assertEqual(montos(online), [("MERCADO_PAGO", 9000)])
        self.assertCountEqual(montos(pisado), [("MERCADO_PAGO", 9000), ("EFECTIVO", 21000)])
        self.assertEqual(montos(externo), [("OBRA_SOCIAL", 30000)])
        self.assertEqual(montos(sin_precio), [("EFECTIVO", 0)])
        self.assertEqual(montos(nada), [])
