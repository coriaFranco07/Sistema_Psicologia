import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import cobranza, transferencias
from .models import AvisoTransferencia, Cobro, ConfiguracionAgenda, Turno
from .tests import PASSWORD, AgendaBaseTestCase

CBU = "2850590940090418135201"


class DestinoTests(SimpleTestCase):
    def test_alias_y_cbu(self):
        self.assertEqual(transferencias.limpiar_destino(" laura.psico.mp "), "laura.psico.mp")
        self.assertEqual(transferencias.limpiar_destino("28505909 40090418135201"), CBU)
        self.assertEqual(transferencias.limpiar_destino(""), "")
        for malo in ("abc", "2850590940090418135202", "2850590840090418135201", "123456", "con_guion_bajo", "a" * 21, "<script>"):
            with self.assertRaises(ValidationError, msg=malo):
                transferencias.limpiar_destino(malo)


class TransferenciasTests(AgendaBaseTestCase):
    def setUp(self):
        super().setUp()
        carpeta = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, carpeta, ignore_errors=True)
        ajuste = override_settings(MEDIA_ROOT=carpeta, MEDIA_X_ACCEL_PREFIX="")
        ajuste.enable()
        self.addCleanup(ajuste.disable)
        self.config = ConfiguracionAgenda.para(self.psicologo)
        self.config.transferencia_destino, self.config.transferencia_titular = "laura.psico.mp", "Laura Pérez"
        self.config.save()
        self.turno = self.crear_turno(-3, "REALIZADO")
        self.url = reverse("agenda:transferir", args=[self.psicologo.pk])
        self.client.force_login(self.user_paciente)

    def crear_turno(self, dias, estado="CONFIRMADO"):
        inicio = timezone.now() + timedelta(days=dias)
        return Turno.objects.create(
            psicologo=self.psicologo, paciente=self.paciente, inicio=inicio, fin=inicio + timedelta(minutes=50),
            estado=estado, monto_sesion=30000,
        )

    def avisar(self, monto=30000, **extra):
        return self.client.post(self.url, {"monto": monto, **extra}, follow=True)

    def deuda(self):
        return cobranza.deuda_de(self.psicologo, self.paciente)

    def test_de_punta_a_punta(self):
        self.assertContains(self.client.get(reverse("agenda:mis_turnos")), "Pagar por transferencia")
        pagina = self.client.get(self.url)
        self.assertContains(pagina, "laura.psico.mp")
        self.assertContains(pagina, "Laura Pérez")
        self.assertContains(self.avisar(), "Falta que tu psicólogo confirme")
        # El aviso solo no paga nada.
        self.assertEqual(self.deuda(), 30000)
        self.assertFalse(Cobro.objects.exists())
        self.assertEqual(mail.outbox[-1].to, [self.psicologo.email])
        aviso = AvisoTransferencia.objects.get()

        self.client.force_login(self.user_psicologo)
        self.assertContains(self.client.get(reverse("agenda:agenda")), "1 transferencia para confirmar")
        self.assertContains(self.client.get(reverse("agenda:cuentas")), "Avisó $30.000")
        confirmar = reverse("agenda:transferencia_confirmar", args=[aviso.pk])
        self.client.post(confirmar, {"monto": "30000"})
        self.assertEqual(self.deuda(), 0)
        cobro = Cobro.objects.get()
        self.assertEqual((cobro.medio, cobro.monto), ("TRANSFERENCIA", 30000))
        self.assertEqual(mail.outbox[-1].to, [self.paciente.email])
        self.client.post(confirmar, {"monto": "30000"})  # doble clic
        self.assertEqual(Cobro.objects.count(), 1)

    def test_llego_menos_de_lo_avisado(self):
        self.avisar()
        self.client.force_login(self.user_psicologo)
        self.client.post(reverse("agenda:transferencia_confirmar", args=[AvisoTransferencia.objects.get().pk]), {"monto": "20000"})
        self.assertEqual(self.deuda(), 10000)
        self.assertEqual(AvisoTransferencia.objects.get().monto, 20000)

    def test_no_llego(self):
        self.avisar()
        self.client.force_login(self.user_psicologo)
        self.client.post(reverse("agenda:transferencia_descartar", args=[AvisoTransferencia.objects.get().pk]))
        self.assertEqual(self.deuda(), 30000)
        self.assertIn("no fue confirmada", mail.outbox[-1].subject)
        self.client.force_login(self.user_paciente)
        self.avisar()  # puede avisar de nuevo
        self.assertEqual(AvisoTransferencia.objects.count(), 2)

    def test_si_ya_lo_habia_anotado_a_mano_no_se_suma_dos_veces(self):
        self.avisar()
        cobranza.registrar_pago_externo(self.turno, medio="TRANSFERENCIA")
        self.client.force_login(self.user_psicologo)
        self.client.post(reverse("agenda:transferencia_confirmar", args=[AvisoTransferencia.objects.get().pk]), {"monto": "30000"})
        self.assertEqual(Cobro.objects.count(), 1)
        self.assertEqual(AvisoTransferencia.objects.get().estado, "PENDIENTE")

    def test_un_aviso_por_vez_y_no_mas_de_lo_que_se_puede_pagar(self):
        self.assertContains(self.avisar(monto=30001), "no puede ser mayor")
        self.crear_turno(4)
        self.avisar(monto=60000)  # la que debe y la que viene
        self.assertContains(self.avisar(monto=100), "Transferencia avisada")
        self.assertEqual(AvisoTransferencia.objects.count(), 1)
        transferencias.confirmar(AvisoTransferencia.objects.get())
        self.assertEqual(cobranza.maximo_a_pagar(self.psicologo, self.paciente), 0)
        self.assertNotContains(self.client.get(reverse("agenda:mis_turnos")), "Pagar por transferencia")

    def test_comprobante_privado(self):
        self.assertContains(self.avisar(comprobante=SimpleUploadedFile("x.pdf", b"MZ no es pdf")), "dañado")
        self.assertFalse(AvisoTransferencia.objects.exists())
        self.avisar(comprobante=SimpleUploadedFile("Marina Gomez.pdf", b"%PDF-1.4 prueba"))
        aviso = AvisoTransferencia.objects.get()
        self.assertNotIn("Marina", aviso.comprobante.name)
        admin = get_user_model().objects.create_superuser("jefa", "jefa@example.com", PASSWORD)
        casos = ((self.user_paciente, 200), (self.user_psicologo, 200), (self.user_otro_paciente, 404), (self.user_otro_psicologo, 404), (admin, 404))
        for usuario, estado in casos:
            self.client.force_login(usuario)
            respuesta = self.client.get(aviso.comprobante.url)
            self.assertEqual(respuesta.status_code, estado, usuario)
            respuesta.close()

    def test_permisos(self):
        self.avisar()
        aviso = AvisoTransferencia.objects.get()
        self.client.force_login(self.user_otro_paciente)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.client.force_login(self.user_otro_psicologo)
        for nombre in ("confirmar", "descartar"):
            url = reverse(f"agenda:transferencia_{nombre}", args=[aviso.pk])
            self.assertEqual(self.client.post(url, {"monto": "1"}).status_code, 404)
        self.client.force_login(self.user_paciente)
        self.client.post(reverse("agenda:transferencia_confirmar", args=[aviso.pk]), {"monto": "30000"})
        self.assertEqual(self.deuda(), 30000)

    def test_cambiar_el_alias_pide_la_clave_y_avisa(self):
        self.client.force_login(self.user_psicologo)
        datos = {"accion": "transferencia", "transferencia_destino": CBU, "transferencia_titular": "Laura Pérez"}
        url = reverse("agenda:cobros")
        self.assertContains(self.client.post(url, {**datos, "clave": "otra"}), "Esa no es tu contraseña")
        self.config.refresh_from_db()
        self.assertEqual(self.config.transferencia_destino, "laura.psico.mp")
        self.assertEqual(mail.outbox, [])
        self.client.post(url, {**datos, "clave": PASSWORD})
        self.config.refresh_from_db()
        self.assertEqual(self.config.transferencia_destino, CBU)
        self.assertEqual(mail.outbox[-1].to, [self.psicologo.email])
        self.assertIn(CBU, mail.outbox[-1].body)
        self.client.post(url, {**datos, "clave": PASSWORD})  # sin cambios no avisa
        self.assertEqual(len(mail.outbox), 1)
        self.assertContains(self.client.post(url, {**datos, "transferencia_titular": "", "clave": PASSWORD}), "Escribí el nombre")

    def test_sin_alias_no_se_ofrece(self):
        ConfiguracionAgenda.objects.update(transferencia_destino="")
        self.assertNotContains(self.client.get(reverse("agenda:mis_turnos")), "Pagar por transferencia")
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_decimales(self):
        self.avisar(monto="1500.50")
        self.assertEqual(AvisoTransferencia.objects.get().monto, Decimal("1500.50"))
