from datetime import date, timedelta

from django.core import mail
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.agenda.models import Turno
from apps.agenda.tests import AgendaBaseTestCase

from . import services
from .models import AccesoHistoria, Consentimiento, Evaluacion, HistoriaClinica, NotaSesion, SolicitudCopia

SECRETO = "Contó un sueño recurrente con el mar"


class ClinicaBase(AgendaBaseTestCase):
    def setUp(self):
        super().setUp()
        self.historia = services.historia_para(self.psicologo, self.paciente)

    def nota(self, texto=SECRETO, **extra):
        return services.crear_nota(
            self.historia, fecha=timezone.now(), modalidad="VIRTUAL", texto=texto, usuario=self.user_psicologo, **extra
        )

    def terminar_vinculo(self):
        self.vinculo.delete()

    def assertPdf(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"%PDF-"))


class HistoriaTests(ClinicaBase):
    def test_el_texto_se_guarda_cifrado(self):
        self.nota()
        services.guardar_ficha(self.historia, {c: SECRETO for c in HistoriaClinica.CAMPOS}, self.user_psicologo)
        with connection.cursor() as cursor:
            for tabla in ("clinica_notaversion", "clinica_historiaclinica", "clinica_historiaversion"):
                cursor.execute(f"SELECT * FROM {tabla}")
                filas = str(cursor.fetchall())
                self.assertTrue(filas != "[]")
                self.assertNotIn("sueño", filas)
        self.assertEqual(NotaSesion.objects.get().actual.texto, SECRETO)

    def test_solo_entra_el_psicologo_del_paciente(self):
        nota = self.nota()
        urls = [
            reverse(f"clinica:{n}", args=[self.paciente.pk])
            for n in ("historia", "ficha", "nota_nueva", "accesos", "historia_pdf")
        ] + [reverse("clinica:nota_corregir", args=[nota.pk])]
        for usuario in (self.user_otro_psicologo, self.user_paciente, self.user_otro_paciente):
            self.client.force_login(usuario)
            for url in urls:
                response = self.client.get(url)
                self.assertIn(response.status_code, (302, 403, 404), url)
        self.client.force_login(self.user_psicologo)
        for url in urls:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)
            self.assertIn("no-store", response["Cache-Control"])

    def test_ni_el_administrador_puede_leerla(self):
        self.user_otro_paciente.is_staff = self.user_otro_paciente.is_superuser = True
        self.user_otro_paciente.save()
        self.client.force_login(self.user_otro_paciente)
        self.assertNotEqual(self.client.get(reverse("clinica:historia", args=[self.paciente.pk])).status_code, 200)

    def test_corregir_conserva_la_version_anterior(self):
        nota = self.nota()
        self.client.force_login(self.user_psicologo)
        url = reverse("clinica:nota_corregir", args=[nota.pk])
        self.assertContains(self.client.post(url, {"texto": "Otro texto", "motivo": ""}), "obligatorio")
        self.client.post(url, {"texto": "Otro texto", "motivo": "Error de tipeo"})
        self.assertEqual([v.texto for v in nota.versiones.order_by("numero")], [SECRETO, "Otro texto"])
        with self.assertRaises(Exception):
            nota.versiones.first().delete()

    def test_nota_desde_un_turno_y_no_se_repite(self):
        inicio = timezone.now() - timedelta(days=1)
        turno = Turno.objects.create(
            psicologo=self.psicologo, paciente=self.paciente, inicio=inicio, fin=inicio + timedelta(minutes=50),
            estado=Turno.ESTADO_REALIZADO,
        )
        self.client.force_login(self.user_psicologo)
        self.assertContains(self.client.get(reverse("clinica:inicio")), "Marina Paciente")
        url = reverse("clinica:nota_nueva", args=[self.paciente.pk]) + f"?turno={turno.pk}"
        self.client.post(url, {"fecha": f"{timezone.localtime(inicio):%Y-%m-%dT%H:%M}", "modalidad": "VIRTUAL", "texto": SECRETO})
        self.assertEqual(NotaSesion.objects.get().turno, turno)
        self.assertFalse(services.sesiones_sin_nota(self.psicologo).exists())
        with self.assertRaises(ValidationError):
            self.nota(turno=turno)

    def test_queda_registro_de_cada_acceso(self):
        self.client.force_login(self.user_psicologo)
        url = reverse("clinica:historia", args=[self.paciente.pk])
        self.client.get(url)
        self.client.get(url)
        self.client.get(reverse("clinica:historia_pdf", args=[self.paciente.pk]))
        acciones = list(self.historia.accesos.values_list("accion", flat=True))
        self.assertEqual(acciones.count(AccesoHistoria.VER), 1)
        self.assertEqual(acciones.count(AccesoHistoria.DESCARGAR), 1)

    def test_si_termina_el_vinculo_la_historia_sigue_guardada(self):
        self.nota()
        self.terminar_vinculo()
        self.client.force_login(self.user_psicologo)
        self.assertContains(self.client.get(reverse("clinica:historia", args=[self.paciente.pk])), SECRETO)
        self.assertEqual(self.client.get(reverse("clinica:historia", args=[self.otro_paciente.pk])).status_code, 404)

    def test_clave_equivocada_avisa_en_vez_de_mostrar_vacio(self):
        self.nota()
        self.client.force_login(self.user_psicologo)
        with override_settings(CLINICA_ENCRYPTION_KEY="otra-clave-distinta"):
            response = self.client.get(reverse("clinica:historia", args=[self.paciente.pk]))
        self.assertEqual(response.status_code, 500)
        self.assertTemplateUsed(response, "clinica/ilegible.html")

    def test_pdf_con_texto_largo_y_simbolos(self):
        self.nota(texto=("Línea con <b>etiqueta</b> & símbolos 😀 \n" * 400))
        self.client.force_login(self.user_psicologo)
        self.assertPdf(self.client.get(reverse("clinica:historia_pdf", args=[self.paciente.pk])))


class NotaDesdeAgendaTests(ClinicaBase):
    def test_la_agenda_pregunta_si_vino_recien_cuando_termina_la_sesion(self):
        inicio = timezone.now() - timedelta(minutes=5)
        turno = Turno.objects.create(
            psicologo=self.psicologo, paciente=self.paciente, inicio=inicio, fin=inicio + timedelta(minutes=50),
        )
        self.client.force_login(self.user_psicologo)
        self.assertNotContains(self.client.get(reverse("agenda:agenda")), "Sesiones sin marcar")

        Turno.objects.filter(pk=turno.pk).update(inicio=inicio - timedelta(hours=1), fin=inicio - timedelta(minutes=10))
        self.assertContains(self.client.get(reverse("agenda:agenda")), "Sesiones sin marcar")

    def test_en_sesion_y_luego_pasa_al_historial(self):
        inicio = timezone.now() - timedelta(minutes=5)
        turno = Turno.objects.create(
            psicologo=self.psicologo, paciente=self.paciente, inicio=inicio, fin=inicio + timedelta(minutes=50),
        )
        self.client.force_login(self.user_psicologo)
        url = reverse("agenda:agenda")
        response = self.client.get(url)
        self.assertContains(response, "En sesión")
        historial = reverse("agenda:historial")
        self.assertContains(response, historial)
        self.assertEqual(list(self.client.get(historial).context["historial"]), [])

        Turno.objects.filter(pk=turno.pk).update(estado=Turno.ESTADO_REALIZADO)
        response = self.client.get(url)
        self.assertEqual(response.context["turnos_por_dia"], [])
        self.assertContains(self.client.get(historial), "Registrar pago")
        for filtro, esperado in (("todas", [turno]), ("realizadas", [turno]), ("canceladas", []), ("pendientes", [])):
            self.assertEqual(list(self.client.get(historial, {"historial": filtro}).context["historial"]), esperado, filtro)

    def test_marcar_que_vino_lleva_a_la_nota_y_vuelve_a_la_agenda(self):
        inicio = timezone.now() - timedelta(hours=3)
        turno = Turno.objects.create(
            psicologo=self.psicologo, paciente=self.paciente, inicio=inicio, fin=inicio + timedelta(minutes=50),
        )
        self.client.force_login(self.user_psicologo)
        nota = reverse("clinica:nota_nueva", args=[self.paciente.pk]) + f"?turno={turno.pk}&volver=agenda"

        response = self.client.post(
            reverse("agenda:turno_asistencia", args=[turno.pk]), {"estado": Turno.ESTADO_REALIZADO, "anotar": "1"}
        )
        self.assertRedirects(response, nota, fetch_redirect_response=False)
        self.assertContains(self.client.get(reverse("agenda:agenda")), "Sesiones sin nota")

        self.assertNotContains(self.client.get(nota), 'name="fecha"')
        # Aunque manden otra fecha u otra modalidad, quedan las del turno.
        response = self.client.post(nota, {"fecha": "2000-01-01T10:00", "modalidad": "PRESENCIAL", "texto": SECRETO})
        self.assertRedirects(response, reverse("agenda:agenda"), fetch_redirect_response=False)
        guardada = NotaSesion.objects.get(turno=turno)
        self.assertEqual((guardada.fecha, guardada.modalidad), (turno.inicio.replace(microsecond=0), turno.modalidad))
        agenda = self.client.get(reverse("agenda:agenda"))
        self.assertNotContains(agenda, "Sesiones sin nota")
        self.assertNotContains(agenda, SECRETO)


class CopiaTests(ClinicaBase):
    def test_pedido_entrega_y_descarga(self):
        self.nota()
        self.client.force_login(self.user_paciente)
        pedir = reverse("clinica:copia_pedir", args=[self.psicologo.pk])
        self.client.post(pedir)
        self.client.post(pedir)
        solicitud = SolicitudCopia.objects.get()
        self.assertEqual(solicitud.vence_en - solicitud.pedida_en, timedelta(hours=48))
        self.assertEqual(mail.outbox[0].to, [self.psicologo.email])
        self.assertNotIn("Marina", mail.outbox[0].body)
        pdf = reverse("clinica:copia_pdf", args=[solicitud.pk])
        self.assertEqual(self.client.get(pdf).status_code, 404)

        entregar = reverse("clinica:copia_entregar", args=[solicitud.pk])
        self.client.force_login(self.user_otro_psicologo)
        self.assertEqual(self.client.post(entregar).status_code, 404)
        self.client.force_login(self.user_psicologo)
        self.client.post(entregar)
        self.client.force_login(self.user_otro_paciente)
        self.assertEqual(self.client.get(pdf).status_code, 404)
        self.client.force_login(self.user_paciente)
        self.assertPdf(self.client.get(pdf))


class ConsentimientoTests(ClinicaBase):
    def aceptar(self, **extra):
        self.client.force_login(self.user_paciente)
        return self.client.post(
            reverse("clinica:consentimiento", args=[self.psicologo.pk]),
            {"firmante_nombre": "Marina Paciente", "firmante_dni": "40000001", "responsable_relacion": "", "acepto": "on", **extra},
        )

    def test_acepta_descarga_y_revoca(self):
        self.assertRedirects(self.aceptar(), reverse("clinica:mi_salud"))
        registro = Consentimiento.objects.get()
        url = reverse("clinica:consentimiento_pdf", args=[registro.pk])
        self.assertPdf(self.client.get(url))
        self.client.force_login(self.user_otro_psicologo)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.user_paciente)
        self.client.post(reverse("clinica:consentimiento_revocar", args=[registro.pk]))
        self.assertIsNone(Consentimiento.vigente(self.psicologo, self.paciente))
        self.aceptar()
        self.assertEqual(Consentimiento.objects.count(), 2)

    def test_hay_que_marcar_la_casilla(self):
        self.aceptar(acepto="")
        self.assertFalse(Consentimiento.objects.exists())

    def test_por_un_menor_firma_el_adulto(self):
        self.paciente.fch_nacimiento = date.today() - timedelta(days=365 * 12)
        self.paciente.save()
        self.aceptar()
        self.assertFalse(Consentimiento.objects.exists())
        self.aceptar(firmante_nombre="Ana Madre", firmante_dni="25000001", responsable_relacion="MADRE")
        self.aceptar(firmante_nombre="Ana Madre", firmante_dni="25000001", responsable_relacion="Madre")
        self.assertEqual(Consentimiento.objects.count(), 1)

    def test_sin_vinculo_no_hay_consentimiento(self):
        self.client.force_login(self.user_otro_paciente)
        self.assertEqual(self.client.get(reverse("clinica:consentimiento", args=[self.psicologo.pk])).status_code, 404)


class EvaluacionesTests(ClinicaBase):
    def responder(self, tipo, respuestas):
        evaluacion = services.pedir_evaluacion(self.psicologo, self.paciente, tipo)
        self.client.force_login(self.user_paciente)
        url = reverse("clinica:evaluacion_responder", args=[evaluacion.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, {f"p{i}": r for i, r in enumerate(respuestas)})
        evaluacion.refresh_from_db()
        return evaluacion, response

    def test_puntaje_e_interpretacion(self):
        evaluacion, _ = self.responder("GAD7", [1, 1, 2, 2, 1, 2, 1])
        self.assertEqual((evaluacion.puntaje, evaluacion.interpretacion, evaluacion.alerta), (10, "Moderado", False))
        self.client.force_login(self.user_psicologo)
        self.assertContains(self.client.get(reverse("clinica:evaluacion_detalle", args=[evaluacion.pk])), "Moderado")
        self.assertPdf(self.client.get(reverse("clinica:evaluacion_pdf", args=[evaluacion.pk])))

    def test_respuesta_de_riesgo_avisa_y_muestra_ayuda(self):
        mail.outbox.clear()
        evaluacion, response = self.responder("PHQ9", [0] * 8 + [1])
        self.assertTrue(evaluacion.alerta)
        self.assertContains(response, "0800 999 0091")
        aviso = mail.outbox[-1]
        self.assertEqual(aviso.to, [self.psicologo.email])
        self.assertIn("revisalo hoy", aviso.subject)
        self.assertNotIn("Marina", aviso.body)
        self.client.force_login(self.user_psicologo)
        self.assertContains(self.client.get(reverse("panel_psicologo")), "Marina Paciente")

    def test_faltan_respuestas(self):
        evaluacion, response = self.responder("GAD7", [1, 1])
        self.assertIsNone(evaluacion.completada_en)
        self.assertContains(response, "Falta responder")

    def test_no_se_ve_ni_se_responde_la_de_otro(self):
        evaluacion = Evaluacion.objects.create(psicologo=self.psicologo, paciente=self.paciente, tipo="GAD7")
        self.client.force_login(self.user_otro_paciente)
        self.assertEqual(self.client.get(reverse("clinica:evaluacion_responder", args=[evaluacion.pk])).status_code, 404)
        self.client.force_login(self.user_otro_psicologo)
        self.assertEqual(self.client.get(reverse("clinica:evaluacion_detalle", args=[evaluacion.pk])).status_code, 404)

    def test_pantalla_del_paciente(self):
        self.client.force_login(self.user_paciente)
        response = self.client.get(reverse("clinica:mi_salud"))
        self.assertContains(response, "Laura Uno")
        self.assertNotContains(response, SECRETO)
