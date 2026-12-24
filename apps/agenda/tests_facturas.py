"""Factura C de ARCA. Se simula el servicio a la altura del XML: nunca sale nada a ARCA."""

import base64
import json
import re
import shutil
import tempfile
from datetime import date, datetime, timedelta, timezone as tz
from decimal import Decimal
from html import escape
from pathlib import Path
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.usuario.models import Grupo, PsicologoPaciente

from . import arca, facturas, grupos, precios, services
from .models import DatosFacturacion, Factura, TicketArca, Turno
from .tests import AgendaBaseTestCase

CUIT = 20300000015


class ArcaFalsa:
    """Guarda los comprobantes que autoriza, como el servicio real."""

    def __init__(self):
        self.hechas, self.pedidos, self.tickets = {}, [], 0
        self.cortar = self.rechazar = self.sin_permiso = False

    def __call__(self, url, cuerpo, accion, timeout=30):
        if "LoginCms" in url:
            self.tickets += 1
            vence = (timezone.now() + timedelta(hours=12)).isoformat()
            ticket = (
                '<?xml version="1.0" encoding="UTF-8"?><loginTicketResponse><header>'
                f"<expirationTime>{vence}</expirationTime></header><credentials><token>TK</token><sign>SG</sign>"
                "</credentials></loginTicketResponse>"
            )
            return f"<e><loginCmsReturn>{escape(ticket)}</loginCmsReturn></e>".encode()
        metodo = accion.rsplit("/", 1)[1]
        self.pedidos.append((metodo, cuerpo))

        def dato(campo):
            encontrado = re.search(f"<{campo}>(.*?)</{campo}>", cuerpo)
            return encontrado.group(1) if encontrado else ""

        clave = (dato("Cuit"), dato("PtoVta"), dato("CbteTipo"))
        if self.sin_permiso:
            adentro = "<Errors><Err><Code>600</Code><Msg>No aparecio CUIT en lista de relaciones</Msg></Err></Errors>"
        elif metodo == "FECompUltimoAutorizado":
            adentro = f"<CbteNro>{max([n for (*c, n) in self.hechas if tuple(c) == clave], default=0)}</CbteNro>"
        elif metodo == "FECompConsultar":
            hecha = self.hechas.get((*clave, int(dato("CbteNro"))))
            adentro = f"<ResultGet>{hecha}</ResultGet>" if hecha else "<Errors><Err><Code>602</Code><Msg>No existen datos</Msg></Err></Errors>"
        elif self.rechazar:
            adentro = (
                "<FeDetResp><FECAEDetResponse><Resultado>R</Resultado><Observaciones><Obs><Code>10016</Code>"
                "<Msg>Fecha invalida</Msg></Obs></Observaciones></FECAEDetResponse></FeDetResp>"
            )
        else:
            numero = int(dato("CbteDesde"))
            cae = f"7{numero:013d}"
            self.hechas[(*clave, numero)] = (
                f"<DocNro>{dato('DocNro')}</DocNro><CbteFch>{dato('CbteFch')}</CbteFch><ImpTotal>{dato('ImpTotal')}</ImpTotal>"
                f"<CodAutorizacion>{cae}</CodAutorizacion><FchVto>20270110</FchVto>"
            )
            if self.cortar:
                raise arca.ArcaSinRespuesta("ARCA no responde.")
            adentro = (
                f"<FeDetResp><FECAEDetResponse><Resultado>A</Resultado><CAE>{cae}</CAE><CAEFchVto>20270110</CAEFchVto>"
                "</FECAEDetResponse></FeDetResp>"
            )
        return f'<r><{metodo}Result xmlns="{arca.NS}">{adentro}</{metodo}Result></r>'.encode()


class CuitTests(SimpleTestCase):
    def test_digito_verificador(self):
        self.assertTrue(facturas.cuit_valido("30500010912"))
        for malo in ("30500010913", "123", "", None, "3050001091a"):
            self.assertFalse(facturas.cuit_valido(malo), malo)


class FacturasTests(AgendaBaseTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.carpeta = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.carpeta, ignore_errors=True)
        clave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        nombre = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "prueba")])
        certificado = (
            x509.CertificateBuilder().subject_name(nombre).issuer_name(nombre).public_key(clave.public_key())
            .serial_number(1).not_valid_before(datetime(2026, 1, 1, tzinfo=tz.utc))
            .not_valid_after(datetime(2040, 1, 1, tzinfo=tz.utc)).sign(clave, hashes.SHA256())
        )
        (cls.carpeta / "c.pem").write_bytes(certificado.public_bytes(serialization.Encoding.PEM))
        (cls.carpeta / "k.pem").write_bytes(
            clave.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )

    def setUp(self):
        super().setUp()
        ajustes = override_settings(
            ARCA_CUIT="30500010912", ARCA_CERT=str(self.carpeta / "c.pem"), ARCA_KEY=str(self.carpeta / "k.pem"),
            ARCA_PRODUCCION=False,
        )
        ajustes.enable()
        self.addCleanup(ajustes.disable)
        self.arca = ArcaFalsa()
        parche = patch("apps.agenda.arca._post", self.arca)
        parche.start()
        self.addCleanup(parche.stop)
        self.datos = DatosFacturacion.objects.create(
            psicologo=self.psicologo, cuit=CUIT, razon_social="Laura Pérez", domicilio="Colón 1", ingresos_brutos="Exento",
            inicio_actividades=date(2020, 1, 1), punto_venta=3, verificado_en=timezone.now(),
        )
        self.turno = self.sesion(5)
        self.client.force_login(self.user_psicologo)

    def sesion(self, dias, estado="REALIZADO"):
        return services.registrar_sesiones_pasadas(
            psicologo=self.psicologo, paciente=self.paciente, inicio=timezone.now() - timedelta(days=dias),
            estado=estado, modalidad="VIRTUAL",
        )[0][0]

    def emitir(self, turno=None):
        return facturas.emitir(turno or self.turno, nombre="Marina", doc_nro=30111222)

    def pasar_espera(self):
        Factura.objects.update(intentada_en=timezone.now() - timedelta(minutes=5))

    def test_factura_c_como_pide_el_manual(self):
        factura = self.emitir()
        self.assertEqual((factura.estado, factura.numero, factura.cae), ("APROBADA", 1, "70000000000001"))
        cuerpo = self.arca.pedidos[-1][1]
        for campo, valor in {
            "CbteTipo": "11", "Concepto": "2", "DocTipo": "96", "DocNro": "30111222", "ImpTotal": "30000.00",
            "ImpNeto": "30000.00", "ImpIVA": "0", "MonId": "PES", "CondicionIVAReceptorId": "5", "Token": "TK", "Cuit": str(CUIT),
        }.items():
            self.assertIn(f"<{campo}>{valor}</{campo}>", cuerpo)
        self.assertNotIn("<Iva>", cuerpo)
        self.assertNotIn("CbtesAsoc", cuerpo)
        # ARCA exige este orden.
        orden = ["Concepto", "DocTipo", "DocNro", "CbteDesde", "CbteHasta", "CbteFch", "ImpTotal", "ImpTotConc", "ImpNeto",
                 "ImpOpEx", "ImpTrib", "ImpIVA", "FchServDesde", "FchServHasta", "FchVtoPago", "MonId", "MonCotiz",
                 "CondicionIVAReceptorId"]
        posiciones = [cuerpo.index(f"<{campo}>") for campo in orden]
        self.assertEqual(posiciones, sorted(posiciones))
        self.assertEqual(self.emitir(self.sesion(9)).numero, 2)
        self.assertEqual(self.arca.tickets, 1)  # el ticket se reusa
        self.assertNotIn("TK", TicketArca.objects.get().token_cifrado)

    def test_no_se_factura_dos_veces_ni_lo_que_no_corresponde(self):
        self.emitir()
        with self.assertRaisesMessage(ValidationError, "ya tiene factura"):
            self.emitir()
        with self.assertRaisesMessage(ValidationError, "ya tiene factura"):
            precios.cambiar_monto(self.turno, 10)
        with self.assertRaises(ValidationError):
            self.emitir(self.sesion(3, estado="AUSENTE"))
        self.assertEqual(len(self.arca.hechas), 1)

    def test_en_una_sesion_conjunta_cada_uno_tiene_la_suya(self):
        PsicologoPaciente.objects.create(id_psicologo=self.psicologo, id_paciente=self.otro_paciente, id_estado=self.activo)
        grupo = grupos.crear(Grupo(psicologo=self.psicologo, precio_sesion=Decimal("50000")), [self.paciente, self.otro_paciente])
        turno = services.registrar_sesiones_pasadas(
            psicologo=self.psicologo, grupo=grupo, inicio=timezone.now() - timedelta(days=3), estado="REALIZADO",
            modalidad="VIRTUAL",
        )[0][0]
        una, otra = turno.partes
        with self.assertRaises(ValidationError):
            self.emitir(turno)
        self.client.post(
            reverse("agenda:parte_facturar", args=[una.pk]), {"nombre": "Marina", "documento": "30111222", "condicion_iva": 5}
        )
        factura = Factura.objects.get(participacion=una)
        self.assertEqual((factura.importe, factura.estado), (25000, Factura.APROBADA))
        with self.assertRaises(ValidationError):
            self.emitir(una)
        self.emitir(otra)
        self.assertEqual(Factura.objects.filter(turno=turno).count(), 2)
        pdf = reverse("agenda:factura_pdf", args=[factura.pk])
        self.client.force_login(self.user_otro_paciente)
        self.assertEqual(self.client.get(pdf).status_code, 404)
        self.client.force_login(self.user_paciente)
        self.assertEqual(self.client.get(pdf)["Content-Type"], "application/pdf")
        self.assertContains(self.client.get(reverse("agenda:mis_turnos")), pdf)

    def test_si_se_corta_no_se_duplica(self):
        self.arca.cortar = True
        with self.assertRaisesMessage(ValidationError, "pendiente"):
            self.emitir()
        self.arca.cortar = False
        factura = Factura.objects.get()
        self.assertEqual(factura.estado, "PENDIENTE")
        with self.assertRaisesMessage(ValidationError, "sin terminar"):
            self.emitir(self.sesion(9))
        with self.assertRaisesMessage(ValidationError, "Todavía se está procesando"):
            facturas.reintentar(factura)
        self.pasar_espera()
        self.assertEqual(facturas.reintentar(factura).cae, "70000000000001")
        self.assertEqual(len(self.arca.hechas), 1)

    def test_si_se_corto_antes_de_llegar_se_pide_de_nuevo(self):
        self.arca.cortar = True
        with self.assertRaises(ValidationError):
            self.emitir()
        self.arca.cortar = False
        self.arca.hechas.clear()
        self.pasar_espera()
        self.assertEqual(facturas.reintentar(Factura.objects.get()).estado, "APROBADA")
        self.assertEqual(len(self.arca.hechas), 1)

    def test_rechazo_se_explica_y_se_puede_repetir(self):
        self.arca.rechazar = True
        with self.assertRaisesMessage(ValidationError, "Fecha invalida (código 10016)"):
            self.emitir()
        self.arca.rechazar = False
        self.assertEqual(self.emitir().estado, "APROBADA")

    def test_anular_con_nota_de_credito(self):
        factura = self.emitir()
        nota = facturas.anular(factura)
        cuerpo = self.arca.pedidos[-1][1]
        self.assertIn("<CbteTipo>13</CbteTipo>", cuerpo)
        self.assertIn(f"<CbteAsoc><Tipo>11</Tipo><PtoVta>3</PtoVta><Nro>1</Nro><Cuit>{CUIT}</Cuit>", cuerpo)
        self.assertEqual((nota.numero, nota.asociada), (1, factura))
        with self.assertRaisesMessage(ValidationError, "ya está anulada"):
            facturas.anular(factura)
        self.assertEqual(self.emitir().numero, 2)  # se puede volver a facturar

    def test_prueba_y_produccion_no_se_mezclan(self):
        self.emitir()
        with override_settings(ARCA_PRODUCCION=True):
            self.assertFalse(self.turno.facturado)
            self.assertFalse(facturas.puede_facturar(self.psicologo))  # hay que verificar de nuevo
            with self.assertRaises(ValidationError):
                self.emitir()

    def test_qr_segun_la_especificacion(self):
        url = facturas.url_qr(self.emitir())
        self.assertTrue(url.startswith("https://www.arca.gob.ar/fe/qr/?p="))
        datos = json.loads(base64.b64decode(url.split("?p=")[1]))
        self.assertEqual(
            datos,
            {"ver": 1, "fecha": self.hoy(), "cuit": CUIT, "ptoVta": 3, "tipoCmp": 11, "nroCmp": 1, "importe": 30000,
             "moneda": "PES", "ctz": 1, "tipoDocRec": 96, "nroDocRec": 30111222, "tipoCodAut": "E", "codAut": 70000000000001},
        )

    @staticmethod
    def hoy():
        return timezone.localdate().isoformat()

    def test_pantallas(self):
        cuenta = reverse("agenda:cuenta", args=[self.paciente.pk])
        self.assertContains(self.client.get(cuenta), "Hacer factura")
        url = reverse("agenda:facturar", args=[self.turno.pk])
        self.assertContains(self.client.get(url), self.paciente.nombres)
        self.assertContains(self.client.post(url, {"nombre": "OSDE", "documento": "30111222", "condicion_iva": "1"}), "hace falta el CUIT")
        self.assertContains(self.client.post(url, {"nombre": "OSDE", "documento": "30-50001091-3", "condicion_iva": "1"}), "CUIT no es válido")
        self.assertRedirects(self.client.post(url, {"nombre": "OSDE", "documento": "30-50001091-2", "condicion_iva": "1"}), reverse("agenda:facturas"))
        factura = Factura.objects.get()
        self.assertEqual((factura.receptor_doc_tipo, factura.receptor_doc_nro), (80, 30500010912))
        self.assertContains(self.client.get(reverse("agenda:facturas")), "00003-00000001")
        pdf = reverse("agenda:factura_pdf", args=[factura.pk])
        for usuario, estado in ((self.user_psicologo, 200), (self.user_paciente, 200), (self.user_otro_psicologo, 404), (self.user_otro_paciente, 404)):
            self.client.force_login(usuario)
            self.assertEqual(self.client.get(pdf).status_code, estado)
        self.client.force_login(self.user_paciente)
        self.assertContains(self.client.get(reverse("agenda:mis_turnos")), pdf)
        self.client.force_login(self.user_otro_psicologo)
        self.assertEqual(self.client.post(reverse("agenda:factura_anular", args=[factura.pk])).status_code, 404)
        self.client.force_login(self.user_psicologo)
        self.client.post(reverse("agenda:factura_anular", args=[factura.pk]))
        self.assertContains(self.client.get(reverse("agenda:facturas")), "Anulada")

    def test_datos_y_autorizacion(self):
        url = reverse("agenda:facturacion_datos")
        datos = {"cuit": "30-50001091-2", "razon_social": "Laura", "condicion_iva": "MONOTRIBUTO", "domicilio": "Colón 1",
                 "ingresos_brutos": "Exento", "inicio_actividades": "2020-01-01", "punto_venta": "4"}
        self.arca.sin_permiso = True
        self.assertContains(self.client.post(url, datos), "todavía no autorizaste")
        self.assertFalse(facturas.puede_facturar(self.psicologo))
        self.assertRedirects(self.client.get(reverse("agenda:facturar", args=[self.turno.pk])), url)
        self.arca.sin_permiso = False
        self.assertRedirects(self.client.post(url, datos), reverse("agenda:facturas"))
        self.assertTrue(facturas.puede_facturar(self.psicologo))
        self.client.force_login(self.user_paciente)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_sin_certificado_no_se_ofrece(self):
        with override_settings(ARCA_CERT=""):
            self.assertNotContains(self.client.get(reverse("agenda:cuenta", args=[self.paciente.pk])), "Hacer factura")
            self.assertContains(self.client.get(reverse("agenda:facturas")), "todavía no está habilitada")
            self.assertEqual(self.client.get(reverse("agenda:facturacion_datos")).status_code, 200)
