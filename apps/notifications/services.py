"""Telegram bildirishnomalari: ulash, qarz eslatmasi, bot buyruqlari."""

import hashlib
import secrets
import time
from collections import OrderedDict
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.core.branding import center_name
from apps.finance.services import get_debtors

from . import messages, telegram
from .models import NotificationLog, TelegramContact, TelegramLinkToken

TOKEN_TTL_HOURS = 72
LOCAL_TZ = ZoneInfo("Asia/Tashkent")
MAX_ATTEMPTS = 6
GLOBAL_PAUSE = 1 / 30  # Telegram: ~30 xabar/soniya umumiy
CHAT_INTERVAL = 1.0  # bitta chatga ~1 xabar/soniya

# Xabar turi -> ota-ona sozlamasi (TelegramContact.notify_*)
KIND_CATEGORY = {
    "debt": "notify_payments",
    "payment": "notify_payments",
    "monthly": "notify_payments",
    "payment_due": "notify_payments",
    "attendance": "notify_attendance",
    "schedule": "notify_schedule",
    "lesson_reminder": "notify_reminders",
    "announcement": "notify_announcements",
}

_last_sent_to_chat = {}  # chat_id -> time.monotonic()


def money(amount):
    return f"{abs(amount):,}".replace(",", " ")


# --- Ulash ---------------------------------------------------------------


def hash_token(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create_link_token(student, user=None):
    """Bir martalik token. Bazada faqat SHA-256 xesh saqlanadi; asl qiymat `raw_token` da bir marta ko'rinadi."""
    raw = secrets.token_urlsafe(24)
    token = TelegramLinkToken.objects.create(
        student=student,
        token=hash_token(raw),
        created_by=user,
        expires_at=timezone.now() + timedelta(hours=TOKEN_TTL_HOURS),
    )
    token.raw_token = raw
    return token


def deep_link(token):
    """Bitta Yurtora boti: havolada markaz kodi bor (routing.payload_for)."""
    from .routing import payload_for

    username = settings.TELEGRAM_BOT_USERNAME.lstrip("@")
    raw = getattr(token, "raw_token", token.token)
    return f"https://t.me/{username}?start={payload_for(raw)}" if username else ""


def link_chat(token_value, chat_id, username="", language_code=""):
    """Tokenni ishlatib chatni o'quvchiga bog'laydi. Yaroqsiz bo'lsa None qaytaradi."""
    # Eski (xeshlanmagan, 32 belgi) tokenlar ham ishlaydi; 64 belgili qiymat xesh deb qabul qilinmaydi
    lookup = Q(token=hash_token(token_value))
    if len(token_value) != 64:
        lookup |= Q(token=token_value)
    with transaction.atomic():
        token = (
            TelegramLinkToken.objects.select_for_update()
            .select_related("student")
            .filter(lookup, used_at__isnull=True, expires_at__gt=timezone.now())
            .first()
        )
        if token is None:
            return None
        token.used_at = timezone.now()
        token.save(update_fields=["used_at"])
        try:
            with transaction.atomic():
                contact, created = TelegramContact.objects.get_or_create(
                    student=token.student,
                    chat_id=chat_id,
                    defaults={
                        "username": username[:64],
                        "language": "ru" if (language_code or "").startswith("ru") else "uz",
                        "consent_at": timezone.now(),
                    },
                )
        except IntegrityError:
            contact = TelegramContact.objects.get(student=token.student, chat_id=chat_id)
            created = False
        if not created:
            contact.is_active = True  # qayta ulanish — yangi rozilik
            contact.consent_at = timezone.now()
            contact.save(update_fields=["is_active", "consent_at"])
        return token.student


def unlink_chat(chat_id):
    return TelegramContact.objects.filter(chat_id=chat_id, is_active=True).update(
        is_active=False
    )


# --- Qarz eslatmasi --------------------------------------------------------


def debts_by_student():
    """[{student, total (musbat), groups: [(guruh nomi, summa)]}], eng katta qarz birinchi."""
    grouped = OrderedDict()
    for item in get_debtors():
        student = item["student"]
        if student is None:
            continue
        entry = grouped.setdefault(student.pk, {"student": student, "total": 0, "groups": []})
        amount = abs(item["balance"])
        entry["total"] += amount
        entry["groups"].append((item["group"].name if item["group"] else "—", amount))
    return sorted(grouped.values(), key=lambda e: -e["total"])


def build_debt_message(student, groups):
    lines = [
        f"Assalomu alaykum! «{center_name()}»: to'lov eslatmasi.",
        f"{student.full_name} bo'yicha to'lanmagan qarzdorlik mavjud:",
    ]
    lines += [f"• {name}: {money(amount)} so'm" for name, amount in groups]
    if len(groups) > 1:
        lines.append(f"Jami: {money(sum(a for _, a in groups))} so'm")
    lines.append(
        "Iltimos, to'lovni amalga oshiring. Savollar bo'lsa, administratorga murojaat qiling."
    )
    return "\n".join(lines)


def last_reminder_at(student_ids):
    """{student_id: oxirgi eslatma vaqti} — yuborilgan va navbatdagilar (qayta yuborilmasligi uchun)."""
    result = {}
    logs = NotificationLog.objects.filter(
        student_id__in=student_ids,
        kind=NotificationLog.Kind.DEBT,
        status__in=[NotificationLog.Status.SENT, NotificationLog.Status.PENDING],
    ).order_by("created_at")
    for log in logs:
        result[log.student_id] = log.created_at
    return result


def cooldown_active(sent_at):
    if sent_at is None:
        return False
    return sent_at > timezone.now() - timedelta(days=settings.TELEGRAM_REMINDER_COOLDOWN_DAYS)


def students_with_telegram(student_ids):
    return set(
        TelegramContact.objects.filter(student_id__in=student_ids, is_active=True).values_list(
            "student_id", flat=True
        )
    )


def send_debt_reminder(student, groups, user=None):
    """O'quvchining barcha faol chatlariga yuboradi. (yuborildi, xato) sonini qaytaradi."""
    text = build_debt_message(student, groups)
    sent = failed = 0
    for contact in student.telegram_contacts.filter(is_active=True):
        try:
            telegram.send_message(contact.chat_id, text)
            status, error = NotificationLog.Status.SENT, ""
            sent += 1
        except telegram.TelegramError as exc:
            status, error = NotificationLog.Status.FAILED, str(exc)[:255]
            failed += 1
            if exc.blocked:
                contact.is_active = False
                contact.save(update_fields=["is_active"])
        NotificationLog.objects.create(
            student=student,
            chat_id=contact.chat_id,
            kind=NotificationLog.Kind.DEBT,
            text=SENT_TEXT_PLACEHOLDER,  # ism va summa bazada saqlanmaydi (shaxsiy ma'lumot)
            status=status,
            error=error,
            sent_by=user,
        )
    return sent, failed


def queue_debt_reminder(student, groups, user=None):
    """Eslatmani yuborish navbatiga qo'yadi (veb-so'rov Telegram'ni kutmaydi). Navbatga qo'yilgan chatlar soni."""
    text = build_debt_message(student, groups)
    queued = 0
    for contact in student.telegram_contacts.filter(is_active=True):
        try:
            with transaction.atomic():
                NotificationLog.objects.create(
                    student=student,
                    chat_id=contact.chat_id,
                    kind=NotificationLog.Kind.DEBT,
                    text=text,
                    status=NotificationLog.Status.PENDING,
                    sent_by=user,
                )
            queued += 1
        except IntegrityError:
            pass  # shu chat uchun allaqachon navbatda
    return queued


SENT_TEXT_PLACEHOLDER = "Qarz eslatmasi (matn saqlanmaydi)"


# --- Yuborish: retry, limitlar, tinch soatlar ---------------------------------


def is_quiet_time(now=None):
    """Tinch soatlar (Asia/Tashkent): shoshilinch bo'lmagan xabarlar ertalabgacha kechiktiriladi."""
    start, end = settings.TELEGRAM_QUIET_START_HOUR, settings.TELEGRAM_QUIET_END_HOUR
    hour = (now or timezone.now()).astimezone(LOCAL_TZ).hour
    if start > end:  # tun yarmidan o'tadi: 22..08
        return hour >= start or hour < end
    return start <= hour < end


def quiet_period_end(now=None):
    local = (now or timezone.now()).astimezone(LOCAL_TZ)
    end = local.replace(hour=settings.TELEGRAM_QUIET_END_HOUR, minute=0, second=0, microsecond=0)
    if end <= local:
        end += timedelta(days=1)
    return end


def backoff_seconds(attempts):
    """30s, 60s, 120s ... 1 soatgacha."""
    return min(30 * 2 ** max(attempts - 1, 0), 3600)


def _due_filter(now):
    return Q(send_after__isnull=True) | Q(send_after__lte=now)


def _throttle(chat_id, sleep):
    last = _last_sent_to_chat.get(chat_id)
    if last is not None:
        wait = CHAT_INTERVAL - (time.monotonic() - last)
        if wait > 0:
            sleep(wait)


def _finish(log, status, error=""):
    log.status = status
    log.error = error[:255]
    log.text = SENT_TEXT_PLACEHOLDER  # yakuniy holatda ism va summa bazada saqlanmaydi (shaxsiy ma'lumot)
    log.save(update_fields=["status", "error", "text", "attempts"])


def _deliver(log, now, sleep):
    """Bitta xabarni qayta ishlaydi. Telegram 429 bergan bo'lsa True (partiyani to'xtatish kerak)."""
    from . import events

    contact = TelegramContact.objects.filter(student_id=log.student_id, chat_id=log.chat_id).first()
    category = KIND_CATEGORY.get(log.kind)
    if contact is None or not contact.is_active or (category and not getattr(contact, category)):
        _finish(log, NotificationLog.Status.CANCELLED, "ota-ona o'chirgan yoki ulanish yo'q")
        return False

    if not log.urgent and is_quiet_time(now):
        log.send_after = quiet_period_end(now)
        log.save(update_fields=["send_after"])
        return False

    text = log.text
    if log.kind == NotificationLog.Kind.ATTENDANCE:
        # Belgi yuborish paytida qayta tekshiriladi: o'qituvchi tuzatgan bo'lsa, xabar ketmaydi
        text = events.current_attendance_text(log.ref, contact.language)
        if text is None:
            _finish(log, NotificationLog.Status.CANCELLED, "belgi o'zgartirilgan")
            return False

    _throttle(log.chat_id, sleep)
    try:
        telegram.send_message(log.chat_id, text)
    except telegram.TelegramError as exc:
        return _handle_error(log, exc, now)
    finally:
        _last_sent_to_chat[log.chat_id] = time.monotonic()
    log.attempts += 1
    _finish(log, NotificationLog.Status.SENT)
    sleep(GLOBAL_PAUSE)
    return False


def _handle_error(log, exc, now):
    if exc.blocked:
        # Bot bloklangan: shu chat nofaol, qayta urinilmaydi
        TelegramContact.objects.filter(chat_id=log.chat_id).update(is_active=False)
        log.attempts += 1
        _finish(log, NotificationLog.Status.FAILED, "bot bloklangan (403)")
        return False
    if exc.retry_after:
        log.send_after = now + timedelta(seconds=exc.retry_after)
        log.error = f"limit, {exc.retry_after}s dan keyin"[:255]
        log.save(update_fields=["send_after", "error"])
        return True
    log.attempts += 1
    if exc.permanent or log.attempts >= MAX_ATTEMPTS:
        _finish(log, NotificationLog.Status.FAILED, str(exc))
    else:
        log.send_after = now + timedelta(seconds=backoff_seconds(log.attempts))
        log.error = str(exc)[:255]
        log.save(update_fields=["send_after", "error", "attempts"])
    return False


def process_pending_notifications(limit=25, pause=GLOBAL_PAUSE, now=None, sleep=time.sleep):
    """Navbatdagi xabarlarni yuboradi (bot chaqiradi). Qayta ishlangan xabarlar soni.

    Xato bo'lsa eksponensial backoff bilan qayta uriniladi (MAX_ATTEMPTS dan keyin xato); 429 da retry_after
    kutiladi; 403 da chat nofaol bo'ladi. Har xabar o'z tranzaksiyasida: bot to'xtasa, xabar yo'qolmaydi.
    """
    now = now or timezone.now()
    ids = list(
        NotificationLog.objects.filter(status=NotificationLog.Status.PENDING)
        .filter(_due_filter(now))
        .order_by("id")
        .values_list("id", flat=True)[:limit]
    )
    done = 0
    for log_id in ids:
        with transaction.atomic():
            log = (
                NotificationLog.objects.select_for_update(skip_locked=True)
                .filter(pk=log_id, status=NotificationLog.Status.PENDING)
                .first()
            )
            if log is None:
                continue
            rate_limited = _deliver(log, now, sleep if pause else (lambda seconds: None))
        done += 1
        if rate_limited:
            break
    return done


def pending_count(now=None):
    """Hozir yuborishga tayyor xabarlar (kechiktirilganlari vaqti kelmaguncha hisoblanmaydi)."""
    return (
        NotificationLog.objects.filter(status=NotificationLog.Status.PENDING)
        .filter(_due_filter(now or timezone.now()))
        .count()
    )


# --- Bot buyruqlari ----------------------------------------------------------

def help_text() -> str:
    return (
        f"Assalomu alaykum! Bu «{center_name()}» boti.\n"
        "Ulanish uchun administratordan olgan havolani bosing.\n"
        "Bildirishnomalarni to'xtatish: /stop"
    )


def handle_update(update):
    """Bitta Telegram update'ni qayta ishlaydi; (chat_id, javob matni) yoki None qaytaradi."""
    message = update.get("message") or {}
    chat = message.get("chat") or {}
    text = (message.get("text") or "").strip()
    chat_id = chat.get("id")
    if not chat_id or not text.startswith("/"):
        return None
    # Faqat shaxsiy chat: guruhlarga qarz ma'lumoti yuborilmasin
    if chat.get("type") != "private":
        return None

    command, _, argument = text.partition(" ")
    command = command.split("@")[0].lower()
    sender = message.get("from") or {}
    username = sender.get("username", "") or ""
    code = sender.get("language_code", "") or ""
    lang = "ru" if code.startswith("ru") else "uz"

    if command == "/start":
        argument = argument.strip()[:128]
        if not argument:
            return chat_id, help_text(lang)
        if argument.startswith("admin_"):
            from . import digest

            user = digest.link_admin_chat(argument[len("admin_"):], chat_id, username)
            if user is None:
                return chat_id, "Havola yaroqsiz yoki muddati tugagan. CRM'dan yangisini oling."
            return chat_id, (
                f"Ulandi: {user.get_username()}. Har hafta qarzdorlar ro'yxati shu yerga keladi, "
                "yuborish faqat sizning tasdig'ingizdan keyin.\nTo'xtatish: /stop"
            )
        student = link_chat(argument, chat_id, username)
        if student is None:
            return chat_id, (
                "Havola yaroqsiz yoki muddati tugagan. Administratordan yangi havola so'rang."
            )
        return chat_id, (
            f"Ulandi: {student.full_name}. Bundan buyon shu yerga davomat, to'lov va oylik hisobot xabarlari keladi.\n"
            "To'xtatish: /stop"
        )
    if command == "/stop":
        from . import digest

        count = unlink_chat(chat_id) + digest.deactivate_admin_chat(chat_id)
        return chat_id, messages.t(lang, "stopped" if count else "nothing_active")
    return chat_id, help_text(lang)
