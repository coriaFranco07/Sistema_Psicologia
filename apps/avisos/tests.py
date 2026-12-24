import json
from unittest import mock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.core.notifications import send_branded_email, send_unread_message_email

from . import services, webpush
from .models import Suscripcion

ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc"


def navegador():
    privada = ec.generate_private_key(ec.SECP256R1())
    publica = privada.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return privada, webpush.b64(publica), webpush.b64(b"0123456789abcdef")


class SuscripcionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("30111222", password="x")
        _, self.p256dh, self.auth = navegador()

    def suscribir(self, endpoint=ENDPOINT):
        return self.client.post(
            reverse("avisos:suscribir"),
            json.dumps({"endpoint": endpoint, "keys": {"p256dh": self.p256dh, "auth": self.auth}}),
            content_type="application/json",
        )

    def test_pide_sesion(self):
        self.assertEqual(self.suscribir().status_code, 302)
        self.assertFalse(Suscripcion.objects.exists())

    def test_guarda_y_al_cerrar_sesion_se_borra(self):
        self.client.force_login(self.user)
        self.assertEqual(self.suscribir().status_code, 204)
        self.assertEqual(Suscripcion.objects.get().usuario, self.user)
        self.client.post(reverse("logout"))
        self.assertFalse(Suscripcion.objects.exists())

    def test_el_navegador_pasa_a_quien_entro_ultimo(self):
        self.client.force_login(self.user)
        self.suscribir()
        otro = get_user_model().objects.create_user("30999888", password="x")
        self.client.force_login(otro)
        self.suscribir()
        self.assertEqual(Suscripcion.objects.get().usuario, otro)

    def test_solo_servicios_de_push_conocidos(self):
        self.client.force_login(self.user)
        for malo in ("http://fcm.googleapis.com/x", "https://127.0.0.1/x", "https://fcm.googleapis.com.evil.com/x"):
            self.assertEqual(self.suscribir(malo).status_code, 400, malo)
        self.assertFalse(Suscripcion.objects.exists())


class CifradoTests(TestCase):
    def test_solo_el_navegador_puede_leer_el_aviso(self):
        privada, p256dh, auth = navegador()
        cuerpo = webpush.cifrar(b"hola", p256dh, auth)
        sal, largo, servidor = cuerpo[:16], cuerpo[20], cuerpo[21:86]
        self.assertEqual(largo, 65)
        compartido = privada.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), servidor))

        def derivar(n, s, info, material):
            return HKDF(algorithm=hashes.SHA256(), length=n, salt=s, info=info).derive(material)

        ikm = derivar(32, webpush.desde_b64(auth), b"WebPush: info\x00" + webpush.desde_b64(p256dh) + servidor, compartido)
        clave = derivar(16, sal, b"Content-Encoding: aes128gcm\x00", ikm)
        nonce = derivar(12, sal, b"Content-Encoding: nonce\x00", ikm)
        self.assertEqual(AESGCM(clave).decrypt(nonce, cuerpo[86:], None), b"hola\x02")


class AvisosTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("30111222", password="x", is_staff=True)
        _, p256dh, auth = navegador()
        Suscripcion.objects.create(usuario=self.user, endpoint=ENDPOINT, p256dh=p256dh, auth=auth)

    def test_manda_y_borra_las_vencidas(self):
        with mock.patch.object(services, "_en_segundo_plano", lambda f, *a: f(*a)), \
             mock.patch.object(webpush, "enviar", return_value=False) as enviar, \
             mock.patch.object(services, "connection"):
            services.avisar_admins("Hola", "https://sitio.com/agenda/?a=1")
        self.assertEqual(enviar.call_args.args[3]["url"], "/agenda/?a=1")
        self.assertFalse(Suscripcion.objects.exists())

    def test_cada_mail_tambien_notifica_menos_el_del_chat(self):
        datos = dict(subject="Turno cancelado", heading="h", intro="i", body_lines=[], footer_note="f")
        with mock.patch("apps.core.notifications.avisar_email") as aviso:
            send_branded_email(to_email="a@b.com", **datos)
            send_unread_message_email(to_email="a@b.com", recipient_name="Ana", sender_name="Leo")
        aviso.assert_called_once_with("a@b.com", "Turno cancelado", None)

    def test_un_error_no_frena_la_accion(self):
        with mock.patch.object(services, "_en_segundo_plano", side_effect=RuntimeError), self.assertLogs("apps.avisos.services", "ERROR"):
            services.avisar_admins("Hola")
