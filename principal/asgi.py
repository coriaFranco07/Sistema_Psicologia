"""
ASGI config for Sistema_Psicologia project.

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/4.2/howto/deployment/asgi/
"""

import os

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'principal.settings')

from django.core.asgi import get_asgi_application

django_asgi_app = get_asgi_application()


async def application(scope, receive, send):
    if scope["type"] == "websocket":
        from apps.chat.websocket import websocket_application

        await websocket_application(scope, receive, send)
        return
    await django_asgi_app(scope, receive, send)
