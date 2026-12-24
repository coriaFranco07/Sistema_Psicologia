"""Recordatorio automatico por WhatsApp. Nunca sale nada a Meta desde los tests."""

import hashlib
import hmac
import json
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from apps.avisos.models import Suscripcion
from apps.usuario.models import Grupo, PsicologoPaciente

from . import grupos, services, whatsapp
from .models import BajaWhatsApp, ConfiguracionAgenda, MensajeWhatsApp, Turno
from .tests import AgendaBaseTestCase

RESPUESTA = {"messages": [{"id": "wamid.1"}]}


@override_settings(
    WHATSAPP_TOKEN="t", WHATSAPP_PHONE_ID="1", WHATSAPP_APP_SECRET="secreto", WHATSAPP_VERIFY_TOKEN="palabra",
    WHATSAPP_CUPO_MENSUAL=100,
)
class WhatsAppAutomaticoTests(AgendaBaseTestCase):
    def setUp(self):
        super().setUp()
        config = ConfiguracionAgenda.para(self.psicologo)
        config.whatsapp_automatico = True
        config.save()
        self.paciente.contacto_telefono = "351 555 1234"
        self.paciente.save()
        patch.object(type(self.paciente), "telefono_contacto", "351 555 1234").start()
        api = patch("apps.agenda.whatsapp._request", return_value=RESPUESTA)
        self.api = api.start()
        self.addCleanup(patch.stopall)
        self.inicio = self.lunes_9
        self.turno = self.crear(self.inicio)
        self.ahora = self.inicio - timedelta(hours=20)  # 13 h del dia anterior

    def crear(self, inicio, **extra):
        return Turno.objects.create(
            psicologo=self.psicologo, paciente=self.paciente, inicio=inicio, fin=inicio + timedelta(minutes=50), **extra
        )

    def test_uno_solo_y_sin_nada_clinico(self):
        self.assertEqual(whatsapp.enviar_recordatorios(self.ahora), 1)
        self.assertEqual(whatsapp.enviar_recordatorios(self.ahora + timedelta(minutes=10)), 0)
        payload = self.api.call_args.args[0]
        self.assertEqual(payload["to"], "5493515551234")
        valores = {p["parameter_name"]: p["text"] for p in payload["template"]["components"][0]["parameters"]}
        self.assertEqual(set(valores), {"paciente", "profesional", "dia", "hora"})
        self.assertEqual((valores["dia"][:5], valores["hora"]), ("lunes", "09:00"))
        self.assertNotIn("psic", json.dumps(payload).lower())

    def test_dos_personas_con_el_mismo_celular_reciben_uno(self):
        PsicologoPaciente.objects.create(id_psicologo=self.psicologo, id_paciente=self.otro_paciente, id_estado=self.activo)
        grupo = grupos.crear(Grupo(psicologo=self.psicologo, precio_sesion=Decimal("50000")), [self.paciente, self.otro_paciente])
        self.turno.delete()
        turno = services.reservar_turno(
            psicologo=self.psicologo, grupo=grupo, inicio=self.inicio, reservado_por=Turno.POR_PSICOLOGO
        )
        self.assertEqual(whatsapp.enviar_recordatorios(self.ahora), 1)
        self.assertEqual(whatsapp.enviar_recordatorios(self.ahora + timedelta(minutes=10)), 0)
        MensajeWhatsApp.objects.all().delete()
        turno.participantes.update(aviso_no_va_en=self.ahora)
        self.assertEqual(whatsapp.enviar_recordatorios(self.ahora), 0)

    def test_cuando_no_se_manda(self):
        casos = {
            "falta mucho": self.inicio - timedelta(hours=30),
            "de noche": self.inicio - timedelta(hours=10),
            "ya empieza": self.inicio - timedelta(minutes=30),
        }
        for nombre, ahora in casos.items():
            self.assertEqual(whatsapp.enviar_recordatorios(ahora), 0, nombre)
        with override_settings(WHATSAPP_TOKEN=""):
            self.assertEqual(whatsapp.enviar_recordatorios(self.ahora), 0)
        ConfiguracionAgenda.objects.update(whatsapp_automatico=False)
        self.assertEqual(whatsapp.enviar_recordatorios(self.ahora), 0)
        self.api.assert_not_called()

    def test_con_notificaciones_no_hace_falta(self):
        Suscripcion.objects.create(usuario=self.user_paciente, endpoint="https://push.example/1", p256dh="x", auth="y")
        self.assertEqual(whatsapp.enviar_recordatorios(self.ahora), 0)

    @override_settings(WHATSAPP_CUPO_MENSUAL=1)
    def test_cupo(self):
        self.crear(self.inicio + timedelta(hours=1))
        with patch("django.utils.timezone.now", return_value=self.ahora):
            self.assertEqual(whatsapp.enviar_recordatorios(), 1)
            self.assertEqual(whatsapp.usados_este_mes(self.psicologo, self.ahora), 1)
            MensajeWhatsApp.objects.update(estado="FALLO", intentos=3)  # los que no llegan no gastan cupo
            self.assertEqual(whatsapp.enviar_recordatorios(), 1)

    def test_rechazo_reintenta_hasta_tres_y_la_duda_no(self):
        self.api.side_effect = whatsapp.WhatsAppError("no", rechazado=True)
        for _ in range(5):
            self.assertEqual(whatsapp.enviar_recordatorios(self.ahora), 0)
        self.assertEqual(self.api.call_count, 3)
        MensajeWhatsApp.objects.all().delete()
        self.api.reset_mock()
        self.api.side_effect = whatsapp.WhatsAppError("sin respuesta")
        for _ in range(3):
            whatsapp.enviar_recordatorios(self.ahora)
        self.assertEqual(self.api.call_count, 1)

    def test_si_cambia_el_dia_se_recuerda_de_nuevo(self):
        whatsapp.enviar_recordatorios(self.ahora)
        Turno.objects.update(inicio=self.inicio + timedelta(days=1), fin=self.inicio + timedelta(days=1, minutes=50))
        self.assertEqual(whatsapp.enviar_recordatorios(self.ahora + timedelta(days=1)), 1)

    def avisar(self, valor, firma=None):
        cuerpo = json.dumps({"entry": [{"changes": [{"value": valor}]}]}).encode()
        firma = firma or "sha256=" + hmac.new(b"secreto", cuerpo, hashlib.sha256).hexdigest()
        return self.client.post(
            reverse("agenda:whatsapp_webhook"), cuerpo, content_type="application/json", headers={"X-Hub-Signature-256": firma}
        )

    def test_avisos_de_meta(self):
        whatsapp.enviar_recordatorios(self.ahora)
        leido = {"statuses": [{"id": "wamid.1", "status": "read"}]}
        self.assertEqual(self.avisar(leido, firma="sha256=mal").status_code, 401)
        self.assertEqual(self.avisar(leido).status_code, 200)
        self.avisar({"statuses": [{"id": "wamid.1", "status": "delivered"}]})
        self.assertEqual(MensajeWhatsApp.objects.get().estado, "LEIDO")
        with override_settings(WHATSAPP_APP_SECRET=""):
            self.assertEqual(self.avisar(leido).status_code, 401)

    def test_baja(self):
        self.avisar({"messages": [{"from": "5493515551234", "text": {"body": "no puedo ir, me doy de baja"}}]})
        self.assertFalse(BajaWhatsApp.objects.exists())
        self.avisar({"messages": [{"from": "5493515551234", "text": {"body": " Baja. "}}]})
        self.assertEqual(whatsapp.enviar_recordatorios(self.ahora), 0)

    def test_verificacion_del_webhook(self):
        url = reverse("agenda:whatsapp_webhook")
        datos = {"hub.mode": "subscribe", "hub.verify_token": "palabra", "hub.challenge": "123"}
        self.assertEqual(self.client.get(url, datos).content, b"123")
        self.assertEqual(self.client.get(url, {**datos, "hub.verify_token": "x"}).status_code, 403)

    def test_pantallas_y_comando(self):
        self.client.force_login(self.user_psicologo)
        url = reverse("agenda:reglas")
        self.assertContains(self.client.get(url), "0 de 100")
        self.client.post(url, {"accion": "whatsapp"})
        self.assertFalse(ConfiguracionAgenda.para(self.psicologo).whatsapp_automatico)
        self.client.post(url, {"accion": "whatsapp", "whatsapp_automatico": "on"})
        self.assertTrue(ConfiguracionAgenda.para(self.psicologo).whatsapp_automatico)
        whatsapp.enviar_recordatorios(self.ahora)
        self.assertContains(self.client.get(reverse("agenda:agenda")), "WhatsApp: enviado")
        with override_settings(WHATSAPP_TOKEN=""):
            self.assertContains(self.client.get(url), "todavía no está habilitado")
            call_command("procesar_agenda", stdout=StringIO())
