import os
import sys
import threading
import time
from datetime import datetime
from django.apps import AppConfig


_queue_worker_started = False


def _styleplus_queue_worker_loop():
    """
    Revisa periódicamente en segundo plano si hay correos en cola de Style.plus
    y si ya se cumplió la ventana de 30 horas para despachar la siguiente tanda de hasta 99 correos.
    """
    time.sleep(15)
    while True:
        try:
            from django.db import close_old_connections
            close_old_connections()
            from core.models import StudentPartnerCoupon, SystemSetting
            from core.views import _get_styleplus_queue_state, _process_styleplus_email_queue_batch

            if (
                SystemSetting.get_setting("styleplus_queue_auto_enabled", "false").lower() == "true"
                and StudentPartnerCoupon.objects.filter(email_sent=False).exists()
            ):
                state = _get_styleplus_queue_state(cutoff_date=datetime(2026, 10, 1).date())
                if state["styleplus_available_slots_in_batch"] > 0:
                    _process_styleplus_email_queue_batch(
                        cutoff_date=datetime(2026, 10, 1).date(),
                        enqueue_new=False,
                    )
        except Exception:
            pass
        time.sleep(600)  # Revisa cada 10 minutos


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'core'

    def ready(self):
        global _queue_worker_started
        if _queue_worker_started:
            return
        # Ejecutar solo en el proceso principal del servidor web (runserver / gunicorn)
        is_runserver = "runserver" in sys.argv and os.environ.get("RUN_MAIN") == "true"
        is_gunicorn = any("gunicorn" in arg for arg in sys.argv)
        if is_runserver or is_gunicorn:
            _queue_worker_started = True
            t = threading.Thread(target=_styleplus_queue_worker_loop, daemon=True, name="styleplus-email-queue")
            t.start()
