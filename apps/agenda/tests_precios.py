"""Precio por paciente, aumento con fecha y monto de un turno."""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from . import precios, services
from .models import AumentoPrecio, Turno
from .tests import AgendaBaseTestCase


class PreciosBase(AgendaBaseTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user_psicologo)

    def turno(self, semanas=0, paciente=None):
        return services.reservar_turno(
            psicologo=self.psicologo, paciente=paciente or self.paciente,
            inicio=self.lunes_9 + timedelta(weeks=semanas), reservado_por=Turno.POR_PSICOLOGO,
        )

    def monto(self, turno):
        return Turno.objects.get(pk=turno.pk).monto_sesion

    def dia(self, semanas=0):
        return timezone.localtime(self.lunes_9 + timedelta(weeks=semanas)).date()


class PrecioPorPacienteTests(PreciosBase):
    url = property(lambda self: reverse("usuario:vinculo_cobertura_update", args=[self.vinculo.pk]))

    def test_precio_propio_cambia_los_turnos_agendados(self):
        comun, pagado = self.turno(), self.turno(1)
        services.registrar_pago_externo(pagado, medio="EFECTIVO")
        a_mano = self.turno(2)
        precios.cambiar_monto(a_mano, Decimal("1000"))
        self.client.post(self.url, {"modalidad_pago": "PARTICULAR", "precio_sesion": "22000"})
        self.assertEqual([self.monto(t) for t in (comun, pagado, a_mano)], [22000, 30000, 1000])
        self.assertEqual(self.monto(self.turno(3)), 22000)
        self.assertContains(self.client.get(reverse("agenda:cobros")), "$22.000")
        self.client.post(self.url, {"modalidad_pago": "PARTICULAR", "precio_sesion": ""})
        self.assertEqual(self.monto(comun), 30000)

    def test_con_obra_social_manda_el_coseguro(self):
        self.psicologo.obras_sociales.add(self.osde)
        self.client.post(self.url, {
            "modalidad_pago": "OBRA_SOCIAL", "obra_social": self.osde.pk, "coseguro": "4000", "precio_sesion": "22000",
        })
        self.vinculo.refresh_from_db()
        self.assertIsNone(self.vinculo.precio_sesion)
        self.assertEqual(self.monto(self.turno()), 4000)


class AumentoTests(PreciosBase):
    def aumentar(self, **datos):
        return self.client.post(reverse("agenda:cobros"), {"accion": "aumento", "incluye_propios": "on", **datos})

    def test_vale_desde_su_fecha_y_se_puede_cancelar(self):
        antes, despues = self.turno(), self.turno(2)
        self.assertEqual(self.aumentar(porcentaje="15", desde=self.dia(1).isoformat()).status_code, 302)
        self.assertEqual([self.monto(antes), self.monto(despues)], [30000, 34500])
        self.assertEqual([self.monto(self.turno(1)), self.monto(self.turno(3))], [34500, 34500])
        self.psicologo.refresh_from_db()
        self.assertEqual(self.psicologo.valor_sesion_base, 30000)
        self.assertContains(self.aumentar(valor="40000", desde=self.dia(1).isoformat()), "programado")
        self.client.post(reverse("agenda:cobros"), {"accion": "cancelar_aumento"})
        self.assertEqual(self.monto(despues), 30000)
        self.assertFalse(AumentoPrecio.objects.exists())

    def test_los_precios_propios_suben_en_proporcion_solo_si_se_elige(self):
        self.vinculo.precio_sesion = Decimal("20000")
        self.vinculo.save()
        turno = self.turno(2)
        self.aumentar(valor="33000", desde=self.dia(1).isoformat())
        self.assertEqual(self.monto(turno), 22000)
        precios.cancelar_aumento(self.psicologo)
        self.aumentar(valor="33000", desde=self.dia(1).isoformat(), incluye_propios="")
        self.assertEqual(self.monto(turno), 20000)

    def test_al_llegar_el_dia_cambia_el_perfil_una_sola_vez(self):
        self.vinculo.precio_sesion = Decimal("20000")
        self.vinculo.save()
        self.aumentar(porcentaje="10", desde=self.dia(1).isoformat())
        AumentoPrecio.objects.update(desde=timezone.localdate() - timedelta(days=1))
        self.assertEqual(self.monto(self.turno()), 22000)  # vale aunque todavia no corrio el comando
        for _ in range(2):
            call_command("procesar_agenda", verbosity=0)
        self.psicologo.refresh_from_db()
        self.vinculo.refresh_from_db()
        self.assertEqual((self.psicologo.valor_sesion_base, self.vinculo.precio_sesion), (33000, 22000))
        self.assertIsNone(precios.aumento_pendiente(self.psicologo))

    def test_datos_invalidos(self):
        hoy = timezone.localdate()
        for datos in (
            {"desde": hoy.isoformat()},
            {"desde": hoy.isoformat(), "valor": "1000", "porcentaje": "5"},
            {"desde": (hoy - timedelta(days=1)).isoformat(), "valor": "1000"},
            {"desde": "", "valor": "1000"},
        ):
            self.assertEqual(self.aumentar(**datos).status_code, 200, datos)
        self.assertFalse(AumentoPrecio.objects.exists())

    def test_el_paciente_ve_el_aumento_al_reservar(self):
        self.aumentar(valor="33000", desde=self.dia(1).isoformat())
        self.client.force_login(self.user_paciente)
        self.assertContains(self.client.get(reverse("agenda:reservar", args=[self.psicologo.pk])), "$33.000")


class MontoTurnoTests(PreciosBase):
    def test_cambiar_el_monto(self):
        turno = self.turno()
        url = reverse("agenda:turno_monto", args=[turno.pk])
        self.assertContains(self.client.get(url), 'value="30000"')
        self.assertRedirects(self.client.post(url, {"monto": "18000", "volver": "agenda"}), reverse("agenda:agenda"))
        self.assertEqual(self.monto(turno), 18000)
        services.registrar_pago_externo(turno, medio="EFECTIVO", monto=Decimal("10000"))
        self.assertContains(self.client.post(url, {"monto": "9000"}), "menor a lo que ya pagó")
        services.cancelar_turno(turno, por=Turno.POR_PSICOLOGO)
        with self.assertRaises(ValidationError):
            precios.cambiar_monto(turno, Decimal("20000"))

    def test_solo_el_psicologo_del_turno(self):
        url = reverse("agenda:turno_monto", args=[self.turno().pk])
        for usuario in (self.user_otro_psicologo, self.user_paciente):
            self.client.force_login(usuario)
            self.assertIn(self.client.post(url, {"monto": "1"}).status_code, (403, 404))
