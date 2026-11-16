"""Yurtora ommaviy qismi (yurtora.uz): bosh sahifa, ro'yxatdan o'tish, Yurtora xodimlari uchun admin."""

from django.contrib import admin
from django.urls import include, path

from apps.notifications.webhook import telegram_webhook
from apps.tenants import views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("panel/", include("apps.tenants.panel_urls", namespace="panel")),
    path("healthz/", views.healthz),
    path("telegram/webhook/", telegram_webhook, name="telegram_webhook"),
    path("_tls/check/", views.tls_check),
    path("", include("apps.tenants.urls", namespace="public")),
]
