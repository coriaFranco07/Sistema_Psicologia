import json

from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse


class PwaTests(TestCase):
    def test_manifest_valido_con_iconos_existentes(self):
        response = self.client.get(reverse("manifest"))
        self.assertEqual(response["Content-Type"], "application/manifest+json")
        datos = json.loads(response.content)
        self.assertEqual(datos["start_url"], "/app/")
        for icono in datos["icons"]:
            self.assertTrue(finders.find(icono["src"].removeprefix("/static/")), icono["src"])

    def test_service_worker_y_sin_conexion(self):
        response = self.client.get(reverse("service_worker"))
        self.assertEqual(response["Content-Type"], "application/javascript")
        self.assertContains(response, "/sin-conexion/")
        self.assertEqual(self.client.get(reverse("sin_conexion")).status_code, 200)

    def test_la_app_abre_en_el_login_sin_sesion(self):
        self.assertRedirects(self.client.get(reverse("app_inicio")), reverse("login"))

    def test_portada_ofrece_descargar_la_app(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, "Descargar app")
        self.assertContains(response, reverse("manifest"))
