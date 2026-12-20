from __future__ import annotations

from datetime import datetime, time, timedelta
import logging
import threading
import uuid
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.db import IntegrityError, transaction
from django.template.loader import render_to_string
from django.utils import timezone


logger = logging.getLogger(__name__)

BLOCKED_RECIPIENT_EMAILS = {"contacto@cimapilates.cl"}
CHILE_TZ = ZoneInfo("America/Santiago")

GIFTCARD_BONUS_BY_CLASSES = {
    4: 1,
    8: 2,
    12: 3,
    16: 4,
}

GIFTCARD_DESIGNS = [
    {
        "key": "design_1",
        "name": "Clásica Botánica",
        "subtitle": "Elegancia verde oliva y detalles dorados",
        "filename": "giftcard-1.jpeg",
        "static_path": "img/giftcards/giftcard-1.jpeg",
        "accent": "#495637",
    },
    {
        "key": "design_2",
        "name": "Navidad Cima",
        "subtitle": "Edición festiva cálida y luminosa",
        "filename": "giftcard-2.jpeg",
        "static_path": "img/giftcards/giftcard-2.jpeg",
        "accent": "#b9734c",
    },
    {
        "key": "design_3",
        "name": "Minimal Crema",
        "subtitle": "Diseño sereno, moderno y sofisticado",
        "filename": "giftcard-3.jpeg",
        "static_path": "img/giftcards/giftcard-3.jpeg",
        "accent": "#8c6d46",
    },
]

GIFTCARD_DESIGN_MAP = {item["key"]: item for item in GIFTCARD_DESIGNS}


def get_giftcard_design(design_key: str) -> dict:
    return GIFTCARD_DESIGN_MAP.get(design_key, GIFTCARD_DESIGNS[0])


def get_primary_email_account() -> str:
    return (getattr(settings, "PRIMARY_EMAIL_ACCOUNT", "") or "sac@cimapilates.cl").strip().lower()


def get_noreply_email_account() -> str:
    return (getattr(settings, "NOREPLY_EMAIL_HOST_USER", "") or "no-reply@cimapilates.cl").strip().lower()


def get_daily_email_limit() -> int:
    return max(int(getattr(settings, "EMAIL_DAILY_LIMIT_PER_ACCOUNT", 99)), 1)


def get_chile_now() -> datetime:
    return timezone.now().astimezone(CHILE_TZ)


def get_chile_today():
    return get_chile_now().date()


def get_next_chile_reset_dt() -> datetime:
    tomorrow = get_chile_today() + timedelta(days=1)
    return datetime.combine(tomorrow, time(0, 5), tzinfo=CHILE_TZ)


def _filter_allowed_emails(emails):
    return [
        addr.strip()
        for addr in (emails or [])
        if addr and addr.strip().lower() not in BLOCKED_RECIPIENT_EMAILS
    ]


def _get_email_models():
    from .models import EmailDailyCounter, EmailDeliveryQueue, EmailQueueStatus, GiftcardOrder, GiftcardOrderStatus

    return EmailDailyCounter, EmailDeliveryQueue, EmailQueueStatus, GiftcardOrder, GiftcardOrderStatus


def try_reserve_email_quota(account_email: str) -> bool:
    """Atomically reserve 1 daily email slot for `account_email` (strict max 99/day Chile time)."""
    EmailDailyCounter, *_ = _get_email_models()
    account_clean = (account_email or "").strip().lower()
    today_cl = get_chile_today()
    limit = get_daily_email_limit()

    for _ in range(2):
        try:
            with transaction.atomic():
                counter, _ = EmailDailyCounter.objects.select_for_update().get_or_create(
                    account_email=account_clean,
                    date_cl=today_cl,
                    defaults={"sent_count": 0},
                )
                if counter.sent_count >= limit:
                    return False
                counter.sent_count += 1
                counter.save(update_fields=["sent_count", "updated_at"])
                return True
        except IntegrityError:
            continue
    return False


def release_email_quota(account_email: str) -> None:
    """Release 1 slot if SMTP dispatch failed after reservation."""
    EmailDailyCounter, *_ = _get_email_models()
    account_clean = (account_email or "").strip().lower()
    today_cl = get_chile_today()
    try:
        with transaction.atomic():
            counter = (
                EmailDailyCounter.objects.select_for_update()
                .filter(account_email=account_clean, date_cl=today_cl)
                .first()
            )
            if counter and counter.sent_count > 0:
                counter.sent_count -= 1
                counter.save(update_fields=["sent_count", "updated_at"])
    except Exception:
        logger.exception("No se pudo liberar cuota de correo para %s", account_clean)


def get_daily_email_quota_snapshot() -> dict:
    EmailDailyCounter, EmailDeliveryQueue, EmailQueueStatus, *_ = _get_email_models()
    today_cl = get_chile_today()
    limit = get_daily_email_limit()
    sac_acc = get_primary_email_account()
    noreply_acc = get_noreply_email_account()

    counters = {
        c.account_email.lower(): c.sent_count
        for c in EmailDailyCounter.objects.filter(
            date_cl=today_cl,
            account_email__in=[sac_acc, noreply_acc],
        )
    }
    sac_sent = counters.get(sac_acc, 0)
    noreply_sent = counters.get(noreply_acc, 0)
    pending_queue = EmailDeliveryQueue.objects.filter(status=EmailQueueStatus.PENDING).count()

    return {
        "date_cl": today_cl,
        "limit": limit,
        "sac": {
            "account": sac_acc,
            "sent": sac_sent,
            "remaining": max(limit - sac_sent, 0),
        },
        "noreply": {
            "account": noreply_acc,
            "sent": noreply_sent,
            "remaining": max(limit - noreply_sent, 0),
        },
        "pending_queue": pending_queue,
    }


def _resolve_smtp_params(account_email: str):
    noreply_acc = get_noreply_email_account()
    if (account_email or "").strip().lower() == noreply_acc:
        return {
            "host": getattr(settings, "NOREPLY_EMAIL_HOST", settings.EMAIL_HOST),
            "port": getattr(settings, "NOREPLY_EMAIL_PORT", settings.EMAIL_PORT),
            "username": getattr(settings, "NOREPLY_EMAIL_HOST_USER", noreply_acc),
            "password": getattr(settings, "NOREPLY_EMAIL_HOST_PASSWORD", ""),
            "use_tls": getattr(settings, "NOREPLY_EMAIL_USE_TLS", True),
            "use_ssl": getattr(settings, "NOREPLY_EMAIL_USE_SSL", False),
            "from_email": getattr(settings, "NOREPLY_DEFAULT_FROM_EMAIL", f"Cima Pilates <{noreply_acc}>"),
        }
    return {
        "host": settings.EMAIL_HOST,
        "port": settings.EMAIL_PORT,
        "username": settings.EMAIL_HOST_USER,
        "password": settings.EMAIL_HOST_PASSWORD,
        "use_tls": settings.EMAIL_USE_TLS,
        "use_ssl": settings.EMAIL_USE_SSL,
        "from_email": settings.DEFAULT_FROM_EMAIL,
    }


def _dispatch_raw_email(
    account_email: str,
    subject: str,
    to_emails: list[str],
    text_body: str,
    html_body: str,
    bcc_emails: list[str] | None = None,
    reply_to: list[str] | None = None,
    fail_silently: bool = False,
) -> bool:
    params = _resolve_smtp_params(account_email)
    connection = get_connection(
        backend=settings.EMAIL_BACKEND,
        host=params["host"],
        port=params["port"],
        username=params["username"],
        password=params["password"],
        use_tls=params["use_tls"],
        use_ssl=params["use_ssl"],
        fail_silently=fail_silently,
    )
    message = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=params["from_email"],
        to=to_emails,
        reply_to=reply_to,
        bcc=bcc_emails or None,
        connection=connection,
    )
    message.attach_alternative(html_body, "text/html")
    sent_count = message.send(fail_silently=fail_silently)
    return bool(sent_count)


def _select_account_with_quota(preferred_account: str, allow_failover: bool) -> str | None:
    sac_acc = get_primary_email_account()
    noreply_acc = get_noreply_email_account()
    pref = (preferred_account or sac_acc).strip().lower()

    if try_reserve_email_quota(pref):
        return pref

    if allow_failover and pref == sac_acc and noreply_acc != sac_acc:
        if try_reserve_email_quota(noreply_acc):
            logger.info("Cuota diaria de %s alcanzada; failover automático a %s.", sac_acc, noreply_acc)
            return noreply_acc

    return None


def enqueue_scheduled_email(
    *,
    idempotency_key: str,
    category: str,
    preferred_account: str,
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    scheduled_for: datetime,
    bcc_emails: list[str] | None = None,
    giftcard=None,
):
    _, EmailDeliveryQueue, EmailQueueStatus, *_ = _get_email_models()
    allowed_to = _filter_allowed_emails([to_email])
    if not allowed_to:
        return None
    allowed_bcc = _filter_allowed_emails(bcc_emails or [])
    bcc_str = ",".join(allowed_bcc) if allowed_bcc else None

    item, _ = EmailDeliveryQueue.objects.get_or_create(
        idempotency_key=idempotency_key,
        defaults={
            "category": category,
            "preferred_account": preferred_account,
            "to_email": allowed_to[0],
            "bcc_emails": bcc_str,
            "subject": subject[:255],
            "text_body": text_body,
            "html_body": html_body,
            "scheduled_for": scheduled_for,
            "status": EmailQueueStatus.PENDING,
            "giftcard": giftcard,
        },
    )
    return item


def _send_with_quota_and_queue(
    *,
    subject: str,
    to_email: str,
    text_template: str,
    html_template: str,
    context: dict,
    preferred_account: str,
    allow_failover: bool = True,
    category: str = "general",
    include_booking_bcc: bool = True,
    idempotency_key: str | None = None,
    giftcard=None,
    fail_silently: bool = True,
) -> bool:
    allowed_to = _filter_allowed_emails([to_email])
    if not allowed_to:
        return False

    allowed_bcc = (
        _filter_allowed_emails(getattr(settings, "BOOKING_NOTIFICATION_EMAILS", None))
        if include_booking_bcc
        else []
    )
    text_body = render_to_string(text_template, context)
    html_body = render_to_string(html_template, context)
    reply_to = [settings.REPLY_TO_EMAIL] if settings.REPLY_TO_EMAIL else None

    chosen_account = _select_account_with_quota(preferred_account, allow_failover=allow_failover)
    if not chosen_account:
        # Sin cuota disponible hoy: encolar para mañana 00:05 hora Chile sin perder el correo
        enqueue_scheduled_email(
            idempotency_key=idempotency_key or f"overflow-{category}-{uuid.uuid4().hex}",
            category=category,
            preferred_account=preferred_account,
            to_email=allowed_to[0],
            bcc_emails=allowed_bcc,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            scheduled_for=get_next_chile_reset_dt(),
            giftcard=giftcard,
        )
        logger.warning("Cuota diaria agotada para %s; correo '%s' encolado para mañana.", preferred_account, subject)
        return False

    # En producción con SMTP real, enviar en segundo plano para no congelar el request HTTP 2-4s.
    # En backends de prueba (locmem/dummy/console) o cuando fail_silently=False, enviar síncrono.
    backend_name = (getattr(settings, "EMAIL_BACKEND", "") or "").lower()
    use_async_smtp = fail_silently and ("smtp" in backend_name)

    def _run_dispatch():
        try:
            sent = _dispatch_raw_email(
                account_email=chosen_account,
                subject=subject,
                to_emails=allowed_to,
                text_body=text_body,
                html_body=html_body,
                bcc_emails=allowed_bcc,
                reply_to=reply_to,
                fail_silently=False,
            )
            if not sent:
                release_email_quota(chosen_account)
            return bool(sent)
        except Exception as exc:
            release_email_quota(chosen_account)
            logger.exception("Error enviando correo '%s' vía %s: %s", subject, chosen_account, exc)
            if not fail_silently:
                raise
            return False

    if use_async_smtp:
        threading.Thread(target=_run_dispatch, daemon=True).start()
        return True

    return _run_dispatch()


def process_pending_email_queue(limit: int = 50) -> dict:
    """Process due scheduled/overflow emails with row locking, quota checks and retries."""
    _, EmailDeliveryQueue, EmailQueueStatus, GiftcardOrder, GiftcardOrderStatus = _get_email_models()
    now = timezone.now()
    stats = {"processed": 0, "sent": 0, "deferred_quota": 0, "retried": 0, "failed": 0}
    sac_acc = get_primary_email_account()

    for _ in range(limit):
        with transaction.atomic():
            item = (
                EmailDeliveryQueue.objects.select_for_update(skip_locked=True)
                .filter(status=EmailQueueStatus.PENDING, scheduled_for__lte=now)
                .order_by("scheduled_for", "id")
                .first()
            )
            if not item:
                break
            item.status = EmailQueueStatus.PROCESSING
            item.save(update_fields=["status"])

        stats["processed"] += 1
        allow_failover = item.preferred_account.strip().lower() == sac_acc
        chosen_account = _select_account_with_quota(item.preferred_account, allow_failover=allow_failover)

        if not chosen_account:
            next_slot = get_next_chile_reset_dt()
            EmailDeliveryQueue.objects.filter(pk=item.pk).update(
                status=EmailQueueStatus.PENDING,
                scheduled_for=next_slot,
                last_error="Cuota diaria (99) alcanzada; reprogramado para el próximo día.",
            )
            stats["deferred_quota"] += 1
            continue

        allowed_to = _filter_allowed_emails([item.to_email])
        if not allowed_to:
            release_email_quota(chosen_account)
            EmailDeliveryQueue.objects.filter(pk=item.pk).update(
                status=EmailQueueStatus.CANCELLED,
                last_error="Destinatario bloqueado.",
            )
            continue

        allowed_bcc = _filter_allowed_emails((item.bcc_emails or "").split(","))
        reply_to = [settings.REPLY_TO_EMAIL] if settings.REPLY_TO_EMAIL else None

        try:
            sent = _dispatch_raw_email(
                account_email=chosen_account,
                subject=item.subject,
                to_emails=allowed_to,
                text_body=item.text_body,
                html_body=item.html_body,
                bcc_emails=allowed_bcc,
                reply_to=reply_to,
                fail_silently=False,
            )
            if not sent:
                raise RuntimeError("SMTP devolvió 0 mensajes enviados.")

            sent_now = timezone.now()
            with transaction.atomic():
                EmailDeliveryQueue.objects.filter(pk=item.pk).update(
                    status=EmailQueueStatus.SENT,
                    sent_from_account=chosen_account,
                    sent_at=sent_now,
                    attempts=item.attempts + 1,
                    last_error=None,
                )
                if item.giftcard_id and item.category == "giftcard_recipient":
                    GiftcardOrder.objects.filter(
                        pk=item.giftcard_id,
                        estado__in=[GiftcardOrderStatus.APPROVED, GiftcardOrderStatus.PENDING],
                    ).update(
                        estado=GiftcardOrderStatus.SENT,
                        sent_at=sent_now,
                        expires_at=sent_now + timedelta(days=90),
                        updated_at=sent_now,
                    )
            stats["sent"] += 1
        except Exception as exc:
            release_email_quota(chosen_account)
            new_attempts = item.attempts + 1
            if new_attempts >= item.max_attempts:
                EmailDeliveryQueue.objects.filter(pk=item.pk).update(
                    status=EmailQueueStatus.FAILED,
                    attempts=new_attempts,
                    last_error=str(exc)[:1000],
                )
                stats["failed"] += 1
            else:
                backoff_minutes = min(5 * (2 ** (new_attempts - 1)), 60)
                EmailDeliveryQueue.objects.filter(pk=item.pk).update(
                    status=EmailQueueStatus.PENDING,
                    attempts=new_attempts,
                    scheduled_for=timezone.now() + timedelta(minutes=backoff_minutes),
                    last_error=str(exc)[:1000],
                )
                stats["retried"] += 1

    return stats


def _send_email(subject, to_email, text_template, html_template, context, fail_silently=True):
    return _send_with_quota_and_queue(
        subject=subject,
        to_email=to_email,
        text_template=text_template,
        html_template=html_template,
        context=context,
        preferred_account=get_primary_email_account(),
        allow_failover=True,
        category="general",
        include_booking_bcc=True,
        fail_silently=fail_silently,
    )


def _send_benefit_email(subject, to_email, text_template, html_template, context, fail_silently=True) -> bool:
    allowed_to = _filter_allowed_emails([to_email])
    if not allowed_to:
        return False

    text_body = render_to_string(text_template, context)
    html_body = render_to_string(html_template, context)
    from_email = getattr(settings, "BENEFITS_DEFAULT_FROM_EMAIL", "Beneficios Cima Pilates <beneficios@cimapilates.cl>")
    reply_to = getattr(settings, "BENEFITS_REPLY_TO_EMAIL", "beneficios@cimapilates.cl")

    connection = get_connection(
        backend=settings.EMAIL_BACKEND,
        host=getattr(settings, "BENEFITS_EMAIL_HOST", settings.EMAIL_HOST),
        port=getattr(settings, "BENEFITS_EMAIL_PORT", settings.EMAIL_PORT),
        username=getattr(settings, "BENEFITS_EMAIL_HOST_USER", "beneficios@cimapilates.cl"),
        password=getattr(settings, "BENEFITS_EMAIL_HOST_PASSWORD", ""),
        use_tls=getattr(settings, "BENEFITS_EMAIL_USE_TLS", True),
        use_ssl=getattr(settings, "BENEFITS_EMAIL_USE_SSL", False),
        fail_silently=fail_silently,
    )

    message = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=from_email,
        to=allowed_to,
        reply_to=[reply_to] if reply_to else None,
        connection=connection,
    )
    message.attach_alternative(html_body, "text/html")
    sent_count = message.send(fail_silently=fail_silently)
    return bool(sent_count)


# ---------------------------------------------------------------------------
# Correos existentes del sistema (mantienen misma firma y comportamiento)
# ---------------------------------------------------------------------------

def send_plan_request_received_email(email, full_name, plan_name, period_label, request_kind, fail_silently=True):
    subject_map = {
        "new_plan": "Recibimos tu solicitud de plan en Cima Pilates",
        "renewal": "Recibimos tu solicitud de renovacion en Cima Pilates",
        "plan_change": "Recibimos tu solicitud de cambio de plan en Cima Pilates",
    }
    template_map = {
        "new_plan": "emails/plan_request_received",
        "renewal": "emails/plan_renewal_received",
        "plan_change": "emails/plan_change_received",
    }
    template_base = template_map.get(request_kind, "emails/plan_request_received")
    context = {
        "full_name": full_name,
        "plan_name": plan_name,
        "period_label": period_label,
        "site_url": settings.SITE_URL,
        "reply_to_email": settings.REPLY_TO_EMAIL,
    }
    _send_email(
        subject_map.get(request_kind, subject_map["new_plan"]),
        email,
        f"{template_base}.txt",
        f"{template_base}.html",
        context,
        fail_silently=fail_silently,
    )


def send_single_class_request_received_email(email, full_name, class_datetime_label, payment_method_label, class_type_name="Clase Suelta", fail_silently=True):
    context = {
        "full_name": full_name,
        "class_datetime_label": class_datetime_label,
        "payment_method_label": payment_method_label,
        "class_type_name": class_type_name,
        "site_url": settings.SITE_URL,
        "reply_to_email": settings.REPLY_TO_EMAIL,
    }
    _send_email(
        f"Recibimos tu solicitud de {class_type_name.lower()} en Cima Pilates",
        email,
        "emails/single_class_request_received.txt",
        "emails/single_class_request_received.html",
        context,
        fail_silently=fail_silently,
    )


def send_class_reservation_confirmation_request_email(email, full_name, class_datetime_label, confirm_url, fail_silently=True):
    context = {
        "full_name": full_name,
        "class_datetime_label": class_datetime_label,
        "confirm_url": confirm_url,
        "site_url": settings.SITE_URL,
        "reply_to_email": settings.REPLY_TO_EMAIL,
    }
    _send_email(
        "Confirma tu asistencia a tu clase en Cima Pilates",
        email,
        "emails/class_reservation_confirmation_request.txt",
        "emails/class_reservation_confirmation_request.html",
        context,
        fail_silently=fail_silently,
    )


def send_single_class_confirmed_email(
    email,
    full_name,
    class_datetime_label,
    class_type_name="Clase Suelta",
    sede_address="",
    is_free_class=False,
    fail_silently=True,
):
    context = {
        "full_name": full_name,
        "class_datetime_label": class_datetime_label,
        "class_type_name": class_type_name,
        "sede_address": sede_address,
        "is_free_class": is_free_class,
        "site_url": settings.SITE_URL,
        "reply_to_email": settings.REPLY_TO_EMAIL,
    }
    subject = (
        "¡Tu Clase Gratis en Cima Pilates está confirmada!"
        if is_free_class
        else f"Confirmación de tu {class_type_name.lower()} en Cima Pilates"
    )
    _send_email(
        subject,
        email,
        "emails/single_class_confirmed.txt",
        "emails/single_class_confirmed.html",
        context,
        fail_silently=fail_silently,
    )


def send_plan_renewal_reminder_email(email, full_name, plan_name, period_label, payment_link=None, fail_silently=True):
    student_panel_url = f"{settings.SITE_URL}/dashboard/alumna/?open_plan=1#solicitud-plan"
    context = {
        "full_name": full_name,
        "plan_name": plan_name,
        "period_label": period_label,
        "payment_link": payment_link or student_panel_url,
        "student_panel_url": student_panel_url,
        "site_url": settings.SITE_URL,
        "reply_to_email": settings.REPLY_TO_EMAIL,
    }
    _send_email(
        f"¡Te queda solo 1 clase en tu {plan_name}! 💚✨ Renueva en CIMA Pilates",
        email,
        "emails/plan_renewal_reminder.txt",
        "emails/plan_renewal_reminder.html",
        context,
        fail_silently=fail_silently,
    )


def send_plan_confirmed_email(email, full_name, plan_name, period_label, fail_silently=True):
    context = {
        "full_name": full_name,
        "plan_name": plan_name,
        "period_label": period_label,
        "schedule_url": f"{settings.SITE_URL}/dashboard/alumna/#agenda",
        "site_url": settings.SITE_URL,
        "reply_to_email": settings.REPLY_TO_EMAIL,
    }
    _send_email(
        f"¡Tu plan {plan_name} está confirmado! 💚✨ Cima Pilates",
        email,
        "emails/plan_confirmed.txt",
        "emails/plan_confirmed.html",
        context,
        fail_silently=fail_silently,
    )


def send_benefit_coupon_email(email, full_name, coupon_code, coupon_type, partner_name="Style.plus x Cima.Pilates", fail_silently=True):
    is_free_trial = (coupon_type == "primera_clase_gratis")
    benefit_title = "Primera Clase de Prueba GRATIS" if is_free_trial else "10% de Descuento en cualquier Plan"
    action_url = (
        f"{settings.SITE_URL}/agenda/clase-suelta/?tipo=prueba"
        if is_free_trial
        else f"{settings.SITE_URL}/#planes"
    )
    reply_to = getattr(settings, "BENEFITS_REPLY_TO_EMAIL", "beneficios@cimapilates.cl")
    context = {
        "full_name": full_name or email,
        "coupon_code": coupon_code,
        "coupon_type": coupon_type,
        "is_free_trial": is_free_trial,
        "benefit_title": benefit_title,
        "partner_name": "Style.plus x Cima.Pilates",
        "studio_partner": "Style.plus",
        "action_url": action_url,
        "site_url": settings.SITE_URL,
        "reply_to_email": reply_to,
    }
    return _send_benefit_email(
        f"Beneficio Style.plus x Cima.Pilates 💅: {benefit_title}",
        email,
        "emails/benefit_coupon.txt",
        "emails/benefit_coupon.html",
        context,
        fail_silently=fail_silently,
    )


def send_student_styleplus_benefit_email(email, full_name, coupon_code, fail_silently=True) -> bool:
    reply_to = getattr(settings, "BENEFITS_REPLY_TO_EMAIL", "beneficios@cimapilates.cl")
    instagram_url = getattr(settings, "STYLEPLUS_INSTAGRAM_URL", "https://www.instagram.com/style.plus._/")
    context = {
        "full_name": full_name or email,
        "student_email": email,
        "coupon_code": coupon_code,
        "partner_name": "Style.plus x Cima.Pilates",
        "studio_partner": "Style.plus",
        "instagram_url": instagram_url,
        "site_url": settings.SITE_URL,
        "reply_to_email": reply_to,
    }
    return _send_benefit_email(
        "Beneficio Exclusivo Alumnas: Style.plus x Cima.Pilates 💅 (10% OFF)",
        email,
        "emails/student_styleplus_benefit.txt",
        "emails/student_styleplus_benefit.html",
        context,
        fail_silently=fail_silently,
    )


# ---------------------------------------------------------------------------
# Correos de Giftcard Digital (enviados vía no-reply@cimapilates.cl)
# ---------------------------------------------------------------------------

def _format_giftcard_delivery_label(order) -> str:
    if order.send_immediately:
        return "Apenas se apruebe el pago (envío inmediato)"
    if order.scheduled_send_at:
        local_dt = order.scheduled_send_at.astimezone(CHILE_TZ)
        return local_dt.strftime("%d/%m/%Y a las %H:%M hrs (hora Chile)")
    return "Apenas se apruebe el pago"


def build_giftcard_email_context(order) -> dict:
    design = get_giftcard_design(order.design_key)
    site_url = settings.SITE_URL.rstrip("/")
    giftcard_image_url = f"{site_url}{settings.STATIC_URL}{design['static_path']}"
    redeem_login_url = f"{site_url}/cuentas/ingresar/?next=/dashboard/alumna/%3Fopen_plan%3D1%26giftcard%3D1"
    register_url = f"{site_url}/cuentas/registrarse/?next=/dashboard/alumna/%3Fopen_plan%3D1%26giftcard%3D1"
    base_classes = order.plan.clases_por_mes if order.plan_id else 0
    total_classes = base_classes + (order.bonus_classes or 0)
    return {
        "order": order,
        "buyer_name": order.buyer_name,
        "buyer_email": order.buyer_email,
        "recipient_name": order.recipient_name,
        "recipient_email": order.recipient_email,
        "plan_name": order.plan.nombre if order.plan_id else "Plan Mensual",
        "base_classes": base_classes,
        "bonus_classes": order.bonus_classes,
        "total_classes": total_classes,
        "precio_formateado": order.precio_formateado,
        "design_name": design["name"],
        "design_key": design["key"],
        "giftcard_image_url": giftcard_image_url,
        "dedicatoria": (order.dedicatoria or "").strip(),
        "coupon_code": order.coupon.code if order.coupon_id else "",
        "delivery_label": _format_giftcard_delivery_label(order),
        "redeem_login_url": redeem_login_url,
        "register_url": register_url,
        "site_url": site_url,
        "reply_to_email": settings.REPLY_TO_EMAIL,
    }


def send_giftcard_buyer_received_email(order, fail_silently=True) -> bool:
    context = build_giftcard_email_context(order)
    return _send_with_quota_and_queue(
        subject="Recibimos tu solicitud de Giftcard en Cima Pilates 🎁",
        to_email=order.buyer_email,
        text_template="emails/giftcard_buyer_received.txt",
        html_template="emails/giftcard_buyer_received.html",
        context=context,
        preferred_account=get_noreply_email_account(),
        allow_failover=False,
        category="giftcard_buyer_received",
        include_booking_bcc=True,
        idempotency_key=f"gc-buyer-received-{order.id}",
        giftcard=order,
        fail_silently=fail_silently,
    )


def send_giftcard_buyer_approved_email(order, fail_silently=True) -> bool:
    context = build_giftcard_email_context(order)
    return _send_with_quota_and_queue(
        subject="¡Tu Giftcard de Cima Pilates fue aprobada! ✨🎁",
        to_email=order.buyer_email,
        text_template="emails/giftcard_buyer_approved.txt",
        html_template="emails/giftcard_buyer_approved.html",
        context=context,
        preferred_account=get_noreply_email_account(),
        allow_failover=False,
        category="giftcard_buyer_approved",
        include_booking_bcc=False,
        idempotency_key=f"gc-buyer-approved-{order.id}",
        giftcard=order,
        fail_silently=fail_silently,
    )


def queue_or_send_giftcard_recipient_email(order, fail_silently=True) -> str:
    """
    Queues the beneficiary Giftcard email in EmailDeliveryQueue (persistent, deduplicated).
    If send_immediately=True or scheduled_send_at <= now, dispatches immediately via process_pending_email_queue.
    Returns 'sent' or 'scheduled'.
    """
    context = build_giftcard_email_context(order)
    subject = "Tenemos un regalo para ti 🎁✨ — Cima Pilates"
    text_body = render_to_string("emails/giftcard_recipient.txt", context)
    html_body = render_to_string("emails/giftcard_recipient.html", context)

    now = timezone.now()
    should_send_now = bool(
        order.send_immediately
        or not order.scheduled_send_at
        or order.scheduled_send_at <= now
    )
    target_time = now if should_send_now else order.scheduled_send_at

    enqueue_scheduled_email(
        idempotency_key=f"gc-recipient-{order.id}",
        category="giftcard_recipient",
        preferred_account=get_noreply_email_account(),
        to_email=order.recipient_email,
        bcc_emails=[],
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        scheduled_for=target_time,
        giftcard=order,
    )

    if should_send_now:
        stats = process_pending_email_queue(limit=5)
        if stats["sent"] > 0:
            return "sent"
    return "scheduled"


def send_giftcard_redeemed_email(email: str, full_name: str, order, fail_silently=True) -> bool:
    context = build_giftcard_email_context(order)
    context.update(
        {
            "full_name": full_name or order.recipient_name,
            "schedule_url": f"{settings.SITE_URL.rstrip('/')}/dashboard/alumna/#agenda",
        }
    )
    return _send_with_quota_and_queue(
        subject="¡Tu Giftcard de Cima Pilates fue canjeada con éxito! 💚✨",
        to_email=email,
        text_template="emails/giftcard_redeemed.txt",
        html_template="emails/giftcard_redeemed.html",
        context=context,
        preferred_account=get_noreply_email_account(),
        allow_failover=False,
        category="giftcard_redeemed",
        include_booking_bcc=True,
        idempotency_key=f"gc-redeemed-{order.id}",
        giftcard=order,
        fail_silently=fail_silently,
    )


def send_giftcard_last_class_email(email: str, full_name: str, plan_name: str, fail_silently=True) -> bool:
    site_url = settings.SITE_URL.rstrip("/")
    context = {
        "full_name": full_name or email,
        "plan_name": plan_name,
        "plans_url": f"{site_url}/#planes",
        "student_panel_url": f"{site_url}/dashboard/alumna/?open_plan=1#solicitud-plan",
        "site_url": site_url,
        "reply_to_email": settings.REPLY_TO_EMAIL,
    }
    return _send_with_quota_and_queue(
        subject="¡Te queda 1 clase de tu Giftcard! 💚 Gracias por ser parte de Cima Pilates",
        to_email=email,
        text_template="emails/giftcard_last_class.txt",
        html_template="emails/giftcard_last_class.html",
        context=context,
        preferred_account=get_noreply_email_account(),
        allow_failover=False,
        category="giftcard_last_class",
        include_booking_bcc=False,
        fail_silently=fail_silently,
    )
