"""Links que sirven igual para la historia de un paciente y para la de una pareja o familia."""

from django import template
from django.urls import reverse

register = template.Library()


@register.simple_tag
def historia_url(nombre, historia):
    return historia.url(nombre)


@register.simple_tag
def nota_url(turno, volver=""):
    """Escribir la nota de esa sesion, en la historia que corresponde."""
    base = (
        reverse("clinica:nota_nueva_conjunta", args=[turno.grupo_id])
        if turno.grupo_id
        else reverse("clinica:nota_nueva", args=[turno.paciente_id])
    )
    return f"{base}?turno={turno.pk}" + (f"&volver={volver}" if volver else "")
