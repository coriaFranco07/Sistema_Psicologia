"""Obras sociales y modalidad de pago.

- El psicologo indica como atiende: particular, con reintegro y/o con que
  obras sociales y prepagas.
- Para cada paciente vinculado registra su modalidad de pago y, si es de obra
  social, afiliado, plan, coseguro y sesiones autorizadas.

El sistema no factura ni cobra a las obras sociales: ordena la informacion
para que el psicologo lleve el control y arme su presentacion mensual.
"""

from django.contrib import messages
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.generic import UpdateView

from .forms import PsicologoCoberturaForm, VinculoCoberturaForm
from .models import Psicologo, PsicologoPaciente
from .views import PsicologoOwnerOrStaffMixin, PsicologoPerfilOwnerOrStaffMixin


class PsicologoCoberturaUpdateView(PsicologoPerfilOwnerOrStaffMixin, UpdateView):
    model = Psicologo
    form_class = PsicologoCoberturaForm
    template_name = "psicologo/psicologo_cobertura_form.html"
    context_object_name = "psicologo"

    def get_success_url(self):
        # El psicologo llega desde el menu: se queda en la pantalla. El staff vuelve a la ficha.
        es_staff = self.request.user.is_staff or self.request.user.is_superuser
        destino = "usuario:psicologo_detail" if es_staff else "usuario:psicologo_cobertura_update"
        return reverse(destino, kwargs={"pk": self.object.pk})

    def form_valid(self, form):
        messages.success(self.request, "Coberturas actualizadas correctamente.")
        return super().form_valid(form)


class VinculoCoberturaUpdateView(PsicologoOwnerOrStaffMixin, UpdateView):
    model = PsicologoPaciente
    form_class = VinculoCoberturaForm
    template_name = "psicologo/vinculo_cobertura_form.html"
    context_object_name = "relacion"

    def get_object(self, queryset=None):
        queryset = self.get_owner_filtered_queryset(
            PsicologoPaciente.objects.select_related("id_psicologo", "id_paciente", "obra_social")
        )
        return get_object_or_404(queryset, pk=self.kwargs["pk"])

    def get_form_kwargs(self):
        # El form de cobertura no recibe user/psicologo (a diferencia de los CRUD heredados).
        return super(PsicologoOwnerOrStaffMixin, self).get_form_kwargs()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from apps.agenda.services import sesiones_usadas

        relacion = self.object
        context["sesiones_usadas"] = sesiones_usadas(relacion)
        return context

    def get_success_url(self):
        return reverse("usuario:psicologo_paciente_list")

    def form_valid(self, form):
        from apps.agenda.precios import ajustando_agendados

        with ajustando_agendados(self.object.id_psicologo_id) as ajuste:
            respuesta = super().form_valid(form)
        aviso = "Precio y cobertura del paciente actualizados."
        if ajuste.cantidad:
            aviso += f" También cambiamos el precio de sus turnos ya agendados ({ajuste.cantidad})."
        messages.success(self.request, aviso)
        return respuesta
