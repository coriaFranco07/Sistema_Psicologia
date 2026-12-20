from datetime import date
from django.contrib.auth import authenticate, get_user_model
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.datos_personales.models import DatosPersonales
from apps.chat.models import ChatConversation, ChatMessage
from apps.parametro.models import (
    CicloVida,
    Estado,
    GradoEstudio,
    Idioma,
    Localidad,
    MetodoPago,
    Ocupacion,
    Pais,
    Provincia,
    Rama,
    Sexo,
    TipoCivil,
    Zona,
)

from .forms import PacienteForm, PsicologoForm, PsicologoPacientePendienteForm
from .models import (
    Paciente,
    PacientePendiente,
    Psicologo,
    PsicologoIdioma,
    PsicologoMetodoPago,
    PsicologoOficina,
    PsicologoPaciente,
    PsicologoPacientePendiente,
    PsicologoPendiente,
    PsicologoRama,
)


TEST_STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


def titulo_pdf_upload(name="titulo.pdf"):
    return SimpleUploadedFile(
        name,
        b"%PDF-1.4\n% Titulo profesional de prueba\n",
        content_type="application/pdf",
    )


def foto_upload(name="perfil.png"):
    return SimpleUploadedFile(
        name,
        b"archivo-imagen-prueba",
        content_type="image/png",
    )


def create_staff_user(username="admin", email="admin@example.com", password="ClaveSegura123"):
    user = get_user_model().objects.create_user(
        username=username,
        email=email,
        password=password,
    )
    user.is_staff = True
    user.save()
    return user


class UsuarioFormWizardTests(TestCase):
    def setUp(self):
        self.staff_user = create_staff_user()
        self.client.force_login(self.staff_user)

    def assert_wizard_response(self, url_name, template_name):
        response = self.client.get(reverse(url_name))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, template_name)
        self.assertContains(response, "Panel de administracion")
        self.assertContains(response, "data-admin-sidebar-toggle")
        self.assertContains(response, "data-admin-section-toggle")
        self.assertContains(response, "Psicologos")
        self.assertContains(response, "Pacientes")
        self.assertContains(response, "Ver psicologos")
        self.assertNotContains(response, 'name="id_estado"', html=False)
        self.assertContains(response, "Paso 1 de")
        self.assertContains(response, "Datos basicos")
        self.assertContains(response, "Contrasena")
        self.assertContains(response, "Confirmar contrasena")
        self.assertContains(response, "data-password-toggle")
        self.assertContains(response, "Las contrasenas no coinciden.")
        self.assertContains(response, "Siguiente")
        self.assertContains(response, "La foto es opcional: podes dejarla vacia.")

    def test_paciente_create_uses_multistep_layout_with_admin_panel(self):
        response = self.client.get(reverse("usuario:paciente_create"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "paciente/paciente_form.html")
        self.assertContains(response, "Panel de administracion")
        self.assertNotContains(response, 'name="id_estado"', html=False)
        self.assertNotContains(response, 'name="id_ciclo_vida"', html=False)
        self.assertContains(response, "Paso 1 de")
        self.assertContains(response, "Datos basicos")
        self.assertContains(response, "Contrasena")
        self.assertContains(response, "Confirmar contrasena")
        self.assertContains(response, "data-password-toggle")
        self.assertContains(response, "Las contrasenas no coinciden.")
        self.assertContains(response, "Siguiente")
        self.assertContains(response, "La foto es opcional: podes dejarla vacia.")
        self.assertContains(response, "calcula automaticamente el ciclo de vida")
        self.assertContains(response, 'name="sobre_mi"', html=False)

    def test_psicologo_create_uses_multistep_layout_with_admin_panel(self):
        self.assert_wizard_response("usuario:psicologo_create", "psicologo/psicologo_form.html")
        response = self.client.get(reverse("usuario:psicologo_create"))
        self.assertContains(response, 'name="titulo"', html=False)
        self.assertContains(response, "Adjunta el titulo profesional en formato PDF")


class UsuarioListLayoutTests(TestCase):
    def setUp(self):
        self.staff_user = create_staff_user()
        self.client.force_login(self.staff_user)

    def assert_modern_list_response(self, url_name, template_name):
        response = self.client.get(reverse(url_name))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, template_name)
        self.assertContains(response, "Panel de administracion")
        self.assertContains(response, "data-admin-section-toggle")
        self.assertContains(response, "Psicologos pendientes")
        self.assertContains(response, "modern-table")
        self.assertContains(response, "list-toolbar")
        self.assertContains(response, "registros encontrados")

    def test_paciente_list_uses_modern_layout_with_admin_panel(self):
        self.assert_modern_list_response("usuario:paciente_list", "paciente/paciente_list.html")

    def test_psicologo_list_uses_modern_layout_with_admin_panel(self):
        self.assert_modern_list_response("usuario:psicologo_list", "psicologo/psicologo_list.html")


class UsuarioAuthProtectionTests(TestCase):
    def assert_login_redirect(self, response, path):
        expected = f"{reverse('login')}?next={path}"
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], expected)

    def test_anonymous_user_is_redirected_from_protected_get_routes(self):
        protected_routes = (
            ("panel_admin", {}),
            ("panel_psicologo", {}),
            ("panel_paciente", {}),
            ("usuario:psicologo_list", {}),
            ("usuario:psicologo_mi_perfil", {}),
            ("usuario:psicologo_detail", {"pk": 1}),
            ("usuario:psicologo_pendiente_list", {}),
            ("usuario:psicologo_pendiente_detail", {"pk": 1}),
            ("usuario:psicologo_update", {"pk": 1}),
            ("usuario:psicologo_delete", {"pk": 1}),
            ("usuario:psicologo_oficina_list", {}),
            ("usuario:psicologo_oficina_create", {}),
            ("usuario:psicologo_oficina_update", {"pk": 1}),
            ("usuario:psicologo_oficina_delete", {"pk": 1}),
            ("usuario:psicologo_metodo_pago_list", {}),
            ("usuario:psicologo_metodo_pago_create", {}),
            ("usuario:psicologo_metodo_pago_update", {"pk": 1}),
            ("usuario:psicologo_metodo_pago_delete", {"pk": 1}),
            ("usuario:psicologo_rama_list", {}),
            ("usuario:psicologo_rama_create", {}),
            ("usuario:psicologo_rama_update", {"pk": 1}),
            ("usuario:psicologo_rama_delete", {"pk": 1}),
            ("usuario:psicologo_idioma_list", {}),
            ("usuario:psicologo_idioma_create", {}),
            ("usuario:psicologo_idioma_update", {"pk": 1}),
            ("usuario:psicologo_idioma_delete", {"pk": 1}),
            ("usuario:psicologo_paciente_list", {}),
            ("usuario:psicologo_paciente_pendiente_list", {}),
            ("usuario:psicologo_paciente_pendiente_create", {}),
            ("usuario:psicologo_paciente_pendiente_update", {"pk": 1}),
            ("usuario:psicologo_paciente_pendiente_confirmar", {"pk": 1}),
            ("usuario:psicologo_paciente_pendiente_rechazar", {"pk": 1}),
            ("usuario:psicologo_paciente_pendiente_delete", {"pk": 1}),
            ("usuario:paciente_list", {}),
            ("usuario:paciente_mi_perfil", {}),
            ("usuario:paciente_mis_psicologos", {}),
            ("usuario:paciente_encontrar_psicologo", {}),
            ("usuario:paciente_detail", {"pk": 1}),
            ("usuario:paciente_update", {"pk": 1}),
            ("usuario:paciente_delete", {"pk": 1}),
        )

        for route_name, kwargs in protected_routes:
            with self.subTest(route=route_name):
                path = reverse(route_name, kwargs=kwargs)
                response = self.client.get(path)
                self.assert_login_redirect(response, path)

    def test_anonymous_user_is_redirected_from_protected_post_routes(self):
        protected_routes = (
            ("usuario:psicologo_paciente_pendiente_create", {}),
            ("usuario:psicologo_paciente_pendiente_confirmar", {"pk": 1}),
            ("usuario:psicologo_paciente_pendiente_rechazar", {"pk": 1}),
            ("usuario:psicologo_pendiente_confirmar", {"pk": 1}),
            ("usuario:psicologo_pendiente_rechazar", {"pk": 1}),
            ("usuario:paciente_solicitar_psicologo", {"psicologo_id": 1}),
        )

        for route_name, kwargs in protected_routes:
            with self.subTest(route=route_name):
                path = reverse(route_name, kwargs=kwargs)
                response = self.client.post(path, data={})
                self.assert_login_redirect(response, path)


@override_settings(STORAGES=TEST_STORAGES)
class PsicologoFormDefaultsTests(TestCase):
    def test_psicologo_form_assigns_activo_by_default(self):
        estado_activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        form = PsicologoForm(
            data={
                "nombres": "Ana Profesional",
                "email": "ana@example.com",
                "dni": "30111222",
                "cuil": "20301112229",
                "fch_nacimiento": "1990-01-15",
                "ramas": [rama.pk],
                "password1": "ClaveSegura123",
                "password2": "ClaveSegura123",
            },
            files={"titulo": titulo_pdf_upload()},
        )

        self.assertTrue(form.is_valid(), form.errors)
        psicologo = form.save()
        form.save_auth_user(psicologo)

        self.assertEqual(psicologo.id_estado, estado_activo)
        self.assertTrue(psicologo.titulo)
        self.assertTrue(psicologo.ramas.filter(id_rama=rama, id_estado=estado_activo).exists())
        self.assertTrue(get_user_model().objects.filter(username="30111222").exists())

    def test_psicologo_form_requires_titulo_pdf(self):
        Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        form = PsicologoForm(
            data={
                "nombres": "Ana Profesional",
                "email": "ana@example.com",
                "dni": "30111222",
                "cuil": "20301112229",
                "fch_nacimiento": "1990-01-15",
                "ramas": [Rama.objects.get(dsc_rama="CLINICA").pk],
                "password1": "ClaveSegura123",
                "password2": "ClaveSegura123",
            }
        )

        self.assertFalse(form.is_valid())
        self.assertIn("titulo", form.errors)

    def test_psicologo_form_rejects_non_pdf_titulo(self):
        Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        form = PsicologoForm(
            data={
                "nombres": "Ana Profesional",
                "email": "ana@example.com",
                "dni": "30111222",
                "cuil": "20301112229",
                "fch_nacimiento": "1990-01-15",
                "ramas": [rama.pk],
                "password1": "ClaveSegura123",
                "password2": "ClaveSegura123",
            },
            files={
                "titulo": SimpleUploadedFile(
                    "titulo.txt",
                    b"no es pdf",
                    content_type="text/plain",
                )
            },
        )

        self.assertFalse(form.is_valid())
        self.assertIn("titulo", form.errors)


class PacienteAutoCicloVidaTests(TestCase):
    @staticmethod
    def birth_date_for_age(age):
        today = date.today()
        try:
            return today.replace(year=today.year - age)
        except ValueError:
            return today.replace(year=today.year - age, month=2, day=28)

    def setUp(self):
        self.estado_activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        self.ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        self.grado_estudio = GradoEstudio.objects.create(
            dsc_grado_estudio="SECUNDARIO",
            flg_activo=True,
        )
        for descripcion in (
            "INFANCIA",
            "ADOLESCENCIA",
            "ADULTEZ INICIAL",
            "ADULTEZ MADURA",
            "VEJEZ",
        ):
            CicloVida.objects.get_or_create(
                dsc_ciclo_vida=descripcion,
                defaults={"flg_activo": True},
            )

    def test_paciente_form_assigns_ciclo_vida_according_to_birth_date(self):
        casos = (
            (10, "INFANCIA"),
            (17, "ADOLESCENCIA"),
            (39, "ADULTEZ INICIAL"),
            (59, "ADULTEZ MADURA"),
            (60, "VEJEZ"),
        )

        for indice, (edad, descripcion) in enumerate(casos, start=1):
            dni = 30_000_000 + indice
            form = PacienteForm(
                data={
                    "nombres": f"Paciente {edad}",
                    "email": f"paciente{indice}@example.com",
                    "dni": str(dni),
                    "cuil": f"20{dni:08d}{indice}",
                    "fch_nacimiento": self.birth_date_for_age(edad).isoformat(),
                    "id_ocupacion": self.ocupacion.pk,
                    "id_grado_estudio": self.grado_estudio.pk,
                    "password1": "ClaveSegura123",
                    "password2": "ClaveSegura123",
                }
            )

            with self.subTest(edad=edad, descripcion=descripcion):
                self.assertTrue(form.is_valid(), form.errors)
                paciente = form.save()
                self.assertEqual(paciente.id_estado, self.estado_activo)
                self.assertEqual(paciente.id_ciclo_vida.dsc_ciclo_vida, descripcion)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    CORREO_OFICIAL="notificaciones@menteclara.test",
)
class PacienteCreateViewTests(TestCase):
    @staticmethod
    def birth_date_for_age(age):
        today = date.today()
        try:
            return today.replace(year=today.year - age)
        except ValueError:
            return today.replace(year=today.year - age, month=2, day=28)

    def setUp(self):
        self.staff_user = create_staff_user()
        self.client.force_login(self.staff_user)
        self.estado_activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        self.estado_inactivo = Estado.objects.create(dsc_estado="INACTIVO", flg_activo=True)
        self.estado_pendiente = Estado.objects.create(dsc_estado="PENDIENTE", flg_activo=True)
        self.estado_aprobado = Estado.objects.create(dsc_estado="APROBADO", flg_activo=True)
        self.estado_rechazado = Estado.objects.create(dsc_estado="RECHAZADO", flg_activo=True)
        self.sexo = Sexo.objects.create(dsc_tipo="MASCULINO", flg_activo=True)
        self.estado_civil = TipoCivil.objects.create(dsc_std_civil="SOLTERO", flg_activo=True)
        self.pais = Pais.objects.create(dsc_pais="ARGENTINA", flg_activo=True)
        self.provincia = Provincia.objects.create(dsc_provincia="CORDOBA", flg_activo=True)
        self.localidad = Localidad.objects.create(dsc_localidad="CORDOBA", flg_activo=True)
        self.zona = Zona.objects.create(dsc_zona="CENTRO", flg_activo=True)
        self.ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        self.grado_estudio = GradoEstudio.objects.create(
            dsc_grado_estudio="SECUNDARIO",
            flg_activo=True,
        )
        for descripcion in (
            "INFANCIA",
            "ADOLESCENCIA",
            "ADULTEZ INICIAL",
            "ADULTEZ MADURA",
            "VEJEZ",
        ):
            CicloVida.objects.get_or_create(
                dsc_ciclo_vida=descripcion,
                defaults={"flg_activo": True},
            )

    def create_patient_with_profile(self):
        paciente = Paciente.objects.create(
            nombres="Pedro Paciente",
            email="pedro@example.com",
            dni=32111222,
            cuil=20321112221,
            fch_nacimiento=date(2000, 1, 15),
            id_estado=self.estado_activo,
            id_ocupacion=self.ocupacion,
            id_ciclo_vida=CicloVida.objects.get(dsc_ciclo_vida="ADULTEZ INICIAL"),
            id_grado_estudio=self.grado_estudio,
        )
        DatosPersonales.objects.create(
            paciente=paciente,
            telefono="3515551234",
            domicilio="San Martin 123",
            id_sexo=self.sexo,
            id_std_civil=self.estado_civil,
            id_pais=self.pais,
            id_provincia=self.provincia,
            id_localidad=self.localidad,
            id_zona=self.zona,
        )
        return paciente

    def paciente_payload(self, age=17):
        return {
            "nombres": "Pedro Paciente",
            "email": "pedro@example.com",
            "dni": "32111222",
            "cuil": "20321112221",
            "fch_nacimiento": self.birth_date_for_age(age).isoformat(),
            "id_ocupacion": self.ocupacion.pk,
            "id_grado_estudio": self.grado_estudio.pk,
            "sobre_mi": "Me gustaria empezar terapia para trabajar ansiedad y autoestima.",
            "telefono": "3515551234",
            "domicilio": "San Martin 123",
            "id_sexo": self.sexo.pk,
            "id_std_civil": self.estado_civil.pk,
            "id_pais": self.pais.pk,
            "id_provincia": self.provincia.pk,
            "id_localidad": self.localidad.pk,
            "id_zona": self.zona.pk,
            "password1": "ClaveSegura123",
            "password2": "ClaveSegura123",
        }

    def create_solicitud(self, age=17):
        response = self.client.post(
            reverse("usuario:paciente_create"),
            data=self.paciente_payload(age=age),
        )

        if response.status_code != 302:
            self.fail(
                f"Form errors: {response.context['form'].errors}; "
                f"datos_form errors: {response.context['datos_form'].errors}"
            )
        return response

    def test_create_paciente_request_shows_success_page(self):
        response = self.create_solicitud(age=17)

        self.assertRedirects(response, reverse("usuario:paciente_solicitud_enviada"))

        success_response = self.client.get(reverse("usuario:paciente_solicitud_enviada"))
        self.assertContains(success_response, "Solicitud enviada exitosamente")
        self.assertContains(success_response, "En menos de 24 hs se te aprobará el perfil")
        self.assertContains(success_response, "pedro@example.com")

        solicitud = PacientePendiente.objects.get(dni=32111222)
        self.assertEqual(solicitud.estado, PacientePendiente.ESTADO_PENDIENTE)
        self.assertEqual(solicitud.id_ciclo_vida.dsc_ciclo_vida, "ADOLESCENCIA")
        self.assertEqual(
            solicitud.sobre_mi,
            "Me gustaria empezar terapia para trabajar ansiedad y autoestima.",
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["pedro@example.com"])
        self.assertIn("tu solicitud está siendo analizada".lower(), mail.outbox[0].alternatives[0][0].lower())
        self.assertFalse(Paciente.objects.filter(dni=32111222).exists())
        self.assertFalse(get_user_model().objects.filter(username="32111222").exists())

    def test_confirm_pending_paciente_creates_real_paciente(self):
        self.create_solicitud(age=17)
        solicitud = PacientePendiente.objects.get(dni=32111222)

        response = self.client.post(
            reverse("usuario:paciente_pendiente_confirmar", args=[solicitud.pk])
        )

        self.assertRedirects(response, reverse("usuario:paciente_pendiente_list"))

        solicitud.refresh_from_db()
        paciente = Paciente.objects.get(dni=32111222)
        self.assertEqual(solicitud.estado, PacientePendiente.ESTADO_APROBADO)
        self.assertEqual(solicitud.paciente, paciente)
        self.assertEqual(paciente.id_estado, self.estado_activo)
        self.assertEqual(paciente.id_ciclo_vida.dsc_ciclo_vida, "ADOLESCENCIA")
        self.assertEqual(
            paciente.sobre_mi,
            "Me gustaria empezar terapia para trabajar ansiedad y autoestima.",
        )
        self.assertTrue(DatosPersonales.objects.filter(paciente=paciente).exists())
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[-1].to, ["pedro@example.com"])
        self.assertIn("tu perfil ya fue aprobado".lower(), mail.outbox[-1].alternatives[0][0].lower())

        user = get_user_model().objects.get(username="32111222")
        self.assertEqual(user.email, "pedro@example.com")
        self.assertTrue(user.check_password("ClaveSegura123"))
        self.assertEqual(authenticate(username="32111222", password="ClaveSegura123"), user)

    def test_reject_pending_paciente_does_not_create_real_paciente(self):
        self.create_solicitud(age=17)
        solicitud = PacientePendiente.objects.get(dni=32111222)

        form_response = self.client.get(
            reverse("usuario:paciente_pendiente_rechazar", args=[solicitud.pk])
        )

        self.assertEqual(form_response.status_code, 200)
        self.assertContains(form_response, "Motivo del rechazo")

        response = self.client.post(
            reverse("usuario:paciente_pendiente_rechazar", args=[solicitud.pk]),
            {"observacion_rechazo": "No cumple con los datos requeridos para aprobar la solicitud."},
        )

        self.assertRedirects(response, reverse("usuario:paciente_pendiente_list"))
        solicitud.refresh_from_db()
        self.assertEqual(solicitud.estado, PacientePendiente.ESTADO_RECHAZADO)
        self.assertEqual(
            solicitud.observacion_rechazo,
            "No cumple con los datos requeridos para aprobar la solicitud.",
        )
        self.assertFalse(Paciente.objects.filter(dni=32111222).exists())
        self.assertFalse(get_user_model().objects.filter(username="32111222").exists())

        detail_response = self.client.get(
            reverse("usuario:paciente_pendiente_detail", args=[solicitud.pk])
        )
        self.assertContains(detail_response, "Ver observacion")
        self.assertContains(
            detail_response,
            "No cumple con los datos requeridos para aprobar la solicitud.",
        )

    def test_paciente_list_shows_view_profile_action(self):
        paciente = self.create_patient_with_profile()

        response = self.client.get(reverse("usuario:paciente_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ver ficha")
        self.assertContains(response, reverse("usuario:paciente_detail", args=[paciente.pk]))

    def test_paciente_detail_displays_full_profile(self):
        paciente = self.create_patient_with_profile()

        response = self.client.get(reverse("usuario:paciente_detail", args=[paciente.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "paciente/paciente_detail.html")
        self.assertContains(response, "Paciente Pedro Paciente")
        self.assertContains(response, "Foto de perfil de Pedro Paciente")
        self.assertContains(response, "pedro@example.com")
        self.assertContains(response, "3515551234")
        self.assertContains(response, "San Martin 123")
        self.assertContains(response, "ESTUDIANTE")
        self.assertContains(response, "ADULTEZ INICIAL")

    def test_paciente_mi_perfil_redirects_to_logged_patient_detail(self):
        paciente = self.create_patient_with_profile()
        user = get_user_model().objects.create_user(
            username=str(paciente.dni),
            email=paciente.email,
            password="ClaveSegura123",
        )
        self.client.force_login(user)

        response = self.client.get(reverse("usuario:paciente_mi_perfil"))

        self.assertRedirects(response, reverse("usuario:paciente_detail", args=[paciente.pk]))

    def test_paciente_confirm_delete_uses_inactivation_copy(self):
        paciente = self.create_patient_with_profile()

        response = self.client.get(reverse("usuario:paciente_delete", args=[paciente.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Inactivar paciente")
        self.assertContains(response, "dar de baja")
        self.assertContains(response, "Inactivar")

    def test_paciente_delete_sets_inactive_state(self):
        paciente = self.create_patient_with_profile()

        response = self.client.post(reverse("usuario:paciente_delete", args=[paciente.pk]))

        self.assertRedirects(response, reverse("usuario:paciente_list"))
        paciente.refresh_from_db()
        self.assertEqual(paciente.id_estado, self.estado_inactivo)

    def test_paciente_list_shows_activate_action_for_inactive_records(self):
        paciente = self.create_patient_with_profile()
        paciente.id_estado = self.estado_inactivo
        paciente.save(update_fields=["id_estado"])

        response = self.client.get(reverse("usuario:paciente_list"))

        self.assertContains(response, reverse("usuario:paciente_delete", args=[paciente.pk]))
        self.assertContains(response, "Activar")

    def test_paciente_confirm_delete_uses_activation_copy_for_inactive_patient(self):
        paciente = self.create_patient_with_profile()
        paciente.id_estado = self.estado_inactivo
        paciente.save(update_fields=["id_estado"])

        response = self.client.get(reverse("usuario:paciente_delete", args=[paciente.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Activar paciente")
        self.assertContains(response, "volver a activar")

    def test_paciente_delete_reactivates_inactive_state(self):
        paciente = self.create_patient_with_profile()
        paciente.id_estado = self.estado_inactivo
        paciente.save(update_fields=["id_estado"])

        response = self.client.post(reverse("usuario:paciente_delete", args=[paciente.pk]))

        self.assertRedirects(response, reverse("usuario:paciente_list"))
        paciente.refresh_from_db()
        self.assertEqual(paciente.id_estado, self.estado_activo)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    CORREO_OFICIAL="notificaciones@menteclara.test",
)
class PacientePsychologistSectionsTests(TestCase):
    def setUp(self):
        self.estado_activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        self.estado_inactivo = Estado.objects.create(dsc_estado="INACTIVO", flg_activo=True)
        self.estado_pendiente = Estado.objects.create(dsc_estado="PENDIENTE", flg_activo=True)
        self.estado_aprobado = Estado.objects.create(dsc_estado="APROBADO", flg_activo=True)
        self.estado_rechazado = Estado.objects.create(dsc_estado="RECHAZADO", flg_activo=True)
        self.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        self.rama_secundaria = Rama.objects.create(dsc_rama="INFANTIL", flg_activo=True)
        self.pais = Pais.objects.create(dsc_pais="ARGENTINA", flg_activo=True)
        self.provincia = Provincia.objects.create(dsc_provincia="CORDOBA", flg_activo=True)
        self.localidad = Localidad.objects.create(dsc_localidad="CORDOBA", flg_activo=True)
        self.zona = Zona.objects.create(dsc_zona="CENTRO", flg_activo=True)
        self.idioma_es = Idioma.objects.create(dsc_idioma="ESPANOL", flg_activo=True)
        self.idioma_en = Idioma.objects.create(dsc_idioma="INGLES", flg_activo=True)
        self.ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        self.grado_estudio = GradoEstudio.objects.create(
            dsc_grado_estudio="SECUNDARIO",
            flg_activo=True,
        )
        self.ciclo_vida = CicloVida.objects.create(
            dsc_ciclo_vida="ADULTEZ INICIAL",
            flg_activo=True,
        )

        self.paciente = Paciente.objects.create(
            nombres="Paula Paciente",
            email="paula@example.com",
            dni=33111222,
            cuil=20331112220,
            fch_nacimiento=date(1998, 4, 20),
            id_estado=self.estado_activo,
            id_ocupacion=self.ocupacion,
            id_ciclo_vida=self.ciclo_vida,
            id_grado_estudio=self.grado_estudio,
        )
        self.user = get_user_model().objects.create_user(
            username=str(self.paciente.dni),
            email=self.paciente.email,
            password="ClaveSegura123",
        )

        self.psicologo_activo = Psicologo.objects.create(
            nombres="Laura Psicologa",
            email="laura@example.com",
            dni=31111222,
            cuil=20311112229,
            fch_nacimiento=date(1988, 6, 10),
            id_estado=self.estado_activo,
            id_rama=self.rama,
            titulo="psicologos/titulos/test.pdf",
        )
        self.psicologo_virtual = Psicologo.objects.create(
            nombres="Sofia Virtual",
            email="sofia@example.com",
            dni=32111222,
            cuil=20321112229,
            fch_nacimiento=date(1990, 8, 11),
            id_estado=self.estado_activo,
            id_rama=self.rama,
            titulo="psicologos/titulos/test3.pdf",
        )
        self.psicologo_inactivo = Psicologo.objects.create(
            nombres="Mario Inactivo",
            email="mario@example.com",
            dni=30111222,
            cuil=20301112229,
            fch_nacimiento=date(1985, 2, 14),
            id_estado=self.estado_inactivo,
            id_rama=self.rama,
            titulo="psicologos/titulos/test2.pdf",
        )
        PsicologoOficina.objects.create(
            id_psicologo=self.psicologo_activo,
            domicilio="San Martin 123",
            telefono="3515551234",
            id_pais=self.pais,
            id_provincia=self.provincia,
            id_localidad=self.localidad,
            id_zona=self.zona,
            id_estado=self.estado_activo,
        )
        PsicologoIdioma.objects.create(
            id_psicologo=self.psicologo_activo,
            id_idioma=self.idioma_es,
            id_estado=self.estado_activo,
        )
        PsicologoIdioma.objects.create(
            id_psicologo=self.psicologo_activo,
            id_idioma=self.idioma_en,
            id_estado=self.estado_activo,
        )
        PsicologoIdioma.objects.create(
            id_psicologo=self.psicologo_virtual,
            id_idioma=self.idioma_es,
            id_estado=self.estado_activo,
        )
        PsicologoRama.objects.create(
            id_psicologo=self.psicologo_activo,
            id_rama=self.rama_secundaria,
            valor_sesion=0,
            id_estado=self.estado_activo,
        )

        self.client.force_login(self.user)

    def test_mis_psicologos_page_shows_professional_empty_state(self):
        response = self.client.get(reverse("usuario:paciente_mis_psicologos"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "paciente/mis_psicologos.html")
        self.assertContains(response, "Tu equipo terapeutico activo, en un solo lugar.")
        self.assertContains(response, "Aun no tienes psicologos vinculados.")
        self.assertContains(response, reverse("usuario:paciente_encontrar_psicologo"))

    def test_encontrar_psicologo_lists_only_active_psychologists(self):
        response = self.client.get(reverse("usuario:paciente_encontrar_psicologo"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "paciente/encontrar_psicologo.html")
        self.assertContains(response, "Encuentra un profesional activo que encaje contigo.")
        self.assertContains(response, self.psicologo_activo.nombres)
        self.assertContains(response, self.psicologo_virtual.nombres)
        self.assertContains(response, self.psicologo_activo.id_rama.dsc_rama)
        self.assertContains(response, reverse("usuario:psicologo_detail", args=[self.psicologo_activo.pk]))
        self.assertContains(response, "Quiero que sea mi psicólogo")
        self.assertContains(response, "Sesiones virtuales y presenciales")
        self.assertContains(response, "Sesiones virtuales")
        self.assertContains(response, self.idioma_es.dsc_idioma)
        self.assertContains(response, self.idioma_en.dsc_idioma)
        self.assertNotContains(response, self.psicologo_inactivo.nombres)
        self.assertNotContains(response, "modern-table")

    def test_encontrar_psicologo_filters_by_query(self):
        response = self.client.get(
            reverse("usuario:paciente_encontrar_psicologo"),
            {"q": "Laura"},
        )

        self.assertContains(response, self.psicologo_activo.nombres)
        self.assertNotContains(response, self.psicologo_inactivo.nombres)
        self.assertContains(response, 'value="Laura"', html=False)

    def test_encontrar_psicologo_filters_by_modalidad_presencial(self):
        response = self.client.get(
            reverse("usuario:paciente_encontrar_psicologo"),
            {"modalidad": "presencial"},
        )

        self.assertContains(response, self.psicologo_activo.nombres)
        self.assertNotContains(response, self.psicologo_virtual.nombres)

    def test_encontrar_psicologo_filters_by_provincia(self):
        response = self.client.get(
            reverse("usuario:paciente_encontrar_psicologo"),
            {"provincia": str(self.provincia.pk)},
        )

        self.assertContains(response, self.psicologo_activo.nombres)
        self.assertNotContains(response, self.psicologo_virtual.nombres)

    def test_patient_psicologo_detail_shows_profile_with_cta(self):
        response = self.client.get(
            reverse("usuario:psicologo_detail", args=[self.psicologo_activo.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Foto de Laura Psicologa")
        self.assertContains(response, "Quiero que sea mi psicólogo")
        self.assertContains(response, "Online y presencial")
        self.assertContains(response, "Especialista en clinica, infantil")
        self.assertContains(response, self.idioma_en.dsc_idioma)
        self.assertContains(
            response,
            f"{self.provincia.dsc_provincia}, {self.localidad.dsc_localidad}",
        )
        self.assertNotContains(response, self.psicologo_activo.email)
        self.assertNotContains(response, "3515551234")
        self.assertNotContains(response, "Ver titulo PDF")

    def test_patient_can_send_psychologist_request_and_email_is_sent(self):
        response = self.client.post(
            reverse("usuario:paciente_solicitar_psicologo", args=[self.psicologo_activo.pk]),
            {"next": reverse("usuario:paciente_encontrar_psicologo")},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Solicitud enviada.")

        relacion = PsicologoPacientePendiente.objects.get(
            id_psicologo=self.psicologo_activo,
            id_paciente=self.paciente,
        )
        self.assertEqual(relacion.estado, PsicologoPacientePendiente.ESTADO_PENDIENTE)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.psicologo_activo.email])
        self.assertIn("nueva solicitud", mail.outbox[0].alternatives[0][0].lower())
        self.assertIn(self.paciente.nombres.lower(), mail.outbox[0].alternatives[0][0].lower())

    def test_pending_request_changes_button_copy_in_list_and_detail(self):
        PsicologoPacientePendiente.objects.create(
            id_psicologo=self.psicologo_activo,
            id_paciente=self.paciente,
            estado=PsicologoPacientePendiente.ESTADO_PENDIENTE,
        )

        response_list = self.client.get(reverse("usuario:paciente_encontrar_psicologo"))
        response_detail = self.client.get(
            reverse("usuario:psicologo_detail", args=[self.psicologo_activo.pk])
        )

        self.assertContains(response_list, "Solicitud enviada")
        self.assertContains(response_detail, "Solicitud enviada")
        self.assertNotContains(response_detail, "Ya es mi psicólogo")

    def test_approved_request_changes_button_copy_and_shows_in_mis_psicologos(self):
        PsicologoPacientePendiente.objects.create(
            id_psicologo=self.psicologo_activo,
            id_paciente=self.paciente,
            estado=PsicologoPacientePendiente.ESTADO_APROBADO,
        )
        PsicologoPaciente.objects.create(
            id_psicologo=self.psicologo_activo,
            id_paciente=self.paciente,
            fecha_inicio=timezone.now(),
            id_estado=self.estado_activo,
        )

        response_list = self.client.get(reverse("usuario:paciente_encontrar_psicologo"))
        response_detail = self.client.get(
            reverse("usuario:psicologo_detail", args=[self.psicologo_activo.pk])
        )
        response_mis_psicologos = self.client.get(reverse("usuario:paciente_mis_psicologos"))

        self.assertContains(response_list, "Ya es mi psicólogo")
        self.assertContains(response_detail, "Ya es mi psicólogo")
        self.assertContains(response_mis_psicologos, self.psicologo_activo.nombres)
        self.assertContains(response_mis_psicologos, "Vinculo activo")
        self.assertContains(response_mis_psicologos, "Ir al chat")
        self.assertContains(response_mis_psicologos, "Foto de Laura Psicologa")
        self.assertNotContains(response_mis_psicologos, "Aun no tienes psicologos vinculados.")

    def test_active_relation_prevents_new_request_and_keeps_approved_copy(self):
        PsicologoPaciente.objects.create(
            id_psicologo=self.psicologo_activo,
            id_paciente=self.paciente,
            fecha_inicio=timezone.now(),
            id_estado=self.estado_activo,
        )

        response = self.client.post(
            reverse("usuario:paciente_solicitar_psicologo", args=[self.psicologo_activo.pk]),
            {"next": reverse("usuario:paciente_encontrar_psicologo")},
            follow=True,
        )
        response_detail = self.client.get(
            reverse("usuario:psicologo_detail", args=[self.psicologo_activo.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Este profesional ya es tu psicologo.")
        self.assertContains(response_detail, 'class="psy-cta is-approved"', html=False)
        self.assertFalse(
            PsicologoPacientePendiente.objects.filter(
                id_psicologo=self.psicologo_activo,
                id_paciente=self.paciente,
            ).exists()
        )

    def test_inactive_relation_shows_request_button_again_and_allows_new_submission(self):
        PsicologoPacientePendiente.objects.create(
            id_psicologo=self.psicologo_activo,
            id_paciente=self.paciente,
            estado=PsicologoPacientePendiente.ESTADO_APROBADO,
        )
        PsicologoPaciente.objects.create(
            id_psicologo=self.psicologo_activo,
            id_paciente=self.paciente,
            fecha_inicio=timezone.now() - timezone.timedelta(days=10),
            fecha_fin=timezone.now(),
            id_estado=self.estado_inactivo,
        )

        response_list = self.client.get(reverse("usuario:paciente_encontrar_psicologo"))
        response_detail = self.client.get(
            reverse("usuario:psicologo_detail", args=[self.psicologo_activo.pk])
        )

        self.assertContains(response_list, 'class="fp-card-cta request-button"', html=False)
        self.assertNotContains(response_list, "Ya es mi psicÃ³logo")
        self.assertContains(response_detail, 'class="psy-cta"', html=False)
        self.assertNotContains(response_detail, "Ya es mi psicÃ³logo")

        response_post = self.client.post(
            reverse("usuario:paciente_solicitar_psicologo", args=[self.psicologo_activo.pk]),
            {"next": reverse("usuario:paciente_encontrar_psicologo")},
            follow=True,
        )

        self.assertEqual(response_post.status_code, 200)
        self.assertContains(response_post, "Solicitud enviada.")
        self.assertEqual(
            PsicologoPacientePendiente.objects.filter(
                id_psicologo=self.psicologo_activo,
                id_paciente=self.paciente,
            ).count(),
            2,
        )
        nueva_relacion = (
            PsicologoPacientePendiente.objects.filter(
                id_psicologo=self.psicologo_activo,
                id_paciente=self.paciente,
            )
            .order_by("-fecha_hora", "-id_psicologo_paciente_pendiente")
            .first()
        )
        self.assertEqual(
            nueva_relacion.estado,
            PsicologoPacientePendiente.ESTADO_PENDIENTE,
        )

    def test_rejected_request_allows_resubmission(self):
        relacion = PsicologoPacientePendiente.objects.create(
            id_psicologo=self.psicologo_activo,
            id_paciente=self.paciente,
            estado=PsicologoPacientePendiente.ESTADO_RECHAZADO,
        )

        response_before = self.client.get(
            reverse("usuario:psicologo_detail", args=[self.psicologo_activo.pk])
        )
        self.assertContains(response_before, "Quiero que sea mi psicólogo")

        response = self.client.post(
            reverse("usuario:paciente_solicitar_psicologo", args=[self.psicologo_activo.pk]),
            {"next": reverse("usuario:psicologo_detail", args=[self.psicologo_activo.pk])},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        relacion.refresh_from_db()
        self.assertEqual(relacion.estado, PsicologoPacientePendiente.ESTADO_RECHAZADO)
        self.assertEqual(
            PsicologoPacientePendiente.objects.filter(
                id_psicologo=self.psicologo_activo,
                id_paciente=self.paciente,
            ).count(),
            2,
        )
        nueva_relacion = (
            PsicologoPacientePendiente.objects.filter(
                id_psicologo=self.psicologo_activo,
                id_paciente=self.paciente,
            )
            .order_by("-fecha_hora", "-id_psicologo_paciente_pendiente")
            .first()
        )
        self.assertNotEqual(nueva_relacion.pk, relacion.pk)
        self.assertEqual(
            nueva_relacion.estado,
            PsicologoPacientePendiente.ESTADO_PENDIENTE,
        )
        self.assertContains(response, "Solicitud enviada.")

    def test_patient_sees_answer_notifications_outside_dashboard(self):
        PsicologoPacientePendiente.objects.create(
            id_psicologo=self.psicologo_activo,
            id_paciente=self.paciente,
            estado=PsicologoPacientePendiente.ESTADO_RECHAZADO,
        )

        response = self.client.get(reverse("usuario:paciente_mis_psicologos"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Notificaciones")
        self.assertContains(response, 'data-psy-bell-toggle', html=False)
        self.assertContains(response, "Mensajes nuevos")
        self.assertContains(response, 'class="fa-regular fa-bell"', html=False)
        self.assertContains(response, 'class="psy-bell-badge"', html=False)
        self.assertContains(response, self.psicologo_activo.nombres)
        self.assertContains(response, "Rechazo tu solicitud")

    def test_patient_sees_chat_notifications_outside_dashboard(self):
        PsicologoPaciente.objects.create(
            id_psicologo=self.psicologo_activo,
            id_paciente=self.paciente,
            id_estado=self.estado_activo,
            fecha_inicio=timezone.now(),
        )
        conversation = ChatConversation.ensure_for_pair(
            psicologo=self.psicologo_activo,
            paciente=self.paciente,
        )
        ChatMessage.objects.create(
            id_conversation=conversation,
            sender_user=get_user_model().objects.create_user(
                username=str(self.psicologo_activo.dni),
                email=self.psicologo_activo.email,
                password="ClaveSegura123",
            ),
            contenido="Te escribi para coordinar la primera sesion",
        )

        response = self.client.get(reverse("usuario:paciente_mis_psicologos"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Mensajes nuevos")
        self.assertContains(response, 'data-chat-shortcut', html=False)
        self.assertContains(response, 'data-chat-badge', html=False)
        self.assertContains(response, self.psicologo_activo.nombres)
        self.assertContains(response, "Te escribi para coordinar")

    def test_patient_notifications_can_be_marked_as_read(self):
        PsicologoPacientePendiente.objects.create(
            id_psicologo=self.psicologo_activo,
            id_paciente=self.paciente,
            estado=PsicologoPacientePendiente.ESTADO_APROBADO,
        )

        response_before = self.client.get(reverse("usuario:paciente_mis_psicologos"))
        self.assertContains(response_before, 'class="psy-bell-badge"', html=False)

        mark_response = self.client.post(reverse("usuario:paciente_notificaciones_read"))
        self.assertEqual(mark_response.status_code, 200)

        response_after = self.client.get(reverse("usuario:paciente_mis_psicologos"))
        self.assertNotContains(response_after, 'class="psy-bell-badge"', html=False)


@override_settings(STORAGES=TEST_STORAGES)
@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    CORREO_OFICIAL="notificaciones@menteclara.test",
)
class PsicologoCreateViewTests(TestCase):
    def setUp(self):
        self.staff_user = create_staff_user()
        self.client.force_login(self.staff_user)
        self.estado_activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        self.estado_inactivo = Estado.objects.create(dsc_estado="INACTIVO", flg_activo=True)
        self.estado_pendiente = Estado.objects.create(dsc_estado="PENDIENTE", flg_activo=True)
        self.estado_aprobado = Estado.objects.create(dsc_estado="APROBADO", flg_activo=True)
        self.estado_rechazado = Estado.objects.create(dsc_estado="RECHAZADO", flg_activo=True)
        self.sexo = Sexo.objects.create(dsc_tipo="FEMENINO", flg_activo=True)
        self.estado_civil = TipoCivil.objects.create(dsc_std_civil="SOLTERO", flg_activo=True)
        self.pais = Pais.objects.create(dsc_pais="ARGENTINA", flg_activo=True)
        self.provincia = Provincia.objects.create(dsc_provincia="CORDOBA", flg_activo=True)
        self.localidad = Localidad.objects.create(dsc_localidad="CORDOBA", flg_activo=True)
        self.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        self.rama_secundaria = Rama.objects.create(dsc_rama="INFANTIL", flg_activo=True)
        self.rama_terciaria = Rama.objects.create(dsc_rama="PAREJA", flg_activo=True)
        self.zona = Zona.objects.create(dsc_zona="CENTRO", flg_activo=True)

    def psicologo_payload(self, include_titulo=True, include_foto=False):
        payload = {
            "nombres": "Laura Psicologa",
            "email": "laura@example.com",
            "dni": "31111222",
            "cuil": "20311112229",
            "fch_nacimiento": "1988-06-10",
            "ramas": [self.rama.pk, self.rama_secundaria.pk],
            "telefono": "3515551234",
            "domicilio": "San Martin 123",
            "id_sexo": self.sexo.pk,
            "id_std_civil": self.estado_civil.pk,
            "id_pais": self.pais.pk,
            "id_provincia": self.provincia.pk,
            "id_localidad": self.localidad.pk,
            "id_zona": self.zona.pk,
            "password1": "ClaveSegura123",
            "password2": "ClaveSegura123",
        }
        if include_titulo:
            payload["titulo"] = titulo_pdf_upload()
        if include_foto:
            payload["foto"] = foto_upload()
        return payload

    def create_solicitud(self, include_foto=False):
        response = self.client.post(
            reverse("usuario:psicologo_create"),
            data=self.psicologo_payload(include_foto=include_foto),
        )

        if response.status_code != 302:
            self.fail(
                f"Form errors: {response.context['form'].errors}; "
                f"datos_form errors: {response.context['datos_form'].errors}"
            )
        return response

    def create_psicologo_aprobado(self):
        self.create_solicitud()
        solicitud = PsicologoPendiente.objects.get(dni=31111222)
        self.client.post(reverse("usuario:psicologo_pendiente_confirmar", args=[solicitud.pk]))
        return Psicologo.objects.get(dni=31111222)

    def psicologo_update_payload(self, psicologo, ramas):
        datos = psicologo.datos_personales_rel
        return {
            "nombres": psicologo.nombres,
            "email": psicologo.email,
            "dni": str(psicologo.dni),
            "cuil": str(psicologo.cuil),
            "fch_nacimiento": psicologo.fch_nacimiento.isoformat(),
            "ramas": ramas,
            "sobre_mi": psicologo.sobre_mi,
            "telefono": datos.telefono,
            "domicilio": datos.domicilio,
            "id_sexo": datos.id_sexo_id,
            "id_std_civil": datos.id_std_civil_id,
            "id_pais": datos.id_pais_id,
            "id_provincia": datos.id_provincia_id,
            "id_localidad": datos.id_localidad_id,
            "id_zona": datos.id_zona_id,
            "password1": "",
            "password2": "",
        }

    def test_create_psicologo_request_shows_success_page(self):
        response = self.create_solicitud()
        self.assertRedirects(response, reverse("usuario:psicologo_solicitud_enviada"))

        success_response = self.client.get(reverse("usuario:psicologo_solicitud_enviada"))
        self.assertContains(success_response, "Solicitud enviada exitosamente")
        self.assertContains(success_response, "En menos de 24 hs se te aprobará el perfil")
        self.assertContains(success_response, "laura@example.com")
        self.assertContains(success_response, reverse("home"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["laura@example.com"])
        self.assertIn("tu solicitud está siendo analizada".lower(), mail.outbox[0].alternatives[0][0].lower())

        solicitud = PsicologoPendiente.objects.get(dni=31111222)
        self.assertEqual(solicitud.estado, PsicologoPendiente.ESTADO_PENDIENTE)
        self.assertEqual(solicitud.id_rama, self.rama)
        self.assertEqual(
            list(
                solicitud.ramas_pendientes.order_by("id_psico_pend_rama").values_list(
                    "id_rama_id", flat=True
                )
            ),
            [self.rama.pk, self.rama_secundaria.pk],
        )
        self.assertTrue(solicitud.titulo)
        self.assertFalse(solicitud.foto)
        self.assertNotEqual(solicitud.password_hash, "ClaveSegura123")
        self.assertFalse(Psicologo.objects.filter(dni=31111222).exists())
        self.assertFalse(get_user_model().objects.filter(username="31111222").exists())

    def test_confirm_pending_psicologo_creates_real_psicologo(self):
        self.create_solicitud()
        solicitud = PsicologoPendiente.objects.get(dni=31111222)

        response = self.client.post(
            reverse("usuario:psicologo_pendiente_confirmar", args=[solicitud.pk])
        )

        self.assertRedirects(response, reverse("usuario:psicologo_pendiente_list"))

        solicitud.refresh_from_db()
        psicologo = Psicologo.objects.get(dni=31111222)
        self.assertEqual(solicitud.estado, PsicologoPendiente.ESTADO_APROBADO)
        self.assertEqual(solicitud.psicologo, psicologo)
        self.assertEqual(psicologo.id_estado, self.estado_activo)
        self.assertTrue(psicologo.titulo)
        self.assertFalse(psicologo.foto)
        self.assertTrue(DatosPersonales.objects.filter(psicologo=psicologo).exists())
        self.assertEqual(psicologo.ramas.count(), 2)
        self.assertTrue(psicologo.ramas.filter(id_rama=self.rama).exists())
        self.assertTrue(psicologo.ramas.filter(id_rama=self.rama_secundaria).exists())
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[-1].to, ["laura@example.com"])
        self.assertIn("tu perfil ya fue aprobado".lower(), mail.outbox[-1].alternatives[0][0].lower())

        user = get_user_model().objects.get(username="31111222")
        self.assertEqual(user.email, "laura@example.com")
        self.assertTrue(user.check_password("ClaveSegura123"))
        self.assertEqual(authenticate(username="31111222", password="ClaveSegura123"), user)

    def test_reject_pending_psicologo_does_not_create_real_psicologo(self):
        self.create_solicitud()
        solicitud = PsicologoPendiente.objects.get(dni=31111222)

        form_response = self.client.get(
            reverse("usuario:psicologo_pendiente_rechazar", args=[solicitud.pk])
        )

        self.assertEqual(form_response.status_code, 200)
        self.assertContains(form_response, "Motivo del rechazo")

        response = self.client.post(
            reverse("usuario:psicologo_pendiente_rechazar", args=[solicitud.pk]),
            {"observacion_rechazo": "La documentacion enviada no es suficiente para validar el alta."},
        )

        self.assertRedirects(response, reverse("usuario:psicologo_pendiente_list"))
        solicitud.refresh_from_db()
        self.assertEqual(solicitud.estado, PsicologoPendiente.ESTADO_RECHAZADO)
        self.assertEqual(
            solicitud.observacion_rechazo,
            "La documentacion enviada no es suficiente para validar el alta.",
        )
        self.assertFalse(Psicologo.objects.filter(dni=31111222).exists())
        self.assertFalse(get_user_model().objects.filter(username="31111222").exists())

        detail_response = self.client.get(
            reverse("usuario:psicologo_pendiente_detail", args=[solicitud.pk])
        )
        self.assertContains(detail_response, "Ver observacion")
        self.assertContains(
            detail_response,
            "La documentacion enviada no es suficiente para validar el alta.",
        )

    def test_create_psicologo_without_titulo_does_not_submit(self):
        response = self.client.post(
            reverse("usuario:psicologo_create"),
            data=self.psicologo_payload(include_titulo=False),
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Psicologo.objects.filter(dni=31111222).exists())
        self.assertFalse(PsicologoPendiente.objects.filter(dni=31111222).exists())
        self.assertIn("titulo", response.context["form"].errors)

    def test_create_form_uses_rama_checkboxes_and_hides_valor_sesion(self):
        response = self.client.get(reverse("usuario:psicologo_create"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'type="checkbox"', html=False)
        self.assertContains(response, self.rama.dsc_rama)
        self.assertContains(response, self.rama_secundaria.dsc_rama)
        self.assertNotContains(response, 'name="valor_sesion"', html=False)

    def test_update_form_uses_rama_checkboxes_and_hides_valor_sesion(self):
        psicologo = self.create_psicologo_aprobado()

        response = self.client.get(reverse("usuario:psicologo_update", args=[psicologo.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'type="checkbox"', html=False)
        self.assertContains(response, self.rama.dsc_rama)
        self.assertContains(response, self.rama_secundaria.dsc_rama)
        self.assertNotContains(response, 'name="valor_sesion"', html=False)

    def test_update_psicologo_creates_new_active_rama_when_selected(self):
        psicologo = self.create_psicologo_aprobado()

        response = self.client.post(
            reverse("usuario:psicologo_update", args=[psicologo.pk]),
            data=self.psicologo_update_payload(
                psicologo,
                [self.rama.pk, self.rama_secundaria.pk, self.rama_terciaria.pk],
            ),
        )

        self.assertRedirects(response, reverse("usuario:psicologo_list"))
        psicologo.refresh_from_db()
        self.assertTrue(psicologo.ramas.filter(id_rama=self.rama_terciaria).exists())
        self.assertEqual(
            psicologo.ramas.get(id_rama=self.rama_terciaria).id_estado,
            self.estado_activo,
        )

    def test_update_psicologo_inactivates_unchecked_rama(self):
        psicologo = self.create_psicologo_aprobado()

        response = self.client.post(
            reverse("usuario:psicologo_update", args=[psicologo.pk]),
            data=self.psicologo_update_payload(psicologo, [self.rama.pk]),
        )

        self.assertRedirects(response, reverse("usuario:psicologo_list"))
        psicologo.refresh_from_db()
        self.assertEqual(
            psicologo.ramas.get(id_rama=self.rama_secundaria).id_estado,
            self.estado_inactivo,
        )

    def test_update_psicologo_reactivates_existing_inactive_rama_without_duplicate(self):
        psicologo = self.create_psicologo_aprobado()
        rama_relacion = psicologo.ramas.get(id_rama=self.rama_secundaria)
        rama_relacion.id_estado = self.estado_inactivo
        rama_relacion.save(update_fields=["id_estado"])

        response = self.client.post(
            reverse("usuario:psicologo_update", args=[psicologo.pk]),
            data=self.psicologo_update_payload(
                psicologo,
                [self.rama.pk, self.rama_secundaria.pk],
            ),
        )

        self.assertRedirects(response, reverse("usuario:psicologo_list"))
        psicologo.refresh_from_db()
        self.assertEqual(psicologo.ramas.filter(id_rama=self.rama_secundaria).count(), 1)
        self.assertEqual(
            psicologo.ramas.get(id_rama=self.rama_secundaria).id_estado,
            self.estado_activo,
        )

    def test_pending_psicologo_list_uses_review_template(self):
        response = self.client.get(reverse("usuario:psicologo_pendiente_list"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "psicologo/psicologo_pendiente.html")
        self.assertContains(response, "Solicitudes de Psicologos")

    def test_pending_psicologo_list_shows_view_profile_action(self):
        self.create_solicitud()
        solicitud = PsicologoPendiente.objects.get(dni=31111222)

        response = self.client.get(reverse("usuario:psicologo_pendiente_list"))

        self.assertContains(
            response,
            reverse("usuario:psicologo_pendiente_detail", args=[solicitud.pk]),
        )
        self.assertContains(response, "Ver ficha")
        self.assertContains(response, "Aprobar")

    def test_pending_psicologo_detail_displays_full_profile(self):
        self.create_solicitud(include_foto=True)
        solicitud = PsicologoPendiente.objects.get(dni=31111222)

        response = self.client.get(reverse("usuario:psicologo_pendiente_detail", args=[solicitud.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "psicologo/psicologo_pendiente_detail.html")
        self.assertContains(response, "Solicitud de Laura Psicologa")
        self.assertContains(response, "Foto de perfil de Laura Psicologa")
        self.assertContains(response, "laura@example.com")
        self.assertContains(response, "3515551234")
        self.assertContains(response, "San Martin 123")
        self.assertContains(response, "CLINICA")
        self.assertContains(response, "INFANTIL")
        self.assertContains(response, "Abrir PDF adjunto")
    def test_psicologo_list_shows_complete_data_and_view_profile_action(self):
        self.create_solicitud(include_foto=True)
        solicitud = PsicologoPendiente.objects.get(dni=31111222)
        self.client.post(reverse("usuario:psicologo_pendiente_confirmar", args=[solicitud.pk]))
        psicologo = Psicologo.objects.get(dni=31111222)

        response = self.client.get(reverse("usuario:psicologo_list"))

        self.assertContains(response, "Laura Psicologa")
        self.assertContains(response, "3515551234")
        self.assertContains(response, "CORDOBA")
        self.assertContains(response, "Acciones")
        self.assertContains(response, reverse("usuario:psicologo_detail", args=[psicologo.pk]))
        self.assertContains(response, "Ver ficha")

    def test_psicologo_detail_displays_full_profile(self):
        self.create_solicitud(include_foto=True)
        solicitud = PsicologoPendiente.objects.get(dni=31111222)
        self.client.post(reverse("usuario:psicologo_pendiente_confirmar", args=[solicitud.pk]))
        psicologo = Psicologo.objects.get(dni=31111222)

        response = self.client.get(reverse("usuario:psicologo_detail", args=[psicologo.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "psicologo/psicologo_detail_admin.html")
        self.assertContains(response, "Psicólogo Laura Psicologa")
        self.assertContains(response, "Foto de Laura Psicologa")
        self.assertContains(response, "laura@example.com")
        self.assertContains(response, "3515551234")
        self.assertContains(response, "San Martin 123")
        self.assertContains(response, "CLINICA")
        self.assertContains(response, "INFANTIL")
        self.assertContains(response, "Abrir PDF adjunto")

    def test_psicologo_confirm_delete_uses_inactivation_copy(self):
        self.create_solicitud(include_foto=True)
        solicitud = PsicologoPendiente.objects.get(dni=31111222)
        self.client.post(reverse("usuario:psicologo_pendiente_confirmar", args=[solicitud.pk]))
        psicologo = Psicologo.objects.get(dni=31111222)

        response = self.client.get(reverse("usuario:psicologo_delete", args=[psicologo.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Inactivar psicologo")
        self.assertContains(response, "dar de baja")
        self.assertContains(response, "Inactivar")

    def test_psicologo_delete_sets_inactive_state(self):
        self.create_solicitud(include_foto=True)
        solicitud = PsicologoPendiente.objects.get(dni=31111222)
        self.client.post(reverse("usuario:psicologo_pendiente_confirmar", args=[solicitud.pk]))
        psicologo = Psicologo.objects.get(dni=31111222)

        response = self.client.post(reverse("usuario:psicologo_delete", args=[psicologo.pk]))

        self.assertRedirects(response, reverse("usuario:psicologo_list"))
        psicologo.refresh_from_db()
        self.assertEqual(psicologo.id_estado, self.estado_inactivo)

    def test_psicologo_list_shows_activate_action_for_inactive_records(self):
        self.create_solicitud(include_foto=True)
        solicitud = PsicologoPendiente.objects.get(dni=31111222)
        self.client.post(reverse("usuario:psicologo_pendiente_confirmar", args=[solicitud.pk]))
        psicologo = Psicologo.objects.get(dni=31111222)
        psicologo.id_estado = self.estado_inactivo
        psicologo.save(update_fields=["id_estado"])

        response = self.client.get(reverse("usuario:psicologo_list"))

        self.assertContains(response, reverse("usuario:psicologo_delete", args=[psicologo.pk]))
        self.assertContains(response, "Activar")

    def test_psicologo_confirm_delete_uses_activation_copy_for_inactive_psicologo(self):
        self.create_solicitud(include_foto=True)
        solicitud = PsicologoPendiente.objects.get(dni=31111222)
        self.client.post(reverse("usuario:psicologo_pendiente_confirmar", args=[solicitud.pk]))
        psicologo = Psicologo.objects.get(dni=31111222)
        psicologo.id_estado = self.estado_inactivo
        psicologo.save(update_fields=["id_estado"])

        response = self.client.get(reverse("usuario:psicologo_delete", args=[psicologo.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Activar psicologo")
        self.assertContains(response, "volver a activar")

    def test_psicologo_delete_reactivates_inactive_state(self):
        self.create_solicitud(include_foto=True)
        solicitud = PsicologoPendiente.objects.get(dni=31111222)
        self.client.post(reverse("usuario:psicologo_pendiente_confirmar", args=[solicitud.pk]))
        psicologo = Psicologo.objects.get(dni=31111222)
        psicologo.id_estado = self.estado_inactivo
        psicologo.save(update_fields=["id_estado"])

        response = self.client.post(reverse("usuario:psicologo_delete", args=[psicologo.pk]))

        self.assertRedirects(response, reverse("usuario:psicologo_list"))
        psicologo.refresh_from_db()
        self.assertEqual(psicologo.id_estado, self.estado_activo)


class PsicologoOficinaListViewTests(TestCase):
    def setUp(self):
        self.estado_activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        self.estado_inactivo = Estado.objects.create(dsc_estado="INACTIVO", flg_activo=True)
        self.pais = Pais.objects.create(dsc_pais="ARGENTINA", flg_activo=True)
        self.provincia = Provincia.objects.create(dsc_provincia="CORDOBA", flg_activo=True)
        self.localidad = Localidad.objects.create(dsc_localidad="CORDOBA", flg_activo=True)
        self.zona = Zona.objects.create(dsc_zona="CENTRO", flg_activo=True)
        self.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)

        self.psicologo = Psicologo.objects.create(
            nombres="Laura Psicologa",
            email="laura@example.com",
            dni=31111222,
            cuil=20311112229,
            fch_nacimiento="1988-06-10",
            id_estado=self.estado_activo,
            id_rama=self.rama,
            titulo="psicologos/titulos/test.pdf",
        )
        self.usuario_psicologo = get_user_model().objects.create_user(
            username="31111222",
            email="laura@example.com",
            password="ClaveSegura123",
        )
        self.usuario_staff = get_user_model().objects.create_user(
            username="admin",
            email="admin@example.com",
            password="ClaveSegura123",
        )
        self.usuario_staff.is_staff = True
        self.usuario_staff.save()

        self.oficina = PsicologoOficina.objects.create(
            id_psicologo=self.psicologo,
            domicilio="San Martin 123",
            telefono="3515551234",
            id_pais=self.pais,
            id_provincia=self.provincia,
            id_localidad=self.localidad,
            id_zona=self.zona,
            id_estado=self.estado_activo,
        )

    def test_staff_sees_psicologo_column_in_office_list(self):
        self.client.force_login(self.usuario_staff)

        response = self.client.get(reverse("usuario:psicologo_oficina_list"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["mostrar_columna_psicologo"])
        self.assertContains(response, 'class="office-person"', html=False)
        self.assertContains(response, "DNI 31111222")
        self.assertContains(response, "Buscar por psic")

    def test_psicologo_does_not_see_psicologo_column_in_office_list(self):
        self.client.force_login(self.usuario_psicologo)

        response = self.client.get(reverse("usuario:psicologo_oficina_list"))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["mostrar_columna_psicologo"])
        self.assertNotContains(response, 'class="office-person"', html=False)
        self.assertNotContains(response, "DNI 31111222")
        self.assertNotContains(response, "Laura Psicologa")
        self.assertNotContains(response, "Buscar por psic")
        self.assertContains(response, "San Martin 123")

    def test_office_delete_reactivates_inactive_record(self):
        self.oficina.id_estado = self.estado_inactivo
        self.oficina.save(update_fields=["id_estado"])
        self.client.force_login(self.usuario_staff)

        response = self.client.post(reverse("usuario:psicologo_oficina_delete", args=[self.oficina.pk]))

        self.assertRedirects(response, reverse("usuario:psicologo_oficina_list"))
        self.oficina.refresh_from_db()
        self.assertEqual(self.oficina.id_estado, self.estado_activo)

    def test_office_confirm_delete_uses_activation_copy_for_inactive_record(self):
        self.oficina.id_estado = self.estado_inactivo
        self.oficina.save(update_fields=["id_estado"])
        self.client.force_login(self.usuario_staff)

        response = self.client.get(reverse("usuario:psicologo_oficina_delete", args=[self.oficina.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Activar consultorio")
        self.assertContains(response, "volvera a activar")


class PsicologoMetodoPagoIdiomaListViewTests(TestCase):
    def setUp(self):
        self.estado_activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        self.estado_inactivo = Estado.objects.create(dsc_estado="INACTIVO", flg_activo=True)
        self.estado_pendiente = Estado.objects.create(dsc_estado="PENDIENTE", flg_activo=True)
        self.estado_aprobado = Estado.objects.create(dsc_estado="APROBADO", flg_activo=True)
        self.estado_rechazado = Estado.objects.create(dsc_estado="RECHAZADO", flg_activo=True)
        self.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        self.metodo_pago = MetodoPago.objects.create(dsc_met_pago="TRANSFERENCIA", flg_activo=True)
        self.idioma = Idioma.objects.create(dsc_idioma="INGLES", flg_activo=True)

        self.psicologo = Psicologo.objects.create(
            nombres="Laura Psicologa",
            email="laura@example.com",
            dni=31111222,
            cuil=20311112229,
            fch_nacimiento="1988-06-10",
            id_estado=self.estado_activo,
            id_rama=self.rama,
            titulo="psicologos/titulos/test.pdf",
        )
        self.usuario_psicologo = get_user_model().objects.create_user(
            username="31111222",
            email="laura@example.com",
            password="ClaveSegura123",
        )
        self.usuario_staff = get_user_model().objects.create_user(
            username="admin",
            email="admin@example.com",
            password="ClaveSegura123",
        )
        self.usuario_staff.is_staff = True
        self.usuario_staff.save()

        self.metodo_pago_registro = PsicologoMetodoPago.objects.create(
            id_psicologo=self.psicologo,
            id_metodo_pago=self.metodo_pago,
            id_estado=self.estado_activo,
        )
        self.idioma_registro = PsicologoIdioma.objects.create(
            id_psicologo=self.psicologo,
            id_idioma=self.idioma,
            id_estado=self.estado_activo,
        )

    def test_staff_sees_psicologo_column_in_payment_list(self):
        self.client.force_login(self.usuario_staff)

        response = self.client.get(reverse("usuario:psicologo_metodo_pago_list"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["mostrar_columna_psicologo"])
        self.assertContains(response, 'class="pay-person"', html=False)
        self.assertContains(response, "DNI 31111222")
        self.assertContains(response, "TRANSFERENCIA")

    def test_psicologo_does_not_see_psicologo_column_in_payment_list(self):
        self.client.force_login(self.usuario_psicologo)

        response = self.client.get(reverse("usuario:psicologo_metodo_pago_list"))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["mostrar_columna_psicologo"])
        self.assertNotContains(response, 'class="pay-person"', html=False)
        self.assertNotContains(response, "DNI 31111222")
        self.assertNotContains(response, "Laura Psicologa")
        self.assertContains(response, "TRANSFERENCIA")

    def test_staff_sees_psicologo_column_in_language_list(self):
        self.client.force_login(self.usuario_staff)

        response = self.client.get(reverse("usuario:psicologo_idioma_list"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["mostrar_columna_psicologo"])
        self.assertContains(response, 'class="lang-person"', html=False)
        self.assertContains(response, "DNI 31111222")
        self.assertContains(response, "INGLES")

    def test_psicologo_does_not_see_psicologo_column_in_language_list(self):
        self.client.force_login(self.usuario_psicologo)

        response = self.client.get(reverse("usuario:psicologo_idioma_list"))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["mostrar_columna_psicologo"])
        self.assertNotContains(response, 'class="lang-person"', html=False)
        self.assertNotContains(response, "DNI 31111222")
        self.assertNotContains(response, "Laura Psicologa")
        self.assertContains(response, "INGLES")

    def test_payment_delete_reactivates_inactive_record(self):
        self.metodo_pago_registro.id_estado = self.estado_inactivo
        self.metodo_pago_registro.save(update_fields=["id_estado"])
        self.client.force_login(self.usuario_staff)

        response = self.client.post(
            reverse("usuario:psicologo_metodo_pago_delete", args=[self.metodo_pago_registro.pk])
        )

        self.assertRedirects(response, reverse("usuario:psicologo_metodo_pago_list"))
        self.metodo_pago_registro.refresh_from_db()
        self.assertEqual(self.metodo_pago_registro.id_estado, self.estado_activo)

    def test_payment_confirm_delete_uses_activation_copy_for_inactive_record(self):
        self.metodo_pago_registro.id_estado = self.estado_inactivo
        self.metodo_pago_registro.save(update_fields=["id_estado"])
        self.client.force_login(self.usuario_staff)

        response = self.client.get(
            reverse("usuario:psicologo_metodo_pago_delete", args=[self.metodo_pago_registro.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Activar metodo de pago")
        self.assertContains(response, "volvera a activar")

    def test_language_delete_reactivates_inactive_record(self):
        self.idioma_registro.id_estado = self.estado_inactivo
        self.idioma_registro.save(update_fields=["id_estado"])
        self.client.force_login(self.usuario_staff)

        response = self.client.post(
            reverse("usuario:psicologo_idioma_delete", args=[self.idioma_registro.pk])
        )

        self.assertRedirects(response, reverse("usuario:psicologo_idioma_list"))
        self.idioma_registro.refresh_from_db()
        self.assertEqual(self.idioma_registro.id_estado, self.estado_activo)

    def test_language_confirm_delete_uses_activation_copy_for_inactive_record(self):
        self.idioma_registro.id_estado = self.estado_inactivo
        self.idioma_registro.save(update_fields=["id_estado"])
        self.client.force_login(self.usuario_staff)

        response = self.client.get(
            reverse("usuario:psicologo_idioma_delete", args=[self.idioma_registro.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Activar idioma")
        self.assertContains(response, "volvera a activar")


class PsicologoPacientePendienteCrudTests(TestCase):
    def setUp(self):
        self.estado_activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        self.estado_inactivo = Estado.objects.create(dsc_estado="INACTIVO", flg_activo=True)
        self.estado_pendiente = Estado.objects.create(dsc_estado="PENDIENTE", flg_activo=True)
        self.estado_aprobado = Estado.objects.create(dsc_estado="APROBADO", flg_activo=True)
        self.estado_rechazado = Estado.objects.create(dsc_estado="RECHAZADO", flg_activo=True)
        self.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        self.ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        self.grado_estudio = GradoEstudio.objects.create(
            dsc_grado_estudio="UNIVERSITARIO",
            flg_activo=True,
        )
        self.ciclo_vida = CicloVida.objects.create(
            dsc_ciclo_vida="ADULTEZ INICIAL",
            flg_activo=True,
        )
        self.pais = Pais.objects.create(dsc_pais="ARGENTINA", flg_activo=True)
        self.provincia = Provincia.objects.create(
            dsc_provincia="CORDOBA",
            flg_activo=True,
        )
        self.localidad = Localidad.objects.create(
            dsc_localidad="CORDOBA CAPITAL",
            flg_activo=True,
        )
        self.zona = Zona.objects.create(
            dsc_zona="CENTRO",
            flg_activo=True,
        )
        self.sexo = Sexo.objects.create(dsc_tipo="FEMENINO", flg_activo=True)
        self.estado_civil = TipoCivil.objects.create(dsc_std_civil="SOLTERA", flg_activo=True)

        self.psicologo = Psicologo.objects.create(
            nombres="Laura Vinculo",
            email="laura.vinculo@example.com",
            dni=36111222,
            cuil=20361112229,
            fch_nacimiento="1988-06-10",
            id_estado=self.estado_activo,
            id_rama=self.rama,
            titulo="psicologos/titulos/test.pdf",
        )
        self.paciente = Paciente.objects.create(
            nombres="Marina Paciente",
            email="marina.paciente@example.com",
            dni=37111222,
            cuil=20371112229,
            fch_nacimiento=date(1994, 2, 15),
            id_estado=self.estado_activo,
            id_ocupacion=self.ocupacion,
            id_ciclo_vida=self.ciclo_vida,
            id_grado_estudio=self.grado_estudio,
        )

        self.usuario_psicologo = get_user_model().objects.create_user(
            username="36111222",
            email="laura.vinculo@example.com",
            password="ClaveSegura123",
        )
        self.usuario_staff = get_user_model().objects.create_user(
            username="admin-vinculo",
            email="admin-vinculo@example.com",
            password="ClaveSegura123",
        )
        self.usuario_staff.is_staff = True
        self.usuario_staff.save()

        self.relacion = PsicologoPacientePendiente.objects.create(
            id_psicologo=self.psicologo,
            id_paciente=self.paciente,
            fecha_hora=timezone.now(),
            estado=PsicologoPacientePendiente.ESTADO_PENDIENTE,
        )

    def test_psicologo_form_locks_psicologo_and_assigns_pending_state(self):
        paciente_nuevo = Paciente.objects.create(
            nombres="Nuevo Paciente",
            email="nuevo.paciente@example.com",
            dni=38111222,
            cuil=20381112229,
            fch_nacimiento=date(1995, 5, 20),
            id_estado=self.estado_activo,
            id_ocupacion=self.ocupacion,
            id_ciclo_vida=self.ciclo_vida,
            id_grado_estudio=self.grado_estudio,
        )
        form = PsicologoPacientePendienteForm(
            data={
                "id_paciente": paciente_nuevo.pk,
                "fecha_hora": "2026-05-16T10:30",
            },
            user=self.usuario_psicologo,
            psicologo=self.psicologo,
        )

        self.assertTrue(form.fields["id_psicologo"].disabled)
        self.assertTrue(form.fields["id_estado"].widget.is_hidden)
        self.assertTrue(form.is_valid(), form.errors)

        nueva_relacion = form.save()

        self.assertEqual(nueva_relacion.id_psicologo, self.psicologo)
        self.assertEqual(
            nueva_relacion.estado,
            PsicologoPacientePendiente.ESTADO_PENDIENTE,
        )

    def test_staff_sees_psicologo_column_in_relation_list(self):
        self.client.force_login(self.usuario_staff)

        response = self.client.get(reverse("usuario:psicologo_paciente_pendiente_list"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["mostrar_columna_psicologo"])
        self.assertContains(response, 'class="pending-person"', html=False)
        self.assertContains(response, "DNI 36111222")
        self.assertContains(response, "Marina Paciente")

    def test_staff_sees_full_request_history_by_default(self):
        paciente_aprobado = Paciente.objects.create(
            nombres="Alicia Aprobada",
            email="alicia.aprobada@example.com",
            dni=38111222,
            cuil=20381112229,
            fch_nacimiento=date(1993, 7, 11),
            id_estado=self.estado_activo,
            id_ocupacion=self.ocupacion,
            id_ciclo_vida=self.ciclo_vida,
            id_grado_estudio=self.grado_estudio,
        )
        paciente_rechazado = Paciente.objects.create(
            nombres="Rocio Rechazada",
            email="rocio.rechazada@example.com",
            dni=39111222,
            cuil=20391112228,
            fch_nacimiento=date(1991, 8, 5),
            id_estado=self.estado_activo,
            id_ocupacion=self.ocupacion,
            id_ciclo_vida=self.ciclo_vida,
            id_grado_estudio=self.grado_estudio,
        )
        PsicologoPacientePendiente.objects.create(
            id_psicologo=self.psicologo,
            id_paciente=paciente_aprobado,
            fecha_hora=timezone.now(),
            estado=PsicologoPacientePendiente.ESTADO_APROBADO,
        )
        PsicologoPacientePendiente.objects.create(
            id_psicologo=self.psicologo,
            id_paciente=paciente_rechazado,
            fecha_hora=timezone.now(),
            estado=PsicologoPacientePendiente.ESTADO_RECHAZADO,
        )
        self.client.force_login(self.usuario_staff)

        response = self.client.get(reverse("usuario:psicologo_paciente_pendiente_list"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["estado_seleccionado"], "")
        self.assertContains(response, "Marina Paciente")
        self.assertContains(response, "Alicia Aprobada")
        self.assertContains(response, "Rocio Rechazada")
        self.assertContains(response, "Pendiente")
        self.assertContains(response, "Aprobado")
        self.assertContains(response, "Rechazado")

    def test_psicologo_does_not_see_psicologo_column_in_relation_list(self):
        self.client.force_login(self.usuario_psicologo)

        response = self.client.get(reverse("usuario:psicologo_paciente_pendiente_list"))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["mostrar_columna_psicologo"])
        self.assertContains(response, 'class="pending-profile-grid"', html=False)
        self.assertNotContains(response, "Editar")
        self.assertNotContains(response, "Nueva solicitud")
        self.assertNotContains(response, "DNI 36111222")
        self.assertNotContains(response, "Laura Vinculo")
        self.assertContains(response, "Marina Paciente")

    def test_psicologo_pending_history_cards_show_profile_data_without_email(self):
        DatosPersonales.objects.create(
            paciente=self.paciente,
            telefono="3515551234",
            domicilio="San Martin 123",
            id_sexo=self.sexo,
            id_std_civil=self.estado_civil,
            id_pais=self.pais,
            id_provincia=self.provincia,
            id_localidad=self.localidad,
            id_zona=self.zona,
        )
        self.client.force_login(self.usuario_psicologo)

        response = self.client.get(reverse("usuario:psicologo_paciente_pendiente_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="pending-profile-card"', html=False)
        self.assertContains(response, "Marina Paciente")
        self.assertContains(response, "DNI 37111222")
        self.assertContains(response, "ARGENTINA")
        self.assertContains(response, "CORDOBA")
        self.assertContains(response, f"{self.paciente.edad} anios")
        self.assertNotContains(response, "marina.paciente@example.com")

    def test_psicologo_sees_full_request_history_by_default(self):
        paciente_aprobado = Paciente.objects.create(
            nombres="Alicia Aprobada",
            email="alicia.aprobada@example.com",
            dni=38111222,
            cuil=20381112229,
            fch_nacimiento=date(1993, 7, 11),
            id_estado=self.estado_activo,
            id_ocupacion=self.ocupacion,
            id_ciclo_vida=self.ciclo_vida,
            id_grado_estudio=self.grado_estudio,
        )
        paciente_rechazado = Paciente.objects.create(
            nombres="Rocio Rechazada",
            email="rocio.rechazada@example.com",
            dni=39111222,
            cuil=20391112228,
            fch_nacimiento=date(1991, 8, 5),
            id_estado=self.estado_activo,
            id_ocupacion=self.ocupacion,
            id_ciclo_vida=self.ciclo_vida,
            id_grado_estudio=self.grado_estudio,
        )
        PsicologoPacientePendiente.objects.create(
            id_psicologo=self.psicologo,
            id_paciente=paciente_aprobado,
            fecha_hora=timezone.now(),
            estado=PsicologoPacientePendiente.ESTADO_APROBADO,
        )
        PsicologoPacientePendiente.objects.create(
            id_psicologo=self.psicologo,
            id_paciente=paciente_rechazado,
            fecha_hora=timezone.now(),
            estado=PsicologoPacientePendiente.ESTADO_RECHAZADO,
        )

        self.client.force_login(self.usuario_psicologo)

        response = self.client.get(reverse("usuario:psicologo_paciente_pendiente_list"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["estado_seleccionado"], "")
        self.assertContains(response, "Historial de solicitudes")
        self.assertContains(response, "Marina Paciente")
        self.assertContains(response, "Alicia Aprobada")
        self.assertContains(response, "Rocio Rechazada")
        self.assertContains(response, "Pendiente")
        self.assertContains(response, "Aprobado")
        self.assertContains(response, "Rechazado")

    def test_pending_actions_show_confirmation_messages(self):
        self.client.force_login(self.usuario_psicologo)

        response = self.client.get(reverse("usuario:psicologo_paciente_pendiente_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-confirm-message="Estas seguro de aprobar esta solicitud?"', html=False)
        self.assertContains(response, 'data-confirm-message="Estas seguro de rechazar esta solicitud?"', html=False)

    def test_psicologo_cannot_access_manual_pending_management_views(self):
        self.client.force_login(self.usuario_psicologo)

        response_create = self.client.get(reverse("usuario:psicologo_paciente_pendiente_create"))
        response_update = self.client.get(
            reverse("usuario:psicologo_paciente_pendiente_update", args=[self.relacion.pk])
        )
        response_delete = self.client.get(
            reverse("usuario:psicologo_paciente_pendiente_delete", args=[self.relacion.pk])
        )

        self.assertEqual(response_create.status_code, 403)
        self.assertEqual(response_update.status_code, 403)
        self.assertEqual(response_delete.status_code, 403)

    def test_relation_can_be_approved_from_list(self):
        self.client.force_login(self.usuario_staff)

        response = self.client.post(
            reverse("usuario:psicologo_paciente_pendiente_confirmar", args=[self.relacion.pk])
        )

        self.assertRedirects(response, reverse("usuario:psicologo_paciente_pendiente_list"))
        self.relacion.refresh_from_db()
        self.assertEqual(
            self.relacion.estado,
            PsicologoPacientePendiente.ESTADO_APROBADO,
        )
        vinculo = PsicologoPaciente.objects.get(
            id_psicologo=self.psicologo,
            id_paciente=self.paciente,
        )
        self.assertEqual(vinculo.id_estado, self.estado_activo)
        self.assertIsNotNone(vinculo.fecha_inicio)
        self.assertIsNone(vinculo.fecha_fin)

    def test_relation_can_be_rejected_from_list(self):
        self.client.force_login(self.usuario_staff)

        response = self.client.post(
            reverse("usuario:psicologo_paciente_pendiente_rechazar", args=[self.relacion.pk])
        )

        self.assertRedirects(response, reverse("usuario:psicologo_paciente_pendiente_list"))
        self.relacion.refresh_from_db()
        self.assertEqual(
            self.relacion.estado,
            PsicologoPacientePendiente.ESTADO_RECHAZADO,
        )

    def test_staff_can_create_new_request_when_previous_one_was_rejected(self):
        self.relacion.estado = PsicologoPacientePendiente.ESTADO_RECHAZADO
        self.relacion.save(update_fields=["id_estado"])
        self.client.force_login(self.usuario_staff)

        response = self.client.post(
            reverse("usuario:psicologo_paciente_pendiente_create"),
            {
                "id_psicologo": self.psicologo.pk,
                "id_paciente": self.paciente.pk,
                "fecha_hora": "2026-05-18T11:30",
                "id_estado": self.estado_pendiente.pk,
            },
        )

        self.assertRedirects(response, reverse("usuario:psicologo_paciente_pendiente_list"))
        relaciones = PsicologoPacientePendiente.objects.filter(
            id_psicologo=self.psicologo,
            id_paciente=self.paciente,
        )
        self.assertEqual(relaciones.count(), 2)
        self.assertEqual(
            relaciones.filter(id_estado__dsc_estado__iexact=PsicologoPacientePendiente.ESTADO_PENDIENTE).count(),
            1,
        )
        self.relacion.refresh_from_db()
        self.assertEqual(self.relacion.estado, PsicologoPacientePendiente.ESTADO_RECHAZADO)

    def test_staff_cannot_create_new_request_when_there_is_an_active_link(self):
        # Una solicitud aprobada que dejo un vinculo ACTIVO bloquea una nueva solicitud.
        # Si el vinculo se cancelo (INACTIVO) se puede volver a solicitar.
        self.relacion.estado = PsicologoPacientePendiente.ESTADO_APROBADO
        self.relacion.save(update_fields=["id_estado"])
        PsicologoPaciente.objects.create(
            id_psicologo=self.psicologo,
            id_paciente=self.paciente,
            id_estado=self.estado_activo,
        )
        self.client.force_login(self.usuario_staff)

        response = self.client.post(
            reverse("usuario:psicologo_paciente_pendiente_create"),
            {
                "id_psicologo": self.psicologo.pk,
                "id_paciente": self.paciente.pk,
                "fecha_hora": "2026-05-18T11:30",
                "id_estado": self.estado_pendiente.pk,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Ya existe una solicitud pendiente o un vinculo activo registrado entre este psicologo y este paciente.",
        )
        self.assertEqual(
            PsicologoPacientePendiente.objects.filter(
                id_psicologo=self.psicologo,
                id_paciente=self.paciente,
            ).count(),
            1,
        )


class PsicologoPacienteListViewTests(TestCase):
    def setUp(self):
        self.estado_activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        self.estado_inactivo = Estado.objects.create(dsc_estado="INACTIVO", flg_activo=True)
        self.estado_pendiente = Estado.objects.create(dsc_estado="PENDIENTE", flg_activo=True)
        self.estado_aprobado = Estado.objects.create(dsc_estado="APROBADO", flg_activo=True)
        self.estado_rechazado = Estado.objects.create(dsc_estado="RECHAZADO", flg_activo=True)
        self.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        self.ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        self.grado_estudio = GradoEstudio.objects.create(
            dsc_grado_estudio="UNIVERSITARIO",
            flg_activo=True,
        )
        self.ciclo_vida = CicloVida.objects.create(
            dsc_ciclo_vida="ADULTEZ INICIAL",
            flg_activo=True,
        )

        self.psicologo = Psicologo.objects.create(
            nombres="Laura Vinculo",
            email="laura.vinculo@example.com",
            dni=36111222,
            cuil=20361112229,
            fch_nacimiento="1988-06-10",
            id_estado=self.estado_activo,
            id_rama=self.rama,
            titulo="psicologos/titulos/test.pdf",
        )
        self.paciente = Paciente.objects.create(
            nombres="Marina Paciente",
            email="marina.paciente@example.com",
            dni=37111222,
            cuil=20371112229,
            fch_nacimiento=date(1994, 2, 15),
            id_estado=self.estado_activo,
            id_ocupacion=self.ocupacion,
            id_ciclo_vida=self.ciclo_vida,
            id_grado_estudio=self.grado_estudio,
        )

        self.usuario_psicologo = get_user_model().objects.create_user(
            username="36111222",
            email="laura.vinculo@example.com",
            password="ClaveSegura123",
        )
        self.usuario_staff = get_user_model().objects.create_user(
            username="admin-vinculo",
            email="admin-vinculo@example.com",
            password="ClaveSegura123",
        )
        self.usuario_staff.is_staff = True
        self.usuario_staff.save()

        self.relacion = PsicologoPaciente.objects.create(
            id_psicologo=self.psicologo,
            id_paciente=self.paciente,
            fecha_inicio=timezone.now(),
            id_estado=self.estado_activo,
        )

    def test_staff_sees_active_relation_module(self):
        self.client.force_login(self.usuario_staff)

        response = self.client.get(reverse("usuario:psicologo_paciente_list"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["mostrar_columna_psicologo"])
        self.assertContains(response, "Psicologo-Paciente")
        self.assertContains(response, "Laura Vinculo")
        self.assertContains(response, "Marina Paciente")

    def test_psicologo_sees_his_patients_as_cards(self):
        self.client.force_login(self.usuario_psicologo)

        response = self.client.get(reverse("usuario:psicologo_paciente_list"))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["mostrar_columna_psicologo"])
        self.assertContains(response, "Mis pacientes")
        self.assertContains(response, 'class="patient-link-profile-card"', html=False)
        self.assertContains(response, "Marina Paciente")
        self.assertContains(
            response,
            reverse("usuario:paciente_detail", args=[self.paciente.pk]),
        )
        self.assertContains(response, "Ver perfil")
        self.assertContains(response, "Agendar sesion")
        self.assertContains(response, "Cancelar vinculo")
        self.assertContains(response, "Estas seguro de cancelar vinculo?")
        self.assertNotContains(response, "Laura Vinculo")

    def test_psicologo_can_cancel_active_relationship(self):
        self.client.force_login(self.usuario_psicologo)

        response = self.client.post(
            reverse("usuario:psicologo_paciente_deactivate", args=[self.relacion.pk])
        )

        self.assertRedirects(response, reverse("usuario:psicologo_paciente_list"))
        self.relacion.refresh_from_db()
        self.assertEqual(self.relacion.id_estado, self.estado_inactivo)
        self.assertIsNotNone(self.relacion.fecha_fin)

    def test_staff_can_cancel_active_relationship(self):
        self.client.force_login(self.usuario_staff)

        response = self.client.post(
            reverse("usuario:psicologo_paciente_deactivate", args=[self.relacion.pk])
        )

        self.assertRedirects(response, reverse("usuario:psicologo_paciente_list"))
        self.relacion.refresh_from_db()
        self.assertEqual(self.relacion.id_estado, self.estado_inactivo)

    def test_psicologo_sees_notification_bell_outside_dashboard(self):
        PsicologoPacientePendiente.objects.create(
            id_psicologo=self.psicologo,
            id_paciente=self.paciente,
            id_estado=self.estado_pendiente,
        )
        self.client.force_login(self.usuario_psicologo)

        response = self.client.get(reverse("usuario:psicologo_paciente_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Notificaciones")
        self.assertContains(response, "Mensajes nuevos")
        self.assertContains(response, 'data-psy-bell-toggle', html=False)
        self.assertContains(response, 'class="fa-regular fa-bell"', html=False)
        self.assertContains(response, 'class="psy-bell-badge"', html=False)
        self.assertContains(response, "Marina Paciente")

    def test_psicologo_sees_chat_notifications_outside_dashboard(self):
        conversation = ChatConversation.ensure_for_pair(
            psicologo=self.psicologo,
            paciente=self.paciente,
        )
        ChatMessage.objects.create(
            id_conversation=conversation,
            sender_user=get_user_model().objects.create_user(
                username=str(self.paciente.dni),
                email=self.paciente.email,
                password="ClaveSegura123",
            ),
            contenido="Hola, queria consultarte por un horario",
        )
        self.client.force_login(self.usuario_psicologo)

        response = self.client.get(reverse("usuario:psicologo_paciente_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Mensajes nuevos")
        self.assertContains(response, 'data-chat-shortcut', html=False)
        self.assertContains(response, 'data-chat-badge', html=False)
        self.assertContains(response, "Marina Paciente")
        self.assertContains(response, "Hola, queria consultarte")

    def test_psicologo_sees_patient_profile_without_edit_actions(self):
        self.client.force_login(self.usuario_psicologo)

        response = self.client.get(reverse("usuario:paciente_detail", args=[self.paciente.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Paciente Marina Paciente")
        self.assertNotContains(response, "Editar ficha")
        self.assertNotContains(response, "Editar Sobre")


class PsicologoRamaListViewTests(TestCase):
    def setUp(self):
        self.estado_activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        self.estado_inactivo = Estado.objects.create(dsc_estado="INACTIVO", flg_activo=True)
        self.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)

        self.psicologo = Psicologo.objects.create(
            nombres="Laura Psicologa",
            email="laura.rama@example.com",
            dni=35111222,
            cuil=20351112229,
            fch_nacimiento="1988-06-10",
            id_estado=self.estado_activo,
            id_rama=self.rama,
            titulo="psicologos/titulos/test.pdf",
        )
        self.usuario_psicologo = get_user_model().objects.create_user(
            username="35111222",
            email="laura.rama@example.com",
            password="ClaveSegura123",
        )
        self.usuario_staff = get_user_model().objects.create_user(
            username="admin-rama",
            email="admin-rama@example.com",
            password="ClaveSegura123",
        )
        self.usuario_staff.is_staff = True
        self.usuario_staff.save()

        self.psicologo_rama = self.psicologo.ramas.get(id_rama=self.rama)
        self.psicologo_rama.valor_sesion = "26000.00"
        self.psicologo_rama.save(update_fields=["valor_sesion"])

    def test_staff_sees_psicologo_column_in_rama_list(self):
        self.client.force_login(self.usuario_staff)

        response = self.client.get(reverse("usuario:psicologo_rama_list"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["mostrar_columna_psicologo"])
        self.assertContains(response, 'class="rama-person"', html=False)
        self.assertContains(response, "DNI 35111222")
        self.assertContains(response, "CLINICA")

    def test_psicologo_does_not_see_psicologo_column_in_rama_list(self):
        self.client.force_login(self.usuario_psicologo)

        response = self.client.get(reverse("usuario:psicologo_rama_list"))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["mostrar_columna_psicologo"])
        self.assertNotContains(response, 'class="rama-person"', html=False)
        self.assertNotContains(response, "DNI 35111222")
        self.assertNotContains(response, "Laura Psicologa")
        self.assertContains(response, "CLINICA")

    def test_rama_delete_reactivates_inactive_record(self):
        self.psicologo_rama.id_estado = self.estado_inactivo
        self.psicologo_rama.save(update_fields=["id_estado"])
        self.client.force_login(self.usuario_staff)

        response = self.client.post(
            reverse("usuario:psicologo_rama_delete", args=[self.psicologo_rama.pk])
        )

        self.assertRedirects(response, reverse("usuario:psicologo_rama_list"))
        self.psicologo_rama.refresh_from_db()
        self.assertEqual(self.psicologo_rama.id_estado, self.estado_activo)

    def test_rama_confirm_delete_uses_activation_copy_for_inactive_record(self):
        self.psicologo_rama.id_estado = self.estado_inactivo
        self.psicologo_rama.save(update_fields=["id_estado"])
        self.client.force_login(self.usuario_staff)

        response = self.client.get(
            reverse("usuario:psicologo_rama_delete", args=[self.psicologo_rama.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Activar rama profesional")
        self.assertContains(response, "volvera a activar")


class UsuarioListPaginationTests(TestCase):
    def setUp(self):
        self.staff_user = create_staff_user()
        self.client.force_login(self.staff_user)

        self.estado_activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        self.estado_pendiente = Estado.objects.create(dsc_estado="PENDIENTE", flg_activo=True)
        self.estado_aprobado = Estado.objects.create(dsc_estado="APROBADO", flg_activo=True)
        self.estado_rechazado = Estado.objects.create(dsc_estado="RECHAZADO", flg_activo=True)
        self.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        self.sexo = Sexo.objects.create(dsc_tipo="FEMENINO", flg_activo=True)
        self.estado_civil = TipoCivil.objects.create(dsc_std_civil="SOLTERO", flg_activo=True)
        self.pais = Pais.objects.create(dsc_pais="ARGENTINA", flg_activo=True)
        self.provincia = Provincia.objects.create(dsc_provincia="CORDOBA", flg_activo=True)
        self.localidad = Localidad.objects.create(dsc_localidad="CORDOBA", flg_activo=True)
        self.zona = Zona.objects.create(dsc_zona="CENTRO", flg_activo=True)
        self.ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        self.grado_estudio = GradoEstudio.objects.create(
            dsc_grado_estudio="SECUNDARIO",
            flg_activo=True,
        )
        self.ciclo_vida = CicloVida.objects.create(
            dsc_ciclo_vida="ADULTEZ INICIAL",
            flg_activo=True,
        )
        self.metodo_pago = MetodoPago.objects.create(dsc_met_pago="TRANSFERENCIA", flg_activo=True)
        self.idioma = Idioma.objects.create(dsc_idioma="INGLES", flg_activo=True)

        self.psicologo_base = Psicologo.objects.create(
            nombres="Laura Base",
            email="laura.base@example.com",
            dni=31111222,
            cuil=20311112229,
            fch_nacimiento=date(1988, 6, 10),
            id_estado=self.estado_activo,
            id_rama=self.rama,
            titulo="psicologos/titulos/test.pdf",
        )

    @staticmethod
    def build_cuil(dni, suffix):
        return int(f"20{dni}{suffix}")

    def assert_paginated(self, url, context_name, second_page_count=2):
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["is_paginated"])
        self.assertEqual(response.context["paginator"].per_page, 10)
        self.assertEqual(len(response.context[context_name]), 10)
        self.assertContains(response, "Pagina 1 de 2")

        response_page_2 = self.client.get(url, {"page": 2})

        self.assertEqual(response_page_2.status_code, 200)
        self.assertEqual(response_page_2.context["page_obj"].number, 2)
        self.assertEqual(len(response_page_2.context[context_name]), second_page_count)
        self.assertContains(response_page_2, "Pagina 2 de 2")

    def assert_page_size_options(self, url, context_name, total_count):
        response_five = self.client.get(url, {"per_page": 5})
        self.assertEqual(response_five.status_code, 200)
        self.assertEqual(response_five.context["paginator"].per_page, 5)
        self.assertEqual(len(response_five.context[context_name]), 5)
        self.assertContains(response_five, "Excel")
        self.assertContains(response_five, "PDF")

        response_all = self.client.get(url, {"per_page": "all"})
        self.assertEqual(response_all.status_code, 200)
        self.assertFalse(response_all.context["is_paginated"])
        self.assertEqual(len(response_all.context[context_name]), total_count)

    def assert_export_responses(self, url, expected_value):
        response_excel = self.client.get(url, {"export": "excel"})
        self.assertEqual(response_excel.status_code, 200)
        self.assertEqual(response_excel["Content-Type"], "application/vnd.ms-excel; charset=utf-8")
        self.assertContains(response_excel, expected_value)
        self.assertNotContains(response_excel, "Acciones")

        response_pdf = self.client.get(url, {"export": "pdf"})
        self.assertEqual(response_pdf.status_code, 200)
        self.assertEqual(response_pdf["Content-Type"], "application/pdf")
        self.assertIn(b"%PDF-1.4", response_pdf.content)

    def create_psicologos(self, total):
        for index in range(total):
            dni = 32000000 + index
            Psicologo.objects.create(
                nombres=f"Psicologo {index:02d}",
                email=f"psicologo{index}@example.com",
                dni=dni,
                cuil=self.build_cuil(dni, index % 10),
                fch_nacimiento=date(1990, 1, 1),
                id_estado=self.estado_activo,
                id_rama=self.rama,
                titulo="psicologos/titulos/test.pdf",
            )

    def create_pacientes(self, total):
        for index in range(total):
            dni = 33000000 + index
            Paciente.objects.create(
                nombres=f"Paciente {index:02d}",
                email=f"paciente{index}@example.com",
                dni=dni,
                cuil=self.build_cuil(dni, index % 10),
                fch_nacimiento=date(1993, 1, 1),
                id_estado=self.estado_activo,
                id_ocupacion=self.ocupacion,
                id_ciclo_vida=self.ciclo_vida,
                id_grado_estudio=self.grado_estudio,
            )

    def create_solicitudes(self, total):
        for index in range(total):
            dni = 34000000 + index
            PsicologoPendiente.objects.create(
                nombres=f"Solicitud {index:02d}",
                email=f"solicitud{index}@example.com",
                dni=dni,
                cuil=self.build_cuil(dni, index % 10),
                fch_nacimiento=date(1991, 1, 1),
                id_rama=self.rama,
                titulo="psicologos/titulos/test.pdf",
                telefono="3515551234",
                domicilio=f"Calle {index}",
                id_sexo=self.sexo,
                id_std_civil=self.estado_civil,
                id_pais=self.pais,
                id_provincia=self.provincia,
                id_localidad=self.localidad,
                id_zona=self.zona,
                id_estado=self.estado_pendiente,
                password_hash="hash-prueba",
            )

    def create_pacientes_pendientes(self, total):
        for index in range(total):
            dni = 35000000 + index
            PacientePendiente.objects.create(
                nombres=f"Paciente pendiente {index:02d}",
                email=f"pacientependiente{index}@example.com",
                dni=dni,
                cuil=self.build_cuil(dni, index % 10),
                fch_nacimiento=date(1994, 1, 1),
                telefono="3515557890",
                domicilio=f"Pasaje {index}",
                id_sexo=self.sexo,
                id_std_civil=self.estado_civil,
                id_pais=self.pais,
                id_provincia=self.provincia,
                id_localidad=self.localidad,
                id_zona=self.zona,
                password_hash="hash-paciente",
                id_ocupacion=self.ocupacion,
                id_ciclo_vida=self.ciclo_vida,
                id_grado_estudio=self.grado_estudio,
                id_estado=self.estado_pendiente,
                sobre_mi="Texto de prueba",
            )

    def create_oficinas(self, total):
        for index in range(total):
            PsicologoOficina.objects.create(
                id_psicologo=self.psicologo_base,
                domicilio=f"Consultorio {index:02d}",
                telefono=f"35155512{index:02d}",
                id_pais=self.pais,
                id_provincia=self.provincia,
                id_localidad=self.localidad,
                id_zona=self.zona,
                id_estado=self.estado_activo,
            )

    def create_metodos_pago(self, total):
        for index in range(total):
            metodo = MetodoPago.objects.create(
                dsc_met_pago=f"METODO {index:02d}",
                flg_activo=True,
            )
            PsicologoMetodoPago.objects.create(
                id_psicologo=self.psicologo_base,
                id_metodo_pago=metodo,
                id_estado=self.estado_activo,
            )

    def create_ramas_profesionales(self, total):
        for index in range(total):
            rama = Rama.objects.create(
                dsc_rama=f"RAMA {index:02d}",
                flg_activo=True,
            )
            PsicologoRama.objects.create(
                id_psicologo=self.psicologo_base,
                id_rama=rama,
                valor_sesion=25000 + index,
                id_estado=self.estado_activo,
            )

    def create_idiomas(self, total):
        for index in range(total):
            idioma = Idioma.objects.create(
                dsc_idioma=f"IDIOMA {index:02d}",
                flg_activo=True,
            )
            PsicologoIdioma.objects.create(
                id_psicologo=self.psicologo_base,
                id_idioma=idioma,
                id_estado=self.estado_activo,
            )

    def test_main_lists_paginate_by_ten(self):
        self.create_psicologos(12)
        self.create_pacientes(12)
        self.create_solicitudes(12)
        self.create_pacientes_pendientes(12)

        self.assert_paginated(reverse("usuario:psicologo_list"), "psicologos", second_page_count=3)
        self.assert_paginated(reverse("usuario:paciente_list"), "pacientes")
        self.assert_paginated(reverse("usuario:psicologo_pendiente_list"), "solicitudes")
        self.assert_paginated(reverse("usuario:paciente_pendiente_list"), "solicitudes")

    def test_psicologo_related_lists_paginate_by_ten(self):
        self.create_oficinas(12)
        self.create_metodos_pago(12)
        self.create_ramas_profesionales(12)
        self.create_idiomas(12)

        self.assert_paginated(reverse("usuario:psicologo_oficina_list"), "oficinas")
        self.assert_paginated(reverse("usuario:psicologo_metodo_pago_list"), "metodos_pago")
        self.assert_paginated(reverse("usuario:psicologo_rama_list"), "ramas", second_page_count=3)
        self.assert_paginated(reverse("usuario:psicologo_idioma_list"), "idiomas")

    def test_tables_support_page_size_selector(self):
        self.create_psicologos(12)
        self.create_pacientes(12)
        self.create_solicitudes(12)
        self.create_pacientes_pendientes(12)
        self.create_oficinas(12)
        self.create_metodos_pago(12)
        self.create_ramas_profesionales(12)
        self.create_idiomas(12)

        self.assert_page_size_options(reverse("usuario:psicologo_list"), "psicologos", 13)
        self.assert_page_size_options(reverse("usuario:paciente_list"), "pacientes", 12)
        self.assert_page_size_options(reverse("usuario:psicologo_pendiente_list"), "solicitudes", 12)
        self.assert_page_size_options(reverse("usuario:paciente_pendiente_list"), "solicitudes", 12)
        self.assert_page_size_options(reverse("usuario:psicologo_oficina_list"), "oficinas", 12)
        self.assert_page_size_options(reverse("usuario:psicologo_metodo_pago_list"), "metodos_pago", 12)
        self.assert_page_size_options(reverse("usuario:psicologo_rama_list"), "ramas", 25)
        self.assert_page_size_options(reverse("usuario:psicologo_idioma_list"), "idiomas", 12)

    def test_tables_support_excel_and_pdf_exports(self):
        self.create_psicologos(2)
        self.create_pacientes(2)
        self.create_solicitudes(2)
        self.create_pacientes_pendientes(2)
        self.create_oficinas(2)
        self.create_metodos_pago(2)
        self.create_ramas_profesionales(2)
        self.create_idiomas(2)

        self.assert_export_responses(reverse("usuario:psicologo_list"), "Psicologo 00")
        self.assert_export_responses(reverse("usuario:paciente_list"), "Paciente 00")
        self.assert_export_responses(reverse("usuario:psicologo_pendiente_list"), "Solicitud 00")
        self.assert_export_responses(reverse("usuario:paciente_pendiente_list"), "Paciente pendiente 00")
        self.assert_export_responses(reverse("usuario:psicologo_oficina_list"), "Consultorio 00")
        self.assert_export_responses(reverse("usuario:psicologo_metodo_pago_list"), "METODO 00")
        self.assert_export_responses(reverse("usuario:psicologo_rama_list"), "RAMA 00")
        self.assert_export_responses(reverse("usuario:psicologo_idioma_list"), "IDIOMA 00")
