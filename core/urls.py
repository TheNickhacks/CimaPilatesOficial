from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("", views.home, name="home"),
    path("pilates-puente-alto/", views.sede_landing_view, {"sede": "puente_alto"}, name="sede_puente_alto"),
    path("pilates-san-miguel/", views.sede_landing_view, {"sede": "san_miguel"}, name="sede_san_miguel"),
    path("robots.txt", views.robots_txt, name="robots_txt"),
    path("sitemap.xml", views.sitemap_xml, name="sitemap_xml"),
    path("llms.txt", views.llms_txt, name="llms_txt"),
    path("agenda/clase-suelta/", views.public_single_class_booking, name="public_single_class_booking"),
    path("agenda/confirmar/<str:token>/", views.confirm_class_reservation, name="confirm_class_reservation"),
    path("dashboard/", views.dashboard_redirect, name="dashboard_redirect"),
    path("dashboard/alumna/", views.student_dashboard, name="student_dashboard"),
    path("dashboard/alumna/agenda/", views.student_schedule, name="student_schedule"),
    path("dashboard/beneficios/", views.beneficiary_dashboard, name="beneficiary_dashboard"),
    path("dashboard/profesor/", views.teacher_dashboard, name="teacher_dashboard"),
    path("dashboard/recepcion/", views.reception_dashboard, name="reception_dashboard"),
    path("dashboard/admin/", views.admin_dashboard, name="admin_dashboard"),
    path("dashboard/admin/agenda/", views.admin_schedule_view, name="admin_schedule"),
    path("dashboard/admin/agenda/quitar/", views.admin_remove_attendee, name="admin_remove_attendee"),
    path("dashboard/admin/agenda/confirmar-pago/", views.admin_confirm_single_class_payment, name="admin_confirm_single_class_payment"),
    path("dashboard/admin/planes/", views.admin_plan_pricing_view, name="admin_plan_pricing"),
    path("dashboard/reporte-horas-excel/", views.export_teacher_hours_excel, name="export_teacher_hours_excel"),
    path("email-preview/renovacion/", views.email_preview_renewal, name="email_preview_renewal"),
    path("email-preview/confirmado/", views.email_preview_confirmed, name="email_preview_confirmed"),
    path("email-preview/beneficio/", views.email_preview_benefit_coupon, name="email_preview_benefit_coupon"),
    path("email-preview/beneficio-alumna/", views.email_preview_student_styleplus, name="email_preview_student_styleplus"),
    path("email-preview/giftcard-recibida/", views.email_preview_giftcard_received, name="email_preview_giftcard_received"),
    path("email-preview/giftcard-aprobada/", views.email_preview_giftcard_approved, name="email_preview_giftcard_approved"),
    path("email-preview/giftcard-regalo/", views.email_preview_giftcard_recipient, name="email_preview_giftcard_recipient"),
    path("email-preview/giftcard-canjeada/", views.email_preview_giftcard_redeemed, name="email_preview_giftcard_redeemed"),
    path("email-preview/giftcard-ultima-clase/", views.email_preview_giftcard_last_class, name="email_preview_giftcard_last_class"),
    path("giftcards/comprar/", views.giftcard_purchase_view, name="giftcard_purchase"),
    path("api/validar-cupon-plan/", views.validate_plan_coupon_api, name="validate_plan_coupon_api"),
    path("api/validar-giftcard/", views.validate_giftcard_api, name="validate_giftcard_api"),
    path("cron/process-email-queue/", views.cron_process_email_queue, name="cron_process_email_queue"),
    path("dev-switch/", views.dev_switch_user, name="dev_switch_user"),
]
