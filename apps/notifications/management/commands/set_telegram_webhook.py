"""Telegram webhook'ni o'rnatadi yoki o'chiradi (production). Token va maxfiy kalit faqat .env dan olinadi."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.notifications import telegram


class Command(BaseCommand):
    help = "Webhook o'rnatish: --url https://yurtora.uz/telegram/webhook/ ; o'chirish: --delete"

    def add_arguments(self, parser):
        parser.add_argument("--url", help="To'liq HTTPS manzil")
        parser.add_argument("--delete", action="store_true", help="Webhook'ni o'chirish (polling'ga qaytish)")

    def handle(self, *args, **options):
        if not telegram.is_configured():
            raise CommandError("TELEGRAM_BOT_TOKEN sozlanmagan.")
        try:
            if options["delete"]:
                telegram.delete_webhook()
                self.stdout.write("Webhook o'chirildi.")
                return
            url = options["url"] or ""
            if not url.startswith("https://"):
                raise CommandError("--url https:// bilan boshlanishi kerak.")
            if not settings.TELEGRAM_WEBHOOK_SECRET:
                raise CommandError("TELEGRAM_WEBHOOK_SECRET sozlanmagan.")
            telegram.set_webhook(url, settings.TELEGRAM_WEBHOOK_SECRET)
        except telegram.TelegramError as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write("Webhook o'rnatildi.")
