"""Telegram webhook (production): so'rov maxfiy sarlavha bilan tekshiriladi, update bot bilan bir xil ishlanadi.

Bot bitta (barcha markazlar uchun), shuning uchun manzil ommaviy domenda (config/urls_public.py).
Markazga yo'naltirish routing.py da: /start <sxema>_<token>.
"""

import hmac
import json
import logging

from django.conf import settings
from django.db import Error as DatabaseError
from django.http import (
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    JsonResponse,
)
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import routing, telegram

logger = logging.getLogger(__name__)

SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


def secret_matches(received):
    expected = settings.TELEGRAM_WEBHOOK_SECRET
    if not expected or not received:
        return False
    return hmac.compare_digest(received.encode("utf-8"), expected.encode("utf-8"))


@csrf_exempt
@require_POST
def telegram_webhook(request):
    if not secret_matches(request.headers.get(SECRET_HEADER, "")):
        return HttpResponseForbidden()
    try:
        update = json.loads(request.body)
    except ValueError:
        return HttpResponseBadRequest()
    if not isinstance(update, dict) or not isinstance(update.get("update_id"), int):
        return HttpResponseBadRequest()
    try:
        routing.process_update(update)
    except telegram.TelegramError as exc:
        logger.warning("Webhook: javob yuborilmadi: %s", exc)
    except DatabaseError:
        logger.exception("Webhook update %s: ma'lumotlar bazasi xatosi", update["update_id"])
        return HttpResponse(status=500)  # Telegram qayta yuboradi
    except Exception:
        logger.exception("Webhook update %s qayta ishlashda xato", update["update_id"])
    return JsonResponse({"ok": True})
