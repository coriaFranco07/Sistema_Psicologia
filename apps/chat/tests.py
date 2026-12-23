import json
import shutil
import tempfile
from datetime import date
from importlib import import_module
from unittest.mock import patch

from asgiref.sync import async_to_sync
from asgiref.testing import ApplicationCommunicator
from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.parametro.models import CicloVida, Estado, GradoEstudio, Ocupacion, Rama
from apps.usuario.models import Paciente, Psicologo, PsicologoPaciente
from principal.asgi import application

from .models import ChatConversation, ChatMessage
from .websocket import get_own_attachment_payload


SessionStore = import_module(settings.SESSION_ENGINE).SessionStore


class ChatBaseMixin:
    def setUp(self):
        super().setUp()
        self.estado_activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        self.ocupacion = Ocupacion.objects.create(
            dsc_ocupacion="ESTUDIANTE",
            flg_activo=True,
        )
        self.grado_estudio = GradoEstudio.objects.create(
            dsc_grado_estudio="SECUNDARIO",
            flg_activo=True,
        )
        self.ciclo_vida = CicloVida.objects.create(
            dsc_ciclo_vida="ADULTEZ INICIAL",
            flg_activo=True,
        )
        self.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)

        self.psicologo = Psicologo.objects.create(
            nombres="Laura Chat",
            email="laura.chat@example.com",
            dni=35111222,
            cuil=20351112229,
            fch_nacimiento=date(1988, 6, 10),
            id_estado=self.estado_activo,
            id_rama=self.rama,
            titulo="psicologos/titulos/test.pdf",
        )
        self.paciente = Paciente.objects.create(
            nombres="Paula Paciente",
            email="paula.chat@example.com",
            dni=33111222,
            cuil=20331112220,
            fch_nacimiento=date(1998, 4, 20),
            id_estado=self.estado_activo,
            id_ocupacion=self.ocupacion,
            id_ciclo_vida=self.ciclo_vida,
            id_grado_estudio=self.grado_estudio,
        )

        self.usuario_psicologo = get_user_model().objects.create_user(
            username=str(self.psicologo.dni),
            email=self.psicologo.email,
            password="ClaveSegura123",
        )
        self.usuario_paciente = get_user_model().objects.create_user(
            username=str(self.paciente.dni),
            email=self.paciente.email,
            password="ClaveSegura123",
        )

        self.relacion_activa = PsicologoPaciente.objects.create(
            id_psicologo=self.psicologo,
            id_paciente=self.paciente,
            fecha_inicio=timezone.now(),
            id_estado=self.estado_activo,
        )

    def create_chat_conversation(self):
        return ChatConversation.ensure_for_pair(
            psicologo=self.psicologo,
            paciente=self.paciente,
        )


class ChatWorkspaceViewTests(ChatBaseMixin, TestCase):
    def test_psicologo_sees_whatsapp_style_workspace_with_his_patient(self):
        self.client.force_login(self.usuario_psicologo)

        response = self.client.get(reverse("chat:conversation_list"))

        conversation = ChatConversation.objects.get(
            id_psicologo=self.psicologo,
            id_paciente=self.paciente,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "chat/chat_workspace.html")
        self.assertContains(response, "Conversaciones en tiempo real")
        self.assertContains(response, "Chat profesional")
        self.assertContains(response, "Mis chats")
        self.assertContains(response, "Paula Paciente")
        self.assertContains(response, reverse("chat:conversation_detail", args=[conversation.pk]))
        self.assertContains(response, "Paciente vinculado contigo")

    def test_paciente_sees_whatsapp_style_workspace_with_his_psicologo(self):
        self.client.force_login(self.usuario_paciente)

        response = self.client.get(reverse("chat:conversation_list"))

        conversation = ChatConversation.objects.get(
            id_psicologo=self.psicologo,
            id_paciente=self.paciente,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Chat con psicologos")
        self.assertContains(response, "Laura Chat")
        self.assertContains(response, reverse("chat:conversation_detail", args=[conversation.pk]))
        self.assertContains(response, "Psicologo vinculado contigo")

    def test_opening_chat_marks_messages_as_read_for_the_current_user(self):
        conversation = self.create_chat_conversation()
        ChatMessage.objects.create(
            id_conversation=conversation,
            sender_user=self.usuario_psicologo,
            contenido="Hola Paula",
        )
        self.client.force_login(self.usuario_paciente)

        response = self.client.get(reverse("chat:conversation_detail", args=[conversation.pk]))

        self.assertEqual(response.status_code, 200)
        mensaje = ChatMessage.objects.get(id_conversation=conversation)
        self.assertTrue(mensaje.leido_por_paciente)
        self.assertContains(response, "Hola Paula")

    def test_user_cannot_open_a_conversation_that_is_not_his(self):
        otro_psicologo = Psicologo.objects.create(
            nombres="Martin Otro",
            email="martin.otro@example.com",
            dni=36111222,
            cuil=20361112228,
            fch_nacimiento=date(1987, 3, 15),
            id_estado=self.estado_activo,
            id_rama=self.rama,
            titulo="psicologos/titulos/test.pdf",
        )
        otra_paciente = Paciente.objects.create(
            nombres="Maria Otra",
            email="maria.otra@example.com",
            dni=34111222,
            cuil=20341112227,
            fch_nacimiento=date(1997, 8, 11),
            id_estado=self.estado_activo,
            id_ocupacion=self.ocupacion,
            id_ciclo_vida=self.ciclo_vida,
            id_grado_estudio=self.grado_estudio,
        )
        PsicologoPaciente.objects.create(
            id_psicologo=otro_psicologo,
            id_paciente=otra_paciente,
            fecha_inicio=timezone.now(),
            id_estado=self.estado_activo,
        )
        conversation = ChatConversation.ensure_for_pair(
            psicologo=otro_psicologo,
            paciente=otra_paciente,
        )

        self.client.force_login(self.usuario_paciente)
        response = self.client.get(reverse("chat:conversation_detail", args=[conversation.pk]))

        self.assertEqual(response.status_code, 404)

    def test_mark_read_endpoint_returns_updated_unread_count(self):
        conversation = self.create_chat_conversation()
        ChatMessage.objects.create(
            id_conversation=conversation,
            sender_user=self.usuario_psicologo,
            contenido="Necesito confirmar el horario",
        )
        self.client.force_login(self.usuario_paciente)

        response = self.client.post(
            reverse("chat:conversation_mark_read", args=[conversation.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(response.content, {"ok": True, "unread_count": 0})
        mensaje = ChatMessage.objects.get(id_conversation=conversation)
        self.assertTrue(mensaje.leido_por_paciente)


class ChatAdjuntosTests(ChatBaseMixin, TestCase):
    def setUp(self):
        super().setUp()
        carpeta = tempfile.mkdtemp(prefix="chat-test-")
        self.addCleanup(shutil.rmtree, carpeta, ignore_errors=True)
        ajuste = override_settings(MEDIA_ROOT=carpeta, MEDIA_X_ACCEL_PREFIX="")
        ajuste.enable()
        self.addCleanup(ajuste.disable)
        self.conversation = self.create_chat_conversation()
        self.url = reverse("chat:conversation_adjunto", args=[self.conversation.pk])

    def enviar(self, nombre="Informe médico.pdf", contenido=b"%PDF-1.4 informe", usuario=None):
        self.client.force_login(usuario or self.usuario_paciente)
        return self.client.post(self.url, {"archivo": SimpleUploadedFile(nombre, contenido)})

    def test_se_guarda_con_nombre_al_azar_y_lo_abren_solo_los_dos(self):
        response = self.enviar()
        self.assertEqual(response.status_code, 201)
        mensaje = ChatMessage.objects.get()
        self.assertEqual(mensaje.contenido, "Informe médico.pdf")
        self.assertNotIn("Informe", mensaje.adjunto.name)
        url = response.json()["message"]["adjunto_url"]
        for usuario in (self.usuario_psicologo, self.usuario_paciente):
            self.client.force_login(usuario)
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertContains(self.client.get(reverse("chat:conversation_detail", args=[self.conversation.pk])), url)
        ajeno = get_user_model().objects.create_user("99", password="x", is_staff=True, is_superuser=True)
        self.client.force_login(ajeno)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_rechaza_tipos_no_permitidos_y_archivos_disfrazados(self):
        for nombre, contenido in (("virus.exe", b"MZ"), ("pagina.html", b"<script>"), ("falso.pdf", b"<html>"), ("a.png", b"")):
            self.assertEqual(self.enviar(nombre, contenido).status_code, 400, nombre)
        self.assertFalse(ChatMessage.objects.exists())

    def test_rechaza_archivos_grandes(self):
        with patch("apps.chat.services.ADJUNTO_MAX_MB", 0):
            self.assertEqual(self.enviar().status_code, 400)

    def test_otro_usuario_no_puede_mandar_a_esta_conversacion(self):
        ajeno = get_user_model().objects.create_user("30999999", password="x")
        self.assertIn(self.enviar(usuario=ajeno).status_code, (403, 404))

    def test_por_socket_solo_se_reenvia_un_archivo_propio(self):
        self.enviar()
        mensaje = ChatMessage.objects.get()
        pedir = async_to_sync(get_own_attachment_payload)
        self.assertEqual(pedir(self.conversation.pk, self.usuario_paciente.pk, mensaje.pk)["id"], mensaje.pk)
        self.assertIsNone(pedir(self.conversation.pk, self.usuario_psicologo.pk, mensaje.pk))
        self.assertIsNone(pedir(self.conversation.pk + 1, self.usuario_paciente.pk, mensaje.pk))


class ChatWebSocketTests(ChatBaseMixin, TransactionTestCase):
    def build_cookie_header(self, user):
        session = SessionStore()
        session[SESSION_KEY] = str(user.pk)
        session.save()
        return f"{settings.SESSION_COOKIE_NAME}={session.session_key}".encode("utf-8")

    async def connect_socket(self, conversation_id, cookie_header):
        communicator = ApplicationCommunicator(
            application,
            {
                "type": "websocket",
                "path": f"/ws/chat/conversations/{conversation_id}/",
                "headers": [(b"cookie", cookie_header), (b"origin", b"http://testserver")],
            },
        )
        await communicator.send_input({"type": "websocket.connect"})

        accepted = await communicator.receive_output(timeout=1)
        self.assertEqual(accepted["type"], "websocket.accept")

        ready_event = await communicator.receive_output(timeout=1)
        self.assertEqual(ready_event["type"], "websocket.send")
        ready_payload = json.loads(ready_event["text"])
        self.assertEqual(ready_payload["type"], "chat.ready")
        self.assertEqual(ready_payload["conversation_id"], conversation_id)

        return communicator

    async def disconnect_socket(self, communicator):
        await communicator.send_input({"type": "websocket.disconnect"})
        await communicator.wait()

    def test_websocket_broadcasts_messages_and_persists_them(self):
        conversation = self.create_chat_conversation()
        psicologo_cookie = self.build_cookie_header(self.usuario_psicologo)
        paciente_cookie = self.build_cookie_header(self.usuario_paciente)

        async def scenario():
            psicologo_socket = await self.connect_socket(
                conversation.pk,
                psicologo_cookie,
            )
            paciente_socket = await self.connect_socket(
                conversation.pk,
                paciente_cookie,
            )

            try:
                await psicologo_socket.send_input(
                    {
                        "type": "websocket.receive",
                        "text": json.dumps({"message": "Hola Paula, bienvenida."}),
                    }
                )

                own_message_event = await psicologo_socket.receive_output(timeout=1)
                mirrored_message_event = await paciente_socket.receive_output(timeout=1)

                own_payload = json.loads(own_message_event["text"])
                mirrored_payload = json.loads(mirrored_message_event["text"])

                self.assertEqual(own_payload["type"], "chat.message")
                self.assertEqual(mirrored_payload["type"], "chat.message")
                self.assertEqual(
                    own_payload["message"]["content"],
                    "Hola Paula, bienvenida.",
                )
                self.assertTrue(own_payload["message"]["is_current_user"])
                self.assertFalse(mirrored_payload["message"]["is_current_user"])

                await paciente_socket.send_input(
                    {
                        "type": "websocket.receive",
                        "text": json.dumps({"message": "Gracias, doctora."}),
                    }
                )

                patient_own_event = await paciente_socket.receive_output(timeout=1)
                psicologo_mirror_event = await psicologo_socket.receive_output(timeout=1)

                patient_payload = json.loads(patient_own_event["text"])
                psicologo_payload = json.loads(psicologo_mirror_event["text"])

                self.assertEqual(
                    patient_payload["message"]["content"],
                    "Gracias, doctora.",
                )
                self.assertTrue(patient_payload["message"]["is_current_user"])
                self.assertFalse(psicologo_payload["message"]["is_current_user"])
            finally:
                await self.disconnect_socket(psicologo_socket)
                await self.disconnect_socket(paciente_socket)

        async_to_sync(scenario)()

        mensajes = list(
            ChatMessage.objects.filter(id_conversation=conversation).order_by("id_chat_message")
        )
        self.assertEqual(len(mensajes), 2)
        self.assertEqual(mensajes[0].contenido, "Hola Paula, bienvenida.")
        self.assertEqual(mensajes[1].contenido, "Gracias, doctora.")

    def test_mensaje_a_destinatario_desconectado_envia_un_aviso_sin_contenido(self):
        from django.core import mail

        conversation = self.create_chat_conversation()
        psicologo_cookie = self.build_cookie_header(self.usuario_psicologo)

        async def scenario():
            socket = await self.connect_socket(conversation.pk, psicologo_cookie)
            try:
                for texto in ("Primer mensaje secreto", "Segundo mensaje secreto"):
                    await socket.send_input(
                        {"type": "websocket.receive", "text": json.dumps({"message": texto})}
                    )
                    await socket.receive_output(timeout=1)
            finally:
                await self.disconnect_socket(socket)

        async_to_sync(scenario)()

        # Dos mensajes seguidos: un solo email (limite de 30 min) y nunca con el contenido.
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.paciente.email])
        self.assertNotIn("secreto", mail.outbox[0].body)
        self.assertIn("Laura Chat", mail.outbox[0].subject)

    def test_no_se_envia_aviso_si_el_destinatario_esta_conectado(self):
        from django.core import mail

        conversation = self.create_chat_conversation()
        psicologo_cookie = self.build_cookie_header(self.usuario_psicologo)
        paciente_cookie = self.build_cookie_header(self.usuario_paciente)

        async def scenario():
            psicologo_socket = await self.connect_socket(conversation.pk, psicologo_cookie)
            paciente_socket = await self.connect_socket(conversation.pk, paciente_cookie)
            try:
                await psicologo_socket.send_input(
                    {"type": "websocket.receive", "text": json.dumps({"message": "Hola"})}
                )
                await psicologo_socket.receive_output(timeout=1)
                await paciente_socket.receive_output(timeout=1)
            finally:
                await self.disconnect_socket(psicologo_socket)
                await self.disconnect_socket(paciente_socket)

        async_to_sync(scenario)()
        self.assertEqual(len(mail.outbox), 0)

    def test_websocket_rejects_missing_or_foreign_origin(self):
        conversation = self.create_chat_conversation()
        cookie = self.build_cookie_header(self.usuario_psicologo)

        async def scenario(extra_headers):
            communicator = ApplicationCommunicator(
                application,
                {
                    "type": "websocket",
                    "path": f"/ws/chat/conversations/{conversation.pk}/",
                    "headers": [(b"cookie", cookie), *extra_headers],
                },
            )
            await communicator.send_input({"type": "websocket.connect"})
            close_event = await communicator.receive_output(timeout=1)
            self.assertEqual(close_event["type"], "websocket.close")
            self.assertEqual(close_event["code"], 4403)
            await communicator.wait()

        # Sin Origin (no es un navegador) y con Origin de otro sitio (CSWSH).
        async_to_sync(scenario)([])
        async_to_sync(scenario)([(b"origin", b"https://sitio-malicioso.example")])

    def test_websocket_rejects_user_outside_the_conversation(self):
        conversation = self.create_chat_conversation()
        paciente_externo = Paciente.objects.create(
            nombres="Sofia Externa",
            email="sofia.externa@example.com",
            dni=37111222,
            cuil=20371112226,
            fch_nacimiento=date(1999, 5, 18),
            id_estado=self.estado_activo,
            id_ocupacion=self.ocupacion,
            id_ciclo_vida=self.ciclo_vida,
            id_grado_estudio=self.grado_estudio,
        )
        usuario_externo = get_user_model().objects.create_user(
            username=str(paciente_externo.dni),
            email=paciente_externo.email,
            password="ClaveSegura123",
        )
        externo_cookie = self.build_cookie_header(usuario_externo)

        async def scenario():
            communicator = ApplicationCommunicator(
                application,
                {
                    "type": "websocket",
                    "path": f"/ws/chat/conversations/{conversation.pk}/",
                    "headers": [(b"cookie", externo_cookie), (b"origin", b"http://testserver")],
                },
            )
            await communicator.send_input({"type": "websocket.connect"})

            close_event = await communicator.receive_output(timeout=1)
            self.assertEqual(close_event["type"], "websocket.close")
            self.assertEqual(close_event["code"], 4403)

            await communicator.wait()

        async_to_sync(scenario)()


class ChatAvisosTests(ChatBaseMixin, TestCase):
    def test_servicio_respeta_la_ventana_de_30_minutos(self):
        from datetime import timedelta

        from django.core import mail

        from .services import notify_recipient_of_new_message

        conversation = self.create_chat_conversation()
        self.assertTrue(notify_recipient_of_new_message(conversation.pk, self.usuario_psicologo.pk))
        self.assertFalse(notify_recipient_of_new_message(conversation.pk, self.usuario_psicologo.pk))
        self.assertEqual(len(mail.outbox), 1)

        # Cada destinatario tiene su propia ventana.
        self.assertTrue(notify_recipient_of_new_message(conversation.pk, self.usuario_paciente.pk))
        self.assertEqual(mail.outbox[1].to, [self.psicologo.email])

        ChatConversation.objects.filter(pk=conversation.pk).update(
            ultimo_aviso_paciente=timezone.now() - timedelta(minutes=31)
        )
        self.assertTrue(notify_recipient_of_new_message(conversation.pk, self.usuario_psicologo.pk))
        self.assertEqual(len(mail.outbox), 3)

    def test_chat_muestra_aviso_de_emergencias_y_horario_de_respuesta(self):
        Psicologo.objects.filter(pk=self.psicologo.pk).update(
            horario_respuesta="Lunes a viernes de 9 a 18 h"
        )
        self.client.force_login(self.usuario_paciente)
        response = self.client.get(reverse("chat:conversation_list"))
        self.assertContains(response, "no es un canal de emergencias")
        self.assertContains(response, "0800-999-0091")
        self.assertContains(response, "Lunes a viernes de 9 a 18 h")
