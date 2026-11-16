"""Ota-onalarga avtomatik xabarlar umumiy Yurtora boti orqali.

Har bir markaz o'z sxemasida ishlaydi; xabarlar NotificationLog navbatiga tushadi va botning
yuborish aylanishi (routing.send_pending_everywhere) ularni yuboradi. Veb-so'rov Telegram'ni kutmaydi.

- Davomat: faqat "Kelmadi" va "Kechikdi". ATTENDANCE_DELAY dan keyin yuboriladi va yuborish paytida
  belgi qayta tekshiriladi: o'qituvchi xatoni tuzatgan bo'lsa ("Keldi"), xabar bekor qilinadi.
- To'lov: kassa to'lovni saqlagandan keyin darhol.
- Oylik hisobot: har oyning 1-3 kunlari, o'tgan oy uchun davomat va balans.
- Jadval: dars bekor qilindi / ko'chirildi / o'qituvchi almashdi.
- Dars eslatmasi: boshlanishiga TELEGRAM_LESSON_REMINDER_HOURS soat qolganda.
- To'lov muddati (har oyning 1-kuni): muddatdan oldin va keyin qarzi borlarga.
- E'lon: markaz tanlagan auditoriyaga (butun markaz, kurs yoki guruh).

Idempotentlik: bitta voqea (kind + ref) bitta chatga faqat bir marta navbatga tushadi (yuborilgandan keyin ham).
Ota-ona o'zi o'chirgan xabar turlari (/settings) navbatga qo'yilmaydi. Tilni (uz/ru) ota-ona tanlaydi.
"""

import logging
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone

from apps.core.branding import center_name
from apps.core.months import MONTH_NAMES, add_months, month_start

from .messages import money, t
from .models import NotificationLog, NotifySettings, TelegramContact

logger = logging.getLogger(__name__)

ATTENDANCE_DELAY = timedelta(minutes=10)
ATTENDANCE_MAX_AGE_DAYS = 1  # eski darslar uchun (orqaga qarab belgilash) xabar yuborilmaydi
MONTHLY_HOUR = 10  # Toshkent vaqti
MONTHLY_LAST_DAY = 3  # oyning shu kunigacha yuborilmagan bo'lsa, keyin yuborilmaydi
ATTENDANCE_STATUSES = ("absent", "late")
ACTIVE_ENROLLMENT = ["active", "trial"]

MONTH_NAMES_RU = [
    "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь",
]


def month_name(value, lang="uz"):
    names = MONTH_NAMES_RU if lang == "ru" else MONTH_NAMES
    return f"{names[value.month - 1]} {value.year}"


def _queue(student, kind, ref, text, send_after=None, urgent=False, category=None):
    """O'quvchining faol chatlariga navbat yozuvi. Navbatga qo'yilganlar soni.

    text — tayyor matn yoki `lambda lang: ...` (har ota-onaga o'z tilida). category — TelegramContact'dagi
    `notify_*` maydoni: ota-ona o'chirgan tur o'tkazib yuboriladi.
    """
    queued = 0
    for contact in TelegramContact.objects.filter(student=student, is_active=True):
        if category and not getattr(contact, category):
            continue
        if (
            ref
            and NotificationLog.objects.filter(
                student=student, chat_id=contact.chat_id, kind=kind, ref=ref
            )
            .exclude(status__in=[NotificationLog.Status.FAILED, NotificationLog.Status.CANCELLED])
            .exists()
        ):
            continue  # shu voqea shu chatga allaqachon navbatga qo'yilgan yoki yuborilgan
        body = text(contact.language) if callable(text) else text
        try:
            with transaction.atomic():
                NotificationLog.objects.create(
                    student=student, chat_id=contact.chat_id, kind=kind, ref=ref, text=body,
                    status=NotificationLog.Status.PENDING, send_after=send_after, urgent=urgent,
                )
            queued += 1
        except IntegrityError:
            pass  # shu voqea shu chat uchun allaqachon navbatda
    return queued


def _safe(func):
    """Xabar tayyorlashdagi xato hech qachon davomat yoki to'lovni buzmasin (on_commit ichida chaqiriladi)."""

    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception:  # noqa: BLE001
            logger.exception("Ota-onaga xabar navbatga qo'yilmadi: %s", func.__name__)
            return 0

    wrapper.__name__ = func.__name__
    wrapper.__doc__ = func.__doc__
    return wrapper


# --- Davomat ----------------------------------------------------------------


def attendance_text(attendance, lang="uz"):
    lesson = attendance.lesson
    when = f"{lesson.date:%d.%m.%Y} {lesson.start_time:%H:%M}"
    key = "att_absent" if attendance.status == "absent" else "att_late"
    return "\n".join(
        [
            t(lang, "att_title", center=center_name()),
            t(lang, key, student=attendance.student.full_name, when=when, group=lesson.group.name),
            t(lang, "footer"),
        ]
    )


@_safe
def on_attendance(attendance_id):
    from apps.attendance.models import Attendance

    attendance = Attendance.objects.select_related("lesson__group", "student").filter(pk=attendance_id).first()
    if attendance is None or attendance.status not in ATTENDANCE_STATUSES:
        return 0  # "Keldi" uchun xabar yo'q; navbatdagisi yuborish paytida bekor qilinadi
    if not NotifySettings.get().attendance:
        return 0
    if attendance.lesson.date < timezone.localdate() - timedelta(days=ATTENDANCE_MAX_AGE_DAYS):
        return 0
    return _queue(
        attendance.student, NotificationLog.Kind.ATTENDANCE, f"att{attendance.pk}",
        "Davomat xabari (yuborishda tayyorlanadi)", send_after=timezone.now() + ATTENDANCE_DELAY,
        category="notify_attendance",
    )


def current_attendance_text(ref, lang="uz"):
    """Yuborish paytidagi matn yoki None (belgi o'zgargan yoki o'chirilgan: xabar bekor)."""
    from apps.attendance.models import Attendance

    try:
        pk = int(ref.removeprefix("att"))
    except ValueError:
        return None
    attendance = Attendance.objects.select_related("lesson__group", "student").filter(pk=pk).first()
    if attendance is None or attendance.status not in ATTENDANCE_STATUSES:
        return None
    return attendance_text(attendance, lang)


# --- To'lov -----------------------------------------------------------------


def payment_text(entry, lang="uz"):
    from apps.finance.services import get_balance

    lines = [
        t(lang, "pay_title", center=center_name()),
        t(lang, "pay_student", student=entry.student.full_name),
    ]
    if entry.group:
        lines.append(t(lang, "pay_group", group=entry.group.name))
    amount = t(lang, "pay_amount", amount=money(entry.amount, lang))
    if entry.period:
        amount += " " + t(lang, "pay_for_month", month=month_name(entry.period, lang))
    lines += [amount, t(lang, "pay_date", date=f"{entry.entry_date:%d.%m.%Y}")]
    if entry.group:
        balance = get_balance(entry.student, entry.group)
        if balance < 0:
            lines.append(t(lang, "pay_debt", amount=money(balance, lang)))
        elif balance > 0:
            lines.append(t(lang, "pay_prepaid", amount=money(balance, lang)))
        else:
            lines.append(t(lang, "pay_clear"))
    return "\n".join(lines)


@_safe
def on_payment(entry_id):
    from apps.finance.models import LedgerEntry

    entry = LedgerEntry.objects.select_related("student", "group").filter(pk=entry_id, kind="payment").first()
    if entry is None or entry.student is None or not NotifySettings.get().payment:
        return 0
    return _queue(
        entry.student, NotificationLog.Kind.PAYMENT, f"pay{entry.pk}",
        lambda lang: payment_text(entry, lang), category="notify_payments",
    )


# --- Oylik hisobot ----------------------------------------------------------


def monthly_text(student, month, lang="uz"):
    """O'tgan oy: har guruh bo'yicha davomat va hozirgi balans."""
    from apps.attendance.models import Attendance
    from apps.finance.services import get_balance
    from apps.groups.models import Enrollment

    next_month = add_months(month, 1)
    lines = [
        t(lang, "monthly_title", center=center_name(), month=month_name(month, lang)),
        t(lang, "monthly_student", student=student.full_name),
        "",
    ]
    enrollments = (
        Enrollment.objects.filter(student=student, status__in=["active", "frozen", "trial"])
        .select_related("group")
        .order_by("group__name")
    )
    for enrollment in enrollments:
        stats = Attendance.objects.filter(
            student=student, lesson__group=enrollment.group, lesson__status="held",
            lesson__date__gte=month, lesson__date__lt=next_month,
        ).aggregate(
            total=Count("id"),
            present=Count("id", filter=Q(status="present")),
            late=Count("id", filter=Q(status="late")),
            absent=Count("id", filter=Q(status="absent")),
            excused=Count("id", filter=Q(status="excused")),
        )
        lines.append(f"• {enrollment.group.name}")
        if stats["total"]:
            percent = round((stats["present"] + stats["late"]) * 100 / stats["total"])
            lines.append(
                t(
                    lang, "monthly_attendance", percent=percent, present=stats["present"],
                    late=stats["late"], absent=stats["absent"], excused=stats["excused"],
                )
            )
        else:
            lines.append(t(lang, "monthly_none"))
        balance = get_balance(student, enrollment.group)
        if balance < 0:
            lines.append(t(lang, "monthly_debt", amount=money(balance, lang)))
        elif balance > 0:
            lines.append(t(lang, "monthly_prepaid", amount=money(balance, lang)))
        else:
            lines.append(t(lang, "monthly_clear"))
    lines += ["", t(lang, "footer")]
    return "\n".join(lines)


def maybe_send_monthly_reports(now=None):
    """Oyning 1-3 kunlari soat 10:00 dan keyin bir marta: o'tgan oy hisoboti. Navbatga qo'yilganlar soni."""
    local_now = (now or timezone.now()).astimezone(ZoneInfo(settings.TIME_ZONE))
    if local_now.day > MONTHLY_LAST_DAY or local_now.hour < MONTHLY_HOUR:
        return 0
    if not NotifySettings.get().monthly:
        return 0
    month = add_months(month_start(local_now.date()), -1)
    ref = f"m{month:%Y%m}"
    if NotificationLog.objects.filter(kind=NotificationLog.Kind.MONTHLY, ref=ref).exists():
        return 0  # bu oy uchun allaqachon tayyorlangan

    from apps.students.models import Student

    queued = 0
    students = Student.objects.filter(
        telegram_contacts__is_active=True,
        enrollments__status__in=["active", "frozen", "trial"],
    ).distinct()
    for student in students:
        queued += _queue(
            student, NotificationLog.Kind.MONTHLY, ref,
            lambda lang, student=student: monthly_text(student, month, lang),
            category="notify_payments",
        )
    return queued


# --- Jadval o'zgarishi ------------------------------------------------------


def lesson_students(lesson):
    """Dars sanasida guruhning faol (sinov ham) o'quvchilari."""
    from apps.groups.models import Enrollment

    enrollments = (
        Enrollment.objects.filter(
            group=lesson.group, status__in=ACTIVE_ENROLLMENT, start_date__lte=lesson.date
        )
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=lesson.date))
        .select_related("student")
    )
    return [e.student for e in enrollments]


def _when(day, time_value):
    return f"{day:%d.%m.%Y} {time_value:%H:%M}"


@_safe
def on_lesson_cancelled(lesson_id):
    from apps.schedule.models import Lesson

    lesson = Lesson.objects.select_related("group").filter(pk=lesson_id).first()
    today = timezone.localdate()
    if lesson is None or lesson.date < today or not NotifySettings.get().schedule:
        return 0
    queued = 0
    for student in lesson_students(lesson):
        queued += _queue(
            student, NotificationLog.Kind.SCHEDULE, f"c{lesson.pk}",
            lambda lang, student=student: t(
                lang, "sch_cancelled", center=center_name(), student=student.full_name,
                group=lesson.group.name, when=_when(lesson.date, lesson.start_time),
            ),
            urgent=lesson.date == today, category="notify_schedule",
        )
    return queued


@_safe
def on_lesson_moved(lesson_id, old_date, old_start):
    from apps.schedule.models import Lesson

    lesson = Lesson.objects.select_related("group").filter(pk=lesson_id).first()
    today = timezone.localdate()
    if lesson is None or max(old_date, lesson.date) < today or not NotifySettings.get().schedule:
        return 0
    queued = 0
    ref = f"mv{lesson.pk}-{lesson.date:%y%m%d}{lesson.start_time:%H%M}"
    for student in lesson_students(lesson):
        queued += _queue(
            student, NotificationLog.Kind.SCHEDULE, ref,
            lambda lang, student=student: t(
                lang, "sch_moved", center=center_name(), student=student.full_name, group=lesson.group.name,
                when=_when(old_date, old_start), new_when=_when(lesson.date, lesson.start_time),
            ),
            urgent=today in (old_date, lesson.date), category="notify_schedule",
        )
    return queued


@_safe
def on_teacher_changed(group_id, teacher_id, lesson_ids):
    """Guruh o'qituvchisi almashdi: eng yaqin dars sanasi bilan bitta xabar (har dars uchun alohida emas)."""
    from apps.groups.models import Group
    from apps.schedule.models import Lesson
    from apps.teachers.models import Teacher

    lessons = list(Lesson.objects.filter(pk__in=lesson_ids).select_related("group").order_by("date", "start_time"))
    group = Group.objects.filter(pk=group_id).first()
    teacher = Teacher.objects.filter(pk=teacher_id).first()
    if not lessons or group is None or teacher is None or not NotifySettings.get().schedule:
        return 0
    first = lessons[0]
    queued = 0
    for student in lesson_students(first):
        queued += _queue(
            student, NotificationLog.Kind.SCHEDULE, f"t{group.pk}-{teacher.pk}-{timezone.localdate():%y%m%d}",
            lambda lang, student=student: t(
                lang, "sch_teacher", center=center_name(), student=student.full_name, group=group.name,
                when=_when(first.date, first.start_time), teacher=teacher.full_name,
            ),
            urgent=first.date == timezone.localdate(), category="notify_schedule",
        )
    return queued


# --- Rejali eslatmalar (bot aylanishi chaqiradi) ------------------------------


@_safe
def maybe_queue_lesson_reminders(now=None):
    """Dars boshlanishiga TELEGRAM_LESSON_REMINDER_HOURS soat qolganda eslatma. Navbatga qo'yilganlar soni."""
    from apps.schedule.models import Lesson

    if not NotifySettings.get().reminders:
        return 0
    zone = ZoneInfo(settings.TIME_ZONE)
    local = (now or timezone.now()).astimezone(zone)
    horizon = local + timedelta(hours=settings.TELEGRAM_LESSON_REMINDER_HOURS)
    if horizon.date() != local.date():
        horizon = datetime.combine(local.date(), datetime.max.time(), tzinfo=zone)
    lessons = Lesson.objects.filter(
        date=local.date(), status="scheduled",
        start_time__gt=local.time(), start_time__lte=horizon.time(),
    ).select_related("group", "room")
    queued = 0
    for lesson in lessons:
        for student in lesson_students(lesson):
            queued += _queue(
                student, NotificationLog.Kind.LESSON_REMINDER, f"lr{lesson.pk}",
                lambda lang, student=student, lesson=lesson: t(
                    lang, "lesson_reminder", center=center_name(), student=student.full_name,
                    group=lesson.group.name, time=f"{lesson.start_time:%H:%M}", room=lesson.room.name,
                ),
                urgent=True, category="notify_reminders",  # dars yaqin: tinch soatlarda ham o'z vaqtida
            )
    return queued


@_safe
def maybe_queue_payment_reminders(today=None):
    """To'lov muddati — har oyning 1-kuni (qarzi borlarga).

    - 1-kungacha TELEGRAM_PAYMENT_REMIND_DAYS kun qolganda: bir marta ("soon").
    - Oy boshidan TELEGRAM_PAYMENT_GRACE_DAYS kundan keyin qarz qolsa: haftasiga bir marta ("overdue").
    """
    from . import services

    if not NotifySettings.get().payment_due:
        return 0
    today = today or timezone.localdate()
    next_due = add_months(month_start(today), 1)
    jobs = []
    if 0 < (next_due - today).days <= settings.TELEGRAM_PAYMENT_REMIND_DAYS:
        jobs.append(("due_soon", next_due, f"ds{next_due:%Y%m}"))
    if today.day > settings.TELEGRAM_PAYMENT_GRACE_DAYS:
        iso = today.isocalendar()
        jobs.append(("due_overdue", month_start(today), f"do{iso.year}W{iso.week:02d}"))
    if not jobs:
        return 0
    debts = services.debts_by_student()
    linked = services.students_with_telegram([d["student"].pk for d in debts])
    queued = 0
    for key, due, ref in jobs:
        for debt in debts:
            if debt["student"].pk not in linked or debt["total"] <= 0:
                continue
            queued += _queue(
                debt["student"], NotificationLog.Kind.PAYMENT_DUE, ref,
                lambda lang, debt=debt, key=key, due=due: t(
                    lang, key, center=center_name(), student=debt["student"].full_name,
                    amount=money(debt["total"], lang), due=f"{due:%d.%m.%Y}",
                ),
                category="notify_payments",
            )
    return queued


# --- E'lon ----------------------------------------------------------------------


def queue_announcement(text, course=None, group=None):
    """Markaz e'loni: har chatga bitta xabar (ota-onaning bir nechta farzandi bo'lsa ham). Navbatga qo'yilganlar soni."""
    from apps.groups.models import Enrollment

    contacts = TelegramContact.objects.filter(is_active=True, notify_announcements=True).select_related("student")
    if group is not None or course is not None:
        enrollments = Enrollment.objects.filter(status__in=ACTIVE_ENROLLMENT)
        enrollments = enrollments.filter(group=group) if group else enrollments.filter(group__course=course)
        contacts = contacts.filter(student_id__in=enrollments.values("student_id"))
    ref = f"an{uuid.uuid4().hex[:12]}"
    seen = set()
    queued = 0
    for contact in contacts.order_by("id"):
        if contact.chat_id in seen:
            continue
        seen.add(contact.chat_id)
        try:
            with transaction.atomic():
                NotificationLog.objects.create(
                    student=contact.student, chat_id=contact.chat_id,
                    kind=NotificationLog.Kind.ANNOUNCEMENT, ref=ref, text=text,
                    status=NotificationLog.Status.PENDING,
                )
            queued += 1
        except IntegrityError:
            pass
    return queued
