"""Historia, consentimiento y copia de las sesiones de pareja y familia."""

from datetime import timedelta
from io import BytesIO
from zipfile import ZipFile

from django.core import mail
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from apps.agenda.models import Turno
from apps.agenda.tests import PASSWORD
from apps.agenda.tests_grupos import ConTurno
from apps.usuario.fichas import crear_ficha
from apps.usuario.models import GrupoMiembro, Paciente

from . import avisos, pdfs, services
from .models import Consentimiento, HistoriaClinica, SolicitudCopia


def texto_del_pdf(documento):
    """Lo que se escribio en el documento, sin abrir el PDF."""
    partes = []

    def juntar(elemento):
        if hasattr(elemento, "text"):
            partes.append(str(elemento.text))
        for hijo in getattr(elemento, "_content", None) or ():
            juntar(hijo)
        for fila in getattr(elemento, "_cellvalues", None) or ():
            for celda in fila:
                for hijo in celda if isinstance(celda, (list, tuple)) else (celda,):
                    partes.append(hijo) if isinstance(hijo, str) else juntar(hijo)

    for elemento in documento.partes:
        juntar(elemento)
    return " ".join(partes)


class HistoriaConjuntaTests(ConTurno):
    def setUp(self):
        super().setUp()
        self.sesion = self.turno(-3)
        asistencia = reverse("agenda:turno_asistencia", args=[self.sesion.pk])
        self.respuesta = self.client.post(asistencia, {"vino": [self.ana.pk, self.juan.pk], "anotar": "1"})
        self.historia = HistoriaClinica.objects.get(grupo=self.grupo)

    def anotar(self, texto="Hablaron de la mudanza"):
        self.client.post(self.respuesta.url, {"texto": texto})

    def privada(self, paciente, texto):
        url = f"{reverse('clinica:nota_nueva', args=[paciente.pk])}?conjunta={self.sesion.pk}"
        fecha = timezone.localtime(self.sesion.inicio).strftime("%Y-%m-%dT%H:%M")
        self.client.post(url, {"fecha": fecha, "modalidad": "VIRTUAL", "texto": texto})

    def test_despues_de_la_sesion_se_elige_nota_conjunta_o_privada(self):
        pagina = self.client.get(self.respuesta.url)
        self.assertContains(pagina, "historia conjunta de Marina Paciente y Juan Sinvinculo")
        self.assertContains(pagina, "Nota privada de Marina Paciente")
        self.assertContains(self.client.get(reverse("agenda:agenda")), "Sesiones sin nota")
        self.anotar()
        self.privada(self.ana, "Tiene dudas que no le contó")
        self.assertEqual(self.historia.notas.get().turno, self.sesion)
        self.assertEqual(self.ana.historias_clinicas.get().notas.count(), 1)
        self.assertNotContains(self.client.get(reverse("agenda:agenda")), "Sesiones sin nota")
        conjunta = self.client.get(reverse("clinica:historia_conjunta", args=[self.grupo.pk]))
        self.assertContains(conjunta, "Hablaron de la mudanza")
        self.assertNotContains(conjunta, "Tiene dudas")
        individual = self.client.get(reverse("clinica:historia", args=[self.ana.pk]))
        self.assertContains(individual, "no va en la copia de la pareja")
        self.assertNotContains(individual, "mudanza")
        with self.assertRaises(ValidationError):
            services.crear_nota(
                self.ana.historias_clinicas.get(), fecha=self.sesion.inicio, modalidad="VIRTUAL", texto="x",
                usuario=self.user_psicologo, turno=self.sesion,
            )

    def test_todas_las_pantallas_de_la_historia_conjunta(self):
        self.anotar()
        for nombre in ("historia", "ficha", "nota_nueva", "accesos", "historia_pdf"):
            self.assertEqual(self.client.get(self.historia.url(nombre)).status_code, 200, nombre)
        self.client.post(self.historia.url("ficha"), {"motivo_consulta": "Discusiones"})
        nota = self.historia.notas.get()
        self.assertEqual(self.client.get(reverse("clinica:nota_corregir", args=[nota.pk])).status_code, 200)
        self.assertRedirects(self.client.post(self.historia.url("alta")), self.historia.url())
        self.assertContains(self.client.get(reverse("clinica:inicio")), "Marina Paciente y Juan Sinvinculo")

    def test_nadie_mas_entra(self):
        self.anotar()
        url = self.historia.url()
        self.client.force_login(self.user_otro_psicologo)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.user_otro_paciente)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_cada_uno_firma_su_consentimiento(self):
        self.assertContains(self.client.get(reverse("agenda:grupo", args=[self.grupo.pk])), "Falta que firme", count=2)
        self.client.force_login(self.user_otro_paciente)
        antes = avisos.total_pendientes_paciente(self.juan)
        url = reverse("clinica:consentimiento_conjunto", args=[self.grupo.pk])
        self.assertContains(self.client.get(url), "entre todos, en partes iguales")
        self.client.post(url, {"firmante_nombre": "Juan", "firmante_dni": "40000002", "acepto": "on"})
        firmado = Consentimiento.objects.get(grupo=self.grupo)
        self.assertEqual((firmado.paciente, firmado.version), (self.juan, "conjunto-2026-12"))
        self.assertIsNone(Consentimiento.vigente(self.psicologo, self.juan))
        self.assertEqual(avisos.total_pendientes_paciente(self.juan), antes - 1)
        pdf = reverse("clinica:consentimiento_pdf", args=[firmado.pk])
        self.assertEqual(self.client.get(pdf).status_code, 200)
        self.client.force_login(self.user_paciente)
        self.assertEqual(self.client.get(pdf).status_code, 404)
        self.assertNotContains(self.client.get(reverse("clinica:mi_salud")), "Aceptado el")
        # Revocar avisa, pero no cancela turnos.
        futuro = self.turno(72)
        mail.outbox.clear()
        self.client.force_login(self.user_otro_paciente)
        self.client.post(reverse("clinica:consentimiento_revocar", args=[firmado.pk]))
        self.assertEqual([m.to for m in mail.outbox], [["laura@example.com"]])
        self.assertEqual(Turno.objects.get(pk=futuro.pk).estado, Turno.ESTADO_CONFIRMADO)

    def test_sin_cuenta_firma_en_papel(self):
        luz = crear_ficha(self.psicologo, Paciente(nombres="Luz", contacto_telefono="3515551234")).id_paciente
        GrupoMiembro.objects.create(grupo=self.grupo, paciente=luz)
        url = reverse("clinica:consentimiento_papel", args=[self.grupo.pk, luz.pk])
        self.assertContains(self.client.get(reverse("agenda:grupo", args=[self.grupo.pk])), url)
        self.assertEqual(self.client.get(url)["Content-Type"], "application/pdf")

    def test_la_copia_conjunta_necesita_que_autoricen_todos(self):
        self.anotar()
        luz = crear_ficha(self.psicologo, Paciente(nombres="Luz", contacto_telefono="3515551234")).id_paciente
        GrupoMiembro.objects.create(grupo=self.grupo, paciente=luz)
        # Juan ya no participa, pero estuvo: tambien tiene que autorizar.
        self.grupo.miembros.filter(paciente=self.juan).update(hasta=timezone.now())
        self.client.force_login(self.user_paciente)
        mail.outbox.clear()
        self.client.post(reverse("clinica:copia_pedir_conjunta", args=[self.grupo.pk]))
        copia = SolicitudCopia.objects.get()
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ["juan@example.com", "laura@example.com"])
        self.assertEqual(copia.faltan_autorizar, [self.juan, luz])
        pdf = reverse("clinica:copia_pdf", args=[copia.pk])
        entregar = reverse("clinica:copia_entregar", args=[copia.pk])

        self.client.force_login(self.user_psicologo)
        self.assertContains(self.client.post(entregar, follow=True), "Falta que autorice: Juan Sinvinculo, Luz")
        self.client.post(reverse("clinica:copia_por_escrito", args=[copia.pk, self.juan.pk]))
        self.assertIn(self.juan, SolicitudCopia.objects.get().faltan_autorizar)
        self.client.post(reverse("clinica:copia_por_escrito", args=[copia.pk, luz.pk]))

        self.client.force_login(self.user_otro_paciente)
        self.assertContains(self.client.get(reverse("clinica:mi_salud")), "Marina Paciente pidió la copia")
        self.client.post(reverse("clinica:copia_autorizar", args=[copia.pk]))
        self.client.force_login(self.user_paciente)
        self.assertEqual(self.client.get(pdf).status_code, 404)
        self.client.force_login(self.user_psicologo)
        mail.outbox.clear()
        self.client.post(entregar)
        self.assertEqual([m.to for m in mail.outbox], [["marina@example.com"]])
        # La baja solo quien la pidio.
        self.client.force_login(self.user_otro_paciente)
        self.assertEqual(self.client.get(pdf).status_code, 404)
        self.assertNotContains(self.client.get(reverse("clinica:mi_salud")), "pidió la copia")
        self.client.force_login(self.user_paciente)
        self.assertEqual(self.client.get(pdf)["Content-Type"], "application/pdf")

    def test_que_dice_cada_copia(self):
        self.anotar()
        self.privada(self.juan, "Secreto de Juan")
        conjunta = texto_del_pdf(pdfs.historia_conjunta_pdf(self.historia))
        individual = texto_del_pdf(pdfs.historia_pdf(self.juan.historias_clinicas.get()))
        self.assertIn("Hablaron de la mudanza", conjunta)
        for ajeno in ("Secreto", "40000001", "40.000.001", "marina@example.com"):
            self.assertNotIn(ajeno, conjunta)
        self.assertIn("Secreto de Juan", individual)
        self.assertIn("sesiones conjuntas, que tienen una historia aparte", individual)
        for ajeno in ("mudanza", "Marina"):
            self.assertNotIn(ajeno, individual)

    def test_descarga_total_con_las_dos_clases_de_sesiones(self):
        self.anotar()
        self.privada(self.juan, "Privado")
        Turno.objects.create(
            psicologo=self.psicologo, paciente=self.ana, inicio=self.lunes_9, fin=self.lunes_9 + timedelta(minutes=50)
        )
        respuesta = self.client.post(reverse("clinica:descargar_todo"), {"clave": PASSWORD})
        z = ZipFile(BytesIO(b"".join(respuesta.streaming_content)))
        nombres = z.namelist()
        self.assertEqual(len([n for n in nombres if n.startswith("historias-conjuntas/")]), 1)
        self.assertEqual(len([n for n in nombres if n.startswith("historias/")]), 1)
        hojas = ZipFile(BytesIO(z.read("datos.xlsx")))
        self.assertEqual(hojas.read("xl/worksheets/sheet2.xml").decode().count("Pareja"), 2)  # una fila por persona
