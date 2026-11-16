"""Ota-ona buyruqlari: /children, /language, /settings va inline tugmalar.

Bot bitta, markazlar ko'p: ota-ona turli markazlarda farzandlari bo'lishi mumkin, shuning uchun buyruqlar
barcha faol markaz sxemalarini aylanib chiqadi. Ota-ona faqat o'z chat_id siga ulangan o'quvchilarni ko'radi.
"""

import time
from collections import defaultdict, deque

from django_tenants.utils import schema_context

from apps.core.branding import center_name
from apps.tenants.services import active_center_schemas

from . import messages, telegram
from .models import TelegramContact

RATE_LIMIT = 10  # buyruq
RATE_WINDOW = 60  # soniya
_hits = defaultdict(deque)
_warned = {}

CATEGORIES = ["payments", "attendance", "schedule", "reminders", "announcements"]
LANG_BUTTONS = [("O'zbekcha", "lang:uz"), ("Русский", "lang:ru")]


def rate_limit_state(chat_id, now=None):
    """0 — ruxsat; 1 — limit oshdi (bir marta ogohlantiriladi); 2 — jim rad etiladi."""
    now = now if now is not None else time.monotonic()
    hits = _hits[chat_id]
    while hits and now - hits[0] > RATE_WINDOW:
        hits.popleft()
    if len(hits) >= RATE_LIMIT:
        if _warned.get(chat_id, -RATE_WINDOW - 1) + RATE_WINDOW < now:
            _warned[chat_id] = now
            return 1
        return 2
    hits.append(now)
    return 0


def reset_rate_limits():
    _hits.clear()
    _warned.clear()


def _guess_language(telegram_code):
    return "ru" if (telegram_code or "").startswith("ru") else messages.DEFAULT_LANG


def chat_contacts(chat_id):
    """[(sxema, [TelegramContact, ...])] — bu chat ulangan faol aloqalar, markaz bo'yicha."""
    result = []
    for schema in active_center_schemas():
        with schema_context(schema):
            contacts = list(
                TelegramContact.objects.filter(chat_id=chat_id, is_active=True).select_related("student")
            )
            if contacts:
                result.append((schema, contacts))
    return result


def language_for(chat_id, telegram_code=""):
    for schema in active_center_schemas():
        with schema_context(schema):
            language = (
                TelegramContact.objects.filter(chat_id=chat_id, is_active=True)
                .values_list("language", flat=True)
                .first()
            )
        if language:
            return messages.normalize(language)
    return _guess_language(telegram_code)


def update_everywhere(chat_id, **fields):
    """Chatning barcha markazlardagi faol aloqalarida maydonlarni yangilaydi. Yangilangan aloqalar soni."""
    count = 0
    for schema in active_center_schemas():
        with schema_context(schema):
            count += TelegramContact.objects.filter(chat_id=chat_id, is_active=True).update(**fields)
    return count


def children_text(chat_id, lang):
    from apps.groups.models import Enrollment

    blocks = []
    for schema, contacts in chat_contacts(chat_id):
        with schema_context(schema):
            groups = defaultdict(list)
            enrollments = Enrollment.objects.filter(
                student_id__in=[c.student_id for c in contacts], status__in=["active", "trial"]
            ).select_related("group")
            for enrollment in enrollments:
                groups[enrollment.student_id].append(enrollment.group.name)
            lines = [f"«{center_name()}»"]
            for contact in contacts:
                names = ", ".join(groups.get(contact.student_id, [])) or messages.t(lang, "no_group")
                lines.append(f"• {contact.student.full_name} — {names}")
            blocks.append("\n".join(lines))
    if not blocks:
        return messages.t(lang, "not_linked")
    return messages.t(lang, "children_title") + "\n\n" + "\n\n".join(blocks)


def _first_contact(chat_id):
    for _schema, contacts in chat_contacts(chat_id):
        return contacts[0]
    return None


def settings_reply(chat_id, lang):
    """Joriy sozlamalar: birinchi topilgan aloqaning qiymati (hammasi bir xil yangilanadi)."""
    contact = _first_contact(chat_id)
    if contact is None:
        return messages.t(lang, "not_linked"), None
    keyboard = []
    for name in CATEGORIES:
        enabled = getattr(contact, f"notify_{name}")
        label = messages.t(lang, f"cat_{name}")
        state = messages.t(lang, "on" if enabled else "off")
        keyboard.append(
            [{"text": f"{'✅' if enabled else '🚫'} {label}: {state}", "callback_data": f"set:{name}"}]
        )
    return messages.t(lang, "settings_title"), {"inline_keyboard": keyboard}


def language_reply(lang):
    keyboard = [[{"text": label, "callback_data": data} for label, data in LANG_BUTTONS]]
    return messages.t(lang, "language_prompt"), {"inline_keyboard": keyboard}


def handle_command(command, argument, chat_id, telegram_code=""):
    """(chat_id, matn[, reply_markup]) — /children, /language, /settings."""
    lang = language_for(chat_id, telegram_code)
    if command == "/children":
        return chat_id, children_text(chat_id, lang)
    if command == "/language":
        chosen = argument.strip().lower()
        if chosen in messages.LANGS:
            if update_everywhere(chat_id, language=chosen):
                return chat_id, messages.t(chosen, "language_set")
            return chat_id, messages.t(lang, "not_linked")
        text, markup = language_reply(lang)
        return chat_id, text, markup
    if command == "/settings":
        text, markup = settings_reply(chat_id, lang)
        return (chat_id, text, markup) if markup else (chat_id, text)
    return chat_id, messages.t(lang, "help_public")


def is_parent_callback(callback):
    return (callback.get("data") or "").split(":", 1)[0] in ("lang", "set")


def handle_callback(callback):
    """Til va sozlama tugmalari. Faqat tugma bosilgan chat o'zgaradi (chat_id xabardan olinadi)."""
    callback_id = callback.get("id")
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if chat.get("type") != "private" or not chat_id:
        return
    action, _, value = (callback.get("data") or "").partition(":")
    lang = language_for(chat_id)
    if action == "lang" and value in messages.LANGS:
        if update_everywhere(chat_id, language=value):
            telegram.answer_callback_query(callback_id, messages.t(value, "language_set"))
        else:
            telegram.answer_callback_query(callback_id, messages.t(lang, "denied"))
        return
    if action == "set" and value in CATEGORIES:
        contact = _first_contact(chat_id)
        if contact is None:
            telegram.answer_callback_query(callback_id, messages.t(lang, "denied"))
            return
        update_everywhere(chat_id, **{f"notify_{value}": not getattr(contact, f"notify_{value}")})
        telegram.answer_callback_query(callback_id)
        text, markup = settings_reply(chat_id, lang)
        telegram.send_message(chat_id, text, reply_markup=markup)
        return
    telegram.answer_callback_query(callback_id)
