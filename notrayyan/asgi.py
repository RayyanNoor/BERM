"""ASGI config for notrayyan."""
import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "notrayyan.settings")

application = get_asgi_application()
