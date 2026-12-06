from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.template.loader import render_to_string


BLOCKED_RECIPIENT_EMAILS = {"contacto@cimapilates.cl"}


def _filter_allowed_emails(emails):
    return [
        addr.strip()
        for addr in (emails or [])
        if addr and addr.strip().lower() not in BLOCKED_RECIPIENT_EMAILS
    ]


def _send_email(subject, to_email, text_template, html_template, context, fail_silently=True):
    allowed_to = _filter_allowed_emails([to_email])
    if not allowed_to:
        return

    allowed_bcc = _filter_allowed_emails(getattr(settings, "BOOKING_NOTIFICATION_EMAILS", None))
    text_body = render_to_string(text_template, context)
    html_body = render_to_string(html_template, context)
    message = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=allowed_to,
        reply_to=[settings.REPLY_TO_EMAIL] if settings.REPLY_TO_EMAIL else None,
        bcc=allowed_bcc or None,
    )
    message.attach_alternative(html_body, "text/html")
    message.send(fail_silently=fail_silently)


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


