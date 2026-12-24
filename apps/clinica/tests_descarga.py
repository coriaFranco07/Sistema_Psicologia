"""Descarga de todos los datos del psicologo."""

import io
import shutil
import tempfile
import zipfile
from datetime import timedelta
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.agenda import services as agenda
from apps.agenda.tests import PASSWORD, AgendaBaseTestCase
from apps.chat.models import ChatConversation, ChatMessage
from apps.core.planillas import _leer_xlsx

from . import services
from .models import AccesoHistoria

SECRETO = "Contó un sueño recurrente"
AJENO = "Nota de otro profesional"


class DescargarTodoTests(AgendaBaseTestCase):
    url = property(lambda self: reverse("clinica:descargar_todo"))

    def setUp(self):
        super().setUp()
        carpeta = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, carpeta, ignore_errors=True)
        ajustes = override_settings(MEDIA_ROOT=carpeta)
        ajustes.enable()
        self.addCleanup(ajustes.disable)

        self.historia = services.historia_para(self.psicologo, self.paciente)
        services.crear_nota(
            self.historia, fecha=timezone.now(), modalidad="VIRTUAL", texto=SECRETO, usuario=self.user_psicologo
        )
        agenda.registrar_sesiones_pasadas(
            psicologo=self.psicologo, paciente=self.paciente, inicio=timezone.now() - timedelta(days=3),
            estado="REALIZADO", modalidad="VIRTUAL", medio="EFECTIVO",
        )
        services.aceptar_consentimiento(self.psicologo, self.paciente, nombre="Paciente Uno", dni=self.paciente.dni)
        self.conversacion = ChatConversation.ensure_for_pair(psicologo=self.psicologo, paciente=self.paciente)
        if isinstance(self.conversacion, tuple):
            self.conversacion = self.conversacion[0]
        self.mensaje = ChatMessage(id_conversation=self.conversacion, sender_user=self.user_paciente, contenido="Hola, mando el estudio")
        self.mensaje.adjunto.save("estudio.pdf", ContentFile(b"%PDF-estudio"), save=False)
        self.mensaje.save()
        self.client.force_login(self.user_psicologo)

    def bajar(self):
        response = self.client.post(self.url, {"clave": PASSWORD})
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertIn("no-store", response["Cache-Control"])
        return zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content)))

    def test_trae_todo(self):
        z = self.bajar()
        nombres = z.namelist()
        self.assertIsNone(z.testzip())
        for carpeta in ("historias/", "consentimientos/"):
            pdf = next(n for n in nombres if n.startswith(carpeta))
            self.assertTrue(z.read(pdf).startswith(b"%PDF-"))
        adjunto = next(n for n in nombres if n.startswith("chats/") and not n.endswith(".txt"))
        self.assertEqual(z.read(adjunto), b"%PDF-estudio")
        chat = z.read(next(n for n in nombres if n.endswith(".txt") and n.startswith("chats/"))).decode("utf-8-sig")
        self.assertIn("mando el estudio", chat)
        hojas = zipfile.ZipFile(io.BytesIO(z.read("datos.xlsx")))
        self.assertIn(SECRETO, hojas.read("xl/worksheets/sheet4.xml").decode())
        self.assertIn("Efectivo", hojas.read("xl/worksheets/sheet3.xml").decode())
        self.assertIn("Realizado", hojas.read("xl/worksheets/sheet2.xml").decode())
        self.assertEqual([f[0] for f in _leer_xlsx(z.read("datos.xlsx"))], ["Paciente", self.paciente.nombres])
        self.assertTrue(AccesoHistoria.objects.filter(historia=self.historia, accion=AccesoHistoria.DESCARGAR).exists())

    def test_nada_de_otro_psicologo(self):
        self.client.force_login(self.user_otro_psicologo)
        z = self.bajar()
        self.assertEqual(sorted(z.namelist()), ["LEEME.txt", "datos.xlsx"])
        self.assertNotIn(self.paciente.nombres.encode(), z.read("datos.xlsx"))
        self.assertEqual(len(_leer_xlsx(z.read("datos.xlsx"))), 1)

    def test_pide_la_clave_y_solo_entra_el_psicologo(self):
        response = self.client.post(self.url, {"clave": "otra"})
        self.assertContains(response, "Esa no es tu contraseña")
        self.assertFalse(AccesoHistoria.objects.filter(accion=AccesoHistoria.DESCARGAR).exists())
        self.client.force_login(self.user_paciente)
        self.assertEqual(self.client.post(self.url, {"clave": PASSWORD}).status_code, 403)

    def test_un_archivo_perdido_no_corta_la_descarga(self):
        self.mensaje.adjunto.storage.delete(self.mensaje.adjunto.name)
        z = self.bajar()
        chat = next(n for n in z.namelist() if n.startswith("chats/"))
        self.assertIn("ya no está", z.read(chat).decode("utf-8-sig"))

    def test_si_no_se_puede_descifrar_avisa(self):
        from .crypto import TextoIlegible

        with patch("apps.clinica.descarga.pdfs.historia_pdf", side_effect=TextoIlegible):
            self.assertEqual(self.client.post(self.url, {"clave": PASSWORD}).status_code, 500)
