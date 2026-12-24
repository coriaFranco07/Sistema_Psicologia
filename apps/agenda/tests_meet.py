from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.urls import reverse

from . import google_meet, services
from .models import ConfiguracionAgenda, Turno
from .tests import AgendaBaseTestCase


class GoogleFalso:
    """Reemplaza las llamadas HTTP a Google y anota lo que se pidio."""

    def __init__(self):
        self.llamadas, self.error = [], None

    def __call__(self, method, url, **kwargs):
        self.llamadas.append((method, url, kwargs))
        if self.error:
            raise self.error
        if url == google_meet.TOKEN_URL:
            return {"access_token": "a", "refresh_token": "r", "expires_in": 3600, "scope": google_meet.SCOPE}
        numero = sum(1 for m, u, _ in self.llamadas if m == "POST" and "conferenceDataVersion" in u)
        return {"id": f"ev{numero}", "hangoutLink": f"https://meet.google.com/abc-{numero}"}

    def metodos(self):
        return [m for m, u, _ in self.llamadas if u.startswith(google_meet.EVENTS_URL)]


@override_settings(GOOGLE_CLIENT_ID="id", GOOGLE_CLIENT_SECRET="secreto")
class MeetTests(AgendaBaseTestCase):
    def setUp(self):
        super().setUp()
        self.google = GoogleFalso()
        parche = mock.patch.object(google_meet, "_request", self.google)
        parche.start()
        self.addCleanup(parche.stop)

    def conectar(self):
        config = ConfiguracionAgenda.para(self.psicologo)
        config.guardar_tokens_google(access_token="a", refresh_token="r", expires_in=3600)
        config.save()
        return config

    def reservar(self, **extra):
        return services.reservar_turno(
            psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9,
            reservado_por=Turno.POR_PSICOLOGO, modalidad=extra.pop("modalidad", "VIRTUAL"), **extra,
        )

    def test_sin_cuenta_conectada_no_se_llama_a_google(self):
        self.assertEqual(self.reservar().meet_link, "")
        self.assertEqual(self.google.llamadas, [])

    def test_genera_mueve_y_borra_el_link(self):
        self.conectar()
        turno = self.reservar()
        self.assertEqual(turno.link_sala, "https://meet.google.com/abc-1")
        self.assertIn("https://meet.google.com/abc-1", mail_cuerpos())
        evento = self.google.llamadas[0][2]["payload"]
        self.assertNotIn("attendees", evento)
        self.assertNotIn(self.paciente.nombres, evento["summary"])

        services.reprogramar_turno(turno, inicio=turno.inicio + timedelta(hours=1), por=Turno.POR_PSICOLOGO)
        services.cancelar_turno(turno, por=Turno.POR_PSICOLOGO)
        self.assertEqual(self.google.metodos(), ["POST", "PATCH", "DELETE"])
        turno.refresh_from_db()
        self.assertEqual((turno.google_event_id, turno.meet_link), ("", ""))

    def test_presencial_o_con_sala_propia_no_genera(self):
        config = self.conectar()
        self.reservar(modalidad="PRESENCIAL")
        config.link_videollamada = "https://zoom.us/j/1"
        config.save()
        turno = services.reservar_turno(
            psicologo=self.psicologo, paciente=self.paciente, inicio=self.lunes_9 + timedelta(hours=1),
            reservado_por=Turno.POR_PSICOLOGO, modalidad="VIRTUAL",
        )
        self.assertEqual(turno.link_sala, "https://zoom.us/j/1")
        self.assertEqual(self.google.llamadas, [])

    def test_si_google_falla_el_turno_se_reserva_igual(self):
        self.conectar()
        self.google.error = google_meet.GoogleError("caido")
        turno = self.reservar()
        self.assertEqual((turno.estado, turno.meet_link), (Turno.ESTADO_CONFIRMADO, ""))

    def test_permiso_revocado_desconecta(self):
        config = self.conectar()
        config.google_token_expira = None
        config.save()
        self.google.error = google_meet.GoogleError("400", codigo=400, detalle='{"error": "invalid_grant"}')
        self.reservar()
        config.refresh_from_db()
        self.assertFalse(config.google_conectado)

    def test_conectar_guarda_cifrado_y_genera_los_pendientes(self):
        turno = self.reservar()
        self.client.force_login(self.user_psicologo)
        respuesta = self.client.post(reverse("agenda:google_conectar"))
        self.assertIn("accounts.google.com", respuesta.url)
        state = self.client.session["google_oauth_state"]
        self.client.get(reverse("agenda:google_callback"), {"code": "c", "state": state})
        config = ConfiguracionAgenda.para(self.psicologo)
        self.assertTrue(config.google_conectado)
        self.assertNotEqual(config.google_refresh_token_cifrado, "r")
        turno.refresh_from_db()
        self.assertEqual(turno.meet_link, "https://meet.google.com/abc-1")
        self.assertContains(self.client.get(reverse("agenda:reglas")), "Tu cuenta está conectada")
        self.client.post(reverse("agenda:google_desconectar"))
        config.refresh_from_db()
        self.assertFalse(config.google_conectado)

    def test_callback_con_state_ajeno_no_conecta(self):
        self.client.force_login(self.user_psicologo)
        self.client.get(reverse("agenda:google_callback"), {"code": "c", "state": "otro"})
        self.assertFalse(ConfiguracionAgenda.para(self.psicologo).google_conectado)


def mail_cuerpos():
    from django.core import mail

    return " ".join(m.body for m in mail.outbox)
