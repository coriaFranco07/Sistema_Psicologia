"""Importar pacientes desde una planilla."""

import io
import json
import zipfile
from decimal import Decimal

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse

from apps.agenda.tests import AgendaBaseTestCase
from apps.core import planillas

from .importar import _precio, interpretar
from .models import Paciente, PsicologoPaciente

TITULOS = ["Nombre", "Apellido", "Teléfono", "Email", "DNI", "Precio"]


def subido(contenido, nombre="pacientes.xlsx"):
    return SimpleUploadedFile(nombre, contenido)


class PlanillasTests(SimpleTestCase):
    def test_lo_escrito_se_vuelve_a_leer(self):
        filas = [["Nombre", "Monto"], ["Ñandú & <hijos> \"S.A.\"", Decimal("1500.50")], [None, 3515551234], ["=1+1", ""]]
        leidas = planillas.leer(subido(planillas.escribir({"Hoja/1": filas, "Otra": []})))
        self.assertEqual(leidas, [["Nombre", "Monto"], ["Ñandú & <hijos> \"S.A.\"", "1500.5"], ["", "3515551234"], ["=1+1"]])

    def test_excel_real_con_textos_compartidos_y_notacion_cientifica(self):
        ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        salida = io.BytesIO()
        with zipfile.ZipFile(salida, "w") as z:
            z.writestr("xl/workbook.xml", f'<workbook {ns} xmlns:r="{rel}"><sheets><sheet name="Oculta" state="hidden" r:id="rId1"/><sheet name="Lista" r:id="rId2"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Target="/xl/worksheets/sheet2.xml"/></Relationships>')
            z.writestr("xl/sharedStrings.xml", f'<sst {ns}><si><t>Nombre</t></si><si><r><t>Ana </t></r><r><t>Paz</t></r></si></sst>')
            z.writestr("xl/worksheets/sheet2.xml", f'<worksheet {ns}><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="str"><v>Tel</v></c></row><row r="2"><c r="A2" t="s"><v>1</v></c><c r="C2"><v>3.515551234E9</v></c></row></sheetData></worksheet>')
        self.assertEqual(planillas.leer(subido(salida.getvalue())), [["Nombre", "", "Tel"], ["Ana Paz", "", "3515551234"]])

    def test_csv_de_excel_en_castellano(self):
        contenido = "Paciente;Teléfono\r\n\"Peña, Inés\";351 555 1234\r\n".encode("cp1252")
        self.assertEqual(interpretar(planillas.leer(subido(contenido, "a.csv")))[0]["nombres"], "Inés Peña")

    def test_archivos_que_no_sirven(self):
        for contenido in (b"PK\x03\x04roto", b"\xd0\xcf\x11\xe0viejo", b"\x89PNG\x00\x00"):
            with self.assertRaises(planillas.PlanillaError):
                planillas.leer(subido(contenido))

    def test_precios(self):
        for texto, esperado in (("$ 30.000", "30000.00"), ("30.000,50", "30000.50"), ("30000.5", "30000.50"), ("30000", "30000.00"), ("a convenir", ""), ("", "")):
            self.assertEqual(_precio(texto), esperado, texto)

    def test_titulos_variados_y_que_no_estan_en_la_primera_fila(self):
        datos = interpretar([["Mis pacientes 2026"], [], ["Nº", "Apellido y nombre", "Obra social", "Celular (WhatsApp)", "Nro. documento", "Honorarios"], ["1", "Paz Ana", "OSDE", "351 555 1234", "30.111.222", "$ 30.000"]])
        self.assertEqual(datos, [{"nombres": "Paz Ana", "contacto_telefono": "351 555 1234", "contacto_email": "", "contacto_dni": "30111222", "precio": "30000.00"}])


class ImportarTests(AgendaBaseTestCase):
    url = property(lambda self: reverse("usuario:importar_pacientes"))

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user_psicologo)

    def subir(self, *filas):
        return self.client.post(self.url, {"archivo": subido(planillas.escribir({"P": [TITULOS, *filas]}))})

    def test_muestra_y_recien_al_confirmar_guarda(self):
        response = self.subir(
            ["Ana", "Paz", 3515551234, "ANA@example.com", 30111222, 28000],
            ["Beto", "Sosa", "", "", "", ""],
            ["Ana", "Paz", 3515551234, "", 30111222, ""],
            [self.paciente.nombres, "", "", "", self.paciente.dni, ""],
            ["Caro", "Luz", "351 555 9999", "no-es-mail", "", ""],
        )
        self.assertEqual((response.context["listos"], response.context["salteados"]), (2, 3))
        self.assertContains(response, "Está repetido en la planilla")
        self.assertFalse(Paciente.objects.filter(dni__isnull=True).exists())
        self.assertRedirects(self.client.post(self.url, {"confirmar": response.context["datos"]}), reverse("usuario:psicologo_paciente_list"))
        ana = PsicologoPaciente.objects.select_related("id_paciente").get(id_paciente__nombres="Ana Paz")
        self.assertEqual(ana.id_psicologo, self.psicologo)
        self.assertEqual((ana.precio_sesion, ana.id_paciente.contacto_email, ana.id_paciente.dni_contacto), (28000, "ana@example.com", 30111222))
        self.assertTrue(ana.id_paciente.sin_cuenta)
        self.assertEqual(mail.outbox, [])
        # Volver a subir la misma planilla no duplica.
        self.client.post(self.url, {"confirmar": response.context["datos"]})
        self.assertEqual(Paciente.objects.filter(nombres="Ana Paz").count(), 1)

    def test_errores_claros(self):
        self.assertContains(self.client.post(self.url), "Elegí la planilla")
        sin_titulos = subido(planillas.escribir({"P": [["Ana Paz", "351"]]}))
        self.assertContains(self.client.post(self.url, {"archivo": sin_titulos}), "títulos de las columnas")
        for roto in ("{", "[1]", '[{"nombres": "x"}]', "7"):
            self.assertContains(self.client.post(self.url, {"confirmar": roto}), "Subí la planilla de nuevo")
        vacio = {"nombres": "", "contacto_telefono": "", "contacto_email": "", "contacto_dni": "", "precio": ""}
        self.client.post(self.url, {"confirmar": json.dumps([vacio])})
        self.assertFalse(Paciente.objects.filter(dni__isnull=True).exists())

    def test_ejemplo_y_permisos(self):
        ejemplo = self.client.get(self.url, {"plantilla": ""})
        self.assertEqual(interpretar(planillas.leer(subido(ejemplo.content)))[0]["nombres"], "Ana Ejemplo")
        self.client.force_login(self.user_paciente)
        self.assertEqual(self.client.get(self.url).status_code, 403)
