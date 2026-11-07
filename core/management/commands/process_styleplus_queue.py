from datetime import datetime
from django.core.management.base import BaseCommand
from core.views import _process_styleplus_email_queue_batch


class Command(BaseCommand):
    help = (
        "Procesa la siguiente tanda de hasta 99 correos de beneficios Style.plus "
        "si ya se cumplieron las 30 horas desde la tanda anterior."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--cutoff-date",
            type=str,
            default="2026-10-01",
            help="Fecha de corte para planes vigentes (YYYY-MM-DD).",
        )
        parser.add_argument(
            "--enqueue-new",
            action="store_true",
            help="Encolar también nuevas personas elegibles antes de enviar la tanda.",
        )

    def handle(self, *args, **options):
        cutoff_raw = options.get("cutoff_date") or "2026-10-01"
        try:
            cutoff_date = datetime.strptime(cutoff_raw, "%Y-%m-%d").date()
        except ValueError:
            cutoff_date = datetime(2026, 10, 1).date()

        result = _process_styleplus_email_queue_batch(
            cutoff_date=cutoff_date,
            enqueue_new=bool(options.get("enqueue_new")),
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Resultado tanda Style.plus: enviados_ahora={result['sent_now']}, "
                f"nuevos_encolados={result['newly_enqueued']}, "
                f"en_cola_restantes={result['queued_remaining']}, "
                f"en_espera_30h={result['blocked_by_cooldown']}"
            )
        )

