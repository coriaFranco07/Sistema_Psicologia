from django.db import models

from . import CatalogoBaseModel


class ObraSocial(CatalogoBaseModel):
    """Obras sociales y prepagas (coberturas) que puede aceptar un psicologo."""

    id_obra_social = models.AutoField(primary_key=True, db_column="id_obra_social")
    dsc_obra_social = models.CharField(max_length=150, db_column="dsc_obra_social", unique=True)

    class Meta:
        db_table = "obra_social"
        ordering = ("dsc_obra_social", "id_obra_social")
        verbose_name = "obra social"
        verbose_name_plural = "obras sociales"

    def __str__(self):
        return self.dsc_obra_social
