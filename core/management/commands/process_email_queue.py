from django.core.management.base import BaseCommand

from core.emails import get_daily_email_quota_snapshot, process_pending_email_queue


class Command(BaseCommand):
    help = "Procesa la cola persistente de correos programados y excedentes de cuota (Giftcards y notificaciones)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=50,
            help="Máximo de correos a procesar en esta ejecución (por defecto 50).",
        )

    def handle(self, *args, **options):
        limit = options["limit"]
        stats = process_pending_email_queue(limit=limit)
        quota = get_daily_email_quota_snapshot()
        self.stdout.write(
            self.style.SUCCESS(
                f"Cola procesada: sent={stats['sent']} deferred_quota={stats['deferred_quota']} "
                f"retried={stats['retried']} failed={stats['failed']} | "
                f"sac={quota['sac']['sent']}/{quota['limit']} "
                f"noreply={quota['noreply']['sent']}/{quota['limit']} "
                f"pending={quota['pending_queue']}"
            )
        )
