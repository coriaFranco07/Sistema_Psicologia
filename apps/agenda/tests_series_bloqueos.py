"""Turnos fijos, cambios de horario, bloqueos, videollamada, calendario, WhatsApp y PDF."""

import uuid
from datetime import date, time, timedelta

from django.core import mail
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from apps.datos_personales.models import DatosPersonales

from . import services, whatsapp
from .forms import BloqueoForm
from .models import BloqueoAgenda, ConfiguracionAgenda, Turno
from .tests import AgendaBaseTestCase, proximo


class _Base(AgendaBaseTestCase):
    def reservar(self, inicio=None, **extra):
        datos = {"psicologo": self.psicologo, "paciente": self.paciente, "reservado_por": Turno.POR_PSICOLOGO}
        return services.reservar_turno(inicio=inicio or self.lunes_9, **{**datos, **extra})

    def bloquear(self, desde, hasta=None, **extra):
        form = BloqueoForm({"fecha_desde": desde, "fecha_hasta": hasta or desde, **extra})
        self.assertTrue(form.is_valid(), form.errors)
        return form.save(self.psicologo)

    def horas(self, dia):
        dias = services.horarios_disponibles(self.psicologo, desde=dia, dias=1)
        return [f"{timezone.localtime(inicio):%H:%M}" for inicio, _ in dias[0][1]] if dias else []


class TurnosFijosTests(_Base):
    def agendar(self, **extra):
        self.client.force_login(self.user_psicologo)
        return self.client.post(
            reverse("agenda:turno_nuevo"),
            {
                "vinculo": self.vinculo.pk,
                "fecha": self.lunes_9.date().isoformat(),
                "hora": "09:00",
                "modalidad": "VIRTUAL",
                "repetir": "1",
                "cantidad": "4",
                **extra,
            },
            follow=True,
        )

    def test_agenda_la_serie_con_un_solo_mail_y_misma_hora(self):
        self.agendar()
        turnos = list(Turno.objects.order_by("inicio"))
        self.assertEqual(len(turnos), 4)
        self.assertEqual(len({t.serie for t in turnos}), 1)
        self.assertEqual({f"{timezone.localtime(t.inicio):%a %H:%M}" for t in turnos}, {f"{self.lunes_9:%a} 09:00"})
        self.assertEqual(len([m for m in mail.outbox if m.to == [self.paciente.email]]), 1)

    def test_saltea_la_fecha_bloqueada_y_lo_informa(self):
        self.bloquear((self.lunes_9 + timedelta(weeks=1)).date())
        response = self.agendar()
        self.assertEqual(Turno.objects.count(), 3)
        self.assertContains(response, f"{self.lunes_9 + timedelta(weeks=1):%d/%m}")

    def test_cancelar_este_y_los_que_siguen(self):
        self.agendar()
        segundo = Turno.objects.order_by("inicio")[1]
        self.client.post(reverse("agenda:turno_cancelar", args=[segundo.pk]), {"alcance": "siguientes"})
        self.assertEqual(Turno.objects.filter(estado=Turno.ESTADO_CANCELADO).count(), 3)
        self.assertEqual(Turno.objects.filter(estado=Turno.ESTADO_CONFIRMADO).count(), 1)

    def test_cancelar_uno_no_toca_la_serie(self):
        self.agendar()
        primero = Turno.objects.order_by("inicio")[0]
        self.client.post(reverse("agenda:turno_cancelar", args=[primero.pk]))
        self.assertEqual(Turno.objects.filter(estado=Turno.ESTADO_CONFIRMADO).count(), 3)


class CambiarTurnoTests(_Base):
    def test_el_psicologo_cambia_horario_y_el_pago_se_mantiene(self):
        turno = self.reservar()
        Turno.objects.filter(pk=turno.pk).update(
            pago_estado=Turno.PAGO_EXTERNO, recordatorio_enviado_en=timezone.now()
        )
        mail.outbox.clear()
        self.client.force_login(self.user_psicologo)
        url = reverse("agenda:turno_editar", args=[turno.pk])
        self.assertContains(self.client.get(url), 'value="09:00"')
        response = self.client.post(
            url, {"fecha": self.lunes_9.date().isoformat(), "hora": "10:30", "modalidad": "PRESENCIAL", "link_videollamada": ""}
        )
        self.assertRedirects(response, reverse("agenda:agenda"))
        turno.refresh_from_db()
        self.assertEqual(f"{timezone.localtime(turno.inicio):%H:%M}", "10:30")
        self.assertEqual((turno.modalidad, turno.pago_estado), ("PRESENCIAL", Turno.PAGO_EXTERNO))
        self.assertIsNone(turno.recordatorio_enviado_en)
        self.assertIn(self.paciente.email, [m.to[0] for m in mail.outbox])

    def test_cambiar_solo_el_link_no_manda_mail(self):
        turno = self.reservar()
        mail.outbox.clear()
        self.client.force_login(self.user_psicologo)
        self.client.post(
            reverse("agenda:turno_editar", args=[turno.pk]),
            {
                "fecha": self.lunes_9.date().isoformat(),
                "hora": "09:00",
                "modalidad": turno.modalidad,
                "link_videollamada": "https://meet.google.com/abc",
            },
        )
        turno.refresh_from_db()
        self.assertEqual(turno.link_sala if turno.modalidad == "VIRTUAL" else turno.link_videollamada, "https://meet.google.com/abc")
        self.assertEqual(mail.outbox, [])

    def test_no_se_pisa_otro_turno(self):
        self.reservar(self.lunes_9.replace(hour=11))
        turno = self.reservar()
        with self.assertRaises(ValidationError):
            services.reprogramar_turno(turno, inicio=self.lunes_9.replace(hour=11, minute=20), por=Turno.POR_PSICOLOGO)

    def test_el_paciente_cambia_a_un_horario_libre(self):
        turno = self.reservar()
        self.client.force_login(self.user_paciente)
        url = reverse("agenda:turno_reprogramar", args=[turno.pk])
        self.assertContains(self.client.get(url), "Cambiar tu turno con")
        nuevo = self.lunes_9 + timedelta(minutes=50)
        self.assertRedirects(self.client.post(url, {"inicio": nuevo.isoformat()}), reverse("agenda:mis_turnos"))
        turno.refresh_from_db()
        self.assertEqual(turno.inicio, nuevo)

    def test_el_paciente_no_elige_un_horario_fuera_de_la_agenda(self):
        turno = self.reservar()
        self.client.force_login(self.user_paciente)
        self.client.post(
            reverse("agenda:turno_reprogramar", args=[turno.pk]), {"inicio": self.lunes_9.replace(hour=20).isoformat()}
        )
        turno.refresh_from_db()
        self.assertEqual(turno.inicio, self.lunes_9)

    def test_nadie_mas_puede_cambiar_el_turno(self):
        turno = self.reservar()
        self.client.force_login(self.user_otro_paciente)
        self.assertEqual(self.client.get(reverse("agenda:turno_reprogramar", args=[turno.pk])).status_code, 404)
        self.client.force_login(self.user_otro_psicologo)
        self.assertEqual(self.client.get(reverse("agenda:turno_editar", args=[turno.pk])).status_code, 404)


class BloqueosTests(_Base):
    def test_un_dia_bloqueado_no_ofrece_horarios_ni_se_puede_reservar(self):
        dia = self.lunes_9.date()
        self.assertTrue(self.horas(dia))
        self.bloquear(dia)
        self.assertEqual(self.horas(dia), [])
        with self.assertRaises(ValidationError):
            self.reservar(reservado_por=Turno.POR_PACIENTE)

    def test_bloqueo_por_horas(self):
        self.bloquear(self.lunes_9.date(), hora_desde="09:00", hora_hasta="09:50")
        self.assertEqual(self.horas(self.lunes_9.date()), ["09:50", "10:40"])

    def test_pantalla_bloquea_avisa_y_quita(self):
        self.reservar()
        self.client.force_login(self.user_psicologo)
        response = self.client.post(
            reverse("agenda:horarios"),
            {"accion": "bloquear", "fecha_desde": self.lunes_9.date().isoformat(), "motivo": "Vacaciones"},
            follow=True,
        )
        self.assertContains(response, "ya tenés 1 turno en esas fechas")
        self.assertContains(response, "Vacaciones")
        bloqueo = BloqueoAgenda.objects.get()
        self.client.force_login(self.user_otro_psicologo)
        self.assertEqual(self.client.post(reverse("agenda:bloqueo_eliminar", args=[bloqueo.pk])).status_code, 404)
        self.client.force_login(self.user_psicologo)
        self.client.post(reverse("agenda:bloqueo_eliminar", args=[bloqueo.pk]))
        self.assertFalse(BloqueoAgenda.objects.exists())

    def test_fechas_al_reves_muestran_el_error(self):
        self.client.force_login(self.user_psicologo)
        response = self.client.post(
            reverse("agenda:horarios"), {"accion": "bloquear", "fecha_desde": "2030-02-10", "fecha_hasta": "2030-02-01"}
        )
        self.assertContains(response, "igual o posterior al primer día")

    def test_feriados_de_2027_y_no_se_duplican(self):
        feriados = dict((nombre, fecha) for fecha, nombre in services.feriados_inamovibles(2027))
        self.assertEqual(feriados["Viernes Santo"], date(2027, 3, 26))
        self.assertIn((date(2027, 2, 8), "Carnaval"), services.feriados_inamovibles(2027))
        self.assertEqual(services.bloquear_feriados(self.psicologo, hoy=date(2027, 1, 2)), 12)
        self.assertEqual(services.bloquear_feriados(self.psicologo, hoy=date(2027, 1, 2)), 0)


class VideollamadaCalendarioWhatsappTests(_Base):
    def setUp(self):
        super().setUp()
        config = ConfiguracionAgenda.para(self.psicologo)
        config.link_videollamada = "https://meet.google.com/sala"
        config.save()

    def test_el_link_solo_sale_en_turnos_virtuales(self):
        virtual = self.reservar(modalidad="VIRTUAL")
        presencial = self.reservar(self.lunes_9.replace(hour=11), modalidad="PRESENCIAL")
        self.assertEqual(virtual.link_sala, "https://meet.google.com/sala")
        self.assertEqual(presencial.link_sala, "")
        self.client.force_login(self.user_paciente)
        self.assertContains(self.client.get(reverse("agenda:mis_turnos")), "Entrar a la videollamada", count=1)

    def test_calendario_secreto_muestra_solo_iniciales(self):
        self.reservar(modalidad="VIRTUAL")
        self.client.force_login(self.user_psicologo)
        response = self.client.post(reverse("agenda:reglas"), {"accion": "calendario"}, follow=True)
        token = ConfiguracionAgenda.para(self.psicologo).calendario_token
        self.assertContains(response, token)
        self.client.logout()
        texto = self.client.get(reverse("agenda:calendario_ics", args=[token])).content.decode()
        self.assertTrue(texto.startswith("BEGIN:VCALENDAR\r\n"))
        self.assertIn("SUMMARY:Turno M.P.", texto)
        self.assertNotIn("Marina", texto)
        self.assertTrue(all(len(linea.encode()) <= 75 for linea in texto.split("\r\n")))
        ConfiguracionAgenda.para(self.psicologo).renovar_calendario()
        self.assertEqual(self.client.get(reverse("agenda:calendario_ics", args=[token])).status_code, 404)

    def test_calendario_con_codigo_inventado_es_404(self):
        self.assertEqual(self.client.get(reverse("agenda:calendario_ics", args=[uuid.uuid4().hex])).status_code, 404)

    def test_normaliza_telefonos_argentinos(self):
        for escrito in ("261 555-1234", "0261 15 555 1234", "+54 9 261 5551234", "5492615551234", "2615551234"):
            self.assertEqual(whatsapp.normalizar_telefono(escrito), "5492615551234", escrito)
        for escrito in ("", "555-1234", "no tengo"):
            self.assertEqual(whatsapp.normalizar_telefono(escrito), "")

    def test_mensaje_de_whatsapp_para_recordar_el_turno(self):
        turno = self.reservar(modalidad="VIRTUAL")
        self.assertEqual(whatsapp.link_recordatorio(turno), "")
        DatosPersonales(paciente=turno.paciente, telefono="2615551234")  # sin guardar: alcanza para el link
        link = whatsapp.link_recordatorio(turno)
        self.assertTrue(link.startswith("https://wa.me/5492615551234?text=Hola%20Marina"))
        self.assertIn("meet.google.com", link)


class DocumentosPdfTests(_Base):
    def setUp(self):
        super().setUp()
        self.turno = Turno.objects.create(
            psicologo=self.psicologo,
            paciente=self.paciente,
            inicio=proximo(0, time(9), semanas=-2),
            fin=proximo(0, time(9), semanas=-2) + timedelta(minutes=50),
            estado=Turno.ESTADO_REALIZADO,
            monto_sesion=30000,
        )

    def assertPdf(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF-"))

    def test_recibo_solo_si_esta_pagado_y_solo_para_los_dos(self):
        url = reverse("agenda:recibo", args=[self.turno.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.user_paciente)
        self.assertEqual(self.client.get(url).status_code, 404)
        services.registrar_pago_externo(self.turno, medio="EFECTIVO")
        self.assertPdf(self.client.get(url))
        self.client.force_login(self.user_psicologo)
        self.assertPdf(self.client.get(url))
        for ajeno in (self.user_otro_paciente, self.user_otro_psicologo):
            self.client.force_login(ajeno)
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_constancia_y_obras_sociales_en_pdf(self):
        self.vinculo.obra_social = self.osde
        self.vinculo.save()
        mes = f"{timezone.localtime(self.turno.inicio):%Y-%m}"
        self.client.force_login(self.user_psicologo)
        self.assertPdf(self.client.get(reverse("agenda:constancia", args=[self.vinculo.pk]), {"mes": mes, "export": "pdf"}))
        self.assertPdf(self.client.get(reverse("agenda:resumen_obras_sociales"), {"mes": mes, "export": "pdf"}))
        self.assertPdf(self.client.get(reverse("agenda:resumen_obras_sociales"), {"mes": "2020-01", "export": "pdf"}))
