"""Ota-onalar boti (umumiy Yurtora boti): token, uz/ru matnlar, retry, 403/429, tinch soatlar, jadval, eslatmalar, buyruqlar."""

import json
from datetime import UTC, date, datetime, time, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.courses.models import Course
from apps.finance import services as finance
from apps.groups.models import Enrollment, Group
from apps.notifications import events, messages, parent_bot, routing, services, telegram
from apps.notifications.models import (
    NotificationLog,
    NotifySettings,
    TelegramContact,
    TelegramLinkToken,
)
from apps.schedule.models import Lesson, Room
from apps.schedule.services import (
    cancel_lesson,
    reassign_future_lessons,
    reschedule_lesson,
)
from apps.students.models import Student
from apps.teachers.models import Teacher

pytestmark = pytest.mark.django_db

UTC = UTC
# Ishchi "hozir": ertaga 06:00 UTC (Toshkentda 11:00) — test qaysi vaqtda ishga tushmasin, kunduzgi vaqt
RUN_AT = (datetime.now(UTC) + timedelta(days=1)).replace(hour=6, minute=0, second=0, microsecond=0)
NIGHT = datetime(2026, 11, 8, 20, 0, tzinfo=UTC)  # Toshkentda 01:00


class FakeTelegram:
    def __init__(self, monkeypatch):
        self.sent = []
        self.errors = []  # navbat: har chaqiruvda bittadan exception ko'tariladi
        monkeypatch.setattr(telegram, "send_message", self.send)
        monkeypatch.setattr(telegram, "answer_callback_query", lambda cid, text="": None)

    def send(self, chat_id, text, reply_markup=None, **kwargs):
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append((chat_id, text))


@pytest.fixture
def tg(monkeypatch, settings):
    settings.TELEGRAM_BOT_TOKEN = "123:TEST"
    settings.TELEGRAM_BOT_USERNAME = "yurtora_test_bot"
    parent_bot.reset_rate_limits()
    services._last_sent_to_chat.clear()
    return FakeTelegram(monkeypatch)


@pytest.fixture
def world(director_user):
    today = timezone.localdate()
    teacher = Teacher.objects.create(full_name="Ustoz", phone="+998900000093")
    course = Course.objects.create(name="Matematika", monthly_price=300000)
    group = Group.objects.create(name="Mat-1", course=course, teacher=teacher, start_date=today - timedelta(days=40))
    room = Room.objects.create(name="1")
    student = Student.objects.create(first_name="Ali", last_name="Aliyev", phone="")
    start = today - timedelta(days=70)
    Enrollment.objects.create(student=student, group=group, status="active", start_date=start, paid_from=start)
    return {"student": student, "group": group, "user": director_user, "room": room, "teacher": teacher, "course": course}


def contact(student, chat_id=777, **kwargs):
    return TelegramContact.objects.create(student=student, chat_id=chat_id, **kwargs)


def make_lesson(world, day=None, start=time(15, 0)):
    return Lesson.objects.create(
        group=world["group"], date=day or timezone.localdate(), start_time=start, end_time=time(16, 0),
        room=world["room"], teacher=world["teacher"],
    )


def pay(world, amount=300000):
    return finance.register_payment(
        world["student"], world["group"], amount, "cash", world["user"], timezone.localdate()
    )


def run(now=None):
    return services.process_pending_notifications(pause=0, now=now or RUN_AT, sleep=lambda s: None)


def due_now():
    NotificationLog.objects.update(send_after=RUN_AT - timedelta(minutes=1))


# --- Token ---------------------------------------------------------------------------


def test_token_stored_hashed_single_use_legacy_and_ttl(world):
    token = services.create_link_token(world["student"])
    assert token.token != token.raw_token and len(token.token) == 64
    assert services.link_chat(token.token, 1) is None  # xeshning o'zi token emas
    assert services.link_chat(token.raw_token, 1) == world["student"]
    assert services.link_chat(token.raw_token, 2) is None  # bir martalik
    expired = services.create_link_token(world["student"])
    TelegramLinkToken.objects.filter(pk=expired.pk).update(expires_at=timezone.now() - timedelta(hours=1))
    assert services.link_chat(expired.raw_token, 3) is None
    TelegramLinkToken.objects.create(
        student=world["student"], token="legacy-plain-token", expires_at=timezone.now() + timedelta(hours=1)
    )
    assert services.link_chat("legacy-plain-token", 5) == world["student"]


def test_link_records_consent_and_language_from_telegram(world):
    token = services.create_link_token(world["student"])
    assert services.link_chat(token.raw_token, 10, "p", "ru") == world["student"]
    c = TelegramContact.objects.get(chat_id=10)
    assert c.consent_at is not None and c.language == "ru"
    assert c.notify_payments and c.notify_attendance and c.notify_schedule


# --- Matnlar ------------------------------------------------------------------------


def test_money_and_texts_in_both_languages(world):
    assert messages.money(1500000, "uz") == "1 500 000 so'm"
    assert messages.money(1500000, "ru") == "1 500 000 сум"
    entry = pay(world, 1500000)
    uz = events.payment_text(entry, "uz")
    ru = events.payment_text(entry, "ru")
    assert "to'lov qabul qilindi" in uz and "1 500 000 so'm" in uz
    assert "оплата получена" in ru and "1 500 000 сум" in ru and "Оплачено вперёд" in ru


# --- Tinch soatlar va backoff -----------------------------------------------------------


def test_quiet_hours_asia_tashkent(settings):
    settings.TELEGRAM_QUIET_START_HOUR = 22
    settings.TELEGRAM_QUIET_END_HOUR = 8
    assert services.is_quiet_time(NIGHT) and not services.is_quiet_time(RUN_AT)
    assert services.is_quiet_time(datetime(2026, 11, 9, 2, 59, tzinfo=UTC))  # 07:59 Toshkent
    assert not services.is_quiet_time(datetime(2026, 11, 9, 3, 0, tzinfo=UTC))  # 08:00
    end = services.quiet_period_end(NIGHT)
    assert end.hour == 8 and end > NIGHT


def test_backoff_is_exponential_and_capped():
    assert [services.backoff_seconds(n) for n in (1, 2, 3)] == [30, 60, 120]
    assert services.backoff_seconds(20) == 3600


# --- Idempotentlik va yuborish ---------------------------------------------------------


def test_payment_event_is_idempotent_even_after_sent(world, tg, django_capture_on_commit_callbacks):
    contact(world["student"])
    with django_capture_on_commit_callbacks(execute=True):
        entry = pay(world)
    assert NotificationLog.objects.filter(kind="payment").count() == 1
    events.on_payment(entry.pk)  # takroriy voqea
    assert NotificationLog.objects.filter(kind="payment").count() == 1
    run()
    assert len(tg.sent) == 1
    events.on_payment(entry.pk)  # yuborilgandan keyin ham dublikat yo'q
    assert NotificationLog.objects.filter(kind="payment").count() == 1
    run()
    assert len(tg.sent) == 1


def test_parent_language_is_used_for_message(world, tg, django_capture_on_commit_callbacks):
    contact(world["student"], language="ru")
    with django_capture_on_commit_callbacks(execute=True):
        pay(world)
    run()
    assert "оплата получена" in tg.sent[0][1]


# --- Retry, 403, 429 -----------------------------------------------------------------------


def test_retry_with_backoff_then_failed_after_max_attempts(world, tg, django_capture_on_commit_callbacks):
    contact(world["student"])
    with django_capture_on_commit_callbacks(execute=True):
        pay(world)
    tg.errors = [telegram.TelegramError("boom") for _ in range(services.MAX_ATTEMPTS)]
    for attempt in range(1, services.MAX_ATTEMPTS + 1):
        due_now()
        run()
        log = NotificationLog.objects.get(kind="payment")
        assert log.attempts == attempt
    assert log.status == "failed" and log.error == "boom" and tg.sent == []


def test_first_failure_schedules_retry_then_succeeds(world, tg, django_capture_on_commit_callbacks):
    contact(world["student"])
    with django_capture_on_commit_callbacks(execute=True):
        pay(world)
    tg.errors = [telegram.TelegramError("timeout")]
    run()
    log = NotificationLog.objects.get(kind="payment")
    assert log.status == "pending" and log.attempts == 1
    assert log.send_after >= RUN_AT + timedelta(seconds=29)
    due_now()
    run()
    assert NotificationLog.objects.get(kind="payment").status == "sent" and len(tg.sent) == 1


def test_blocked_bot_deactivates_chat_and_is_not_retried(world, tg, django_capture_on_commit_callbacks):
    c = contact(world["student"])
    with django_capture_on_commit_callbacks(execute=True):
        pay(world)
        pay(world, 1000)
    tg.errors = [telegram.TelegramError("HTTP 403", blocked=True)]
    run()
    c.refresh_from_db()
    assert c.is_active is False
    assert sorted(NotificationLog.objects.values_list("status", flat=True)) == ["cancelled", "failed"]
    assert tg.sent == []
    with django_capture_on_commit_callbacks(execute=True):
        pay(world, 2000)  # nofaol chatga yangi xabar yaratilmaydi
    assert NotificationLog.objects.count() == 2


def test_429_waits_retry_after_without_counting_attempt(world, tg, django_capture_on_commit_callbacks):
    contact(world["student"])
    with django_capture_on_commit_callbacks(execute=True):
        pay(world)
    tg.errors = [telegram.TelegramError("HTTP 429", retry_after=42)]
    run()
    log = NotificationLog.objects.get(kind="payment")
    assert log.status == "pending" and log.attempts == 0
    assert log.send_after >= RUN_AT + timedelta(seconds=42)


def test_permanent_error_fails_immediately(world, tg, django_capture_on_commit_callbacks):
    contact(world["student"])
    with django_capture_on_commit_callbacks(execute=True):
        pay(world)
    tg.errors = [telegram.TelegramError("chat not found", permanent=True)]
    run()
    assert NotificationLog.objects.get(kind="payment").status == "failed"


def test_quiet_hours_defer_normal_but_not_urgent(world, tg, settings, django_capture_on_commit_callbacks):
    settings.TELEGRAM_QUIET_START_HOUR = 22
    settings.TELEGRAM_QUIET_END_HOUR = 8
    contact(world["student"])
    with django_capture_on_commit_callbacks(execute=True):
        pay(world)  # oddiy
    lesson = make_lesson(world, timezone.localdate())
    with django_capture_on_commit_callbacks(execute=True):
        cancel_lesson(lesson, "", world["user"])  # bugungi dars: shoshilinch
    NotificationLog.objects.update(send_after=NIGHT - timedelta(minutes=1))
    run(NIGHT)
    by_kind = {n.kind: n for n in NotificationLog.objects.all()}
    assert by_kind["payment"].status == "pending" and by_kind["payment"].send_after > NIGHT
    assert by_kind["payment"].attempts == 0
    assert by_kind["schedule"].status == "sent"


# --- Ota-ona sozlamalari ---------------------------------------------------------------------


def test_disabled_category_not_queued_and_stopped_chat_gets_nothing(world, tg, django_capture_on_commit_callbacks):
    c = contact(world["student"], notify_payments=False)
    with django_capture_on_commit_callbacks(execute=True):
        pay(world)
    assert NotificationLog.objects.count() == 0  # o'chirilgan tur navbatga qo'yilmaydi

    c.notify_payments = True
    c.save()
    with django_capture_on_commit_callbacks(execute=True):
        pay(world, 5000)
    c.notify_payments = False  # navbatda turganda ota-ona o'chirdi
    c.save()
    run()
    assert tg.sent == [] and NotificationLog.objects.get().status == "cancelled"

    c.notify_payments = True
    c.save()
    with django_capture_on_commit_callbacks(execute=True):
        pay(world, 6000)
    services.handle_update({"message": {"chat": {"id": 777, "type": "private"}, "text": "/stop"}})
    run()
    assert tg.sent == []


# --- Jadval o'zgarishi -------------------------------------------------------------------------


def test_cancel_and_reschedule_notify_enrolled_students(world, tg, django_capture_on_commit_callbacks):
    contact(world["student"])
    lesson = make_lesson(world, timezone.localdate() + timedelta(days=2))
    with django_capture_on_commit_callbacks(execute=True):
        reschedule_lesson(lesson, lesson.date + timedelta(days=1), time(17, 0), time(18, 0), reason="x")
    moved = NotificationLog.objects.get(kind="schedule")
    assert moved.urgent is False and moved.ref.startswith("mv")
    other = make_lesson(world, timezone.localdate() + timedelta(days=5))
    with django_capture_on_commit_callbacks(execute=True):
        cancel_lesson(other, "kasal", world["user"])
    assert NotificationLog.objects.filter(kind="schedule").count() == 2
    run()
    texts = [t for _, t in tg.sent]
    assert any("ko'chirildi" in t for t in texts) and any("bekor qilindi" in t for t in texts)


def test_teacher_change_sends_one_message_per_student(world, tg, django_capture_on_commit_callbacks):
    contact(world["student"], language="ru")
    make_lesson(world, timezone.localdate() + timedelta(days=1))
    make_lesson(world, timezone.localdate() + timedelta(days=3))
    new_teacher = Teacher.objects.create(full_name="Yangi Ustoz", phone="+998900000094")
    with django_capture_on_commit_callbacks(execute=True):
        reassign_future_lessons(world["group"], new_teacher)
    assert NotificationLog.objects.filter(kind="schedule").count() == 1
    run()
    assert "замена преподавателя" in tg.sent[0][1] and "Yangi Ustoz" in tg.sent[0][1]


def test_schedule_setting_off(world, tg, django_capture_on_commit_callbacks):
    contact(world["student"])
    s = NotifySettings.get()
    s.schedule = False
    s.save()
    lesson = make_lesson(world, timezone.localdate() + timedelta(days=2))
    with django_capture_on_commit_callbacks(execute=True):
        cancel_lesson(lesson, "", world["user"])
    assert not NotificationLog.objects.filter(kind="schedule").exists()


# --- Rejali eslatmalar ---------------------------------------------------------------------------


def test_lesson_reminder_two_hours_before_is_idempotent(world, tg):
    contact(world["student"])
    zone_day = datetime(2026, 11, 9, 6, 0, tzinfo=UTC)  # Toshkentda 11:00
    make_lesson(world, date(2026, 11, 9), time(12, 0))
    assert events.maybe_queue_lesson_reminders(zone_day) == 1
    assert events.maybe_queue_lesson_reminders(zone_day) == 0  # qayta: dublikat yo'q
    log = NotificationLog.objects.get(kind="lesson_reminder")
    assert log.urgent is True
    assert events.maybe_queue_lesson_reminders(datetime(2026, 11, 9, 1, 0, tzinfo=UTC)) == 0  # 06:00 Toshkent: erta


def test_payment_reminders_soon_and_overdue(world, tg):
    contact(world["student"])
    finance.add_adjustment(world["student"], world["group"], -400000, world["user"], "qarz")
    count = NotificationLog.objects.filter(kind="payment_due").count
    assert events.maybe_queue_payment_reminders(date(2026, 11, 3)) == 0  # na yaqin, na muddati o'tgan
    # 29-noyabr: 1-dekabrgacha 2 kun ("soon") va oy boshidan 5 kundan ko'p ("overdue")
    assert events.maybe_queue_payment_reminders(date(2026, 11, 29)) == 2
    assert events.maybe_queue_payment_reminders(date(2026, 11, 29)) == 0
    assert count() == 2
    events.maybe_queue_payment_reminders(date(2026, 11, 15))  # boshqa hafta
    assert count() == 3
    events.maybe_queue_payment_reminders(date(2026, 11, 17))  # keyingi hafta (15-noyabr yakshanba)
    assert count() == 4
    events.maybe_queue_payment_reminders(date(2026, 11, 18))  # o'sha hafta: dublikat yo'q
    assert count() == 4


def test_payment_reminders_only_for_linked_parents(world, tg):
    finance.add_adjustment(world["student"], world["group"], -400000, world["user"], "qarz")
    assert events.maybe_queue_payment_reminders(date(2026, 11, 29)) == 0


# --- Buyruqlar, avtorizatsiya, rate limit -----------------------------------------------------------


def update(chat_id, text, code="uz"):
    return {"message": {"chat": {"id": chat_id, "type": "private"}, "text": text, "from": {"language_code": code}}}


def test_children_shows_only_own_children(world, tg):
    other = Student.objects.create(first_name="Vali", last_name="Karimov", phone="")
    contact(world["student"], chat_id=100)
    contact(other, chat_id=200)
    reply = routing.handle_update(update(100, "/children"))
    assert "Aliyev" in reply[1] and "Karimov" not in reply[1]
    reply = routing.handle_update(update(200, "/children"))
    assert "Karimov" in reply[1] and "Aliyev" not in reply[1]
    unknown = routing.handle_update(update(999, "/children"))
    assert "Aliyev" not in unknown[1] and "Karimov" not in unknown[1]


def test_language_command_and_button(world, tg):
    c = contact(world["student"], chat_id=100)
    reply = routing.handle_update(update(100, "/language ru"))
    c.refresh_from_db()
    assert c.language == "ru" and "Язык" in reply[1]
    menu = routing.handle_update(update(100, "/language"))
    assert len(menu) == 3 and menu[2]["inline_keyboard"]
    cb = {"id": "1", "data": "lang:uz", "message": {"chat": {"id": 100, "type": "private"}, "message_id": 1}}
    routing.process_update({"update_id": 1, "callback_query": cb})
    c.refresh_from_db()
    assert c.language == "uz"


def test_settings_button_toggles_only_own_chat(world, tg):
    a = contact(world["student"], chat_id=100)
    b = contact(world["student"], chat_id=101)
    cb = {"id": "1", "data": "set:attendance", "message": {"chat": {"id": 100, "type": "private"}, "message_id": 5}}
    routing.process_update({"update_id": 1, "callback_query": cb})
    a.refresh_from_db()
    b.refresh_from_db()
    assert a.notify_attendance is False and b.notify_attendance is True
    assert tg.sent and tg.sent[-1][0] == 100


def test_unlinked_chat_cannot_change_settings(world, tg):
    cb = {"id": "1", "data": "set:payments", "message": {"chat": {"id": 555, "type": "private"}, "message_id": 5}}
    routing.process_update({"update_id": 1, "callback_query": cb})
    assert tg.sent == []
    reply = routing.handle_update(update(555, "/settings"))
    assert len(reply) == 2  # tugmalarsiz: "ulanmagansiz"


def test_command_rate_limit(world, tg):
    contact(world["student"], chat_id=100)
    replies = [routing.handle_update(update(100, "/children")) for _ in range(parent_bot.RATE_LIMIT + 3)]
    assert replies[parent_bot.RATE_LIMIT - 1] is not None
    assert "Juda ko'p" in replies[parent_bot.RATE_LIMIT][1]
    assert replies[parent_bot.RATE_LIMIT + 1] is None


# --- Webhook ----------------------------------------------------------------------------------------

HEADER = "HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN"


def test_webhook_checks_secret_and_processes_update(public_client, tg, settings):
    settings.TELEGRAM_WEBHOOK_SECRET = "s3cret"
    url = "/telegram/webhook/"
    body = json.dumps({"update_id": 1, **update(555, "/start")})
    assert public_client.post(url, body, content_type="application/json").status_code == 403
    assert public_client.post(url, body, content_type="application/json", **{HEADER: "nope"}).status_code == 403
    ok = public_client.post(url, body, content_type="application/json", **{HEADER: "s3cret"})
    assert ok.status_code == 200 and tg.sent and tg.sent[0][0] == 555
    assert public_client.post(url, "not json", content_type="application/json", **{HEADER: "s3cret"}).status_code == 400
    assert public_client.get(url).status_code == 405


def test_webhook_disabled_without_configured_secret(public_client, settings):
    settings.TELEGRAM_WEBHOOK_SECRET = ""
    response = public_client.post("/telegram/webhook/", "{}", content_type="application/json", **{HEADER: ""})
    assert response.status_code == 403


# --- E'lon -----------------------------------------------------------------------------------------------


def test_announcement_by_group_one_message_per_chat(client, world, tg, admin_user):
    other_group = Group.objects.create(name="Ing-1", course=world["course"], teacher=world["teacher"], start_date="2026-01-01")
    other = Student.objects.create(first_name="Vali", last_name="Karimov", phone="")
    Enrollment.objects.create(student=other, group=other_group, status="active", start_date=date(2026, 1, 1), paid_from=date(2026, 1, 1))
    sibling = Student.objects.create(first_name="Sara", last_name="Aliyeva", phone="")
    Enrollment.objects.create(student=sibling, group=world["group"], status="active", start_date=date(2026, 1, 1), paid_from=date(2026, 1, 1))
    contact(world["student"], chat_id=100)
    contact(sibling, chat_id=100)  # bitta ota-ona, ikki farzand
    contact(other, chat_id=200)
    client.force_login(admin_user)
    url = reverse("notifications:announce")
    response = client.post(url, {"audience": "group", "group": world["group"].pk, "text": "Ertaga dars yo'q"})
    assert response.status_code == 302
    assert list(NotificationLog.objects.values_list("chat_id", flat=True)) == [100]  # bitta chatga bitta xabar
    run()
    assert tg.sent == [(100, "Ertaga dars yo'q")]
    assert client.post(url, {"audience": "all", "text": ""}).status_code == 200  # bo'sh matn rad etiladi
    client.post(url, {"audience": "all", "text": "Hamma uchun"})
    assert NotificationLog.objects.filter(kind="announcement").count() == 3


def test_announcement_requires_staff_role(client, teacher_user):
    client.force_login(teacher_user)
    assert client.get(reverse("notifications:announce")).status_code == 403
