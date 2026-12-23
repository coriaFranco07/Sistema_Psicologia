from django.urls import path

from .views import ChatAdjuntoView, ChatMarkReadView, ChatWorkspaceView


app_name = "chat"


urlpatterns = [
    # Workspace principal: muestra la primera conversacion disponible.
    path("", ChatWorkspaceView.as_view(), name="conversation_list"),
    # Variante con conversacion seleccionada desde la columna izquierda.
    path("conversaciones/<int:pk>/", ChatWorkspaceView.as_view(), name="conversation_detail"),
    path("conversaciones/<int:pk>/adjunto/", ChatAdjuntoView.as_view(), name="conversation_adjunto"),
    path("conversaciones/<int:pk>/marcar-leido/", ChatMarkReadView.as_view(), name="conversation_mark_read"),
]
