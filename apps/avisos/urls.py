from django.urls import path

from .views import BajaView, ClaveView, SuscribirView

app_name = "avisos"

urlpatterns = [
    path("clave/", ClaveView.as_view(), name="clave"),
    path("suscribir/", SuscribirView.as_view(), name="suscribir"),
    path("baja/", BajaView.as_view(), name="baja"),
]
