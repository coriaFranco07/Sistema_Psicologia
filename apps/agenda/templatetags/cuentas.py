"""Links que sirven igual para una sesion individual y para una de pareja o familia."""

from django import template
from django.urls import reverse

register = template.Library()


@register.simple_tag
def cuenta_url(nombre, cuenta):
    """`cuenta` es un Turno o la parte de un participante: cada uno tiene su direccion."""
    return reverse(f"agenda:{'parte_' if cuenta.es_parte else ''}{nombre}", args=[cuenta.pk])
