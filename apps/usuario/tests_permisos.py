"""Tests de autorizacion por rol.

Cubre el agujero detectado en la auditoria del 20/12/2026: varias vistas solo
exigian estar logueado, de modo que cualquier paciente o psicologo podia
aprobar altas, editar o dar de baja perfiles ajenos y listar datos sensibles.
"""

from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.parametro.models import CicloVida, Estado, GradoEstudio, Ocupacion, Rama

from .models import Paciente, Psicologo, PsicologoPaciente

PASSWORD = "ClaveSegura123"


class PermisosPorRolTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.activo = Estado.objects.create(dsc_estado="ACTIVO", flg_activo=True)
        cls.inactivo = Estado.objects.create(dsc_estado="INACTIVO", flg_activo=True)
        cls.rama = Rama.objects.create(dsc_rama="CLINICA", flg_activo=True)
        cls.ocupacion = Ocupacion.objects.create(dsc_ocupacion="ESTUDIANTE", flg_activo=True)
        cls.grado = GradoEstudio.objects.create(dsc_grado_estudio="UNIVERSITARIO", flg_activo=True)
        cls.ciclo = CicloVida.objects.create(dsc_ciclo_vida="ADULTEZ INICIAL", flg_activo=True)

        cls.psicologo = cls._crear_psicologo("Laura Uno", 30000001)
        cls.otro_psicologo = cls._crear_psicologo("Pedro Dos", 30000002)
        cls.paciente = cls._crear_paciente("Marina Uno", 40000001)
        cls.otro_paciente = cls._crear_paciente("Julio Dos", 40000002)

        PsicologoPaciente.objects.create(
            id_psicologo=cls.psicologo,
            id_paciente=cls.paciente,
            id_estado=cls.activo,
        )

        User = get_user_model()
        cls.user_staff = User.objects.create_user("admin", "admin@example.com", PASSWORD)
        cls.user_staff.is_staff = True
        cls.user_staff.save()
        cls.user_psicologo = User.objects.create_user("30000001", "l@example.com", PASSWORD)
        cls.user_otro_psicologo = User.objects.create_user("30000002", "p@example.com", PASSWORD)
        cls.user_paciente = User.objects.create_user("40000001", "m@example.com", PASSWORD)
        cls.user_otro_paciente = User.objects.create_user("40000002", "j@example.com", PASSWORD)

    @classmethod
    def _crear_psicologo(cls, nombres, dni):
        return Psicologo.objects.create(
            nombres=nombres,
            email=f"{dni}@example.com",
            dni=dni,
            cuil=int(f"20{dni}9"),
            fch_nacimiento=date(1988, 6, 10),
            id_estado=cls.activo,
            id_rama=cls.rama,
            titulo="psicologos/titulos/test.pdf",
        )

    @classmethod
    def _crear_paciente(cls, nombres, dni):
        return Paciente.objects.create(
            nombres=nombres,
            email=f"{dni}@example.com",
            dni=dni,
            cuil=int(f"20{dni}9"),
            fch_nacimiento=date(1994, 2, 15),
            id_estado=cls.activo,
            id_ocupacion=cls.ocupacion,
            id_ciclo_vida=cls.ciclo,
            id_grado_estudio=cls.grado,
        )

    # --- Solo staff -----------------------------------------------------

    STAFF_ONLY_GET = (
        ("usuario:psicologo_list", {}),
        ("usuario:paciente_list", {}),
        ("usuario:psicologo_pendiente_list", {}),
        ("usuario:paciente_pendiente_list", {}),
        ("usuario:psicologo_pendiente_detail", {"pk": 999999}),
        ("usuario:paciente_pendiente_detail", {"pk": 999999}),
        ("usuario:psicologo_delete", {"pk": 1}),
        ("usuario:paciente_delete", {"pk": 1}),
    )

    STAFF_ONLY_POST = (
        ("usuario:psicologo_pendiente_confirmar", {"pk": 999999}),
        ("usuario:psicologo_pendiente_rechazar", {"pk": 999999}),
        ("usuario:paciente_pendiente_confirmar", {"pk": 999999}),
        ("usuario:paciente_pendiente_rechazar", {"pk": 999999}),
    )

    def test_usuarios_no_staff_no_acceden_a_vistas_de_administracion(self):
        for user in (self.user_psicologo, self.user_paciente):
            self.client.force_login(user)
            for name, kwargs in self.STAFF_ONLY_GET:
                with self.subTest(user=user.username, route=name):
                    response = self.client.get(reverse(name, kwargs=kwargs))
                    self.assertEqual(response.status_code, 403)
            for name, kwargs in self.STAFF_ONLY_POST:
                with self.subTest(user=user.username, route=name, method="POST"):
                    response = self.client.post(reverse(name, kwargs=kwargs))
                    self.assertEqual(response.status_code, 403)

    def test_no_staff_no_puede_exportar_listados_globales(self):
        self.client.force_login(self.user_paciente)
        for name in ("usuario:paciente_list", "usuario:psicologo_list"):
            for export in ("excel", "pdf"):
                with self.subTest(route=name, export=export):
                    response = self.client.get(reverse(name), {"export": export})
                    self.assertEqual(response.status_code, 403)

    def test_staff_si_accede_a_vistas_de_administracion(self):
        self.client.force_login(self.user_staff)
        for name in ("usuario:psicologo_list", "usuario:paciente_list"):
            with self.subTest(route=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)
        # El permiso se resuelve antes que el objeto: staff llega al handler (404 por pk inexistente).
        response = self.client.post(
            reverse("usuario:psicologo_pendiente_confirmar", kwargs={"pk": 999999})
        )
        self.assertEqual(response.status_code, 404)

    def test_anonimo_es_redirigido_al_login(self):
        for name, kwargs in self.STAFF_ONLY_GET:
            with self.subTest(route=name):
                response = self.client.get(reverse(name, kwargs=kwargs))
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse("login"), response["Location"])

    # --- Edicion: solo dueño o staff -------------------------------------

    def test_psicologo_no_puede_editar_ni_dar_de_baja_a_otro(self):
        self.client.force_login(self.user_psicologo)
        pk = self.otro_psicologo.pk
        for name in ("usuario:psicologo_update", "usuario:psicologo_sobre_mi_update"):
            with self.subTest(route=name, method="GET"):
                self.assertEqual(self.client.get(reverse(name, args=[pk])).status_code, 403)
            with self.subTest(route=name, method="POST"):
                response = self.client.post(reverse(name, args=[pk]), {"sobre_mi": "hackeado"})
                self.assertEqual(response.status_code, 403)
        self.assertEqual(
            self.client.post(reverse("usuario:psicologo_delete", args=[pk])).status_code, 403
        )
        self.otro_psicologo.refresh_from_db()
        self.assertEqual(self.otro_psicologo.id_estado, self.activo)
        self.assertNotEqual(self.otro_psicologo.sobre_mi, "hackeado")

    def test_paciente_no_puede_editar_ni_dar_de_baja_a_otro(self):
        self.client.force_login(self.user_paciente)
        pk = self.otro_paciente.pk
        for name in ("usuario:paciente_update", "usuario:paciente_sobre_mi_update"):
            with self.subTest(route=name, method="GET"):
                self.assertEqual(self.client.get(reverse(name, args=[pk])).status_code, 403)
            with self.subTest(route=name, method="POST"):
                response = self.client.post(reverse(name, args=[pk]), {"sobre_mi": "hackeado"})
                self.assertEqual(response.status_code, 403)
        self.assertEqual(
            self.client.post(reverse("usuario:paciente_delete", args=[pk])).status_code, 403
        )
        self.otro_paciente.refresh_from_db()
        self.assertEqual(self.otro_paciente.id_estado, self.activo)

    def test_paciente_no_puede_editar_un_psicologo_y_viceversa(self):
        self.client.force_login(self.user_paciente)
        response = self.client.get(reverse("usuario:psicologo_update", args=[self.psicologo.pk]))
        self.assertEqual(response.status_code, 403)
        self.client.force_login(self.user_psicologo)
        response = self.client.get(reverse("usuario:paciente_update", args=[self.paciente.pk]))
        self.assertEqual(response.status_code, 403)

    def test_dueño_puede_editar_su_propio_perfil(self):
        self.client.force_login(self.user_psicologo)
        self.assertEqual(
            self.client.get(reverse("usuario:psicologo_update", args=[self.psicologo.pk])).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(
                reverse("usuario:psicologo_sobre_mi_update", args=[self.psicologo.pk])
            ).status_code,
            200,
        )
        response = self.client.post(
            reverse("usuario:psicologo_sobre_mi_update", args=[self.psicologo.pk]),
            {"sobre_mi": "Mi descripcion"},
        )
        self.assertEqual(response.status_code, 302)
        self.psicologo.refresh_from_db()
        self.assertEqual(self.psicologo.sobre_mi, "Mi descripcion")

        self.client.force_login(self.user_paciente)
        self.assertEqual(
            self.client.get(reverse("usuario:paciente_update", args=[self.paciente.pk])).status_code,
            200,
        )

    def test_staff_puede_editar_cualquier_perfil(self):
        self.client.force_login(self.user_staff)
        self.assertEqual(
            self.client.get(reverse("usuario:psicologo_update", args=[self.otro_psicologo.pk])).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(reverse("usuario:paciente_update", args=[self.otro_paciente.pk])).status_code,
            200,
        )

    # --- Fichas -----------------------------------------------------------

    def test_paciente_no_ve_la_ficha_de_otro_paciente(self):
        self.client.force_login(self.user_paciente)
        response = self.client.get(reverse("usuario:paciente_detail", args=[self.otro_paciente.pk]))
        self.assertEqual(response.status_code, 403)
        own = self.client.get(reverse("usuario:paciente_detail", args=[self.paciente.pk]))
        self.assertEqual(own.status_code, 200)

    def test_psicologo_solo_ve_fichas_de_sus_pacientes_vinculados(self):
        self.client.force_login(self.user_psicologo)
        vinculado = self.client.get(reverse("usuario:paciente_detail", args=[self.paciente.pk]))
        self.assertEqual(vinculado.status_code, 200)
        ajeno = self.client.get(reverse("usuario:paciente_detail", args=[self.otro_paciente.pk]))
        self.assertEqual(ajeno.status_code, 403)

    def test_psicologo_sin_vinculo_activo_no_ve_al_paciente(self):
        PsicologoPaciente.objects.filter(id_psicologo=self.psicologo).update(id_estado=self.inactivo)
        self.client.force_login(self.user_psicologo)
        response = self.client.get(reverse("usuario:paciente_detail", args=[self.paciente.pk]))
        self.assertEqual(response.status_code, 403)

    def test_ficha_de_psicologo_visible_para_paciente_pero_no_para_otro_psicologo(self):
        self.client.force_login(self.user_paciente)
        response = self.client.get(reverse("usuario:psicologo_detail", args=[self.psicologo.pk]))
        self.assertEqual(response.status_code, 200)

        self.client.force_login(self.user_otro_psicologo)
        response = self.client.get(reverse("usuario:psicologo_detail", args=[self.psicologo.pk]))
        self.assertEqual(response.status_code, 403)

        self.client.force_login(self.user_psicologo)
        response = self.client.get(reverse("usuario:psicologo_detail", args=[self.psicologo.pk]))
        self.assertEqual(response.status_code, 200)

    def test_paciente_no_ve_ficha_de_psicologo_inactivo_sin_vinculo(self):
        Psicologo.objects.filter(pk=self.otro_psicologo.pk).update(id_estado=self.inactivo)
        self.client.force_login(self.user_paciente)
        response = self.client.get(reverse("usuario:psicologo_detail", args=[self.otro_psicologo.pk]))
        self.assertEqual(response.status_code, 403)
