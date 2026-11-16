"""Ota-onalarga yuboriladigan matnlar (uz — lotin, ru) bitta joyda.

Matnlar oddiy (parse_mode yo'q): ism va summalardagi belgilar xabarni buzmaydi.
"""

DEFAULT_LANG = "uz"
LANGS = ("uz", "ru")


def money(amount, lang=DEFAULT_LANG):
    """1500000 -> "1 500 000 so'm" / "1 500 000 сум"."""
    number = f"{abs(int(amount)):,}".replace(",", " ")
    return f"{number} so'm" if lang == "uz" else f"{number} сум"


TEXTS = {
    "uz": {
        # --- buyruqlar ---
        "help": (
            "Assalomu alaykum! Bu «{center}» boti.\n"
            "Ulanish uchun administratordan olgan havolani bosing.\n"
            "Buyruqlar: /children, /language, /settings, /stop"
        ),
        "help_public": (
            "Assalomu alaykum! Bu «Yurtora CRM» boti.\n"
            "Ulanish uchun o'quv markazi administratoridan havola oling.\n"
            "Buyruqlar: /children, /language, /settings, /stop"
        ),
        "linked": (
            "Ulandi: {student}. Bundan buyon shu yerga davomat, to'lov, jadval va oylik hisobot xabarlari keladi. "
            "Ulanish orqali xabarlar olishga rozilik bildirasiz.\n"
            "Sozlamalar: /settings, to'xtatish: /stop"
        ),
        "bad_link": "Havola yaroqsiz yoki muddati tugagan. Administratordan yangi havola so'rang.",
        "stopped": "Bildirishnomalar o'chirildi.",
        "nothing_active": "Faol ulanish topilmadi.",
        "not_linked": "Siz hali ulanmagansiz. Administratordan havola so'rang.",
        "children_title": "Farzandlaringiz:",
        "no_group": "guruh yo'q",
        "language_prompt": "Tilni tanlang:",
        "language_set": "Til o'zgartirildi: O'zbekcha.",
        "settings_title": "Bildirishnoma sozlamalari (bosib yoqing/o'chiring):",
        "on": "yoqilgan",
        "off": "o'chirilgan",
        "cat_payments": "To'lovlar",
        "cat_attendance": "Davomat",
        "cat_schedule": "Jadval o'zgarishi",
        "cat_reminders": "Dars eslatmalari",
        "cat_announcements": "E'lonlar",
        "too_many": "Juda ko'p so'rov. Bir daqiqadan keyin urinib ko'ring.",
        "denied": "Ruxsat yo'q",
        # --- xabarlar ---
        "footer": "Savollar bo'lsa, administratorga murojaat qiling.",
        "att_title": "«{center}»: davomat.",
        "att_absent": "{student} {when} «{group}» darsga kelmadi.",
        "att_late": "{student} {when} «{group}» darsga kechikib keldi.",
        "pay_title": "«{center}»: to'lov qabul qilindi. Rahmat!",
        "pay_student": "O'quvchi: {student}",
        "pay_group": "Guruh: {group}",
        "pay_amount": "Summa: {amount}",
        "pay_for_month": "({month} uchun)",
        "pay_date": "Sana: {date}",
        "pay_debt": "Qolgan qarz: {amount}",
        "pay_prepaid": "Oldindan to'langan: {amount}",
        "pay_clear": "Qarz yo'q.",
        "monthly_title": "«{center}»: {month} hisoboti",
        "monthly_student": "O'quvchi: {student}",
        "monthly_attendance": "  Davomat: {percent}% — keldi {present}, kechikdi {late}, kelmadi {absent}, sababli {excused}",
        "monthly_none": "  Bu oyda belgilangan dars yo'q.",
        "monthly_debt": "  To'lov: qarz {amount}",
        "monthly_prepaid": "  To'lov: oldindan {amount}",
        "monthly_clear": "  To'lov: qarz yo'q",
        "sch_cancelled": "«{center}»: dars bekor qilindi.\n{student}: «{group}», {when}.",
        "sch_moved": "«{center}»: dars ko'chirildi.\n{student}: «{group}», {when} → yangi vaqt: {new_when}.",
        "sch_teacher": "«{center}»: o'qituvchi almashdi.\n{student}: «{group}», {when} darsdan boshlab yangi o'qituvchi: {teacher}.",
        "lesson_reminder": "«{center}»: dars tez orada boshlanadi.\n{student}: «{group}», {time}, xona: {room}.",
        "due_soon": "«{center}»: to'lov muddati yaqinlashmoqda ({due}).\n{student}: qarz {amount}.\nIltimos, to'lovni amalga oshiring.",
        "due_overdue": "«{center}»: to'lov muddati o'tdi.\n{student}: qarz {amount}.\nIltimos, to'lovni amalga oshiring.",
    },
    "ru": {
        "help": (
            "Здравствуйте! Это бот «{center}».\n"
            "Для подключения перейдите по ссылке, полученной у администратора.\n"
            "Команды: /children, /language, /settings, /stop"
        ),
        "help_public": (
            "Здравствуйте! Это бот «Yurtora CRM».\n"
            "Для подключения получите ссылку у администратора учебного центра.\n"
            "Команды: /children, /language, /settings, /stop"
        ),
        "linked": (
            "Подключено: {student}. Теперь сюда будут приходить уведомления о посещаемости, оплате, "
            "расписании и ежемесячный отчёт. Подключаясь, вы соглашаетесь получать уведомления.\n"
            "Настройки: /settings, отключить: /stop"
        ),
        "bad_link": "Ссылка недействительна или истекла. Попросите у администратора новую.",
        "stopped": "Уведомления отключены.",
        "nothing_active": "Активных подключений не найдено.",
        "not_linked": "Вы ещё не подключены. Попросите ссылку у администратора.",
        "children_title": "Ваши дети:",
        "no_group": "нет групп",
        "language_prompt": "Выберите язык:",
        "language_set": "Язык изменён: Русский.",
        "settings_title": "Настройки уведомлений (нажмите, чтобы включить/выключить):",
        "on": "включено",
        "off": "выключено",
        "cat_payments": "Оплата",
        "cat_attendance": "Посещаемость",
        "cat_schedule": "Изменения расписания",
        "cat_reminders": "Напоминания о занятиях",
        "cat_announcements": "Объявления",
        "too_many": "Слишком много запросов. Попробуйте через минуту.",
        "denied": "Нет доступа",
        "footer": "Если есть вопросы, обратитесь к администратору.",
        "att_title": "«{center}»: посещаемость.",
        "att_absent": "{student} отсутствовал(а) на занятии {when} «{group}».",
        "att_late": "{student} опоздал(а) на занятие {when} «{group}».",
        "pay_title": "«{center}»: оплата получена. Спасибо!",
        "pay_student": "Ученик: {student}",
        "pay_group": "Группа: {group}",
        "pay_amount": "Сумма: {amount}",
        "pay_for_month": "(за {month})",
        "pay_date": "Дата: {date}",
        "pay_debt": "Остаток долга: {amount}",
        "pay_prepaid": "Оплачено вперёд: {amount}",
        "pay_clear": "Долга нет.",
        "monthly_title": "«{center}»: отчёт за {month}",
        "monthly_student": "Ученик: {student}",
        "monthly_attendance": "  Посещаемость: {percent}% — пришёл {present}, опоздал {late}, пропустил {absent}, по уважительной причине {excused}",
        "monthly_none": "  В этом месяце отмеченных занятий нет.",
        "monthly_debt": "  Оплата: долг {amount}",
        "monthly_prepaid": "  Оплата: вперёд {amount}",
        "monthly_clear": "  Оплата: долга нет",
        "sch_cancelled": "«{center}»: занятие отменено.\n{student}: «{group}», {when}.",
        "sch_moved": "«{center}»: занятие перенесено.\n{student}: «{group}», {when} → новое время: {new_when}.",
        "sch_teacher": "«{center}»: замена преподавателя.\n{student}: «{group}», с занятия {when} новый преподаватель: {teacher}.",
        "lesson_reminder": "«{center}»: скоро занятие.\n{student}: «{group}», {time}, кабинет: {room}.",
        "due_soon": "«{center}»: приближается срок оплаты ({due}).\n{student}: долг {amount}.\nПожалуйста, внесите оплату.",
        "due_overdue": "«{center}»: срок оплаты прошёл.\n{student}: долг {amount}.\nПожалуйста, внесите оплату.",
    },
}


def t(lang, key, **kwargs):
    table = TEXTS.get(lang, TEXTS[DEFAULT_LANG])
    text = table[key]
    return text.format(**kwargs) if kwargs else text


def normalize(lang):
    return lang if lang in LANGS else DEFAULT_LANG
