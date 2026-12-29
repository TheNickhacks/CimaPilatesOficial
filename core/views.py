import json
import secrets
from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone as dt_timezone

from django.contrib import messages
from django.db import IntegrityError, models, transaction
from django.contrib.auth.decorators import login_required
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.core.cache import cache
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.models import User, UserRole
from accounts.permissions import admin_required, student_required, teacher_required, reception_required, beneficiary_required
from . import holidays_cl
from .emails import (
	GIFTCARD_BONUS_BY_CLASSES,
	GIFTCARD_DESIGNS,
	build_giftcard_email_context,
	get_chile_now,
	get_daily_email_quota_snapshot,
	get_giftcard_design,
	process_pending_email_queue,
	queue_or_send_giftcard_recipient_email,
	send_benefit_coupon_email,
	send_giftcard_buyer_approved_email,
	send_giftcard_buyer_received_email,
	send_giftcard_last_class_email,
	send_giftcard_redeemed_email,
	send_plan_request_received_email,
	send_single_class_confirmed_email,
	send_single_class_request_received_email,
	send_student_styleplus_benefit_email,
)
from .forms import (
	COUPON_POOL_SIZE,
	ClassReservationForm,
	GiftcardPurchaseForm,
	LandingLeadForm,
	PlanRequestForm,
	SingleClassPublicBookingForm,
	consume_coupon_and_replenish,
	create_giftcard_coupon,
	ensure_coupon_pool,
	generate_unique_student_styleplus_code,
	has_redeemed_trial_class,
	has_used_coupon_of_type,
	validate_holiday_promo_coupon,
)
from .models import (
	BenefitCoupon,
	BenefitCouponType,
	BenefitCouponUsage,
	ClassCreditAdjustment,
	ClassAttendance,
	ClassReservation,
	ClassSession,
	EmailDeliveryQueue,
	EmailQueueStatus,
	GiftcardOrder,
	GiftcardOrderStatus,
	AdminActionLog,
	AdminActionType,
	PaymentMethod,
	PlanBillingPeriod,
	PlanCatalog,
	PlanRequest,
	PlanRequestStatus,
	SingleClassBooking,
	SingleClassBookingStatus,
	SingleClassType,
	StudentPartnerCoupon,
	SystemSetting,
	TeacherHoursAdjustment,
	TeacherSessionNote,
	TeacherShiftKind,
	TeacherMonthlyShift,
	TeacherWorkShift,
)


DEFAULT_TRANSFER_ACCOUNT_PRINCIPAL = {
	"nombre": "Cima.Pilates SpA",
	"rut": "78434624-2",
	"banco": "Scotiabank Chile / Sudamericano",
	"tipo_cuenta": "Corriente",
	"numero_cuenta": "994170058",
	"email": "nnavarrogarrido02@gmail.com",
}

DEFAULT_TRANSFER_ACCOUNT_SECUNDARIA = {
	"nombre": "Cima.Pilates SpA (Cuenta Secundaria)",
	"rut": "78434624-2",
	"banco": "Banco de Chile",
	"tipo_cuenta": "Corriente",
	"numero_cuenta": "000000000",
	"email": "nnavarrogarrido02@gmail.com",
}


def _get_active_transfer_context():
	active_acc = SystemSetting.get_setting("active_transfer_account", "principal").strip().lower()
	if active_acc not in {"principal", "secundaria"}:
		active_acc = "principal"

	prefix = "transfer_secundaria_" if active_acc == "secundaria" else "transfer_principal_"
	defaults = DEFAULT_TRANSFER_ACCOUNT_SECUNDARIA if active_acc == "secundaria" else DEFAULT_TRANSFER_ACCOUNT_PRINCIPAL

	nombre = SystemSetting.get_setting(f"{prefix}nombre", defaults["nombre"])
	rut = SystemSetting.get_setting(f"{prefix}rut", defaults["rut"])
	banco = SystemSetting.get_setting(f"{prefix}banco", defaults["banco"])
	tipo_cuenta = SystemSetting.get_setting(f"{prefix}tipo_cuenta", defaults["tipo_cuenta"])
	numero_cuenta = SystemSetting.get_setting(f"{prefix}numero_cuenta", defaults["numero_cuenta"])
	email = SystemSetting.get_setting(f"{prefix}email", defaults["email"])

	details = (
		("Nombre", nombre),
		("RUT", rut),
		("Banco", banco),
		("Tipo de cuenta", tipo_cuenta),
		("Número de cuenta", numero_cuenta),
		("Correo", email),
	)

	is_secondary = (active_acc == "secundaria")
	notice_message = (
		"Se utiliza esta cuenta debido a problemas en la cuenta principal de la empresa."
		if is_secondary
		else ""
	)

	return {
		"active_transfer_account": active_acc,
		"transfer_details": details,
		"is_secondary_transfer_account": is_secondary,
		"transfer_notice": notice_message,
	}


def _get_full_transfer_settings_context():
	active_acc = SystemSetting.get_setting("active_transfer_account", "principal").strip().lower()
	if active_acc not in {"principal", "secundaria"}:
		active_acc = "principal"

	p_defaults = DEFAULT_TRANSFER_ACCOUNT_PRINCIPAL
	s_defaults = DEFAULT_TRANSFER_ACCOUNT_SECUNDARIA

	principal = {
		"nombre": SystemSetting.get_setting("transfer_principal_nombre", p_defaults["nombre"]),
		"rut": SystemSetting.get_setting("transfer_principal_rut", p_defaults["rut"]),
		"banco": SystemSetting.get_setting("transfer_principal_banco", p_defaults["banco"]),
		"tipo_cuenta": SystemSetting.get_setting("transfer_principal_tipo_cuenta", p_defaults["tipo_cuenta"]),
		"numero_cuenta": SystemSetting.get_setting("transfer_principal_numero_cuenta", p_defaults["numero_cuenta"]),
		"email": SystemSetting.get_setting("transfer_principal_email", p_defaults["email"]),
	}

	secundaria = {
		"nombre": SystemSetting.get_setting("transfer_secundaria_nombre", s_defaults["nombre"]),
		"rut": SystemSetting.get_setting("transfer_secundaria_rut", s_defaults["rut"]),
		"banco": SystemSetting.get_setting("transfer_secundaria_banco", s_defaults["banco"]),
		"tipo_cuenta": SystemSetting.get_setting("transfer_secundaria_tipo_cuenta", s_defaults["tipo_cuenta"]),
		"numero_cuenta": SystemSetting.get_setting("transfer_secundaria_numero_cuenta", s_defaults["numero_cuenta"]),
		"email": SystemSetting.get_setting("transfer_secundaria_email", s_defaults["email"]),
	}

	return {
		"active_transfer_account": active_acc,
		"principal": principal,
		"secundaria": secundaria,
		"is_secondary_transfer_account": (active_acc == "secundaria"),
		"transfer_notice": "Se utiliza esta cuenta debido a problemas en la cuenta principal de la empresa." if active_acc == "secundaria" else "",
	}


DISPLAY_SCHEDULE_DAYS = 21
TEACHER_DASHBOARD_DAYS = 21
BOOKING_OPEN_DELTA = timedelta(days=7)
DEFAULT_CLASS_CAPACITY = 8
SAN_MIGUEL_CAPACITY = 5
SAN_MIGUEL_LAUNCH_DATE = date(2026, 12, 9)
WEEKDAYS_ES_LIST = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]

STUDIO_SEDES_META = {
	"puente_alto": {
		"code": "puente_alto",
		"label": "Puente Alto",
		"full_label": "Sede Puente Alto",
		"address": "Av. Concha y Toro 3346, Local 41 (4to Piso), Puente Alto",
		"metro": "Metro Sótero del Río",
		"capacity": DEFAULT_CLASS_CAPACITY,
		"machines_label": "8 máquinas Reformer",
		"launch_note": "",
	},
	"san_miguel": {
		"code": "san_miguel",
		"label": "San Miguel",
		"full_label": "Sede San Miguel",
		"address": "Fernando Lazcano 1496-A, 2do Piso, San Miguel",
		"metro": "Metro El Llano (Línea 2)",
		"capacity": SAN_MIGUEL_CAPACITY,
		"machines_label": "5 máquinas Reformer",
		"launch_note": "Apertura Miércoles 09/12",
	},
}


def _normalize_sede(value, default="puente_alto"):
	clean = (str(value or "").strip().lower())
	if clean in STUDIO_SEDES_META:
		return clean
	return default if default in STUDIO_SEDES_META else "puente_alto"


def _get_sede_capacity(sede):
	return SAN_MIGUEL_CAPACITY if _normalize_sede(sede) == "san_miguel" else DEFAULT_CLASS_CAPACITY


def _get_sede_meta(sede):
	return STUDIO_SEDES_META[_normalize_sede(sede)]


def _get_other_sede_meta(sede):
	other = "puente_alto" if _normalize_sede(sede) == "san_miguel" else "san_miguel"
	return STUDIO_SEDES_META[other]

def _get_spanish_weekday(date_obj):
	return WEEKDAYS_ES_LIST[date_obj.weekday()]

def _get_spanish_date_label(date_obj):
	return f"{_get_spanish_weekday(date_obj)} {date_obj.strftime('%d/%m/%Y')}"

def _get_calendar_navigation_start_date(today):
	current_monday = today - timedelta(days=today.weekday())
	if today.weekday() == 6: # Domingo a las 00:00 el cambio de agenda pasa a la siguiente semana
		return current_monday + timedelta(days=7)
	return current_monday

STUDIO_SLOT_TIMES = {
	0: (
		(time(7, 10), time(8, 0)),
		(time(8, 10), time(9, 0)),
		(time(9, 10), time(10, 0)),
		(time(10, 10), time(11, 0)),
		(time(11, 10), time(12, 0)),
		(time(16, 10), time(17, 0)),
		(time(17, 10), time(18, 0)),
		(time(18, 10), time(19, 0)),
		(time(19, 10), time(20, 0)),
		(time(20, 10), time(21, 0)),
	),
	1: (
		(time(7, 10), time(8, 0)),
		(time(8, 10), time(9, 0)),
		(time(9, 10), time(10, 0)),
		(time(10, 10), time(11, 0)),
		(time(11, 10), time(12, 0)),
		(time(16, 10), time(17, 0)),
		(time(17, 10), time(18, 0)),
		(time(18, 10), time(19, 0)),
		(time(19, 10), time(20, 0)),
		(time(20, 10), time(21, 0)),
	),
	2: (
		(time(7, 10), time(8, 0)),
		(time(8, 10), time(9, 0)),
		(time(9, 10), time(10, 0)),
		(time(10, 10), time(11, 0)),
		(time(11, 10), time(12, 0)),
		(time(16, 10), time(17, 0)),
		(time(17, 10), time(18, 0)),
		(time(18, 10), time(19, 0)),
		(time(19, 10), time(20, 0)),
		(time(20, 10), time(21, 0)),
	),
	3: (
		(time(7, 10), time(8, 0)),
		(time(8, 10), time(9, 0)),
		(time(9, 10), time(10, 0)),
		(time(10, 10), time(11, 0)),
		(time(11, 10), time(12, 0)),
		(time(16, 10), time(17, 0)),
		(time(17, 10), time(18, 0)),
		(time(18, 10), time(19, 0)),
		(time(19, 10), time(20, 0)),
		(time(20, 10), time(21, 0)),
	),
	4: (
		(time(7, 10), time(8, 0)),
		(time(8, 10), time(9, 0)),
		(time(9, 10), time(10, 0)),
		(time(10, 10), time(11, 0)),
		(time(11, 10), time(12, 0)),
		(time(16, 10), time(17, 0)),
		(time(17, 10), time(18, 0)),
		(time(18, 10), time(19, 0)),
		(time(19, 10), time(20, 0)),
		(time(20, 10), time(21, 0)),
	),
	5: (
		(time(9, 10), time(10, 0)),
		(time(10, 10), time(11, 0)),
		(time(11, 10), time(12, 0)),
		(time(12, 10), time(13, 0)),
		(time(13, 10), time(14, 0)),
	),
}

SAN_MIGUEL_SLOT_TIMES = {
	# Lunes: AM 07:10–12:00, PM 17:10–21:00
	0: (
		(time(7, 10), time(8, 0)),
		(time(8, 10), time(9, 0)),
		(time(9, 10), time(10, 0)),
		(time(10, 10), time(11, 0)),
		(time(11, 10), time(12, 0)),
		(time(17, 10), time(18, 0)),
		(time(18, 10), time(19, 0)),
		(time(19, 10), time(20, 0)),
		(time(20, 10), time(21, 0)),
	),
	# Martes: AM 08:10–12:00, PM 17:10–21:00
	1: (
		(time(8, 10), time(9, 0)),
		(time(9, 10), time(10, 0)),
		(time(10, 10), time(11, 0)),
		(time(11, 10), time(12, 0)),
		(time(17, 10), time(18, 0)),
		(time(18, 10), time(19, 0)),
		(time(19, 10), time(20, 0)),
		(time(20, 10), time(21, 0)),
	),
	# Miércoles: AM 08:10–12:00, PM 17:10–21:00
	2: (
		(time(8, 10), time(9, 0)),
		(time(9, 10), time(10, 0)),
		(time(10, 10), time(11, 0)),
		(time(11, 10), time(12, 0)),
		(time(17, 10), time(18, 0)),
		(time(18, 10), time(19, 0)),
		(time(19, 10), time(20, 0)),
		(time(20, 10), time(21, 0)),
	),
	# Jueves: AM 08:10–12:00, PM 17:10–21:00
	3: (
		(time(8, 10), time(9, 0)),
		(time(9, 10), time(10, 0)),
		(time(10, 10), time(11, 0)),
		(time(11, 10), time(12, 0)),
		(time(17, 10), time(18, 0)),
		(time(18, 10), time(19, 0)),
		(time(19, 10), time(20, 0)),
		(time(20, 10), time(21, 0)),
	),
	# Viernes: AM 07:10–12:00, PM 16:10–21:00
	4: (
		(time(7, 10), time(8, 0)),
		(time(8, 10), time(9, 0)),
		(time(9, 10), time(10, 0)),
		(time(10, 10), time(11, 0)),
		(time(11, 10), time(12, 0)),
		(time(16, 10), time(17, 0)),
		(time(17, 10), time(18, 0)),
		(time(18, 10), time(19, 0)),
		(time(19, 10), time(20, 0)),
		(time(20, 10), time(21, 0)),
	),
	# Sábado: 09:10–12:00
	5: (
		(time(9, 10), time(10, 0)),
		(time(10, 10), time(11, 0)),
		(time(11, 10), time(12, 0)),
	),
}

SAN_MIGUEL_OPEN_HOUSE_START = date(2026, 12, 9)
SAN_MIGUEL_OPEN_HOUSE_END = date(2026, 12, 12)
ACTIVE_SINGLE_CLASS_STATUSES = (
	SingleClassBookingStatus.PENDING,
	SingleClassBookingStatus.CONFIRMED,
)


def _ensure_aware_datetime(value):
	if timezone.is_naive(value):
		return timezone.make_aware(value, timezone.get_current_timezone())
	return value


def _get_safe_local_datetime(value):
	if value is None:
		return None
	if timezone.is_naive(value):
		return timezone.localtime(value.replace(tzinfo=dt_timezone.utc), timezone.get_current_timezone())
	return timezone.localtime(value, timezone.get_current_timezone())


def _get_session_local_datetime(value):
	if timezone.is_naive(value):
		return timezone.localtime(value.replace(tzinfo=dt_timezone.utc), timezone.get_current_timezone())
	return timezone.localtime(value, timezone.get_current_timezone())


def _to_session_storage_datetime(value):
	local_value = value
	if timezone.is_naive(local_value):
		local_value = timezone.make_aware(local_value, timezone.get_current_timezone())
	return local_value.astimezone(dt_timezone.utc)


def _normalize_session_storage_datetime(value):
	if timezone.is_naive(value):
		return value.replace(tzinfo=dt_timezone.utc)
	return value.astimezone(dt_timezone.utc)


def _combine_local_datetime(day, value):
	return timezone.make_aware(datetime.combine(day, value), timezone.get_current_timezone())


def _add_months(value, months):
	month_index = value.month - 1 + months
	year = value.year + month_index // 12
	month = month_index % 12 + 1
	day = min(value.day, monthrange(year, month)[1])
	return value.replace(year=year, month=month, day=day)


def _get_plan_valid_until(plan_request):
	months_by_period = {
		PlanBillingPeriod.MONTHLY: 1,
		PlanBillingPeriod.QUARTERLY: 3,
		PlanBillingPeriod.SEMESTER: 6,
	}
	months = months_by_period.get(plan_request.periodo, 1)
	start_time = _ensure_aware_datetime(plan_request.updated_at or plan_request.created_at)
	return start_time + timedelta(days=30 * months)


def _get_plan_total_class_limit(plan_request):
	months_by_period = {
		PlanBillingPeriod.MONTHLY: 1,
		PlanBillingPeriod.QUARTERLY: 3,
		PlanBillingPeriod.SEMESTER: 6,
	}
	months = months_by_period.get(plan_request.periodo, 1)
	return int(plan_request.plan.clases_por_mes) * int(months)


def _get_plan_bonus_class_count(user, plan_request):
	total = (
		ClassCreditAdjustment.objects.filter(user=user, plan_request=plan_request)
		.aggregate(models.Sum("cantidad"))
		.get("cantidad__sum")
	)
	return int(total or 0)


def _get_plan_used_class_count(user, plan_request, now=None):
	now = now or timezone.now()
	valid_until = _get_plan_valid_until(plan_request)
	if valid_until <= now:
		return 0
	approval_time = _ensure_aware_datetime(plan_request.updated_at or plan_request.created_at)
	window_end = _to_session_storage_datetime(_ensure_aware_datetime(valid_until))
	return int(
		ClassReservation.objects.filter(
			user=user,
			created_at__gte=approval_time,
			class_session__starts_at__lt=window_end,
		).count()
	)


def _get_allowed_reservations_total(user, plan_request):
	return _get_plan_total_class_limit(plan_request) + _get_plan_bonus_class_count(user, plan_request)


def _get_user_plan_usage_count(user, plan_request, now=None):
	return _get_plan_used_class_count(user, plan_request, now=now)



def _format_remaining_time(valid_until):
	remaining = _ensure_aware_datetime(valid_until) - timezone.now()
	if remaining.total_seconds() <= 0:
		return "Vigencia finalizada", True

	days = remaining.days
	hours = remaining.seconds // 3600
	if days > 0 and hours > 0:
		return f"{days} dias y {hours} horas restantes", False
	if days > 0:
		return f"{days} dias restantes", False
	if hours > 0:
		return f"{hours} horas restantes", False
	minutes = max(remaining.seconds // 60, 1)
	return f"{minutes} minutos restantes", False


def _get_active_plan_request(user):
	return (
		PlanRequest.objects.filter(user=user, estado=PlanRequestStatus.CONFIRMED)
		.select_related("plan")
		.first()
	)


def _get_eligible_styleplus_students(cutoff_date=None):
	"""
	Retorna lista de tuplas (user, latest_plan_request) para:
	1) Todas las usuarias que tengan un plan activo o hayan tenido un plan confirmado
	   vigente entre el 01/10/2026 (cutoff_date) y la fecha.
	2) Todas las personas en la base de datos con rol de profesora (profesor/profesora),
	   administrador o recepcionista.
	"""
	if cutoff_date is None:
		cutoff_date = datetime(2026, 10, 1).date()
	cutoff_dt = _combine_local_datetime(cutoff_date, time(0, 0))
	now = timezone.now()

	confirmed_plans = list(
		PlanRequest.objects.filter(estado=PlanRequestStatus.CONFIRMED)
		.select_related("user", "plan")
		.order_by("-updated_at", "-created_at")
	)
	eligible_by_user = {}
	latest_plan_by_user = {}
	for pr in confirmed_plans:
		if not pr.user_id or not getattr(pr.user, "email", None):
			continue
		if pr.user_id not in latest_plan_by_user:
			latest_plan_by_user[pr.user_id] = pr
		if pr.user_id in eligible_by_user:
			continue
		valid_until = _get_plan_valid_until(pr)
		start_dt = _ensure_aware_datetime(pr.updated_at or pr.created_at)
		if valid_until >= cutoff_dt or start_dt >= cutoff_dt or valid_until > now:
			eligible_by_user[pr.user_id] = (pr.user, pr)

	# Incluir también a quienes tengan rol de profesora (profesor/profesora), administrador y recepcionista
	staff_users = list(
		User.objects.filter(
			role__in=(UserRole.TEACHER, "profesora", UserRole.ADMIN, UserRole.RECEPTION),
			is_active=True,
		).order_by("created_at")
	)
	for staff_user in staff_users:
		if not getattr(staff_user, "email", None):
			continue
		if staff_user.id not in eligible_by_user:
			eligible_by_user[staff_user.id] = (staff_user, latest_plan_by_user.get(staff_user.id))

	return list(eligible_by_user.values())


STYLEPLUS_BATCH_LIMIT = 99
STYLEPLUS_BATCH_INTERVAL_HOURS = 30


def _enqueue_styleplus_eligible_users(cutoff_date=None):
	"""
	Asegura que todas las personas elegibles (alumnas con plan vigente desde cutoff_date
	y staff con rol profesor/profesora, administrador, recepcionista) tengan su registro
	StudentPartnerCoupon creado en la cola (email_sent=False si aún no se les ha enviado).
	Retorna la cantidad de nuevos registros encolados.
	"""
	eligible_students = _get_eligible_styleplus_students(cutoff_date=cutoff_date)
	existing_by_user = {
		c.user_id: c
		for c in StudentPartnerCoupon.objects.all()
	}
	existing_by_email = {
		(c.email or "").strip().lower(): c
		for c in existing_by_user.values()
		if c.email
	}

	newly_enqueued = 0
	for student_user, plan_req in eligible_students:
		clean_email = (student_user.email or "").strip().lower()
		if not clean_email:
			continue
		coupon_record = existing_by_user.get(student_user.id) or existing_by_email.get(clean_email)
		if coupon_record is not None:
			continue
		with transaction.atomic():
			coupon_record = StudentPartnerCoupon.objects.create(
				user=student_user,
				plan_request=plan_req,
				email=clean_email,
				rut=getattr(student_user, "rut", None) or None,
				nombre_alumna=student_user.get_full_name() or clean_email,
				code=generate_unique_student_styleplus_code(),
				descuento_porcentaje=10,
				is_active=True,
				email_sent=False,
			)
			existing_by_user[student_user.id] = coupon_record
			existing_by_email[clean_email] = coupon_record
			newly_enqueued += 1

	return newly_enqueued


def _get_styleplus_queue_state(cutoff_date=None):
	"""
	Calcula el estado completo de la cola de envío masivo (tandas de máx. 99 correos
	con 30 horas de diferencia) y las métricas para la barra de progreso.
	"""
	if cutoff_date is None:
		cutoff_date = datetime(2026, 10, 1).date()

	now = timezone.now()
	window_start = now - timedelta(hours=STYLEPLUS_BATCH_INTERVAL_HOURS)

	eligible_list = _get_eligible_styleplus_students(cutoff_date=cutoff_date)
	all_coupons = list(StudentPartnerCoupon.objects.select_related("user").order_by("-sent_at", "-created_at"))

	sent_coupons = [c for c in all_coupons if c.email_sent]
	queued_coupons = [c for c in all_coupons if not c.email_sent]

	sent_user_ids = {c.user_id for c in sent_coupons}
	sent_emails = {(c.email or "").strip().lower() for c in sent_coupons if c.email}
	queued_user_ids = {c.user_id for c in queued_coupons}
	queued_emails = {(c.email or "").strip().lower() for c in queued_coupons if c.email}

	not_enqueued_yet_count = sum(
		1
		for u, _ in eligible_list
		if u.id not in sent_user_ids
		and u.id not in queued_user_ids
		and (u.email or "").strip().lower() not in sent_emails
		and (u.email or "").strip().lower() not in queued_emails
	)

	sent_in_window = [
		c for c in sent_coupons
		if c.sent_at is not None and _ensure_aware_datetime(c.sent_at) >= window_start
	]
	sent_in_window_count = len(sent_in_window)
	available_slots_in_batch = max(STYLEPLUS_BATCH_LIMIT - sent_in_window_count, 0)

	next_batch_at = None
	cooldown_remaining_label = ""
	if sent_in_window:
		latest_in_window = max(_ensure_aware_datetime(c.sent_at) for c in sent_in_window)
		candidate_next = latest_in_window + timedelta(hours=STYLEPLUS_BATCH_INTERVAL_HOURS)
		if available_slots_in_batch == 0 and candidate_next > now:
			next_batch_at = _get_safe_local_datetime(candidate_next)
			rem = candidate_next - now
			total_minutes = max(int(rem.total_seconds() // 60), 1)
			rem_hours = total_minutes // 60
			rem_mins = total_minutes % 60
			if rem_hours > 0:
				cooldown_remaining_label = f"{rem_hours}h {rem_mins}m"
			else:
				cooldown_remaining_label = f"{rem_mins} min"

	already_sent_count = len(sent_coupons)
	queued_count = len(queued_coupons)
	pending_total_count = queued_count + not_enqueued_yet_count
	total_target_count = already_sent_count + pending_total_count

	if total_target_count > 0:
		progress_sent_percent = round((already_sent_count / total_target_count) * 100)
		progress_queued_percent = max(0, min(100 - progress_sent_percent, round((queued_count / total_target_count) * 100)))
	else:
		progress_sent_percent = 0
		progress_queued_percent = 0

	remaining_batches_needed = (
		(pending_total_count + STYLEPLUS_BATCH_LIMIT - 1) // STYLEPLUS_BATCH_LIMIT
		if pending_total_count > 0
		else 0
	)

	return {
		"styleplus_batch_limit": STYLEPLUS_BATCH_LIMIT,
		"styleplus_batch_interval_hours": STYLEPLUS_BATCH_INTERVAL_HOURS,
		"styleplus_eligible_total": total_target_count,
		"styleplus_already_sent_count": already_sent_count,
		"styleplus_queued_count": queued_count,
		"styleplus_not_enqueued_yet_count": not_enqueued_yet_count,
		"styleplus_pending_send_count": pending_total_count,
		"styleplus_used_count": sum(1 for c in all_coupons if not c.is_active),
		"styleplus_sent_in_window_count": sent_in_window_count,
		"styleplus_available_slots_in_batch": available_slots_in_batch,
		"styleplus_can_send_batch_now": available_slots_in_batch > 0,
		"styleplus_next_batch_at": next_batch_at,
		"styleplus_cooldown_remaining_label": cooldown_remaining_label,
		"styleplus_progress_sent_percent": progress_sent_percent,
		"styleplus_progress_queued_percent": progress_queued_percent,
		"styleplus_remaining_batches_needed": remaining_batches_needed,
		"styleplus_student_coupons": all_coupons[:30],
	}


def _process_styleplus_email_queue_batch(cutoff_date=None, enqueue_new=True):
	"""
	Encola a las personas elegibles pendientes y envía hasta un máximo de 99 correos
	por tanda cada 30 horas desde beneficios@cimapilates.cl.
	"""
	newly_enqueued = 0
	if enqueue_new:
		newly_enqueued = _enqueue_styleplus_eligible_users(cutoff_date=cutoff_date)

	state_before = _get_styleplus_queue_state(cutoff_date=cutoff_date)
	available_slots = state_before["styleplus_available_slots_in_batch"]

	if available_slots <= 0:
		return {
			"newly_enqueued": newly_enqueued,
			"sent_now": 0,
			"queued_remaining": StudentPartnerCoupon.objects.filter(email_sent=False).count(),
			"blocked_by_cooldown": True,
			"next_batch_at": state_before["styleplus_next_batch_at"],
			"cooldown_remaining_label": state_before["styleplus_cooldown_remaining_label"],
		}

	queued_batch = list(
		StudentPartnerCoupon.objects.filter(email_sent=False)
		.select_related("user")
		.order_by("created_at", "id")[:available_slots]
	)

	sent_now = 0
	for coupon_record in queued_batch:
		clean_email = (coupon_record.email or "").strip().lower()
		if not clean_email:
			continue
		full_name = (
			coupon_record.nombre_alumna
			or (coupon_record.user.get_full_name() if coupon_record.user_id else "")
			or clean_email
		)
		send_student_styleplus_benefit_email(
			email=clean_email,
			full_name=full_name,
			coupon_code=coupon_record.code,
			fail_silently=True,
		)
		coupon_record.email_sent = True
		coupon_record.sent_at = timezone.now()
		coupon_record.save(update_fields=["email_sent", "sent_at"])
		sent_now += 1

	if sent_now > 0:
		SystemSetting.set_setting("styleplus_last_batch_at", timezone.now().isoformat())
	if StudentPartnerCoupon.objects.filter(email_sent=False).exists():
		SystemSetting.set_setting("styleplus_queue_auto_enabled", "true")

	state_after = _get_styleplus_queue_state(cutoff_date=cutoff_date)
	return {
		"newly_enqueued": newly_enqueued,
		"sent_now": sent_now,
		"queued_remaining": state_after["styleplus_queued_count"],
		"blocked_by_cooldown": False,
		"next_batch_at": state_after["styleplus_next_batch_at"],
		"cooldown_remaining_label": state_after["styleplus_cooldown_remaining_label"],
	}


def _get_week_bounds_from_datetime(value):
	local_value = _get_session_local_datetime(value)
	week_start_date = local_value.date() - timedelta(days=local_value.weekday())
	week_start = _combine_local_datetime(week_start_date, time(0, 0))
	week_end = week_start + timedelta(days=7)
	return week_start, week_end


def _generate_day_slots(day, sede="puente_alto"):
	if holidays_cl.is_holiday(day) or day.weekday() == 6:
		return
	slot_map = SAN_MIGUEL_SLOT_TIMES if _normalize_sede(sede) == "san_miguel" else STUDIO_SLOT_TIMES
	for start_time, end_time in slot_map.get(day.weekday(), ()):
		yield _combine_local_datetime(day, start_time), _combine_local_datetime(day, end_time)


TEACHER_EMAIL_VISIBLE_WEEKDAYS = {
	"coriarayaflores@gmail.com": {0, 4, 5},  # Lunes (0), Viernes (4), Sábado (5)
	"victoriamov3@gmail.com": {1, 2, 3},     # Martes (1), Miércoles (2), Jueves (3)
}


def _get_teacher_display_for_session(class_session, teachers=None, monthly_shifts=None, is_student_view=False):
	local_start = _get_session_local_datetime(class_session.starts_at)
	shift_kind = _get_shift_kind_for_local_start(local_start)
	if shift_kind is None:
		return "Profesora por confirmar"

	session_sede = _normalize_sede(getattr(class_session, "sede", "puente_alto"))
	weekday = local_start.weekday()

	if monthly_shifts is not None:
		matching_shifts = [
			s for s in monthly_shifts
			if s.year == local_start.year and s.month == local_start.month and s.shift_kind == shift_kind
		]
		if matching_shifts and teachers is not None:
			teacher_ids = {s.teacher_id for s in matching_shifts}
			matching_teachers = [
				t for t in teachers
				if t.id in teacher_ids and _normalize_sede(getattr(t, "sede_preferencia", "puente_alto")) == session_sede
			]
		elif matching_shifts:
			matching_teachers = [
				s.teacher for s in matching_shifts
				if getattr(s, "teacher", None) and _normalize_sede(getattr(s.teacher, "sede_preferencia", "puente_alto")) == session_sede
			]
		else:
			matching_teachers = []
	else:
		matching_shifts = list(
			TeacherMonthlyShift.objects.filter(
				year=local_start.year,
				month=local_start.month,
				shift_kind=shift_kind,
				teacher__sede_preferencia=session_sede,
			).select_related("teacher")
		)
		matching_teachers = [s.teacher for s in matching_shifts if getattr(s, "teacher", None)]

	# Reglas específicas de visibilidad por día de la semana (coriarayaflores@gmail.com y victoriamov3@gmail.com)
	for special_email, allowed_weekdays in TEACHER_EMAIL_VISIBLE_WEEKDAYS.items():
		if weekday not in allowed_weekdays:
			matching_teachers = [
				t for t in matching_teachers
				if (getattr(t, "email", "") or "").strip().lower() != special_email
			]
		else:
			special_teacher = next(
				(
					t for t in (teachers if teachers is not None else [])
					if (getattr(t, "email", "") or "").strip().lower() == special_email
					and _normalize_sede(getattr(t, "sede_preferencia", "puente_alto")) == session_sede
				),
				None,
			)
			if special_teacher is None and teachers is None:
				special_teacher = User.objects.filter(
					email__iexact=special_email,
					role=UserRole.TEACHER,
					sede_preferencia=session_sede,
				).first()
			if special_teacher is not None and all(t.id != special_teacher.id for t in matching_teachers):
				matching_teachers.append(special_teacher)

	# Regla específica de profesoras AM aplica únicamente a Sede Puente Alto
	if session_sede == "puente_alto" and shift_kind in (TeacherShiftKind.AM, "am"):
		sede_teachers = [
			t for t in (teachers or [])
			if _normalize_sede(getattr(t, "sede_preferencia", "puente_alto")) == "puente_alto"
		]
		# Lunes (0), Jueves (3) y Viernes (4) -> Profesora Isidora Montero (no considerando al profesor Benjamín)
		if weekday in (0, 3, 4):
			isidora_teacher = next((t for t in matching_teachers if "isidor" in (t.get_full_name() or t.email).lower()), None)
			if not isidora_teacher and sede_teachers:
				isidora_teacher = next((t for t in sede_teachers if "isidor" in (t.get_full_name() or t.email).lower()), None)
			base_name = (isidora_teacher.get_full_name() or isidora_teacher.email) if isidora_teacher else "Isidora Montero"
			extra_specials = [
				(t.get_full_name() or t.email)
				for t in matching_teachers
				if (getattr(t, "email", "") or "").strip().lower() in TEACHER_EMAIL_VISIBLE_WEEKDAYS
			]
			if extra_specials:
				return ", ".join([base_name, *extra_specials])
			return base_name
		# Martes (1) y Miércoles (2) -> Profesora Francisca Beltrán
		elif weekday in (1, 2):
			francisca_teacher = next(
				(
					t for t in matching_teachers
					if "francisc" in (t.get_full_name() or t.email).lower()
					or "beltr" in (t.get_full_name() or t.email).lower()
				),
				None,
			)
			if not francisca_teacher and sede_teachers:
				francisca_teacher = next(
					(
						t for t in sede_teachers
						if "francisc" in (t.get_full_name() or t.email).lower()
						or "beltr" in (t.get_full_name() or t.email).lower()
					),
					None,
				)
			if francisca_teacher:
				return francisca_teacher.get_full_name() or francisca_teacher.email
			return "Francisca Beltrán"

	if not matching_teachers:
		return "Profesora por confirmar"

	return ", ".join((t.get_full_name() or t.email) for t in matching_teachers)


def _get_shift_kind_for_local_start(local_start):
	if local_start.weekday() == 5:
		return TeacherShiftKind.SATURDAY
	if local_start.weekday() > 5:
		return None
	if local_start.time() < time(12, 0):
		return TeacherShiftKind.AM
	if local_start.time() >= time(16, 0):
		return TeacherShiftKind.PM
	return None


def _get_shift_time_range_label(shift_kind):
	if shift_kind == TeacherShiftKind.AM:
		return "07:10 - 12:00"
	if shift_kind == TeacherShiftKind.PM:
		return "16:10 - 21:00"
	return "09:10 - 14:00"


def _validate_teacher_shift(shift_date, shift_kind):
	if shift_date < timezone.localdate():
		return False, "Solo puedes asignar turnos desde hoy en adelante."
	if shift_date.weekday() == 6:
		return False, "Los domingos no tienen clases programadas."
	if shift_date.weekday() == 5 and shift_kind != TeacherShiftKind.SATURDAY:
		return False, "Los sábados solo admiten el turno Sábado de 09:10 a 14:00."
	if shift_date.weekday() < 5 and shift_kind == TeacherShiftKind.SATURDAY:
		return False, "El turno Sábado solo puede usarse en días sábado."
	if shift_date.weekday() < 5 and shift_kind not in {TeacherShiftKind.AM, TeacherShiftKind.PM}:
		return False, "Selecciona un bloque válido para el día elegido."
	return True, ""


def _get_teacher_month_key_from_session(class_session):
	local_start = _get_session_local_datetime(class_session.starts_at)
	shift_kind = _get_shift_kind_for_local_start(local_start)
	if shift_kind is None:
		return None
	return (local_start.year, local_start.month, shift_kind)


def _get_teacher_monthly_shift_set(teacher, year_month_pairs=None):
	query = TeacherMonthlyShift.objects.filter(teacher=teacher)
	if year_month_pairs:
		q = models.Q()
		for year, month in year_month_pairs:
			q |= models.Q(year=year, month=month)
		query = query.filter(q)
	return {(item.year, item.month, item.shift_kind) for item in query}


def _teacher_has_access_to_session(teacher, class_session, monthly_shift_set=None):
	teacher_sede = _normalize_sede(getattr(teacher, "sede_preferencia", "puente_alto"))
	session_sede = _normalize_sede(getattr(class_session, "sede", "puente_alto"))
	if teacher_sede != session_sede:
		return False
	shift_key = _get_teacher_month_key_from_session(class_session)
	if shift_key is None:
		return False
	# Profesoras con regla fija semanal pueden ver ambos bloques (AM, PM y Sábado) de su sede para organizar su agenda
	if (getattr(teacher, "email", "") or "").strip().lower() in TEACHER_EMAIL_VISIBLE_WEEKDAYS:
		return True
	if monthly_shift_set is None:
		monthly_shift_set = _get_teacher_monthly_shift_set(teacher)
	return shift_key in monthly_shift_set


def _format_minutes_label(total_minutes):
	hours, minutes = divmod(max(int(total_minutes), 0), 60)
	if hours and minutes:
		return f"{hours} h {minutes} min"
	if hours:
		return f"{hours} h"
	return f"{minutes} min"


def _get_counted_session_minutes(local_start, local_end):
	if local_start.time() == time(7, 10) and local_end.time() == time(8, 0):
		return 60
	return int((local_end - local_start).total_seconds() // 60)


def _build_teacher_month_metrics(teacher, target_month=None, prefetch_data=None):
	target_month = target_month or timezone.localdate()
	month_start = target_month.replace(day=1)
	next_month = _add_months(_combine_local_datetime(month_start, time(0, 0)), 1).date()
	month_end = next_month - timedelta(days=1)

	if prefetch_data is not None:
		selected_shift_kinds = prefetch_data["shifts"].get(teacher.id, set())
	else:
		selected_shift_kinds = set(
			TeacherMonthlyShift.objects.filter(
				teacher=teacher,
				year=month_start.year,
				month=month_start.month,
			).values_list("shift_kind", flat=True)
		)
	monthly_shift_set = {(month_start.year, month_start.month, kind) for kind in selected_shift_kinds}

	scheduled_shift_day_count = 0
	current_day = month_start
	loop_end = month_end
	while current_day <= loop_end:
		if current_day.weekday() == 6:
			current_day += timedelta(days=1)
			continue
		if current_day.weekday() == 5:
			if TeacherShiftKind.SATURDAY in selected_shift_kinds:
				scheduled_shift_day_count += 1
		else:
			if TeacherShiftKind.AM in selected_shift_kinds or TeacherShiftKind.PM in selected_shift_kinds:
				scheduled_shift_day_count += 1
		current_day += timedelta(days=1)

	window_start = _to_session_storage_datetime(_combine_local_datetime(month_start, time(0, 0)))
	window_end = _to_session_storage_datetime(_combine_local_datetime(next_month, time(0, 0)))
	
	month_sessions = []
	if prefetch_data is not None:
		sessions_pool = prefetch_data["sessions"]
	else:
		sessions_pool = list(ClassSession.objects.filter(starts_at__gte=window_start, starts_at__lt=window_end).order_by("starts_at"))

	for session in sessions_pool:
		if not _teacher_has_access_to_session(teacher, session, monthly_shift_set=monthly_shift_set):
			continue
		month_sessions.append(session)

	if prefetch_data is not None:
		session_ids_set = {s.id for s in month_sessions}
		student_reservations = [r for r in prefetch_data["reservations"] if r.class_session_id in session_ids_set]
		single_class_requests = [b for b in prefetch_data["single_bookings"] if b.class_session_id in session_ids_set]
		
		student_by_session = defaultdict(list)
		single_class_by_session = defaultdict(list)
		for reservation in student_reservations:
			student_by_session[reservation.class_session_id].append(reservation)
		for booking in single_class_requests:
			single_class_by_session[booking.class_session_id].append(booking)
		total_by_session = defaultdict(int)
		for session in month_sessions:
			total_by_session[session.id] = len(student_by_session[session.id]) + len(single_class_by_session[session.id])
		
		capacity_maps = {
			"student_reservations": student_reservations,
			"student_by_session": student_by_session,
			"single_class_requests": single_class_requests,
			"single_class_by_session": single_class_by_session,
			"total_by_session": total_by_session,
		}
	else:
		capacity_maps = _get_capacity_maps(month_sessions)
		student_reservations = capacity_maps["student_reservations"]

	total_effective_minutes, last_block_skipped_count = _count_teacher_effective_minutes(month_sessions)

	if prefetch_data is not None:
		adjustment_minutes = prefetch_data["adjustments"].get(teacher.id, 0)
	else:
		adjustment_minutes = int(
			TeacherHoursAdjustment.objects.filter(
				teacher=teacher,
				year=month_start.year,
				month=month_start.month,
			).aggregate(models.Sum("minutes_delta")).get("minutes_delta__sum")
			or 0
		)
	total_effective_minutes += adjustment_minutes

	if prefetch_data is not None:
		attendance_marked_count = sum(1 for a in prefetch_data["attendances"] if a.teacher_id == teacher.id and a.class_session_id in session_ids_set and a.present)
	else:
		attendance_marked_count = ClassAttendance.objects.filter(
			teacher=teacher,
			class_session__in=month_sessions,
			present=True,
		).count()

	unique_student_ids = {reservation.user_id for reservation in student_reservations}
	return {
		"month_label": month_start.strftime("%B %Y").capitalize(),
		"selected_shift_kind_count": len(selected_shift_kinds),
		"scheduled_shift_day_count": scheduled_shift_day_count,
		"accessible_session_count": len(month_sessions),
		"classes_with_students_count": sum(
			1 for session in month_sessions if capacity_maps["total_by_session"][session.id] > 0
		),
		"effective_minutes": total_effective_minutes,
		"effective_hours_label": _format_minutes_label(total_effective_minutes),
		"effective_cutoff_label": month_end.strftime("%d/%m/%Y"),
		"adjustment_minutes": adjustment_minutes,
		"adjustment_label": _format_minutes_label(abs(adjustment_minutes)) if adjustment_minutes else "",
		"last_block_skipped_count": last_block_skipped_count,
		"attendance_marked_count": attendance_marked_count,
		"unique_students_count": len(unique_student_ids),
	}


def _build_teacher_schedule_context(teacher, selected_session_id=None, selected_month=None, sede="puente_alto"):
	sede = _normalize_sede(sede)
	today = timezone.localdate()
	_ensure_schedule_sessions(today, TEACHER_DASHBOARD_DAYS, sede=sede)
	window_start = _to_session_storage_datetime(_combine_local_datetime(today, time(0, 0)))
	window_end = _to_session_storage_datetime(
		_combine_local_datetime(today + timedelta(days=TEACHER_DASHBOARD_DAYS), time(0, 0))
	)
	selected_month = selected_month or today.replace(day=1)
	selected_month_start = selected_month.replace(day=1)
	selected_month_str = f"{selected_month_start.year}-{selected_month_start.month:02d}"
	selected_month_shift_kinds = list(
		TeacherMonthlyShift.objects.filter(
			teacher=teacher,
			year=selected_month_start.year,
			month=selected_month_start.month,
		).values_list("shift_kind", flat=True)
	)

	end_date = today + timedelta(days=TEACHER_DASHBOARD_DAYS)
	year_month_pairs = []
	month_cursor = today.replace(day=1)
	last_month = end_date.replace(day=1)
	while month_cursor <= last_month:
		year_month_pairs.append((month_cursor.year, month_cursor.month))
		month_cursor = _add_months(_combine_local_datetime(month_cursor, time(0, 0)), 1).date()
	monthly_shift_set = _get_teacher_monthly_shift_set(teacher, year_month_pairs=year_month_pairs)
	sessions = [
		session
		for session in ClassSession.objects.filter(sede=sede, starts_at__gte=window_start, starts_at__lt=window_end).order_by("starts_at")
		if _teacher_has_access_to_session(teacher, session, monthly_shift_set=monthly_shift_set)
	]
	capacity_maps = _get_capacity_maps(sessions)
	attendance_records = list(
		ClassAttendance.objects.filter(class_session__in=sessions).select_related("user", "teacher")
	)
	attendance_by_session_user = {
		(record.class_session_id, record.user_id): record
		for record in attendance_records
	}
	notes_by_session = {
		note.class_session_id: note
		for note in TeacherSessionNote.objects.filter(class_session__in=sessions, teacher=teacher)
	}
	schedule_days = []
	for session in sessions:
		local_start = _get_session_local_datetime(session.starts_at)
		local_end = _get_session_local_datetime(session.ends_at)
		if not _is_valid_schedule_slot(local_start, local_end, sede=session.sede):
			continue
		day_key = local_start.date()
		if not schedule_days or schedule_days[-1]["date"] != day_key:
			schedule_days.append(
				{
					"date": day_key,
					"weekday": _get_spanish_weekday(local_start),
					"slots": [],
				}
			)
		student_reservations = capacity_maps["student_by_session"][session.id]
		single_bookings = capacity_maps["single_class_by_session"][session.id]
		present_count = sum(
			1
			for reservation in student_reservations
			if attendance_by_session_user.get((session.id, reservation.user_id))
			and attendance_by_session_user[(session.id, reservation.user_id)].present
		) + sum(
			1
			for booking in single_bookings
			if getattr(booking, "asistio", False)
		)
		attendees_list = []
		for reservation in student_reservations:
			attendance_record = attendance_by_session_user.get((session.id, reservation.user_id))
			attendees_list.append({
				"type": "Reserva",
				"name": reservation.user.get_full_name() or reservation.user.email,
				"email": reservation.user.email,
				"telefono": getattr(reservation.user, "telefono", "") or "",
				"note": reservation.nota or "",
				"present": attendance_record.present if attendance_record is not None else False,
			})
		for booking in single_bookings:
			is_blocked_spot = (
				getattr(booking, "tipo_clase", "") == "bloqueo"
				or getattr(booking, "tipo_clase", "") == SingleClassType.BLOQUEO
				or "cupo bloqueado" in (booking.nombre or "").lower()
				or (booking.email or "").startswith("bloqueo_")
			)
			attendees_list.append({
				"type": "Cupo bloqueado" if is_blocked_spot else "Clase suelta",
				"name": f"{booking.nombre or ''} {booking.apellido or ''}".strip() or booking.email,
				"email": "" if is_blocked_spot else (booking.email or ""),
				"telefono": getattr(booking, "telefono", "") or "",
				"note": getattr(booking, "notas", None) or "",
				"present": getattr(booking, "asistio", False),
				"is_blocked_spot": is_blocked_spot,
			})
		real_single_count = sum(1 for item in attendees_list if item["type"] == "Clase suelta")
		active_attendees_count = len(student_reservations) + real_single_count
		schedule_days[-1]["slots"].append(
			{
				"session": session,
				"date_label": _get_spanish_date_label(local_start),
				"time_label": f"{local_start.strftime('%H:%M')} - {local_end.strftime('%H:%M')}",
				"time_key": local_start.strftime("%H:%M"),
				"date": day_key,
				"starts_at_local": local_start,
				"ends_at_local": local_end,
				"student_count": len(student_reservations),
				"single_class_count": real_single_count,
				"active_attendees_count": active_attendees_count,
				"has_attendees": active_attendees_count > 0,
				"total_count": capacity_maps["total_by_session"][session.id],
				"attendance_present_count": present_count,
				"capacity_left": max(session.capacidad_maxima - capacity_maps["total_by_session"][session.id], 0),
				"is_selected": selected_session_id == session.id,
				"teacher_note_preview": (notes_by_session.get(session.id).note[:80] if notes_by_session.get(session.id) else ""),
				"session_id": session.id,
				"is_blocked": session.is_blocked,
				"blocked_reason": _get_display_blocked_reason(session),
				"attendees_list": attendees_list,
				"attendees_list_json": json.dumps(attendees_list, ensure_ascii=False, default=str),
			}
		)

	calendar_weeks = _build_calendar_weeks(schedule_days)
	selected_session = next((session for session in sessions if session.id == selected_session_id), None)
	if selected_session is None and sessions:
		selected_session = sessions[0]
	selected_attendance = []
	selected_note = None
	selected_stats = {}
	if selected_session is not None:
		selected_note = notes_by_session.get(selected_session.id)
		selected_reservations = capacity_maps["student_by_session"][selected_session.id]
		selected_user_ids = [reservation.user_id for reservation in selected_reservations]
		user_attendance_totals = defaultdict(lambda: {"present": 0, "records": 0})
		for record in ClassAttendance.objects.filter(user_id__in=selected_user_ids):
			user_attendance_totals[record.user_id]["records"] += 1
			if record.present:
				user_attendance_totals[record.user_id]["present"] += 1
		selected_stats = {
			"student_count": len(selected_reservations),
			"single_class_count": len(capacity_maps["single_class_by_session"][selected_session.id]),
			"capacity_left": max(
				selected_session.capacidad_maxima - capacity_maps["total_by_session"][selected_session.id],
				0,
			),
			"total_count": capacity_maps["total_by_session"][selected_session.id],
		}
		for reservation in selected_reservations:
			attendance_record = attendance_by_session_user.get((selected_session.id, reservation.user_id))
			attendance_totals = user_attendance_totals[reservation.user_id]
			selected_attendance.append(
				{
					"reservation": reservation,
					"user": reservation.user,
					"is_present": attendance_record.present if attendance_record is not None else False,
					"marked_at": _get_safe_local_datetime(attendance_record.marked_at).strftime("%d/%m/%Y %H:%M")
					if attendance_record is not None and _get_safe_local_datetime(attendance_record.marked_at) is not None
					else "",
					"attendance_present_total": attendance_totals["present"],
					"attendance_record_total": attendance_totals["records"],
				}
			)

	return {
		"teacher_selected_month": selected_month_str,
		"teacher_selected_month_label": selected_month_start.strftime("%B %Y").capitalize(),
		"teacher_selected_shift_kinds": selected_month_shift_kinds,
		"calendar_weeks": calendar_weeks,
		"default_calendar_week_index": _get_default_calendar_week_index(
			calendar_weeks,
			preferred_session_id=selected_session.id if selected_session else None,
		),
		"selected_teacher_session": (
			setattr(selected_session, "display_blocked_reason", _get_display_blocked_reason(selected_session)) or selected_session
			if selected_session else None
		),
		"selected_teacher_session_local_start": _get_session_local_datetime(selected_session.starts_at) if selected_session else None,
		"selected_teacher_session_local_end": _get_session_local_datetime(selected_session.ends_at) if selected_session else None,
		"selected_teacher_session_students": selected_attendance,
		"selected_teacher_session_single_bookings": capacity_maps["single_class_by_session"][selected_session.id] if selected_session else [],
		"selected_teacher_note": selected_note.note if selected_note else "",
		"selected_teacher_stats": selected_stats,
		"teacher_month_metrics": _build_teacher_month_metrics(teacher, target_month=selected_month_start),
		"teacher_shift_choices": TeacherShiftKind.choices,
		"selected_sede": sede,
		"selected_sede_meta": _get_sede_meta(sede),
		"sede_list": [STUDIO_SEDES_META["puente_alto"], STUDIO_SEDES_META["san_miguel"]],
	}


def _is_valid_schedule_slot(starts_at_local, ends_at_local, sede="puente_alto"):
	if _normalize_sede(sede) == "san_miguel" and starts_at_local.date() < SAN_MIGUEL_LAUNCH_DATE:
		return False
	for expected_start, expected_end in _generate_day_slots(starts_at_local.date(), sede=sede):
		if starts_at_local == expected_start and ends_at_local == expected_end:
			return True
	return False


def _ensure_schedule_sessions(start_date, total_days, sede="puente_alto"):
	sede = _normalize_sede(sede)
	cache_key = f"ensure_sessions_{sede}_{start_date}_{total_days}_v8"
	if cache.get(cache_key):
		return

	sede_capacity = _get_sede_capacity(sede)
	expected_sessions = {}
	for day_offset in range(total_days):
		target_date = start_date + timedelta(days=day_offset)
		if sede == "san_miguel" and target_date < SAN_MIGUEL_LAUNCH_DATE:
			continue
		for starts_at, ends_at in _generate_day_slots(target_date, sede=sede):
			storage_start = _to_session_storage_datetime(starts_at)
			expected_sessions[storage_start] = {
				"ends_at": _to_session_storage_datetime(ends_at),
				"capacidad_maxima": sede_capacity,
			}

	if not expected_sessions:
		return

	window_start = min(expected_sessions.keys())
	window_end = max(expected_sessions.keys()) + timedelta(seconds=1)

	# Update existing Puente Alto sessions to match the new times in place, preserving DB data and IDs
	if sede == "puente_alto":
		for session in ClassSession.objects.filter(sede=sede, starts_at__gte=window_start, starts_at__lt=window_end):
			local_start = _get_session_local_datetime(session.starts_at)
			t = local_start.time()
			day = local_start.date()
			new_start_local = None
			new_end_local = None
			if local_start.weekday() < 5:  # Weekday
				if t == time(8, 0):
					new_start_local = _combine_local_datetime(day, time(8, 10))
					new_end_local = _combine_local_datetime(day, time(9, 0))
				elif t == time(9, 0):
					new_start_local = _combine_local_datetime(day, time(9, 10))
					new_end_local = _combine_local_datetime(day, time(10, 0))
				elif t == time(10, 0):
					new_start_local = _combine_local_datetime(day, time(10, 10))
					new_end_local = _combine_local_datetime(day, time(11, 0))
				elif t == time(11, 0):
					new_start_local = _combine_local_datetime(day, time(11, 10))
					new_end_local = _combine_local_datetime(day, time(12, 0))
				elif t == time(16, 0):
					new_start_local = _combine_local_datetime(day, time(16, 10))
					new_end_local = _combine_local_datetime(day, time(17, 0))
				elif t == time(17, 0):
					new_start_local = _combine_local_datetime(day, time(17, 10))
					new_end_local = _combine_local_datetime(day, time(18, 0))
				elif t == time(18, 0):
					new_start_local = _combine_local_datetime(day, time(18, 10))
					new_end_local = _combine_local_datetime(day, time(19, 0))
				elif t == time(19, 0):
					new_start_local = _combine_local_datetime(day, time(19, 10))
					new_end_local = _combine_local_datetime(day, time(20, 0))
				elif t == time(20, 0):
					new_start_local = _combine_local_datetime(day, time(20, 10))
					new_end_local = _combine_local_datetime(day, time(21, 0))
			elif local_start.weekday() == 5:  # Saturday
				if t in {time(9, 0), time(9, 10)}:
					if t != time(9, 10) or session.ends_at.time() != time(10, 0):
						new_start_local = _combine_local_datetime(day, time(9, 10))
						new_end_local = _combine_local_datetime(day, time(10, 0))
				elif t in {time(10, 0), time(10, 10)}:
					if t != time(10, 10) or session.ends_at.time() != time(11, 0):
						new_start_local = _combine_local_datetime(day, time(10, 10))
						new_end_local = _combine_local_datetime(day, time(11, 0))
				elif t in {time(11, 0), time(11, 10)}:
					if t != time(11, 10) or session.ends_at.time() != time(12, 0):
						new_start_local = _combine_local_datetime(day, time(11, 10))
						new_end_local = _combine_local_datetime(day, time(12, 0))
				elif t in {time(12, 0), time(12, 10)}:
					if t != time(12, 10) or session.ends_at.time() != time(13, 0):
						new_start_local = _combine_local_datetime(day, time(12, 10))
						new_end_local = _combine_local_datetime(day, time(13, 0))
				elif t in {time(13, 0), time(13, 10)}:
					if t != time(13, 10) or session.ends_at.time() != time(14, 0):
						new_start_local = _combine_local_datetime(day, time(13, 10))
						new_end_local = _combine_local_datetime(day, time(14, 0))

			if new_start_local and new_end_local:
				session.starts_at = _to_session_storage_datetime(new_start_local)
				session.ends_at = _to_session_storage_datetime(new_end_local)
				try:
					session.save(update_fields=["starts_at", "ends_at", "updated_at"])
				except Exception:
					pass

	existing_sessions = {
		_normalize_session_storage_datetime(session.starts_at): session
		for session in ClassSession.objects.filter(sede=sede, starts_at__gte=window_start, starts_at__lt=window_end)
	}

	sessions_to_create = []
	sessions_to_update = []
	for storage_start, session_data in expected_sessions.items():
		existing_session = existing_sessions.get(storage_start)
		if existing_session is None:
			sessions_to_create.append(
				ClassSession(
					sede=sede,
					starts_at=storage_start,
					ends_at=session_data["ends_at"],
					capacidad_maxima=session_data["capacidad_maxima"],
				)
			)
			continue

		expected_end = session_data["ends_at"]
		normalized_end = _normalize_session_storage_datetime(existing_session.ends_at)
		if normalized_end != expected_end or existing_session.capacidad_maxima != session_data["capacidad_maxima"]:
			existing_session.ends_at = expected_end
			existing_session.capacidad_maxima = session_data["capacidad_maxima"]
			sessions_to_update.append(existing_session)

	if sessions_to_create:
		ClassSession.objects.bulk_create(sessions_to_create, ignore_conflicts=True)
	if sessions_to_update:
		ClassSession.objects.bulk_update(sessions_to_update, ["ends_at", "capacidad_maxima"])

	cache.set(cache_key, True, 3600)  # cache for 1 hour


def _get_booking_close_delta(class_session):
	starts_at_local = _get_session_local_datetime(class_session.starts_at)
	if starts_at_local.time() < time(10, 0):
		return timedelta(hours=10)
	return timedelta(hours=3)


def _get_display_blocked_reason(class_session):
	if not getattr(class_session, "is_blocked", False):
		return ""
	reason = (getattr(class_session, "blocked_reason", "") or "").strip()
	if not reason or reason.lower().startswith("bloqueado por administrac") or reason.lower().startswith("bloqueada por administrac"):
		return "Bloqueada por falta de agendamiento"
	return reason


def _booking_window_allows_session(class_session, now=None):
	now = now or timezone.now()
	starts_at = _get_session_local_datetime(class_session.starts_at)
	if getattr(class_session, "is_blocked", False):
		return False, _get_display_blocked_reason(class_session)
	if starts_at.weekday() == 6:
		return False, "No hay clases disponibles los domingos."
	holiday_name = holidays_cl.get_holiday_name(starts_at.date())
	if holiday_name:
		return False, f"No hay clases disponibles por feriado: {holiday_name}."
	if now < starts_at - BOOKING_OPEN_DELTA:
		return False, "Esta clase se habilita exactamente una semana antes de su inicio."
	if starts_at <= now:
		return False, "Este bloque ya comenzo o ya paso."
	close_delta = _get_booking_close_delta(class_session)
	if now >= starts_at - close_delta:
		closes_at_label = (starts_at - close_delta).strftime("%d/%m/%Y %H:%M")
		return (
			False,
			f"Las reservas para este bloque cierran {int(close_delta.total_seconds() // 3600)} horas antes del inicio (cierre: {closes_at_label}).",
		)
	return True, ""


def _plan_allows_booking(plan_request, class_session, now=None):
	now = now or timezone.now()
	window_allowed, window_message = _booking_window_allows_session(class_session, now=now)
	if not window_allowed:
		return False, window_message
	if plan_request is None:
		return False, "Necesitas un plan activo para reservar clases."
	valid_until = _get_plan_valid_until(plan_request)
	if valid_until <= now:
		return False, "Tu plan ya no tiene vigencia activa."
	session_local_dt = _get_session_local_datetime(class_session.starts_at)
	if session_local_dt > valid_until:
		return False, "La fecha de esta clase supera la vigencia de tu plan actual."

	# Restricción exclusiva para Plan AM: Solo Lunes a Viernes entre 07:10 y 12:00 hrs
	plan_slug = (getattr(plan_request.plan, "slug", "") or "").lower()
	plan_nombre = (getattr(plan_request.plan, "nombre", "") or "").lower()
	if plan_slug == "plan-am" or "plan am" in plan_nombre:
		from datetime import time
		if session_local_dt.weekday() >= 5:
			return False, "El Plan AM permite reservar únicamente de lunes a viernes."
		session_time = session_local_dt.time()
		if session_time < time(7, 10) or session_time > time(12, 0):
			return False, "El Plan AM permite reservar únicamente en el bloque AM (07:10 a 12:00 hrs)."

	allowed_total = _get_plan_total_class_limit(plan_request) + _get_plan_bonus_class_count(plan_request.user, plan_request)
	used_total = _get_plan_used_class_count(plan_request.user, plan_request, now=now)
	if used_total >= allowed_total:
		return False, "Ya alcanzaste el maximo total de clases disponibles para tu plan vigente."
	return True, ""



def _build_calendar_weeks(schedule_days):
	if not schedule_days:
		return []

	day_lookup = {day["date"]: day for day in schedule_days}
	first_day = schedule_days[0]["date"]
	last_day = schedule_days[-1]["date"]
	first_week_start = first_day - timedelta(days=first_day.weekday())
	last_week_start = last_day - timedelta(days=last_day.weekday())

	calendar_weeks = []
	week_start = first_week_start
	while week_start <= last_week_start:
		week_days = []
		time_keys = set()
		for day_offset in range(7):
			current_date = week_start + timedelta(days=day_offset)
			holiday_name = holidays_cl.get_holiday_name(current_date)
			day_data = day_lookup.get(
				current_date,
				{
					"date": current_date,
					"weekday": _get_spanish_weekday(current_date),
					"slots": [],
				},
			)
			slot_map = {}
			for slot in day_data["slots"]:
				time_key = slot["time_key"]
				slot_map[time_key] = slot
				time_keys.add(time_key)
			week_days.append(
				{
					"date": current_date,
					"weekday": day_data["weekday"],
					"slots": day_data["slots"],
					"slot_map": slot_map,
					"is_holiday": holiday_name is not None,
					"holiday_name": holiday_name or "",
					"is_closed": bool(holiday_name) or not day_data["slots"],
				}
			)

		time_rows = []
		for time_key in sorted(time_keys):
			time_rows.append(
				{
					"time_key": time_key,
					"cells": [day["slot_map"].get(time_key) for day in week_days],
				}
			)

		calendar_weeks.append(
			{
				"label": f"{week_start.strftime('%d/%m')} - {(week_start + timedelta(days=6)).strftime('%d/%m')}",
				"days": week_days,
				"time_rows": time_rows,
			}
		)
		week_start += timedelta(days=7)

	return calendar_weeks


def _get_default_calendar_week_index(calendar_weeks, preferred_session_id=None, now=None):
	if not calendar_weeks:
		return 0

	if preferred_session_id is not None:
		for index, week in enumerate(calendar_weeks):
			for row in week["time_rows"]:
				for slot in row["cells"]:
					if slot and slot["session"].id == preferred_session_id:
						return index

	today = (now or timezone.now()).date()
	for index, week in enumerate(calendar_weeks):
		week_dates = [day["date"] for day in week.get("days", [])]
		if today in week_dates:
			return index

	return 0


def _get_capacity_maps(sessions):
	student_reservations = list(
		ClassReservation.objects.filter(class_session__in=sessions).select_related("user")
	)
	single_class_requests = list(
		SingleClassBooking.objects.filter(
			class_session__in=sessions,
			estado__in=ACTIVE_SINGLE_CLASS_STATUSES,
		)
	)
	student_by_session = defaultdict(list)
	single_class_by_session = defaultdict(list)
	for reservation in student_reservations:
		student_by_session[reservation.class_session_id].append(reservation)
	for booking in single_class_requests:
		single_class_by_session[booking.class_session_id].append(booking)
	total_by_session = defaultdict(int)
	for session in sessions:
		total_by_session[session.id] = len(student_by_session[session.id]) + len(single_class_by_session[session.id])
	return {
		"student_reservations": student_reservations,
		"student_by_session": student_by_session,
		"single_class_requests": single_class_requests,
		"single_class_by_session": single_class_by_session,
		"total_by_session": total_by_session,
	}


def _build_plan_request_kind(user, plan):
	active_plan_request = _get_active_plan_request(user)
	if active_plan_request is None:
		return "new_plan"
	if active_plan_request.plan_id == plan.id:
		return "renewal"
	return "plan_change"


def _log_admin_action(actor, action_type, *, details=None, target_user=None, plan_request=None, class_session=None):
	AdminActionLog.objects.create(
		actor=actor,
		action_type=action_type,
		target_user=target_user,
		plan_request=plan_request,
		class_session=class_session,
		details=details,
	)


def _count_teacher_effective_minutes(month_sessions, present_session_ids=None, now=None):
	now = now or timezone.now()
	now_local = _get_session_local_datetime(now)

	if present_session_ids is None:
		present_session_ids = set(
			ClassAttendance.objects.filter(class_session__in=month_sessions, present=True).values_list(
				"class_session_id",
				flat=True,
			)
		)
	reservation_session_ids = set(
		ClassReservation.objects.filter(class_session__in=month_sessions).values_list(
			"class_session_id",
			flat=True,
		)
	)
	single_booking_session_ids = set(
		SingleClassBooking.objects.filter(
			class_session__in=month_sessions,
			estado__in=ACTIVE_SINGLE_CLASS_STATUSES,
		).values_list("class_session_id", flat=True)
	)
	has_students_session_ids = present_session_ids | reservation_session_ids | single_booking_session_ids

	worked_session_ids = set()
	for s in month_sessions:
		dt_local = _get_session_local_datetime(s.starts_at)
		if dt_local <= now_local:
			if s.id in has_students_session_ids:
				worked_session_ids.add(s.id)

	sessions_by_shift = defaultdict(list)
	for session in month_sessions:
		local_start = _get_session_local_datetime(session.starts_at)
		day = local_start.date()
		shift_kind = _get_shift_kind_for_local_start(local_start)
		if shift_kind:
			sessions_by_shift[(day, shift_kind)].append(session)

	total_minutes = 0
	skipped_last_block_count = 0
	for (day, shift_kind), shift_sessions in sessions_by_shift.items():
		shift_sessions.sort(key=lambda s: _get_session_local_datetime(s.starts_at))
		counted_sessions = shift_sessions[:5]
		if counted_sessions and counted_sessions[-1].id not in worked_session_ids:
			skipped_last_block_count += 1
		total_minutes += sum(60 for s in counted_sessions if s.id in worked_session_ids)

	return total_minutes, skipped_last_block_count


@login_required
def export_teacher_hours_excel(request):
	import csv
	from django.http import HttpResponse
	user = request.user
	if user.role not in {UserRole.ADMIN, UserRole.TEACHER, UserRole.RECEPTION}:
		messages.error(request, "No tienes permisos para descargar este reporte.")
		return redirect("core:dashboard_redirect")

	month_raw = (request.GET.get("month") or "").strip()
	try:
		target_month = datetime.strptime(f"{month_raw}-01", "%Y-%m-%d").date().replace(day=1)
	except ValueError:
		target_month = timezone.localdate().replace(day=1)

	if user.role == UserRole.TEACHER:
		teachers = [user]
	else:
		teacher_id = request.GET.get("teacher_id")
		if teacher_id:
			teachers = list(User.objects.filter(role=UserRole.TEACHER, pk=teacher_id))
		else:
			teachers = list(User.objects.filter(role=UserRole.TEACHER).order_by("nombre", "apellido", "email"))

	response = HttpResponse(content_type="text/csv; charset=utf-8")
	filename = f"reporte_horas_profesoras_{target_month.strftime('%Y_%m')}.csv"
	response["Content-Disposition"] = f'attachment; filename="{filename}"'

	response.write('\ufeff')

	writer = csv.writer(response, delimiter=";")
	writer.writerow(["Profesora", "Correo", "Año-Mes", "Días Asignados", "Clases con Alumnas", "Minutos Efectivos", "Ajuste Manual (Minutos)", "Total Horas Trabajadas", "Etiqueta Horas"])

	for teacher in teachers:
		metrics = _build_teacher_month_metrics(teacher, target_month=target_month)
		total_minutes = metrics["effective_minutes"]
		hours = total_minutes // 60
		mins = total_minutes % 60
		total_hours_str = f"{hours}h {mins}m" if mins else f"{hours}h"

		writer.writerow([
			teacher.get_full_name() or teacher.email,
			teacher.email,
			f"{target_month.year}-{target_month.month:02d}",
			metrics["scheduled_shift_day_count"],
			metrics["classes_with_students_count"],
			metrics["effective_minutes"],
			metrics["adjustment_minutes"],
			total_hours_str,
			metrics["effective_hours_label"],
		])

	return response


def _get_cached_teachers():
	key = "cima_all_teachers_v1"
	teachers = cache.get(key)
	if teachers is None:
		teachers = list(User.objects.filter(role=UserRole.TEACHER).order_by("nombre", "apellido", "email"))
		cache.set(key, teachers, timeout=300)
	return teachers


def _get_cached_email_quota_snapshot():
	key = "cima_email_quota_snapshot_v1"
	snap = cache.get(key)
	if snap is None:
		snap = get_daily_email_quota_snapshot()
		cache.set(key, snap, timeout=30)
	return snap


def _build_schedule_context(user, active_plan_request, sede=None):
	sede = _normalize_sede(sede or getattr(user, "sede_preferencia", "puente_alto"))
	today = timezone.localdate()
	week_start_date = _get_calendar_navigation_start_date(today)
	_ensure_schedule_sessions(week_start_date, 14, sede=sede)
	window_start = _to_session_storage_datetime(_combine_local_datetime(week_start_date, time(0, 0)))
	window_end = _to_session_storage_datetime(_combine_local_datetime(week_start_date + timedelta(days=14), time(0, 0)))
	now = timezone.now()
	sessions = list(
		ClassSession.objects.filter(sede=sede, starts_at__gte=window_start, starts_at__lt=window_end)
		.order_by("starts_at")
	)
	capacity_maps = _get_capacity_maps(sessions)
	teachers = _get_cached_teachers()
	years_months = set((_get_session_local_datetime(s.starts_at).year, _get_session_local_datetime(s.starts_at).month) for s in sessions)
	q = models.Q()
	for y, m in years_months:
		q |= models.Q(year=y, month=m)
	monthly_shifts = list(TeacherMonthlyShift.objects.filter(q).select_related("teacher")) if years_months else []
	reservations = capacity_maps["student_reservations"]
	user_reservations = [reservation for reservation in reservations if reservation.user_id == user.id]
	user_reservations_by_session = {reservation.class_session_id: reservation for reservation in user_reservations}

	plan_total_limit = 0
	plan_bonus_count = 0
	plan_used_count = 0
	plan_remaining_count = 0
	if active_plan_request is not None:
		plan_total_limit = _get_plan_total_class_limit(active_plan_request)
		plan_bonus_count = _get_plan_bonus_class_count(user, active_plan_request)
		plan_used_count = _get_plan_used_class_count(user, active_plan_request, now=now)
		plan_remaining_count = max(plan_total_limit + plan_bonus_count - plan_used_count, 0)

	schedule_days = []
	for session in sessions:
		local_start = _get_session_local_datetime(session.starts_at)
		local_end = _get_session_local_datetime(session.ends_at)
		is_booked = session.id in user_reservations_by_session
		if not _is_valid_schedule_slot(local_start, local_end, sede=session.sede) and not is_booked:
			continue
		day_key = local_start.date()
		if not schedule_days or schedule_days[-1]["date"] != day_key:
			schedule_days.append(
				{
					"date": day_key,
					"weekday": _get_spanish_weekday(local_start),
					"slots": [],
				}
			)

		week_start, _ = _get_week_bounds_from_datetime(session.starts_at)
		can_book, blocked_reason = _plan_allows_booking(active_plan_request, session, now=now)
		total_reservations = capacity_maps["total_by_session"][session.id]
		if can_book and not is_booked and total_reservations >= session.capacidad_maxima:
			can_book = False
			blocked_reason = f"Este bloque ya completó sus {session.capacidad_maxima} cupos."

		schedule_days[-1]["slots"].append(
			{
				"session": session,
				"starts_at_local": local_start,
				"ends_at_local": local_end,
				"date_label": _get_spanish_date_label(local_start),
				"time_label": f"{local_start.strftime('%H:%M')} - {local_end.strftime('%H:%M')}",
				"reservation_count": total_reservations,
				"capacity_left": max(session.capacidad_maxima - total_reservations, 0),
				"is_booked": is_booked,
				"user_reservation": user_reservations_by_session.get(session.id),
				"can_book": can_book,
				"blocked_reason": blocked_reason if not is_booked else "",
				"booking_opens_at": local_start - BOOKING_OPEN_DELTA,
				"booking_opens_at_label": (local_start - BOOKING_OPEN_DELTA).strftime("%d/%m/%Y %H:%M"),
				"plan_total_limit": plan_total_limit,
				"plan_bonus_count": plan_bonus_count,
				"plan_used_count": plan_used_count,
				"plan_remaining_count": plan_remaining_count,
				"single_class_count": len(capacity_maps["single_class_by_session"][session.id]),
				"student_count": len(capacity_maps["student_by_session"][session.id]),
				"time_key": local_start.strftime("%H:%M"),
				"teacher_label": _get_teacher_display_for_session(session, teachers=teachers, monthly_shifts=monthly_shifts, is_student_view=True),
			}
		)

	calendar_weeks = _build_calendar_weeks(schedule_days)[:2]
	default_week_idx = _get_default_calendar_week_index(calendar_weeks)
	if calendar_weeks and not calendar_weeks[default_week_idx]["days"]:
		for idx, w in enumerate(calendar_weeks):
			if w["days"]:
				default_week_idx = idx
				break

	return {
		"selected_sede": sede,
		"selected_sede_meta": _get_sede_meta(sede),
		"other_sede_meta": _get_other_sede_meta(sede),
		"sede_list": [STUDIO_SEDES_META["puente_alto"], STUDIO_SEDES_META["san_miguel"]],
		"san_miguel_launch_date": SAN_MIGUEL_LAUNCH_DATE,
		"schedule_days": schedule_days,
		"calendar_weeks": calendar_weeks,
		"default_calendar_week_index": default_week_idx,
		"plan_total_limit": plan_total_limit,
		"plan_bonus_count": plan_bonus_count,
		"plan_used_count": plan_used_count,
		"plan_remaining_count": plan_remaining_count,
		"upcoming_reservations_count": len(user_reservations),
		"reservation_form": ClassReservationForm(),
	}


def _format_session_label(class_session):
	local_start = _get_session_local_datetime(class_session.starts_at)
	local_end = _get_session_local_datetime(class_session.ends_at)
	return f"Sede {class_session.sede_label} · {local_start.strftime('%d/%m/%Y')} de {local_start.strftime('%H:%M')} a {local_end.strftime('%H:%M')}"


def _build_public_single_class_context(selected_session_id=None, booking_form=None, tipo_clase="prueba", sede=None):
	sede_selected = sede in STUDIO_SEDES_META
	effective_sede = _normalize_sede(sede) if sede_selected else "puente_alto"
	today = timezone.localdate()
	week_start_date = _get_calendar_navigation_start_date(today)
	if sede_selected:
		_ensure_schedule_sessions(week_start_date, 14, sede=effective_sede)
	window_start = _to_session_storage_datetime(_combine_local_datetime(week_start_date, time(0, 0)))
	window_end = _to_session_storage_datetime(_combine_local_datetime(week_start_date + timedelta(days=14), time(0, 0)))
	now = timezone.now()
	sessions = (
		list(
			ClassSession.objects.filter(sede=effective_sede, starts_at__gte=window_start, starts_at__lt=window_end)
			.order_by("starts_at")
		)
		if sede_selected
		else []
	)
	capacity_maps = _get_capacity_maps(sessions)
	schedule_days = []
	selected_session = next((session for session in sessions if session.id == selected_session_id), None)
	
	is_trial = (tipo_clase == "prueba")
	is_gratis = (tipo_clase == "gratis")
	allow_pm_trials = (SystemSetting.get_setting("allow_pm_trial_classes", "false").lower() == "true")
	if selected_session and is_trial and not allow_pm_trials:
		sel_start = _get_session_local_datetime(selected_session.starts_at)
		if sel_start.weekday() < 5 and sel_start.time() >= time(12, 0):
			selected_session = None
	if selected_session and is_gratis:
		sel_start = _get_session_local_datetime(selected_session.starts_at)
		if effective_sede != "san_miguel" or not (SAN_MIGUEL_OPEN_HOUSE_START <= sel_start.date() <= SAN_MIGUEL_OPEN_HOUSE_END):
			selected_session = None

	for session in sessions:
		local_start = _get_session_local_datetime(session.starts_at)
		local_end = _get_session_local_datetime(session.ends_at)
		if not _is_valid_schedule_slot(local_start, local_end, sede=session.sede):
			continue
		day_key = local_start.date()
		if not schedule_days or schedule_days[-1]["date"] != day_key:
			schedule_days.append(
				{
					"date": day_key,
					"weekday": _get_spanish_weekday(local_start),
					"slots": [],
				}
			)

		can_book, blocked_reason = _booking_window_allows_session(session, now=now)
		total_reservations = capacity_maps["total_by_session"][session.id]
		if can_book and total_reservations >= session.capacidad_maxima:
			can_book = False
			blocked_reason = f"Este bloque ya completó sus {session.capacidad_maxima} cupos."

		if is_trial and not allow_pm_trials:
			if local_start.weekday() < 5 and local_start.time() >= time(12, 0):
				can_book = False
				blocked_reason = "Clase de prueba ($5.000) sólo disponible en horario AM y Sábados."

		if is_gratis:
			if effective_sede != "san_miguel":
				can_book = False
				blocked_reason = "Puertas Abiertas ($0) es exclusivo de Sede San Miguel."
			elif not (SAN_MIGUEL_OPEN_HOUSE_START <= local_start.date() <= SAN_MIGUEL_OPEN_HOUSE_END):
				can_book = False
				blocked_reason = "Puertas Abiertas disponible solo del 09/12 al 12/12."

		schedule_days[-1]["slots"].append(
			{
				"session": session,
				"starts_at_local": local_start,
				"ends_at_local": local_end,
				"date_label": _get_spanish_date_label(local_start),
				"time_label": f"{local_start.strftime('%H:%M')} - {local_end.strftime('%H:%M')}",
				"reservation_count": total_reservations,
				"capacity_left": max(session.capacidad_maxima - total_reservations, 0),
				"can_book": can_book,
				"blocked_reason": blocked_reason,
				"is_selected": selected_session and selected_session.id == session.id,
				"booking_opens_at": local_start - BOOKING_OPEN_DELTA,
				"booking_opens_at_label": (local_start - BOOKING_OPEN_DELTA).strftime("%d/%m/%Y %H:%M"),
				"time_key": local_start.strftime("%H:%M"),
			}
		)

	calendar_weeks = _build_calendar_weeks(schedule_days)[:2]
	default_week_idx = _get_default_calendar_week_index(calendar_weeks)
	if calendar_weeks and not calendar_weeks[default_week_idx]["days"]:
		for idx, w in enumerate(calendar_weeks):
			if w["days"]:
				default_week_idx = idx
				break
	initial_data = {"tipo_clase": tipo_clase}
	if selected_session:
		initial_data["session_id"] = selected_session.id

	is_trial = (tipo_clase == "prueba")
	is_gratis = (tipo_clase == "gratis")
	if is_gratis:
		class_title = "Clase Gratis · Puertas Abiertas"
		class_price = 0
		class_description = "Puertas Abiertas Sede San Miguel del 09/12 al 12/12 (1 clase gratis por persona · grupos de 5 personas por clase)."
	elif is_trial:
		class_title = "Clase de Prueba"
		class_price = 5000
		class_description = "Primera clase de prueba para conocer nuestro estudio ($5.000, 1 por persona)."
	else:
		class_title = "Clase Suelta"
		class_price = 9990
		class_description = "Clase individual suelta para asistir cuando quieras ($9.990)."

	computed_week_index = _get_default_calendar_week_index(
		calendar_weeks,
		preferred_session_id=selected_session.id if selected_session else None,
	)
	if calendar_weeks and not calendar_weeks[computed_week_index]["days"]:
		computed_week_index = default_week_idx

	context = {
		"sede_selected": sede_selected,
		"selected_sede": effective_sede if sede_selected else "",
		"selected_sede_meta": _get_sede_meta(effective_sede),
		"other_sede_meta": _get_other_sede_meta(effective_sede),
		"sede_list": [STUDIO_SEDES_META["puente_alto"], STUDIO_SEDES_META["san_miguel"]],
		"san_miguel_launch_date": SAN_MIGUEL_LAUNCH_DATE,
		"schedule_days": schedule_days,
		"calendar_weeks": calendar_weeks,
		"default_calendar_week_index": computed_week_index,
		"selected_single_class_session": selected_session,
		"selected_single_class_session_local_start": _get_session_local_datetime(selected_session.starts_at) if selected_session else None,
		"selected_single_class_session_local_end": _get_session_local_datetime(selected_session.ends_at) if selected_session else None,
		"single_class_booking_form": booking_form or SingleClassPublicBookingForm(
			initial=initial_data
		),
		"tipo_clase": tipo_clase,
		"is_trial": is_trial,
		"is_gratis": is_gratis,
		"class_title": class_title,
		"class_price": class_price,
		"class_description": class_description,
		"single_class_plan": PlanCatalog.objects.filter(activo=True, es_clase_suelta=True).first(),
		"open_single_class_form": selected_session is not None,
	}
	context.update(_get_active_transfer_context())
	return context


def home(request):
	home_cache_key = "cima_home_catalog_v1"
	cached_home_data = cache.get(home_cache_key)
	if cached_home_data is None:
		all_active_plans = list(PlanCatalog.objects.filter(activo=True).order_by("orden", "id"))
		catalog_plans = [p for p in all_active_plans if not p.es_clase_suelta]
		single_class_plan = next((p for p in all_active_plans if p.es_clase_suelta), None)
		if single_class_plan and not getattr(single_class_plan, "descripcion", None):
			single_class_plan.descripcion = "Perfecta para conocer el estudio o asistir de manera flexible cuando lo necesites."
		giftcard_plans_qs = sorted(
			[
				p
				for p in catalog_plans
				if p.clases_por_mes in GIFTCARD_BONUS_BY_CLASSES and p.slug != "plan-am"
			],
			key=lambda p: (p.clases_por_mes, p.orden, p.id),
		)
		giftcard_plans = []
		for p in giftcard_plans_qs:
			bonus = GIFTCARD_BONUS_BY_CLASSES.get(p.clases_por_mes, 1)
			giftcard_plans.append(
				{
					"slug": p.slug,
					"nombre": p.nombre,
					"clases_base": p.clases_por_mes,
					"bonus": bonus,
					"total_clases": p.clases_por_mes + bonus,
					"precio": p.precio_mensual,
					"precio_formateado": p.precio_mensual_formateado,
					"link_pago": p.link_pago_mensual or p.link_pago or "",
				}
			)
		cached_home_data = {
			"catalog_plans": catalog_plans,
			"single_class_plan": single_class_plan,
			"giftcard_plans": giftcard_plans,
			"giftcard_plans_json": json.dumps(giftcard_plans),
			"transfer_ctx": _get_active_transfer_context(),
		}
		cache.set(home_cache_key, cached_home_data, timeout=180)

	now_cl = get_chile_now()
	context = {
		"hours_week": "Lunes a viernes: 07:10 - 12:00 y 16:00 - 21:00",
		"hours_saturday": "Sábado: 09:00 - 14:00",
		"location": "Club Cima Pilates, sector oriente de la ciudad",
		"studio_images": [
			{"src": "img/studio-reformer.svg", "title": "Sala Reformer", "text": "Clases guiadas en estaciones individuales."},
			{"src": "img/studio-group.svg", "title": "Espacio de práctica", "text": "Ambiente ordenado para técnica, control y progresión."},
			{"src": "img/studio-cta.svg", "title": "Bienvenida", "text": "Una experiencia visual cálida y minimalista."},
		],
		"benefits": ["Postura", "Movilidad", "Fuerza", "Control", "Respiración"],
		"catalog_plans": cached_home_data["catalog_plans"],
		"single_class_plan": cached_home_data["single_class_plan"],
		"giftcard_plans": cached_home_data["giftcard_plans"],
		"giftcard_plans_json": cached_home_data["giftcard_plans_json"],
		"giftcard_designs": GIFTCARD_DESIGNS,
		"giftcard_designs_json": json.dumps(GIFTCARD_DESIGNS),
		"giftcard_year": now_cl.year,
		"giftcard_min_schedule": f"{now_cl.year}-12-01T00:00",
		"giftcard_max_schedule": f"{now_cl.year}-12-25T00:00",
	}
	context.update(cached_home_data["transfer_ctx"])
	return render(request, "core/home.html", context)


@login_required
def dashboard_redirect(request):
	role = request.user.role
	query_string = request.GET.urlencode()
	if role == UserRole.ADMIN:
		target = reverse("core:admin_dashboard")
	elif role == UserRole.RECEPTION:
		target = reverse("core:reception_dashboard")
	elif role == UserRole.TEACHER:
		target = reverse("core:teacher_dashboard")
	elif role == UserRole.BENEFICIARY:
		target = reverse("core:beneficiary_dashboard")
	else:
		target = reverse("core:student_dashboard")
	if query_string:
		target = f"{target}?{query_string}"
	return redirect(target)


@student_required
def student_dashboard(request):
	available_plans = list(PlanCatalog.objects.filter(activo=True).order_by("orden", "id"))
	subscription_plans = [plan for plan in available_plans if not plan.es_clase_suelta]
	all_plan_requests = list(PlanRequest.objects.filter(user=request.user).select_related("plan")[:5])
	current_plan_request = _get_active_plan_request(request.user)
	selected_period = request.GET.get("period", PlanBillingPeriod.MONTHLY)
	if selected_period not in {choice[0] for choice in PlanBillingPeriod.choices}:
		selected_period = PlanBillingPeriod.MONTHLY
	selected_plan = None
	selected_slug = request.GET.get("plan")
	if selected_slug:
		selected_plan = next((plan for plan in subscription_plans if plan.slug == selected_slug), None)
	if selected_plan is None and subscription_plans:
		if current_plan_request is not None:
			selected_plan = current_plan_request.plan
			if not request.GET.get("period"):
				selected_period = current_plan_request.periodo
		else:
			selected_plan = subscription_plans[0]

	if request.method == "POST":
		if request.POST.get("action") == "redeem_giftcard":
			raw_code = (request.POST.get("codigo_giftcard") or "").strip().upper()
			if not raw_code:
				messages.error(request, "Ingresa el código de tu Giftcard para canjearla.")
				return redirect(f"{reverse('core:student_dashboard')}?open_plan=1&giftcard=1#solicitud-plan")
			try:
				with transaction.atomic():
					coupon = (
						BenefitCoupon.objects.select_for_update()
						.filter(code__iexact=raw_code, coupon_type=BenefitCouponType.GIFTCARD)
						.first()
					)
					if coupon is None:
						messages.error(request, "El código ingresado no corresponde a una Giftcard válida.")
						return redirect(f"{reverse('core:student_dashboard')}?open_plan=1&giftcard=1#solicitud-plan")
					if not coupon.is_active:
						messages.error(request, "Esta Giftcard ya fue canjeada anteriormente.")
						return redirect(f"{reverse('core:student_dashboard')}?open_plan=1&giftcard=1#solicitud-plan")

					order = (
						GiftcardOrder.objects.select_for_update(of=("self",))
						.select_related("plan")
						.filter(coupon=coupon)
						.first()
					)
					if order is None or order.estado not in {GiftcardOrderStatus.APPROVED, GiftcardOrderStatus.SENT}:
						messages.error(request, "Esta Giftcard aún no está habilitada para canje o ya fue utilizada.")
						return redirect(f"{reverse('core:student_dashboard')}?open_plan=1&giftcard=1#solicitud-plan")

					now = timezone.now()
					if order.expires_at and now > order.expires_at:
						messages.error(request, "El plazo de 3 meses para canjear esta Giftcard ya expiró.")
						return redirect(f"{reverse('core:student_dashboard')}?open_plan=1&giftcard=1#solicitud-plan")

					plan_request = PlanRequest.objects.create(
						user=request.user,
						plan=order.plan,
						periodo=PlanBillingPeriod.MONTHLY,
						metodo_pago=PaymentMethod.COUPON,
						estado=PlanRequestStatus.CONFIRMED,
						codigo_cupon=coupon.code,
						descuento_porcentaje=100,
						notas=(
							f"[🎁 Giftcard canjeada: {coupon.code} · Regalada por {order.buyer_name} · "
							f"{order.plan.clases_por_mes} + {order.bonus_classes} clases extra]"
						),
					)
					if order.bonus_classes and order.bonus_classes > 0:
						ClassCreditAdjustment.objects.create(
							user=request.user,
							plan_request=plan_request,
							cantidad=order.bonus_classes,
							motivo=f"Clases extra de regalo Giftcard {coupon.code}",
						)

					coupon.is_active = False
					coupon.used_at = now
					coupon.used_by_email = request.user.email
					coupon.save(update_fields=["is_active", "used_at", "used_by_email"])

					BenefitCouponUsage.objects.create(
						coupon=coupon,
						codigo_cupon=coupon.code,
						tipo_cupon=BenefitCouponType.GIFTCARD,
						email=request.user.email,
						rut=getattr(request.user, "rut", None),
						nombre=request.user.get_full_name() or request.user.email,
						user=request.user,
						plan_request=plan_request,
					)

					order.estado = GiftcardOrderStatus.REDEEMED
					order.redeemed_by = request.user
					order.redeemed_plan_request = plan_request
					order.redeemed_at = now
					order.save(
						update_fields=[
							"estado",
							"redeemed_by",
							"redeemed_plan_request",
							"redeemed_at",
							"updated_at",
						]
					)

				send_giftcard_redeemed_email(
					email=request.user.email,
					full_name=request.user.get_full_name() or request.user.email,
					order=order,
				)
				messages.success(
					request,
					f"¡Giftcard canjeada con éxito ($0)! Ya tienes activo tu {order.plan.nombre} con {order.total_classes} clases totales para Puente Alto y San Miguel.",
				)
				return redirect("core:student_dashboard")
			except Exception:
				messages.error(request, "Ocurrió un error al canjear tu Giftcard. Intenta nuevamente.")
				return redirect(f"{reverse('core:student_dashboard')}?open_plan=1&giftcard=1#solicitud-plan")

		plan_request_form = PlanRequestForm(request.POST, request.FILES, user=request.user)
		if plan_request_form.is_valid():
			request_kind = _build_plan_request_kind(request.user, plan_request_form.plan)
			plan_request = plan_request_form.save(request.user)
			send_plan_request_received_email(
				request.user.email,
				request.user.get_full_name() or request.user.email,
				plan_request.plan.nombre,
				plan_request.get_periodo_display(),
				request_kind,
			)
			messages.success(
				request,
				f"Solicitud enviada para {plan_request.plan.nombre}. Te escribiremos por correo cuando el pago sea confirmado.",
			)
			return redirect(f"{reverse('core:student_dashboard')}#solicitud-plan")
		form_selected_slug = plan_request_form.data.get("plan_slug")
		selected_plan = next((plan for plan in subscription_plans if plan.slug == form_selected_slug), selected_plan)
		selected_period = plan_request_form.data.get("periodo", selected_period)
		open_plan_modal = True
	else:
		initial_data = {"periodo": selected_period}
		if selected_plan is not None:
			initial_data["plan_slug"] = selected_plan.slug
		if request.GET.get("cupon"):
			initial_data["codigo_cupon"] = request.GET.get("cupon").strip().upper()
		plan_request_form = PlanRequestForm(initial=initial_data, user=request.user)
		open_giftcard_tab = request.GET.get("giftcard") == "1"
		open_plan_modal = request.GET.get("open_plan") == "1" or bool(request.GET.get("cupon")) or open_giftcard_tab

	if request.method == "POST":
		open_giftcard_tab = False

	current_plan_valid_until = None
	current_plan_remaining_label = None
	current_plan_expired = False
	upgrade_plan = None
	if current_plan_request is not None:
		current_plan_valid_until = _get_plan_valid_until(current_plan_request)
		current_plan_remaining_label, current_plan_expired = _format_remaining_time(current_plan_valid_until)
		upgrade_plan = next(
			(plan for plan in subscription_plans if plan.orden > current_plan_request.plan.orden),
			None,
		)

	context = {
		"plans": subscription_plans,
		"single_class_plan": next((plan for plan in available_plans if plan.es_clase_suelta), None),
		"selected_plan": selected_plan,
		"selected_period": selected_period,
		"open_plan_modal": open_plan_modal,
		"open_giftcard_tab": open_giftcard_tab,
		"plan_request_form": plan_request_form,
		"plan_requests": all_plan_requests,
		"current_plan_request": current_plan_request,
		"current_plan_valid_until": current_plan_valid_until,
		"current_plan_remaining_label": current_plan_remaining_label,
		"current_plan_expired": current_plan_expired,
		"upgrade_plan": upgrade_plan,
		"plan_total_limit": _get_plan_total_class_limit(current_plan_request) if current_plan_request is not None else 0,
		"plan_bonus_count": _get_plan_bonus_class_count(request.user, current_plan_request) if current_plan_request is not None else 0,
		"plan_used_count": _get_plan_used_class_count(request.user, current_plan_request) if current_plan_request is not None else 0,
	}
	context["plan_remaining_count"] = max(
		context["plan_total_limit"] + context["plan_bonus_count"] - context["plan_used_count"],
		0,
	)
	context.update(_get_active_transfer_context())
	return render(request, "core/dashboards/student.html", context)


@student_required
def student_schedule(request):
	active_plan_request = _get_active_plan_request(request.user)
	sede = _normalize_sede(
		request.GET.get("sede") or request.POST.get("sede") or getattr(request.user, "sede_preferencia", "puente_alto")
	)
	schedule_redirect_url = f"{reverse('core:student_schedule')}?sede={sede}"

	if request.method == "POST":
		action = request.POST.get("action")
		if action == "book":
			reservation_form = ClassReservationForm(request.POST)
			if reservation_form.is_valid():
				try:
					with transaction.atomic():
						class_session = ClassSession.objects.select_for_update().get(pk=reservation_form.cleaned_data["session_id"])
						sede = _normalize_sede(class_session.sede)
						schedule_redirect_url = f"{reverse('core:student_schedule')}?sede={sede}"
						can_book, blocked_reason = _plan_allows_booking(active_plan_request, class_session)
						if not can_book:
							messages.error(request, blocked_reason)
							return redirect(schedule_redirect_url)

						existing_reservation = ClassReservation.objects.filter(
							class_session=class_session,
							user=request.user,
						).first()
						if existing_reservation is not None:
							messages.info(request, "Ya estas inscrita en esta clase.")
							return redirect(schedule_redirect_url)

						allowed_total = _get_plan_total_class_limit(active_plan_request) + _get_plan_bonus_class_count(request.user, active_plan_request)
						used_total = _get_plan_used_class_count(request.user, active_plan_request)
						if used_total >= allowed_total:
							messages.error(request, "Ya alcanzaste el maximo total de clases disponibles para tu plan vigente.")
							return redirect(schedule_redirect_url)

						current_reservations = (
							ClassReservation.objects.filter(class_session=class_session).count()
							+ SingleClassBooking.objects.filter(
								class_session=class_session,
								estado__in=ACTIVE_SINGLE_CLASS_STATUSES,
							).count()
						)
						if current_reservations >= class_session.capacidad_maxima:
							messages.error(request, f"Este bloque ya completó sus {class_session.capacidad_maxima} cupos disponibles.")
							return redirect(schedule_redirect_url)

						ClassReservation.objects.create(
							class_session=class_session,
							user=request.user,
							nota=reservation_form.cleaned_data["nota"] or None,
						)

						remaining_after = allowed_total - (used_total + 1)
						if remaining_after == 1 and active_plan_request is not None:
							if GiftcardOrder.objects.filter(redeemed_plan_request=active_plan_request).exists():
								send_giftcard_last_class_email(
									email=request.user.email,
									full_name=request.user.get_full_name() or request.user.email,
									plan_name=active_plan_request.plan.nombre,
								)
							else:
								from .emails import send_plan_renewal_reminder_email
								payment_link = (
									active_plan_request.plan.link_pago_mensual if active_plan_request.periodo == PlanBillingPeriod.MONTHLY else
									active_plan_request.plan.link_pago_trimestral if active_plan_request.periodo == PlanBillingPeriod.QUARTERLY else
									active_plan_request.plan.link_pago_semestral if active_plan_request.periodo == PlanBillingPeriod.SEMESTER else
									active_plan_request.plan.link_pago
								)
								send_plan_renewal_reminder_email(
									email=request.user.email,
									full_name=request.user.get_full_name() or request.user.email,
									plan_name=active_plan_request.plan.nombre,
									period_label=active_plan_request.get_periodo_display(),
									payment_link=payment_link,
								)

						messages.success(
							request,
							f"Tu clase en Sede {class_session.sede_label} ({_format_session_label(class_session)}) quedó reservada correctamente.",
						)
						return redirect(schedule_redirect_url)
				except IntegrityError:
					messages.error(request, "No fue posible completar la reserva. Intenta nuevamente.")
			else:
				for errors in reservation_form.errors.values():
					for error in errors:
						messages.error(request, error)
		elif action == "cancel":
			reservation_id = request.POST.get("reservation_id")
			try:
				with transaction.atomic():
					reservation = (
						ClassReservation.objects.select_for_update()
						.select_related("class_session")
						.get(pk=reservation_id, user=request.user)
					)
					sede = _normalize_sede(reservation.class_session.sede)
					schedule_redirect_url = f"{reverse('core:student_schedule')}?sede={sede}"
					if _get_session_local_datetime(reservation.class_session.starts_at) <= timezone.now():
						messages.error(request, "No puedes eliminar una clase que ya comenzo.")
					else:
						reservation.delete()
						messages.success(request, "La clase fue eliminada de tu agenda.")
			except (ClassReservation.DoesNotExist, ValueError, TypeError):
				messages.error(request, "No encontramos la reserva que intentas eliminar.")
			return redirect(schedule_redirect_url)

	context = {
		"active_plan_request": active_plan_request,
	}
	context.update(_build_schedule_context(request.user, active_plan_request, sede=sede))
	return render(request, "core/dashboards/schedule.html", context)


def public_single_class_booking(request):
	selected_session_id = request.GET.get("session")
	try:
		selected_session_id = int(selected_session_id) if selected_session_id else None
	except (TypeError, ValueError):
		selected_session_id = None

	tipo_clase = request.GET.get("tipo", "prueba").strip().lower()
	if tipo_clase not in {"prueba", "suelta", "gratis"}:
		tipo_clase = "prueba"

	raw_sede = (request.GET.get("sede") or request.POST.get("sede") or "").strip().lower()
	sede = raw_sede if raw_sede in STUDIO_SEDES_META else None
	if sede is None and tipo_clase == "gratis":
		sede = "san_miguel"
	if sede is None and selected_session_id:
		existing_sess = ClassSession.objects.filter(pk=selected_session_id).first()
		if existing_sess:
			sede = _normalize_sede(existing_sess.sede)

	if request.method == "POST":
		booking_form = SingleClassPublicBookingForm(request.POST, request.FILES)
		if booking_form.is_valid():
			tipo_clase = booking_form.cleaned_data.get("tipo_clase") or tipo_clase
			try:
				with transaction.atomic():
					class_session = ClassSession.objects.select_for_update().get(pk=booking_form.cleaned_data["session_id"])
					sede = _normalize_sede(class_session.sede)
					can_book, blocked_reason = _booking_window_allows_session(class_session)
					if not can_book:
						messages.error(request, blocked_reason)
						return redirect(f"{reverse('core:public_single_class_booking')}?tipo={tipo_clase}&sede={sede}")

					total_reservations = (
						ClassReservation.objects.filter(class_session=class_session).count()
						+ SingleClassBooking.objects.filter(
							class_session=class_session,
							estado__in=ACTIVE_SINGLE_CLASS_STATUSES,
						).count()
					)
					if total_reservations >= class_session.capacidad_maxima:
						messages.error(request, f"Este bloque ya completó sus {class_session.capacidad_maxima} cupos disponibles.")
						return redirect(f"{reverse('core:public_single_class_booking')}?tipo={tipo_clase}&sede={sede}")

					single_class_booking = booking_form.save()
					full_student_name = f"{single_class_booking.nombre} {single_class_booking.apellido or ''}".strip()
					if single_class_booking.tipo_clase == "gratis":
						send_single_class_confirmed_email(
							single_class_booking.email,
							full_student_name,
							_format_session_label(class_session),
							class_type_name="Clase Gratis Puertas Abiertas San Miguel (09/12–12/12)",
							sede_address=class_session.sede_address,
							is_free_class=True,
						)
						messages.success(
							request,
							f"¡Tu Clase Gratis de Puertas Abiertas en Sede {class_session.sede_label} ({_format_session_label(class_session)}) quedó confirmada! Revisa tu correo con las indicaciones.",
						)
					elif single_class_booking.metodo_pago == PaymentMethod.COUPON:
						send_single_class_confirmed_email(
							single_class_booking.email,
							full_student_name,
							_format_session_label(class_session),
							class_type_name="Clase de Prueba Gratis (💅 Beneficio Style.plus x Cima.Pilates)",
							sede_address=class_session.sede_address,
							is_free_class=True,
						)
						messages.success(
							request,
							f"¡Tu cupón {single_class_booking.codigo_cupon} fue canjeado con éxito! Tu Primera Clase Gratis en Sede {class_session.sede_label} quedó confirmada inmediatamente.",
						)
					else:
						class_name = "Clase de Prueba ($5.000)" if single_class_booking.tipo_clase == "prueba" else "Clase Suelta ($9.990)"
						send_single_class_request_received_email(
							single_class_booking.email,
							full_student_name,
							_format_session_label(class_session),
							single_class_booking.get_metodo_pago_display(),
							class_type_name=class_name,
						)
						msg_type = "clase de prueba ($5.000)" if single_class_booking.tipo_clase == "prueba" else "clase suelta ($9.990)"
						messages.success(
							request,
							f"Tu solicitud de {msg_type} en Sede {class_session.sede_label} fue recibida. Te enviaremos un correo con la confirmacion de recepcion.",
						)
					return redirect(f"{reverse('core:public_single_class_booking')}?tipo={tipo_clase}&sede={sede}&single_class=ok")
			except IntegrityError:
				messages.error(request, "No fue posible registrar la solicitud. Intenta nuevamente.")
		selected_session_id = booking_form.data.get("session_id")
		try:
			selected_session_id = int(selected_session_id) if selected_session_id else None
		except (TypeError, ValueError):
			selected_session_id = None
		if selected_session_id and sede is None:
			existing_sess = ClassSession.objects.filter(pk=selected_session_id).first()
			if existing_sess:
				sede = _normalize_sede(existing_sess.sede)
		if booking_form.data.get("tipo_clase") in {"prueba", "suelta", "gratis"}:
			tipo_clase = booking_form.data.get("tipo_clase")
	else:
		booking_form = None

	context = {
		"single_class_success": request.GET.get("single_class") == "ok",
	}
	context.update(
		_build_public_single_class_context(
			selected_session_id,
			booking_form=booking_form,
			tipo_clase=tipo_clase,
			sede=sede,
		)
	)
	return render(request, "core/public_single_class_booking.html", context)


def confirm_class_reservation(request, token):
	signer = TimestampSigner(salt="class-reservation-confirm")
	try:
		reservation_id = int(signer.unsign(token, max_age=60 * 60 * 24 * 14))
	except (BadSignature, SignatureExpired, ValueError, TypeError):
		messages.error(request, "El enlace de confirmacion no es valido o expiro.")
		return redirect("core:home")

	try:
		reservation = (
			ClassReservation.objects.select_related("class_session", "user")
			.get(pk=reservation_id)
		)
	except ClassReservation.DoesNotExist:
		messages.error(request, "No encontramos la reserva que intentas confirmar.")
		return redirect("core:home")

	if _get_session_local_datetime(reservation.class_session.starts_at) <= timezone.now():
		messages.error(request, "Esta clase ya comenzo o ya paso.")
		return redirect("core:home")

	reservation.confirmed_at = timezone.now()
	reservation.save(update_fields=["confirmed_at"])
	messages.success(request, "Tu clase fue confirmada correctamente.")
	if request.user.is_authenticated:
		return redirect("core:student_schedule")
	return redirect("core:home")


@teacher_required
def teacher_dashboard(request):
	selected_session_id = request.GET.get("session") or request.POST.get("session_id")
	try:
		selected_session_id = int(selected_session_id) if selected_session_id else None
	except (TypeError, ValueError):
		selected_session_id = None

	selected_month_raw = request.GET.get("month") or request.POST.get("month")
	selected_month_raw = (selected_month_raw or "").strip()
	try:
		selected_month = datetime.strptime(f"{selected_month_raw}-01", "%Y-%m-%d").date().replace(day=1)
	except ValueError:
		selected_month = timezone.localdate().replace(day=1)
	selected_month_str = f"{selected_month.year}-{selected_month.month:02d}"

	if request.method == "POST":
		action = request.POST.get("action")
		if action == "set_month_shifts":
			selected_kinds = [
				value
				for value in request.POST.getlist("shift_kinds")
				if value in {choice[0] for choice in TeacherShiftKind.choices}
			]
			existing = list(
				TeacherMonthlyShift.objects.filter(
					teacher=request.user,
					year=selected_month.year,
					month=selected_month.month,
				)
			)
			existing_by_kind = {item.shift_kind: item for item in existing}
			to_create = [kind for kind in selected_kinds if kind not in existing_by_kind]
			to_delete = [item.id for kind, item in existing_by_kind.items() if kind not in set(selected_kinds)]
			if to_delete:
				TeacherMonthlyShift.objects.filter(id__in=to_delete).delete()
			for kind in to_create:
				TeacherMonthlyShift.objects.create(
					teacher=request.user,
					year=selected_month.year,
					month=selected_month.month,
					shift_kind=kind,
				)
			messages.success(request, "Tu turno mensual quedó actualizado.")
			return redirect(f"{reverse('core:teacher_dashboard')}?month={selected_month_str}")

		if action in {"mark_attendance", "save_teacher_note"}:
			if selected_session_id is None:
				messages.error(request, "Selecciona una clase válida.")
				return redirect(f"{reverse('core:teacher_dashboard')}?month={selected_month_str}")
			class_session = ClassSession.objects.filter(pk=selected_session_id).first()
			if class_session is None or not _teacher_has_access_to_session(request.user, class_session):
				messages.error(request, "No tienes acceso a esa clase desde tu agenda de trabajo.")
				return redirect(f"{reverse('core:teacher_dashboard')}?month={selected_month_str}")

			if action == "mark_attendance":
				present_user_ids = {
					user_id
					for user_id in request.POST.getlist("present_user_ids")
					if user_id
				}
				present_single_booking_ids = {
					str(booking_id)
					for booking_id in request.POST.getlist("present_single_booking_ids")
					if booking_id
				}
				reservations = list(
					ClassReservation.objects.filter(class_session=class_session).select_related("user")
				)
				for reservation in reservations:
					record = ClassAttendance.objects.filter(
						class_session=class_session,
						user=reservation.user,
					).first()
					is_present = str(reservation.user_id) in present_user_ids
					if record is None:
						ClassAttendance.objects.create(
							class_session=class_session,
							user=reservation.user,
							teacher=request.user,
							present=is_present,
						)
					else:
						record.present = is_present
						record.teacher = request.user
						record.save(update_fields=["present", "teacher", "marked_at"])

				single_bookings = list(
					SingleClassBooking.objects.filter(class_session=class_session, estado__in=ACTIVE_SINGLE_CLASS_STATUSES)
				)
				for booking in single_bookings:
					is_present = str(booking.id) in present_single_booking_ids
					if booking.asistio != is_present:
						booking.asistio = is_present
						booking.save(update_fields=["asistio", "updated_at"])

				messages.success(request, "La asistencia de la clase quedó actualizada.")
				return redirect(f"{reverse('core:teacher_dashboard')}?month={selected_month_str}&session={class_session.id}#detalle-clase")

			note_value = (request.POST.get("teacher_note") or "").strip()
			note_record = TeacherSessionNote.objects.filter(
				class_session=class_session,
				teacher=request.user,
			).first()
			if note_record is None and note_value:
				TeacherSessionNote.objects.create(
					class_session=class_session,
					teacher=request.user,
					note=note_value,
				)
				messages.success(request, "La nota privada quedó guardada.")
			elif note_record is not None:
				note_record.note = note_value
				note_record.save(update_fields=["note", "updated_at"])
				messages.success(request, "La nota privada fue actualizada.")
			else:
				messages.info(request, "No había contenido para guardar en la nota.")
			return redirect(f"{reverse('core:teacher_dashboard')}?month={selected_month_str}&session={class_session.id}#detalle-clase")

	# Los profesores solo operan en su sede asignada para evitar cruces entre sucursales
	sede = _normalize_sede(getattr(request.user, "sede_preferencia", "puente_alto"))
	context = {}
	context.update(
		_build_teacher_schedule_context(
			request.user,
			selected_session_id=selected_session_id,
			selected_month=selected_month,
			sede=sede,
		)
	)
	return render(request, "core/dashboards/teacher.html", context)

def _build_admin_overview_context(selected_month=None, sede_filter="all"):
	sede_filter = (sede_filter or "all").strip().lower()
	if sede_filter not in {"all", "puente_alto", "san_miguel"}:
		sede_filter = "all"

	today = selected_month or timezone.localdate()
	overview_cache_key = f"cima_admin_overview_{today.strftime('%Y-%m')}_{sede_filter}_v1"
	cached_overview = cache.get(overview_cache_key)
	if cached_overview is not None:
		return cached_overview
	week_start_date = _get_calendar_navigation_start_date(today)
	if sede_filter in {"all", "puente_alto"}:
		_ensure_schedule_sessions(week_start_date, DISPLAY_SCHEDULE_DAYS, sede="puente_alto")
	if sede_filter in {"all", "san_miguel"}:
		_ensure_schedule_sessions(week_start_date, DISPLAY_SCHEDULE_DAYS, sede="san_miguel")
	window_start = _to_session_storage_datetime(_combine_local_datetime(week_start_date, time(0, 0)))
	window_end = _to_session_storage_datetime(_combine_local_datetime(week_start_date + timedelta(days=DISPLAY_SCHEDULE_DAYS), time(0, 0)))
	sessions_qs = ClassSession.objects.filter(starts_at__gte=window_start, starts_at__lt=window_end)
	if sede_filter != "all":
		sessions_qs = sessions_qs.filter(sede=sede_filter)
	sessions = list(sessions_qs.order_by("starts_at"))
	
	# Fetch teachers (filtered by sede if selected)
	teachers_qs = User.objects.filter(role=UserRole.TEACHER)
	if sede_filter != "all":
		teachers_qs = teachers_qs.filter(sede_preferencia=sede_filter)
	teachers = list(teachers_qs.order_by("nombre", "apellido", "email"))
	
	# Month boundaries
	month_start = today.replace(day=1)
	next_month = _add_months(_combine_local_datetime(month_start, time(0, 0)), 1).date()
	month_end = next_month - timedelta(days=1)
	window_start_month = _to_session_storage_datetime(_combine_local_datetime(month_start, time(0, 0)))
	window_end_month = _to_session_storage_datetime(_combine_local_datetime(next_month, time(0, 0)))
	
	# Pre-fetch monthly data once for ALL teachers and global metrics
	prefetch_sessions_qs = ClassSession.objects.filter(starts_at__gte=window_start_month, starts_at__lt=window_end_month)
	if sede_filter != "all":
		prefetch_sessions_qs = prefetch_sessions_qs.filter(sede=sede_filter)
	prefetch_sessions = list(prefetch_sessions_qs.order_by("starts_at"))
	prefetch_reservations = list(ClassReservation.objects.filter(class_session__in=prefetch_sessions))
	prefetch_single_bookings = list(SingleClassBooking.objects.filter(class_session__in=prefetch_sessions, estado__in=ACTIVE_SINGLE_CLASS_STATUSES))
	prefetch_attendances = list(ClassAttendance.objects.filter(class_session__in=prefetch_sessions, present=True))
	
	# Calculate total occupied for the entire month
	student_by_session_month = defaultdict(list)
	single_class_by_session_month = defaultdict(list)
	for r in prefetch_reservations:
		student_by_session_month[r.class_session_id].append(r)
	for b in prefetch_single_bookings:
		single_class_by_session_month[b.class_session_id].append(b)
	total_by_session_month = defaultdict(int)
	for s in prefetch_sessions:
		total_by_session_month[s.id] = len(student_by_session_month[s.id]) + len(single_class_by_session_month[s.id])
	
	total_occupied = sum(total_by_session_month[s.id] for s in prefetch_sessions)
	
	# Calculate theoretical month capacity based on weekdays, Saturdays, and holidays
	total_capacity = 0
	current_day = month_start
	while current_day <= month_end:
		if holidays_cl.is_holiday(current_day) or current_day.weekday() == 6:
			pass
		elif current_day.weekday() == 5:
			total_capacity += 5 * DEFAULT_CLASS_CAPACITY  # 5 classes * 8 capacity
		else:
			total_capacity += 10 * DEFAULT_CLASS_CAPACITY  # 10 classes * 8 capacity
		current_day += timedelta(days=1)
		
	# Deduct blocked sessions capacity
	blocked_capacity_month = sum(s.capacidad_maxima for s in prefetch_sessions if s.is_blocked)
	total_capacity = max(total_capacity - blocked_capacity_month, 0)
	
	now = timezone.now()
	past_sessions_month = []
	for s in prefetch_sessions:
		dt = s.starts_at
		if timezone.is_naive(dt):
			dt = timezone.make_aware(dt, dt_timezone.utc)
		now_aware = now if not timezone.is_naive(now) else timezone.make_aware(now, dt_timezone.utc)
		if dt <= now_aware:
			past_sessions_month.append(s)
			
	past_occupied = sum(total_by_session_month[s.id] for s in past_sessions_month)
	past_session_ids = {s.id for s in past_sessions_month}
	present_attendance_count = sum(1 for a in prefetch_attendances if a.class_session_id in past_session_ids)
	
	# Shifts dictionary mapping teacher_id to set of shift kinds
	prefetch_shifts = defaultdict(set)
	for s in TeacherMonthlyShift.objects.filter(year=month_start.year, month=month_start.month):
		prefetch_shifts[s.teacher_id].add(s.shift_kind)
		
	# Adjustments dict mapping teacher_id to sum of minutes_delta
	prefetch_adjustments = defaultdict(int)
	adjustments_qs = TeacherHoursAdjustment.objects.filter(year=month_start.year, month=month_start.month).values("teacher_id").annotate(total_delta=models.Sum("minutes_delta"))
	for adj in adjustments_qs:
		prefetch_adjustments[adj["teacher_id"]] = adj["total_delta"] or 0
		
	# Build the prefetch_data dictionary
	prefetch_data = {
		"sessions": prefetch_sessions,
		"reservations": prefetch_reservations,
		"single_bookings": prefetch_single_bookings,
		"attendances": prefetch_attendances,
		"shifts": prefetch_shifts,
		"adjustments": prefetch_adjustments,
	}
	
	teacher_month_summaries = [
		{
			"teacher": teacher,
			"metrics": _build_teacher_month_metrics(teacher, target_month=selected_month, prefetch_data=prefetch_data),
		}
		for teacher in teachers
	]
	# Financial & KPI Metrics for current month (separated by sede when filtered)
	confirmed_plans_qs = PlanRequest.objects.filter(
		estado=PlanRequestStatus.CONFIRMED,
		updated_at__year=month_start.year,
		updated_at__month=month_start.month,
	).select_related("plan", "user")
	if sede_filter != "all":
		confirmed_plans_qs = confirmed_plans_qs.filter(user__sede_preferencia=sede_filter)
	confirmed_plans_month = list(confirmed_plans_qs)

	confirmed_single_qs = SingleClassBooking.objects.filter(
		estado=SingleClassBookingStatus.CONFIRMED,
		created_at__year=month_start.year,
		created_at__month=month_start.month,
	).select_related("class_session")
	if sede_filter != "all":
		confirmed_single_qs = confirmed_single_qs.filter(class_session__sede=sede_filter)
	confirmed_single_bookings_month = list(confirmed_single_qs)

	trial_classes_month = [b for b in confirmed_single_bookings_month if getattr(b, "tipo_clase", "prueba") == "prueba"]
	suelta_classes_month = [b for b in confirmed_single_bookings_month if getattr(b, "tipo_clase", "prueba") == "suelta"]
	gratis_classes_month = [b for b in confirmed_single_bookings_month if getattr(b, "tipo_clase", "prueba") == "gratis"]

	plans_revenue = sum(p.precio_final for p in confirmed_plans_month)
	paid_trial_classes_month = [b for b in trial_classes_month if getattr(b, "metodo_pago", "") != PaymentMethod.COUPON]
	trial_revenue = len(paid_trial_classes_month) * 5000
	suelta_revenue = len(suelta_classes_month) * 9990
	total_revenue_month = plans_revenue + trial_revenue + suelta_revenue

	# Weekly Stacked Bar Chart calculation (4 weeks in month)
	weekly_chart_data = []
	month_max_days = monthrange(month_start.year, month_start.month)[1]
	for week_num in range(1, 5):
		w_start_day = (week_num - 1) * 7 + 1
		w_end_day = week_num * 7 if week_num < 4 else month_max_days

		w_plans = [p for p in confirmed_plans_month if w_start_day <= p.updated_at.day <= w_end_day]
		w_trial = [b for b in trial_classes_month if w_start_day <= b.created_at.day <= w_end_day]
		w_suelta = [b for b in suelta_classes_month if w_start_day <= b.created_at.day <= w_end_day]

		p_count = len(w_plans)
		t_count = len(w_trial)
		s_count = len(w_suelta)
		w_total = p_count + t_count + s_count

		weekly_chart_data.append({
			"label": f"Semana {week_num}",
			"days_range": f"{w_start_day:02d}-{w_end_day:02d}/{month_start.month:02d}",
			"plans_count": p_count,
			"trial_count": t_count,
			"suelta_count": s_count,
			"total_count": w_total,
			"plans_percent": round((p_count / w_total * 100)) if w_total else 0,
			"trial_percent": round((t_count / w_total * 100)) if w_total else 0,
			"suelta_percent": round((s_count / w_total * 100)) if w_total else 0,
		})

	result = {
		"dashboard_session_count": len(prefetch_sessions),
		"dashboard_total_capacity": total_capacity,
		"dashboard_total_occupied": total_occupied,
		"dashboard_occupancy_rate": (total_occupied / total_capacity) if total_capacity else 0,
		"dashboard_occupancy_percent": round((total_occupied / total_capacity) * 100) if total_capacity else 0,
		"dashboard_attendance_rate": (present_attendance_count / past_occupied) if past_occupied else 0,
		"dashboard_attendance_percent": round((present_attendance_count / past_occupied) * 100) if past_occupied else 0,
		"dashboard_present_attendance_count": present_attendance_count,
		"dashboard_total_occupied_past": past_occupied,
		"dashboard_blocked_session_count": sum(1 for session in prefetch_sessions if session.is_blocked),
		"dashboard_teacher_summary_count": len(teacher_month_summaries),
		"teacher_month_summaries": teacher_month_summaries,
		"dashboard_confirmed_plans_count": len(confirmed_plans_month),
		"dashboard_trial_classes_count": len(trial_classes_month),
		"dashboard_suelta_classes_count": len(suelta_classes_month),
		"dashboard_plans_revenue": plans_revenue,
		"dashboard_plans_revenue_formatted": f"{int(plans_revenue):,}".replace(",", "."),
		"dashboard_trial_revenue": trial_revenue,
		"dashboard_trial_revenue_formatted": f"{int(trial_revenue):,}".replace(",", "."),
		"dashboard_suelta_revenue": suelta_revenue,
		"dashboard_suelta_revenue_formatted": f"{int(suelta_revenue):,}".replace(",", "."),
		"dashboard_total_revenue_month": total_revenue_month,
		"dashboard_total_revenue_month_formatted": f"{int(total_revenue_month):,}".replace(",", "."),
		"weekly_chart_data": weekly_chart_data,
	}
	cache.set(overview_cache_key, result, timeout=60)
	return result


def _maybe_process_email_queue_opportunistically():
	"""Dispara procesamiento de cola de correos programados máx 1 vez cada 60s."""
	lock_key = "cima_email_queue_last_run"
	if cache.add(lock_key, "1", timeout=60):
		try:
			return process_pending_email_queue(limit=20)
		except Exception:
			return None
	return None


def _handle_giftcard_admin_action(request, action: str, redirect_target: str):
	if action == "process_email_queue_now":
		stats = process_pending_email_queue(limit=50)
		messages.success(
			request,
			f"Cola procesada: {stats['sent']} enviado(s), {stats['deferred_quota']} diferido(s) por cuota, {stats['retried']} reintento(s).",
		)
		return redirect(redirect_target)

	if action not in {"approve_giftcard", "reject_giftcard"}:
		return None

	try:
		giftcard_id = int(request.POST.get("giftcard_id") or "")
	except (TypeError, ValueError):
		giftcard_id = None
	if not giftcard_id:
		messages.error(request, "No encontramos la solicitud de Giftcard seleccionada.")
		return redirect(redirect_target)

	try:
		with transaction.atomic():
			order = GiftcardOrder.objects.select_for_update(of=("self",)).select_related("plan", "coupon").get(pk=giftcard_id)
			if action == "approve_giftcard":
				if order.estado not in {GiftcardOrderStatus.PENDING, GiftcardOrderStatus.REJECTED}:
					messages.info(request, f"La Giftcard #{order.id} ya se encuentra en estado {order.get_estado_display()}.")
					return redirect(redirect_target)
				coupon = create_giftcard_coupon(order)
				now = timezone.now()
				order.coupon = coupon
				order.estado = GiftcardOrderStatus.APPROVED
				order.approved_by = request.user
				order.approved_at = now
				order.save(update_fields=["coupon", "estado", "approved_by", "approved_at", "updated_at"])
			else:
				# Rechazo silencioso: NO se envía correo al comprador (se contacta por interno)
				order.estado = GiftcardOrderStatus.REJECTED
				order.save(update_fields=["estado", "updated_at"])
				messages.success(
					request,
					f"Solicitud de Giftcard #{order.id} marcada como rechazada (sin envío de correo; recuerda contactar internamente).",
				)
				return redirect(redirect_target)
	except GiftcardOrder.DoesNotExist:
		messages.error(request, "No encontramos la solicitud de Giftcard seleccionada.")
		return redirect(redirect_target)

	# Fuera del lock: enviar confirmación al comprador y encolar/enviar a la beneficiaria
	send_giftcard_buyer_approved_email(order)
	delivery_status = queue_or_send_giftcard_recipient_email(order)
	if delivery_status == "sent":
		messages.success(
			request,
			f"Giftcard #{order.id} aprobada (código {order.coupon.code}). Confirmación enviada al comprador y Giftcard enviada de inmediato a {order.recipient_email}.",
		)
	else:
		messages.success(
			request,
			f"Giftcard #{order.id} aprobada (código {order.coupon.code}). Confirmación enviada al comprador y envío a {order.recipient_email} programado correctamente.",
		)
	return redirect(redirect_target)


def _handle_single_class_admin_action(request, action: str, redirect_target: str):
	if action not in {"confirm_single_class", "reject_single_class"}:
		return None

	try:
		booking_id = int(request.POST.get("booking_id") or "")
	except (TypeError, ValueError):
		booking_id = None
	if not booking_id:
		messages.error(request, "No encontramos la solicitud de clase seleccionada.")
		return redirect(redirect_target)

	try:
		with transaction.atomic():
			booking = (
				SingleClassBooking.objects.select_for_update(of=("self",))
				.select_related("class_session")
				.get(pk=booking_id)
			)
			full_name = f"{booking.nombre} {booking.apellido or ''}".strip() or booking.email
			if action == "confirm_single_class":
				booking.estado = SingleClassBookingStatus.CONFIRMED
				booking.save(update_fields=["estado", "updated_at"])
				_log_admin_action(
					request.user,
					AdminActionType.CLASS_BOOKED,
					class_session=booking.class_session,
					details=f"Confirmada clase {booking.tipo_clase} de {full_name} ({booking.class_session.sede_label}).",
				)
			else:
				booking.estado = SingleClassBookingStatus.CANCELLED
				booking.save(update_fields=["estado", "updated_at"])
				_log_admin_action(
					request.user,
					AdminActionType.CLASS_REMOVED,
					class_session=booking.class_session,
					details=f"Rechazada/cancelada clase {booking.tipo_clase} de {full_name} ({booking.class_session.sede_label}).",
				)
				messages.success(request, f"La solicitud de clase de {full_name} fue rechazada y el cupo quedó liberado.")
				return redirect(redirect_target)
	except SingleClassBooking.DoesNotExist:
		messages.error(request, "No encontramos la solicitud de clase seleccionada.")
		return redirect(redirect_target)

	# Fuera de la transacción: enviar correo de confirmación con dirección de la sede
	tipo = getattr(booking, "tipo_clase", "prueba")
	class_type_name = (
		"Clase de Prueba ($5.000)" if tipo == "prueba"
		else "Clase Gratis ($0)" if tipo == "gratis"
		else "Clase Suelta ($9.990)"
	)
	sede_meta = STUDIO_SEDES_META.get(booking.class_session.sede, STUDIO_SEDES_META["puente_alto"])
	send_single_class_confirmed_email(
		booking.email,
		full_name,
		_format_session_label(booking.class_session),
		class_type_name=class_type_name,
		sede_address=sede_meta.get("address", ""),
		is_free_class=(tipo == "gratis"),
	)
	messages.success(
		request,
		f"Pago confirmado para {full_name} ({class_type_name} · Sede {booking.class_session.sede_label}) y correo de confirmación enviado.",
	)
	return redirect(redirect_target)


@login_required
@admin_required
def admin_dashboard(request):
	if request.method == "POST":
		action = request.POST.get("action")
		gc_response = _handle_giftcard_admin_action(request, action, "core:admin_dashboard")
		if gc_response is not None:
			return gc_response
		sc_response = _handle_single_class_admin_action(request, action, "core:admin_dashboard")
		if sc_response is not None:
			return sc_response
		if action == "create_teacher":
			nombre = (request.POST.get("teacher_nombre") or "").strip()
			apellido = (request.POST.get("teacher_apellido") or "").strip()
			email = (request.POST.get("teacher_email") or "").strip().lower()
			password = (request.POST.get("teacher_password") or "").strip()
			sede_pref = _normalize_sede(request.POST.get("teacher_sede"), default="puente_alto")

			if not nombre or not email or not password:
				messages.error(request, "Completa nombre, correo y contraseña para crear el profesor.")
				return redirect("core:admin_dashboard")
			if len(password) < 6:
				messages.error(request, "La contraseña del profesor debe tener al menos 6 caracteres.")
				return redirect("core:admin_dashboard")
			if User.objects.filter(email__iexact=email).exists():
				messages.error(request, f"Ya existe una cuenta registrada con el correo {email}.")
				return redirect("core:admin_dashboard")

			full_name = f"{nombre} {apellido}".strip()
			new_teacher = User(
				email=email,
				nombre=nombre,
				apellido=apellido or None,
				nombre_completo=full_name,
				role=UserRole.TEACHER,
				sede_preferencia=sede_pref,
				is_active=True,
			)
			new_teacher.set_password(password)
			new_teacher.save()
			cache.delete("cima_all_teachers_v1")
			messages.success(
				request,
				f"Profesor/a {full_name} ({email}) creado correctamente y asignado a Sede {new_teacher.sede_preferencia_label}.",
			)
			return redirect("core:admin_dashboard")

		if action == "update_teacher_sede":
			teacher_id = request.POST.get("teacher_id")
			sede_pref = _normalize_sede(request.POST.get("teacher_sede"), default="puente_alto")
			teacher_obj = User.objects.filter(pk=teacher_id, role=UserRole.TEACHER).first()
			if teacher_obj is None:
				messages.error(request, "No encontramos al profesor seleccionado.")
				return redirect("core:admin_dashboard")
			teacher_obj.sede_preferencia = sede_pref
			teacher_obj.save(update_fields=["sede_preferencia"])
			cache.delete("cima_all_teachers_v1")
			messages.success(
				request,
				f"Sede actualizada: {teacher_obj.get_full_name() or teacher_obj.email} ahora pertenece exclusivamente a Sede {teacher_obj.sede_preferencia_label}.",
			)
			return redirect("core:admin_dashboard")

		if action == "toggle_pm_trials":
			current_val = SystemSetting.get_setting("allow_pm_trial_classes", "false").lower() == "true"
			new_val = "false" if current_val else "true"
			SystemSetting.set_setting("allow_pm_trial_classes", new_val)
			msg = "Las clases de prueba en horario PM ahora están HABILITADAS." if new_val == "true" else "Las clases de prueba en horario PM ahora están BLOQUEADAS."
			messages.success(request, msg)
			return redirect("core:admin_dashboard")

		if action == "direct_activate_plan":
			email = (request.POST.get("student_email") or "").strip().lower()
			plan_id = request.POST.get("plan_id")
			periodo = (request.POST.get("periodo") or "monthly").strip().lower()

			if not email or not plan_id:
				messages.error(request, "Por favor ingresa el correo de la alumna y selecciona un plan.")
				return redirect("core:admin_dashboard")

			if periodo not in {"monthly", "quarterly", "semester"}:
				periodo = "monthly"

			try:
				plan = PlanCatalog.objects.get(pk=plan_id)
			except PlanCatalog.DoesNotExist:
				messages.error(request, "El plan seleccionado no existe.")
				return redirect("core:admin_dashboard")

			student = User.objects.filter(email__iexact=email).first()
			if student is None:
				first_name = email.split("@")[0].capitalize()
				student = User.objects.create_user(
					email=email,
					nombre=first_name,
					role=UserRole.STUDENT,
				)

			plan_request = PlanRequest.objects.create(
				user=student,
				plan=plan,
				periodo=periodo,
				metodo_pago=PaymentMethod.IN_STUDIO,
				estado=PlanRequestStatus.CONFIRMED,
				notas=f"Activación directa por Administración ({request.user.email})",
			)

			_log_admin_action(
				request.user,
				AdminActionType.PLAN_CONFIRMED,
				target_user=student,
				plan_request=plan_request,
				details=f"Activación directa admin: {plan.nombre} ({plan_request.get_periodo_display()})",
			)

			from .emails import send_plan_confirmed_email
			send_plan_confirmed_email(
				email=student.email,
				full_name=student.get_full_name() or student.email,
				plan_name=plan.nombre,
				period_label=plan_request.get_periodo_display(),
			)

			messages.success(
				request,
				f"¡El plan '{plan.nombre}' ({plan_request.get_periodo_display()}) fue activado exitosamente para {student.get_full_name() or student.email}!"
			)
			return redirect("core:admin_dashboard")

		if action in {"confirm_plan", "reject_plan"}:
			try:
				plan_request_id = int(request.POST.get("plan_request_id") or "")
			except (TypeError, ValueError):
				plan_request_id = None
			if not plan_request_id:
				messages.error(request, "No encontramos la solicitud seleccionada.")
				return redirect("core:admin_dashboard")
			try:
				with transaction.atomic():
					plan_request = PlanRequest.objects.select_for_update().get(pk=plan_request_id)
					if action == "confirm_plan":
						plan_request.estado = PlanRequestStatus.CONFIRMED
						plan_request.save(update_fields=["estado", "updated_at"])
						_log_admin_action(
							request.user,
							AdminActionType.PLAN_CONFIRMED,
							target_user=plan_request.user,
							plan_request=plan_request,
							details=f"{plan_request.plan.nombre} · {plan_request.get_periodo_display()}",
						)
						from .emails import send_plan_confirmed_email
						send_plan_confirmed_email(
							email=plan_request.user.email,
							full_name=plan_request.user.get_full_name() or plan_request.user.email,
							plan_name=plan_request.plan.nombre,
							period_label=plan_request.get_periodo_display(),
						)
						messages.success(request, "La solicitud fue confirmada y el plan quedó vigente.")
					else:
						plan_request.estado = PlanRequestStatus.REJECTED
						plan_request.save(update_fields=["estado", "updated_at"])
						_log_admin_action(
							request.user,
							AdminActionType.PLAN_REJECTED,
							target_user=plan_request.user,
							plan_request=plan_request,
							details=f"{plan_request.plan.nombre} · {plan_request.get_periodo_display()}",
						)
						messages.success(request, "La solicitud fue rechazada.")
			except PlanRequest.DoesNotExist:
				messages.error(request, "No encontramos la solicitud seleccionada.")
			return redirect("core:admin_dashboard")

		if action == "add_bonus_classes":
			email = (request.POST.get("student_email") or "").strip().lower()
			motivo = (request.POST.get("motivo") or "").strip() or None
			try:
				cantidad = int(request.POST.get("cantidad") or "0")
			except (TypeError, ValueError):
				cantidad = 0
			if not email or cantidad == 0:
				messages.error(request, "Ingresa el correo de la alumna y una cantidad válida distinta de 0.")
				return redirect("core:admin_dashboard")
			student = User.objects.filter(email__iexact=email).first()
			if student is None:
				messages.error(request, "No encontramos una alumna con ese correo.")
				return redirect("core:admin_dashboard")
			active_plan = _get_active_plan_request(student)
			if active_plan is None:
				messages.error(request, "La alumna no tiene un plan vigente confirmado.")
				return redirect("core:admin_dashboard")
			adjustment = ClassCreditAdjustment.objects.create(
				user=student,
				plan_request=active_plan,
				cantidad=cantidad,
				motivo=motivo,
			)
			if cantidad > 0:
				detail_str = f"+{cantidad} clases"
				success_msg = f"Se agregaron {cantidad} clases adicionales a la cuenta de la alumna."
			else:
				detail_str = f"{cantidad} clases"
				success_msg = f"Se descontaron {abs(cantidad)} clases de la cuenta de la alumna."
			_log_admin_action(
				request.user,
				AdminActionType.BONUS_CLASSES_ADDED,
				target_user=student,
				plan_request=active_plan,
				details=detail_str,
			)
			messages.success(request, success_msg)
			return redirect("core:admin_dashboard")

		if action == "adjust_teacher_hours":
			teacher_email = (request.POST.get("teacher_email") or "").strip().lower()
			month_raw = (request.POST.get("month") or "").strip()
			reason = (request.POST.get("reason") or "").strip() or None
			try:
				hours_delta = int(request.POST.get("hours_delta") or "0")
			except (TypeError, ValueError):
				hours_delta = 0
			if not teacher_email or not month_raw or hours_delta == 0:
				messages.error(request, "Ingresa el correo de la profesora, el mes y un ajuste distinto de 0.")
				return redirect("core:admin_dashboard")
			try:
				month_date = datetime.strptime(f"{month_raw}-01", "%Y-%m-%d").date()
			except ValueError:
				messages.error(request, "El mes no es válido.")
				return redirect("core:admin_dashboard")
			teacher = User.objects.filter(email__iexact=teacher_email, role=UserRole.TEACHER).first()
			if teacher is None:
				messages.error(request, "No encontramos una profesora con ese correo.")
				return redirect("core:admin_dashboard")
			adjustment = TeacherHoursAdjustment.objects.create(
				teacher=teacher,
				year=month_date.year,
				month=month_date.month,
				minutes_delta=hours_delta * 60,
				reason=reason,
			)
			_log_admin_action(
				request.user,
				AdminActionType.TEACHER_HOURS_ADJUSTED,
				target_user=teacher,
				details=f"{adjustment.year}-{adjustment.month:02d}: {adjustment.minutes_delta} min",
			)
		if action == "cancel_student_plan":
			email = (request.POST.get("student_email") or "").strip().lower()
			if not email:
				messages.error(request, "Ingresa el correo de la alumna.")
				return redirect("core:admin_dashboard")
			student = User.objects.filter(email__iexact=email).first()
			if student is None:
				messages.error(request, "No encontramos una alumna con ese correo.")
				return redirect("core:admin_dashboard")
			active_plan = _get_active_plan_request(student)
			if active_plan is None:
				messages.error(request, "La alumna no tiene un plan activo para cancelar.")
				return redirect("core:admin_dashboard")
			active_plan.estado = PlanRequestStatus.REJECTED
			active_plan.save(update_fields=["estado", "updated_at"])
			_log_admin_action(
				request.user,
				AdminActionType.PLAN_REJECTED,
				target_user=student,
				plan_request=active_plan,
				details=f"Plan cancelado manualmente por administración para {student.email}",
			)
			messages.success(request, f"El plan de {student.get_full_name() or student.email} fue cancelado exitosamente.")
			return redirect("core:admin_dashboard")

		if action == "update_user_role":
			email = (request.POST.get("user_email") or "").strip().lower()
			new_role = (request.POST.get("new_role") or "").strip()
			valid_roles = {choice[0] for choice in UserRole.choices}
			if not email or new_role not in valid_roles:
				messages.error(request, "Ingresa un correo válido y selecciona un rol válido.")
				return redirect("core:admin_dashboard")
			target_user = User.objects.filter(email__iexact=email).first()
			if target_user is None:
				messages.error(request, "No encontramos un usuario registrado con ese correo.")
				return redirect("core:admin_dashboard")
			target_user.role = new_role
			target_user.save(update_fields=["role"])
			messages.success(
				request,
				f"El rol de {target_user.get_full_name() or target_user.email} fue actualizado a '{target_user.get_role_display()}'.",
			)
			return redirect("core:admin_dashboard")

		if action == "send_mass_styleplus_benefit":
			if request.user.role != UserRole.ADMIN:
				messages.error(request, "Solo los administradores pueden ejecutar la generación y envío masivo de este beneficio.")
				return redirect("core:admin_dashboard")

			cutoff_raw = (request.POST.get("cutoff_date") or "2026-10-01").strip()
			try:
				cutoff_date = datetime.strptime(cutoff_raw, "%Y-%m-%d").date()
			except ValueError:
				cutoff_date = datetime(2026, 10, 1).date()

			batch_result = _process_styleplus_email_queue_batch(cutoff_date=cutoff_date, enqueue_new=True)
			sent_now = batch_result["sent_now"]
			newly_enqueued = batch_result["newly_enqueued"]
			queued_remaining = batch_result["queued_remaining"]
			blocked_by_cooldown = batch_result["blocked_by_cooldown"]
			next_batch_at = batch_result["next_batch_at"]
			cooldown_label = batch_result["cooldown_remaining_label"]

			if sent_now > 0 and queued_remaining > 0:
				next_str = next_batch_at.strftime("%d/%m/%Y a las %H:%M") if next_batch_at else "en 30 horas"
				messages.success(
					request,
					f"Tanda procesada desde beneficios@cimapilates.cl: se enviaron {sent_now} correos en esta tanda (máx. {STYLEPLUS_BATCH_LIMIT} cada {STYLEPLUS_BATCH_INTERVAL_HOURS} hrs) y quedaron {queued_remaining} correos en cola para la siguiente tanda programada el {next_str}.",
				)
			elif sent_now > 0:
				messages.success(
					request,
					f"Envío masivo completado desde beneficios@cimapilates.cl: se enviaron {sent_now} correos en esta tanda y la cola quedó 100% al día (0 pendientes).",
				)
			elif blocked_by_cooldown and queued_remaining > 0:
				next_str = next_batch_at.strftime("%d/%m/%Y a las %H:%M") if next_batch_at else "30 horas después de la última tanda"
				messages.info(
					request,
					f"Se alcanzó el límite de {STYLEPLUS_BATCH_LIMIT} correos en la tanda actual (ventana de {STYLEPLUS_BATCH_INTERVAL_HOURS} hrs). Hay {queued_remaining} correos en cola (incluyendo {newly_enqueued} nuevos encolados) que se enviarán en la próxima tanda el {next_str} (faltan {cooldown_label}).",
				)
			else:
				messages.info(
					request,
					"No había personas nuevas pendientes de envío; todas las personas elegibles ya recibieron su código anteriormente.",
				)
			return redirect("core:admin_dashboard")

	sede_filter = (request.GET.get("sede") or "all").strip().lower()
	if sede_filter not in {"all", "puente_alto", "san_miguel"}:
		sede_filter = "all"

	pending_plan_qs = PlanRequest.objects.filter(estado__in=(PlanRequestStatus.PENDING, PlanRequestStatus.UNDER_REVIEW)).select_related("user", "plan")
	recent_confirmed_qs = PlanRequest.objects.filter(estado=PlanRequestStatus.CONFIRMED).select_related("user", "plan")
	if sede_filter != "all":
		pending_plan_qs = pending_plan_qs.filter(user__sede_preferencia=sede_filter)
		recent_confirmed_qs = recent_confirmed_qs.filter(user__sede_preferencia=sede_filter)

	pending_plan_requests = list(pending_plan_qs.order_by("-created_at")[:25])
	recent_confirmed_plans = list(recent_confirmed_qs.order_by("-created_at")[:10])
	recent_adjustments = list(
		ClassCreditAdjustment.objects.select_related("user", "plan_request", "plan_request__plan")
		.order_by("-created_at")[:20]
	)
	recent_teacher_notes = list(
		TeacherSessionNote.objects.select_related("teacher", "class_session")
		.order_by("-updated_at")[:12]
	)
	recent_teacher_hour_adjustments = list(
		TeacherHoursAdjustment.objects.select_related("teacher").order_by("-created_at")[:20]
	)
	recent_admin_actions = list(
		AdminActionLog.objects.select_related("actor", "target_user", "plan_request", "plan_request__plan", "class_session")
		.order_by("-created_at")[:20]
	)
	plan_approval_history = list(
		AdminActionLog.objects.filter(
			action_type__in=(AdminActionType.PLAN_CONFIRMED, AdminActionType.PLAN_REJECTED)
		)
		.select_related("actor", "target_user", "plan_request", "plan_request__plan")
		.order_by("-created_at")[:12]
	)
	student_search_query = (request.GET.get("student_search") or "").strip()
	approved_students_search_results = []
	if student_search_query:
		matching_users = User.objects.filter(
			models.Q(nombre__icontains=student_search_query) |
			models.Q(apellido__icontains=student_search_query) |
			models.Q(email__icontains=student_search_query) |
			models.Q(rut__icontains=student_search_query)
		)
		confirmed_requests = list(
			PlanRequest.objects.filter(user__in=matching_users, estado=PlanRequestStatus.CONFIRMED)
			.select_related("user", "plan")
			.order_by("-updated_at")[:20]
		)
		logs_by_plan = {
			log.plan_request_id: log.actor
			for log in AdminActionLog.objects.filter(
				action_type=AdminActionType.PLAN_CONFIRMED,
				plan_request__in=confirmed_requests
			).select_related("actor")
		}
		now = timezone.now()
		for req in confirmed_requests:
			approver = logs_by_plan.get(req.id)
			approver_name = (approver.get_full_name() or approver.email) if approver else "Administración"
			valid_until = _get_plan_valid_until(req)
			total_limit = _get_plan_total_class_limit(req)
			bonus_count = _get_plan_bonus_class_count(req.user, req)
			used_count = _get_plan_used_class_count(req.user, req)
			total_capacity = total_limit + bonus_count
			remaining_count = max(total_capacity - used_count, 0)
			is_expired = valid_until <= now

			approved_students_search_results.append({
				"student": req.user,
				"plan": req.plan,
				"periodo_display": req.get_periodo_display(),
				"approved_at": req.updated_at,
				"approver": approver_name,
				"valid_until": valid_until,
				"total_capacity": total_capacity,
				"used_count": used_count,
				"remaining_count": remaining_count,
				"is_expired": is_expired,
			})

	selected_month_raw = request.GET.get("month") or request.POST.get("month")
	selected_month_raw = (selected_month_raw or "").strip()
	try:
		selected_month = datetime.strptime(f"{selected_month_raw}-01", "%Y-%m-%d").date().replace(day=1)
	except ValueError:
		selected_month = timezone.localdate().replace(day=1)

	if (
		SystemSetting.get_setting("styleplus_queue_auto_enabled", "false").lower() == "true"
		and StudentPartnerCoupon.objects.filter(email_sent=False).exists()
	):
		pre_state = _get_styleplus_queue_state(cutoff_date=datetime(2026, 10, 1).date())
		if pre_state["styleplus_available_slots_in_batch"] > 0:
			auto_res = _process_styleplus_email_queue_batch(
				cutoff_date=datetime(2026, 10, 1).date(),
				enqueue_new=False,
			)
			if auto_res["sent_now"] > 0:
				messages.success(
					request,
					f"Cola automática Style.plus: se enviaron {auto_res['sent_now']} correos de la siguiente tanda tras cumplirse las {STYLEPLUS_BATCH_INTERVAL_HOURS} hrs.",
				)

	styleplus_queue_state = _get_styleplus_queue_state(cutoff_date=datetime(2026, 10, 1).date())

	all_teachers_qs = _get_cached_teachers()
	all_teachers_puente_alto = [t for t in all_teachers_qs if _normalize_sede(getattr(t, "sede_preferencia", "puente_alto")) == "puente_alto"]
	all_teachers_san_miguel = [t for t in all_teachers_qs if _normalize_sede(getattr(t, "sede_preferencia", "puente_alto")) == "san_miguel"]

	_maybe_process_email_queue_opportunistically()
	pending_giftcards = list(
		GiftcardOrder.objects.select_related("plan", "coupon")
		.filter(estado=GiftcardOrderStatus.PENDING)
		.order_by("-created_at")
	)
	recent_giftcards = list(
		GiftcardOrder.objects.select_related("plan", "coupon", "approved_by", "redeemed_by")
		.exclude(estado=GiftcardOrderStatus.PENDING)
		.order_by("-updated_at")[:25]
	)
	email_quota_snapshot = _get_cached_email_quota_snapshot()
	dec_start = timezone.make_aware(datetime(2026, 12, 1, 0, 0))
	pending_single_class_bookings = list(
		SingleClassBooking.objects.select_related("class_session")
		.filter(
			estado=SingleClassBookingStatus.PENDING,
			class_session__starts_at__gte=dec_start,
		)
		.order_by("class_session__starts_at", "-created_at")
	)
	for _sc_booking in pending_single_class_bookings:
		_sc_booking.local_starts_at = _get_session_local_datetime(_sc_booking.class_session.starts_at)
		_sc_booking.local_ends_at = _get_session_local_datetime(_sc_booking.class_session.ends_at)
	recent_confirmed_single_classes = list(
		SingleClassBooking.objects.select_related("class_session")
		.filter(estado=SingleClassBookingStatus.CONFIRMED)
		.order_by("-updated_at")[:12]
	)

	context = {
		"selected_month": selected_month,
		"sede_filter": sede_filter,
		"all_teachers_puente_alto": all_teachers_puente_alto,
		"all_teachers_san_miguel": all_teachers_san_miguel,
		"pending_plan_requests": pending_plan_requests,
		"pending_single_class_bookings": pending_single_class_bookings,
		"recent_confirmed_single_classes": recent_confirmed_single_classes,
		"pending_giftcards": pending_giftcards,
		"recent_giftcards": recent_giftcards,
		"email_quota_snapshot": email_quota_snapshot,
		"recent_confirmed_plans": recent_confirmed_plans,
		"recent_adjustments": recent_adjustments,
		"recent_teacher_notes": recent_teacher_notes,
		"recent_teacher_hour_adjustments": recent_teacher_hour_adjustments,
		"recent_admin_actions": recent_admin_actions,
		"plan_approval_history": plan_approval_history,
		"student_search_query": student_search_query,
		"approved_students_search_results": approved_students_search_results,
		"allow_pm_trial_classes": SystemSetting.get_setting("allow_pm_trial_classes", "false").lower() == "true",
		"all_catalog_plans": list(PlanCatalog.objects.all().order_by("orden")),
	}
	context.update(styleplus_queue_state)
	context.update(_build_admin_overview_context(selected_month=selected_month, sede_filter=sede_filter))
	return render(request, "core/dashboards/admin.html", context)


@login_required
@reception_required
def reception_dashboard(request):
	redirect_target = "core:reception_dashboard" if request.user.role == UserRole.RECEPTION else "core:admin_dashboard"
	if request.method == "POST":
		action = request.POST.get("action")
		gc_response = _handle_giftcard_admin_action(request, action, redirect_target)
		if gc_response is not None:
			return gc_response
		sc_response = _handle_single_class_admin_action(request, action, redirect_target)
		if sc_response is not None:
			return sc_response
		if action == "toggle_pm_trials":
			if request.user.role == UserRole.RECEPTION:
				messages.error(request, "Sólo los administradores pueden cambiar la configuración de clases de prueba PM.")
				return redirect("core:reception_dashboard")
			current_val = SystemSetting.get_setting("allow_pm_trial_classes", "false").lower() == "true"
			new_val = "false" if current_val else "true"
			SystemSetting.set_setting("allow_pm_trial_classes", new_val)
			msg = "Las clases de prueba en horario PM ahora están HABILITADAS." if new_val == "true" else "Las clases de prueba en horario PM ahora están BLOQUEADAS."
			messages.success(request, msg)
			return redirect(redirect_target)

		if action in {"confirm_plan", "reject_plan"}:
			try:
				plan_request_id = int(request.POST.get("plan_request_id") or "")
			except (TypeError, ValueError):
				plan_request_id = None
			if not plan_request_id:
				messages.error(request, "No encontramos la solicitud seleccionada.")
				return redirect(redirect_target)
			try:
				with transaction.atomic():
					plan_request = PlanRequest.objects.select_for_update().get(pk=plan_request_id)
					if action == "confirm_plan":
						plan_request.estado = PlanRequestStatus.CONFIRMED
						plan_request.save(update_fields=["estado", "updated_at"])
						_log_admin_action(
							request.user,
							AdminActionType.PLAN_CONFIRMED,
							target_user=plan_request.user,
							plan_request=plan_request,
							details=f"{plan_request.plan.nombre} · {plan_request.get_periodo_display()}",
						)
						from .emails import send_plan_confirmed_email
						send_plan_confirmed_email(
							email=plan_request.user.email,
							full_name=plan_request.user.get_full_name() or plan_request.user.email,
							plan_name=plan_request.plan.nombre,
							period_label=plan_request.get_periodo_display(),
						)
						messages.success(request, "La solicitud fue confirmada y el plan quedó vigente.")
					else:
						plan_request.estado = PlanRequestStatus.REJECTED
						plan_request.save(update_fields=["estado", "updated_at"])
						_log_admin_action(
							request.user,
							AdminActionType.PLAN_REJECTED,
							target_user=plan_request.user,
							plan_request=plan_request,
							details=f"{plan_request.plan.nombre} · {plan_request.get_periodo_display()}",
						)
						messages.success(request, "La solicitud fue rechazada.")
			except PlanRequest.DoesNotExist:
				messages.error(request, "No encontramos la solicitud seleccionada.")
			return redirect(redirect_target)

		if action == "add_bonus_classes":
			email = (request.POST.get("student_email") or "").strip().lower()
			motivo = (request.POST.get("motivo") or "").strip() or None
			try:
				cantidad = int(request.POST.get("cantidad") or "0")
			except (TypeError, ValueError):
				cantidad = 0
			if not email or cantidad == 0:
				messages.error(request, "Ingresa el correo de la alumna y una cantidad válida distinta de 0.")
				return redirect(redirect_target)
			student = User.objects.filter(email__iexact=email).first()
			if student is None:
				messages.error(request, "No encontramos una alumna con ese correo.")
				return redirect(redirect_target)
			active_plan = _get_active_plan_request(student)
			if active_plan is None:
				messages.error(request, "La alumna no tiene un plan vigente confirmado.")
				return redirect(redirect_target)
			adjustment = ClassCreditAdjustment.objects.create(
				user=student,
				plan_request=active_plan,
				cantidad=cantidad,
				motivo=motivo,
			)
			if cantidad > 0:
				detail_str = f"+{cantidad} clases"
				success_msg = f"Se agregaron {cantidad} clases adicionales a la cuenta de la alumna."
			else:
				detail_str = f"{cantidad} clases"
				success_msg = f"Se descontaron {abs(cantidad)} clases de la cuenta de la alumna."
			_log_admin_action(
				request.user,
				AdminActionType.BONUS_CLASSES_ADDED,
				target_user=student,
				plan_request=active_plan,
				details=detail_str,
			)
			messages.success(request, success_msg)
			return redirect(redirect_target)

		if action == "cancel_student_plan":
			email = (request.POST.get("student_email") or "").strip().lower()
			if not email:
				messages.error(request, "Ingresa el correo de la alumna.")
				return redirect(redirect_target)
			student = User.objects.filter(email__iexact=email).first()
			if student is None:
				messages.error(request, "No encontramos una alumna con ese correo.")
				return redirect(redirect_target)
			active_plan = _get_active_plan_request(student)
			if active_plan is None:
				messages.error(request, "La alumna no tiene un plan activo para cancelar.")
				return redirect(redirect_target)
			active_plan.estado = PlanRequestStatus.REJECTED
			active_plan.save(update_fields=["estado", "updated_at"])
			_log_admin_action(
				request.user,
				AdminActionType.PLAN_REJECTED,
				target_user=student,
				plan_request=active_plan,
				details=f"Plan cancelado manualmente por recepción para {student.email}",
			)
			messages.success(request, f"El plan de {student.get_full_name() or student.email} fue cancelado exitosamente.")
			return redirect(redirect_target)

	sede_filter = (request.GET.get("sede") or "all").strip().lower()
	if sede_filter not in {"all", "puente_alto", "san_miguel"}:
		sede_filter = "all"

	pending_plan_qs = PlanRequest.objects.filter(estado__in=(PlanRequestStatus.PENDING, PlanRequestStatus.UNDER_REVIEW)).select_related("user", "plan")
	recent_confirmed_qs = PlanRequest.objects.filter(estado=PlanRequestStatus.CONFIRMED).select_related("user", "plan")
	if sede_filter != "all":
		pending_plan_qs = pending_plan_qs.filter(user__sede_preferencia=sede_filter)
		recent_confirmed_qs = recent_confirmed_qs.filter(user__sede_preferencia=sede_filter)

	pending_plan_requests = list(pending_plan_qs.order_by("-created_at")[:25])
	recent_confirmed_plans = list(recent_confirmed_qs.order_by("-created_at")[:10])
	student_search_query = (request.GET.get("student_search") or "").strip()
	approved_students_search_results = []
	if student_search_query:
		matching_users = User.objects.filter(
			models.Q(nombre__icontains=student_search_query) |
			models.Q(apellido__icontains=student_search_query) |
			models.Q(email__icontains=student_search_query) |
			models.Q(rut__icontains=student_search_query)
		)
		confirmed_requests = list(
			PlanRequest.objects.filter(user__in=matching_users, estado=PlanRequestStatus.CONFIRMED)
			.select_related("user", "plan")
			.order_by("-updated_at")[:20]
		)
		logs_by_plan = {
			log.plan_request_id: log.actor
			for log in AdminActionLog.objects.filter(
				action_type=AdminActionType.PLAN_CONFIRMED,
				plan_request__in=confirmed_requests
			).select_related("actor")
		}
		now = timezone.now()
		for req in confirmed_requests:
			approver = logs_by_plan.get(req.id)
			approver_name = (approver.get_full_name() or approver.email) if approver else "Administración"
			valid_until = _get_plan_valid_until(req)
			total_limit = _get_plan_total_class_limit(req)
			bonus_count = _get_plan_bonus_class_count(req.user, req)
			used_count = _get_plan_used_class_count(req.user, req)
			total_capacity = total_limit + bonus_count
			remaining_count = max(total_capacity - used_count, 0)
			is_expired = valid_until <= now

			approved_students_search_results.append({
				"student": req.user,
				"plan": req.plan,
				"periodo_display": req.get_periodo_display(),
				"approved_at": req.updated_at,
				"approver": approver_name,
				"valid_until": valid_until,
				"total_capacity": total_capacity,
				"used_count": used_count,
				"remaining_count": remaining_count,
				"is_expired": is_expired,
			})

	selected_month_raw = request.GET.get("month") or request.POST.get("month")
	selected_month_raw = (selected_month_raw or "").strip()
	try:
		selected_month = datetime.strptime(f"{selected_month_raw}-01", "%Y-%m-%d").date().replace(day=1)
	except ValueError:
		selected_month = timezone.localdate().replace(day=1)

	recent_adjustments = list(
		ClassCreditAdjustment.objects.select_related("user", "plan_request")
		.order_by("-created_at")[:20]
	)

	_maybe_process_email_queue_opportunistically()
	pending_giftcards = list(
		GiftcardOrder.objects.select_related("plan", "coupon")
		.filter(estado=GiftcardOrderStatus.PENDING)
		.order_by("-created_at")
	)
	recent_giftcards = list(
		GiftcardOrder.objects.select_related("plan", "coupon", "approved_by", "redeemed_by")
		.exclude(estado=GiftcardOrderStatus.PENDING)
		.order_by("-updated_at")[:20]
	)
	email_quota_snapshot = _get_cached_email_quota_snapshot()
	dec_start = timezone.make_aware(datetime(2026, 12, 1, 0, 0))
	pending_single_class_bookings = list(
		SingleClassBooking.objects.select_related("class_session")
		.filter(
			estado=SingleClassBookingStatus.PENDING,
			class_session__starts_at__gte=dec_start,
		)
		.order_by("class_session__starts_at", "-created_at")
	)
	for _sc_booking in pending_single_class_bookings:
		_sc_booking.local_starts_at = _get_session_local_datetime(_sc_booking.class_session.starts_at)
		_sc_booking.local_ends_at = _get_session_local_datetime(_sc_booking.class_session.ends_at)
	recent_confirmed_single_classes = list(
		SingleClassBooking.objects.select_related("class_session")
		.filter(estado=SingleClassBookingStatus.CONFIRMED)
		.order_by("-updated_at")[:12]
	)

	context = {
		"selected_month": selected_month,
		"pending_plan_requests": pending_plan_requests,
		"pending_single_class_bookings": pending_single_class_bookings,
		"recent_confirmed_single_classes": recent_confirmed_single_classes,
		"pending_giftcards": pending_giftcards,
		"recent_giftcards": recent_giftcards,
		"email_quota_snapshot": email_quota_snapshot,
		"recent_confirmed_plans": recent_confirmed_plans,
		"recent_adjustments": recent_adjustments,
		"student_search_query": student_search_query,
		"approved_students_search_results": approved_students_search_results,
		"allow_pm_trial_classes": SystemSetting.get_setting("allow_pm_trial_classes", "false").lower() == "true",
	}
	context.update(_build_admin_overview_context(selected_month=selected_month))
	return render(request, "core/dashboards/reception.html", context)


@login_required
@reception_required
def admin_schedule_view(request):
	import json
	sede = _normalize_sede(request.GET.get("sede") or request.POST.get("sede") or "puente_alto")
	admin_schedule_url = f"{reverse('core:admin_schedule')}?sede={sede}"
	today = timezone.localdate()
	week_start_date = _get_calendar_navigation_start_date(today)
	_ensure_schedule_sessions(week_start_date, DISPLAY_SCHEDULE_DAYS, sede=sede)
	window_start = _to_session_storage_datetime(_combine_local_datetime(week_start_date, time(0, 0)))
	window_end = _to_session_storage_datetime(_combine_local_datetime(week_start_date + timedelta(days=DISPLAY_SCHEDULE_DAYS), time(0, 0)))

	if request.method == "POST":
		action = request.POST.get("action")
		if action == "admin_book_user":
			email = (request.POST.get("user_email") or "").strip().lower()
			nota = (request.POST.get("nota") or "").strip() or None
			try:
				session_id = int(request.POST.get("session_id") or "")
			except (TypeError, ValueError):
				session_id = None
			if not email or session_id is None:
				messages.error(request, "Ingresa un correo y una clase válidos.")
				return redirect("core:admin_schedule")
			if not nota:
				messages.error(request, "Debes agregar una nota necesaria para agendar.")
				return redirect("core:admin_schedule")
			student = User.objects.filter(email__iexact=email).first()
			try:
				with transaction.atomic():
					class_session = ClassSession.objects.select_for_update().get(pk=session_id)
					current_occupancy = ClassReservation.objects.filter(class_session=class_session).count() + SingleClassBooking.objects.filter(
						class_session=class_session,
						estado__in=ACTIVE_SINGLE_CLASS_STATUSES,
					).count()
					if current_occupancy >= class_session.capacidad_maxima:
						messages.error(request, "Este bloque ya completó sus cupos.")
						return redirect("core:admin_schedule")

					if student is not None:
						if class_session.is_blocked:
							active_plan = _get_active_plan_request(student)
							if active_plan is None:
								messages.error(request, class_session.blocked_reason or "La clase está bloqueada por falta de agendamiento.")
								return redirect("core:admin_schedule")
							else:
								nota = f"[Agendada en clase bloqueada con plan vendido] {nota or ''}".strip()
						if ClassReservation.objects.filter(class_session=class_session, user=student).exists():
							messages.info(request, "La usuaria ya está agendada en esta clase.")
							return redirect("core:admin_schedule")
						reservation = ClassReservation.objects.create(class_session=class_session, user=student, nota=nota)
						_log_admin_action(
							request.user,
							AdminActionType.CLASS_BOOKED,
							target_user=student,
							class_session=class_session,
							details=f"Reserva manual #{reservation.id}: {nota}",
						)
						active_plan_req = _get_active_plan_request(student)
						if active_plan_req is not None:
							try:
								allowed_total = _get_plan_total_class_limit(active_plan_req) + _get_plan_bonus_class_count(student, active_plan_req)
								used_total = _get_plan_used_class_count(student, active_plan_req)
								if (allowed_total - used_total) == 1:
									if GiftcardOrder.objects.filter(redeemed_plan_request=active_plan_req).exists():
										send_giftcard_last_class_email(
											email=student.email,
											full_name=student.get_full_name() or student.email,
											plan_name=active_plan_req.plan.nombre,
										)
									else:
										from .emails import send_plan_renewal_reminder_email
										payment_link = (
											active_plan_req.plan.link_pago_mensual if active_plan_req.periodo == PlanBillingPeriod.MONTHLY else
											active_plan_req.plan.link_pago_trimestral if active_plan_req.periodo == PlanBillingPeriod.QUARTERLY else
											active_plan_req.plan.link_pago_semestral if active_plan_req.periodo == PlanBillingPeriod.SEMESTER else
											active_plan_req.plan.link_pago
										)
										send_plan_renewal_reminder_email(
											email=student.email,
											full_name=student.get_full_name() or student.email,
											plan_name=active_plan_req.plan.nombre,
											period_label=active_plan_req.get_periodo_display(),
											payment_link=payment_link,
										)
							except Exception:
								pass
						messages.success(request, "La usuaria quedó agendada en la clase.")
					else:
						if class_session.is_blocked:
							messages.error(request, class_session.blocked_reason or "La clase está bloqueada por falta de agendamiento.")
							return redirect("core:admin_schedule")
						if SingleClassBooking.objects.filter(
							class_session=class_session,
							email__iexact=email,
							estado__in=ACTIVE_SINGLE_CLASS_STATUSES,
						).exists():
							messages.info(request, "Ese correo ya está agendado en esta clase.")
							return redirect("core:admin_schedule")
						nombre_local = email.split("@")[0][:100] or "Cupo"
						booking = SingleClassBooking.objects.create(
							class_session=class_session,
							nombre=nombre_local,
							rut="99999999-9",
							email=email,
							telefono="000000000",
							notas=nota,
							metodo_pago=PaymentMethod.IN_STUDIO,
							tipo_clase=SingleClassType.SUELTA,
							estado=SingleClassBookingStatus.CONFIRMED,
						)
						_log_admin_action(
							request.user,
							AdminActionType.CLASS_BOOKED,
							class_session=class_session,
							details=f"Reserva por correo (cupo bypass) #{booking.id} - {email}: {nota}",
						)
						messages.success(request, f"Cupo apartado exitosamente para {email}.")
			except ClassSession.DoesNotExist:
				messages.error(request, "No encontramos la clase seleccionada.")
			except IntegrityError:
				messages.error(request, "No fue posible completar la reserva debido a un conflicto. Intenta nuevamente.")
			except Exception as exc:
				messages.error(request, f"Ocurrió un error al agendar la usuaria: {str(exc)}")
			return redirect("core:admin_schedule")

		if action in {"block_class", "unblock_class", "block_spots", "unblock_all_spots"}:
			try:
				session_id = int(request.POST.get("session_id") or "")
			except (TypeError, ValueError):
				session_id = None
			if session_id is None:
				messages.error(request, "No encontramos la clase seleccionada.")
				return redirect("core:admin_schedule")
			try:
				with transaction.atomic():
					class_session = ClassSession.objects.select_for_update().get(pk=session_id)
					if action == "block_spots":
						if class_session.is_blocked:
							messages.error(request, "Esta clase ya está completamente bloqueada.")
							return redirect("core:admin_schedule")
						try:
							num_spots = int(request.POST.get("num_spots") or "1")
						except (TypeError, ValueError):
							num_spots = 1
						if num_spots < 1:
							messages.error(request, "Debes indicar al menos 1 cupo para bloquear.")
							return redirect("core:admin_schedule")

						current_occupancy = (
							ClassReservation.objects.filter(class_session=class_session).count()
							+ SingleClassBooking.objects.filter(
								class_session=class_session,
								estado__in=ACTIVE_SINGLE_CLASS_STATUSES,
							).count()
						)
						available_spots = max(class_session.capacidad_maxima - current_occupancy, 0)
						if available_spots <= 0:
							messages.error(request, "Este bloque ya completó todos sus cupos y no tiene espacios disponibles para bloquear.")
							return redirect("core:admin_schedule")
						if num_spots > available_spots:
							messages.error(request, f"Solo puedes bloquear hasta {available_spots} cupos en esta clase.")
							return redirect("core:admin_schedule")

						contacto = (request.POST.get("contacto") or "").strip()
						nota_bloqueo = (request.POST.get("nota_bloqueo") or "").strip()
						timestamp = int(timezone.now().timestamp())
						for i in range(1, num_spots + 1):
							label_num = f" #{i}" if num_spots > 1 else ""
							spot_name = f"Cupo Bloqueado{label_num}"
							if contacto:
								spot_name = f"Cupo: {contacto}{label_num}"
							notas_full = nota_bloqueo or "Bloqueado por administración para gente específica"
							if contacto and contacto not in notas_full:
								notas_full = f"{notas_full} (Contacto: {contacto})"

							SingleClassBooking.objects.create(
								class_session=class_session,
								nombre=spot_name[:100],
								apellido="",
								rut="99999999-9",
								email=f"bloqueo_{class_session.id}_{timestamp}_{i}@cima.local",
								telefono="",
								notas=notas_full,
								metodo_pago=PaymentMethod.IN_STUDIO,
								tipo_clase=SingleClassType.BLOQUEO,
								estado=SingleClassBookingStatus.CONFIRMED,
							)

						_log_admin_action(
							request.user,
							AdminActionType.CLASS_BLOCKED,
							class_session=class_session,
							details=f"Se bloquearon {num_spots} cupo(s) para gente específica. {nota_bloqueo or ''}".strip(),
						)
						messages.success(request, f"Se bloquearon exitosamente {num_spots} cupo{'s' if num_spots > 1 else ''} en la clase.")

					elif action == "unblock_all_spots":
						blocked_bookings = SingleClassBooking.objects.select_for_update().filter(
							class_session=class_session,
						).filter(
							models.Q(tipo_clase=SingleClassType.BLOQUEO)
							| models.Q(tipo_clase="bloqueo")
							| models.Q(email__startswith="bloqueo_")
							| models.Q(nombre__icontains="cupo bloqueado")
						)
						deleted_count = blocked_bookings.count()
						if deleted_count > 0:
							blocked_bookings.delete()
							_log_admin_action(
								request.user,
								AdminActionType.CLASS_UNBLOCKED,
								class_session=class_session,
								details=f"Se liberaron todos los {deleted_count} cupos bloqueados por administración.",
							)
							messages.success(request, f"Se liberaron exitosamente los {deleted_count} cupos bloqueados.")
						else:
							messages.info(request, "No hay cupos bloqueados en esta clase.")

					elif action == "block_class":
						blocked_reason = (request.POST.get("blocked_reason") or "").strip() or None
						class_session.is_blocked = True
						class_session.blocked_reason = blocked_reason or "Bloqueada por falta de agendamiento"
						class_session.save(update_fields=["is_blocked", "blocked_reason", "updated_at"])
						_log_admin_action(
							request.user,
							AdminActionType.CLASS_BLOCKED,
							class_session=class_session,
							details=class_session.blocked_reason,
						)
						messages.success(request, "La clase fue bloqueada completamente.")

					else:  # unblock_class
						class_session.is_blocked = False
						class_session.blocked_reason = None
						class_session.save(update_fields=["is_blocked", "blocked_reason", "updated_at"])
						_log_admin_action(
							request.user,
							AdminActionType.CLASS_UNBLOCKED,
							class_session=class_session,
							details="Bloque liberado por administración.",
						)
						messages.success(request, "La clase fue desbloqueada.")
			except ClassSession.DoesNotExist:
				messages.error(request, "No encontramos la clase seleccionada.")
			return redirect(admin_schedule_url)

	sessions = list(ClassSession.objects.filter(sede=sede, starts_at__gte=window_start, starts_at__lt=window_end).order_by("starts_at"))
	capacity_maps = _get_capacity_maps(sessions)
	teachers = _get_cached_teachers()
	years_months = set((_get_session_local_datetime(s.starts_at).year, _get_session_local_datetime(s.starts_at).month) for s in sessions)
	q = models.Q()
	for y, m in years_months:
		q |= models.Q(year=y, month=m)
	monthly_shifts = list(TeacherMonthlyShift.objects.filter(q).select_related("teacher")) if years_months else []
	attendance_records = list(
		ClassAttendance.objects.filter(class_session__in=sessions, present=True).select_related("user", "teacher")
	)
	attendance_by_session = defaultdict(list)
	for record in attendance_records:
		attendance_by_session[record.class_session_id].append(record)

	schedule_days = []
	for session in sessions:
		local_start = _get_session_local_datetime(session.starts_at)
		local_end = _get_session_local_datetime(session.ends_at)
		reservation_count = capacity_maps["total_by_session"][session.id]
		if not _is_valid_schedule_slot(local_start, local_end, sede=session.sede) and reservation_count == 0:
			continue
		day_key = local_start.date()
		if not schedule_days or schedule_days[-1]["date"] != day_key:
			schedule_days.append(
				{
					"date": day_key,
					"weekday": _get_spanish_weekday(local_start),
					"slots": [],
				}
			)
		student_reservations = capacity_maps["student_by_session"][session.id]
		single_bookings = capacity_maps["single_class_by_session"][session.id]
		present_records = attendance_by_session[session.id]
		reservation_count = capacity_maps["total_by_session"][session.id]
		total_capacity = session.capacidad_maxima or 0

		attendees = []
		for r in student_reservations:
			attendees.append({
				"id": r.id,
				"type": "regular",
				"name": r.user.get_full_name() or r.user.email,
				"email": r.user.email,
				"telefono": getattr(r.user, "telefono", "") or "",
				"is_blocked_spot": False,
				"nota": r.nota or "",
			})
		blocked_spots_count = 0
		student_display_names = [reservation.user.get_full_name() or reservation.user.email for reservation in student_reservations]
		for b in single_bookings:
			is_blocked_spot = (
				getattr(b, "tipo_clase", "") == "bloqueo"
				or getattr(b, "tipo_clase", "") == SingleClassType.BLOQUEO
				or "cupo bloqueado" in (b.nombre or "").lower()
				or (b.email or "").startswith("bloqueo_")
			)
			if is_blocked_spot:
				blocked_spots_count += 1
				tipo_label = "Cupo Bloqueado"
				student_display_names.append(f"🔒 {b.nombre}")
			elif getattr(b, "tipo_clase", "prueba") == "prueba":
				tipo_label = "Clase de Prueba ($5.000)"
				student_display_names.append(f"{b.nombre} {b.apellido or ''} (Prueba)".strip())
			else:
				tipo_label = "Clase Suelta ($9.990)"
				student_display_names.append(f"{b.nombre} {b.apellido or ''} (Clase Suelta)".strip())

			attendees.append({
				"id": b.id,
				"type": "blocked" if is_blocked_spot else "single",
				"name": f"{b.nombre} {b.apellido or ''}".strip(),
				"email": "" if is_blocked_spot else b.email,
				"telefono": getattr(b, "telefono", "") or "",
				"estado": b.estado,
				"tipo_clase": getattr(b, "tipo_clase", "prueba"),
				"tipo_label": tipo_label,
				"comprobante_url": b.comprobante_url if not is_blocked_spot else None,
				"is_blocked_spot": is_blocked_spot,
				"nota": getattr(b, "notas", "") or "",
			})

		schedule_days[-1]["slots"].append(
			{
				"session": session,
				"starts_at_local": local_start,
				"ends_at_local": local_end,
				"date_label": _get_spanish_date_label(local_start),
				"time_label": f"{local_start.strftime('%H:%M')} - {local_end.strftime('%H:%M')}",
				"reservation_count": reservation_count,
				"attendance_count": len(present_records),
				"attendance_rate": (len(present_records) / reservation_count) if reservation_count else 0,
				"capacity_left": max(total_capacity - reservation_count, 0),
				"blocked_spots_count": blocked_spots_count,
				"student_names": student_display_names,
				"present_names": [record.user.get_full_name() or record.user.email for record in present_records],
				"teacher_label": _get_teacher_display_for_session(session, teachers=teachers, monthly_shifts=monthly_shifts),
				"is_blocked": session.is_blocked,
				"blocked_reason": _get_display_blocked_reason(session),
				"time_key": local_start.strftime("%H:%M"),
				"attendees_json": json.dumps(attendees),
			}
		)

	calendar_weeks = _build_calendar_weeks(schedule_days)
	visible_sessions = []
	for day in schedule_days:
		for slot in day["slots"]:
			visible_sessions.append(slot["session"])
	
	total_sessions_count = len(visible_sessions)
	blocked_sessions_count = sum(1 for s in visible_sessions if s.is_blocked)

	show_teacher_view = (request.GET.get("teacher_view") or "").strip().lower() in {"1", "true", "on", "yes", "si", "s"}
	admin_teacher_view_context = {}
	if show_teacher_view:
		selected_session_id = request.GET.get("session") or request.POST.get("session_id")
		try:
			selected_session_id = int(selected_session_id) if selected_session_id else None
		except (TypeError, ValueError):
			selected_session_id = None
		selected_month_raw = (request.GET.get("month") or "").strip()
		try:
			selected_month = datetime.strptime(f"{selected_month_raw}-01", "%Y-%m-%d").date().replace(day=1)
		except ValueError:
			selected_month = timezone.localdate().replace(day=1)

		today = timezone.localdate()
		_ensure_schedule_sessions(today, TEACHER_DASHBOARD_DAYS, sede=sede)
		window_start = _to_session_storage_datetime(_combine_local_datetime(today, time(0, 0)))
		window_end = _to_session_storage_datetime(
			_combine_local_datetime(today + timedelta(days=TEACHER_DASHBOARD_DAYS), time(0, 0))
		)
		selected_month_start = selected_month.replace(day=1)
		selected_month_str = f"{selected_month_start.year}-{selected_month_start.month:02d}"

		end_date = today + timedelta(days=TEACHER_DASHBOARD_DAYS)
		year_month_pairs = []
		month_cursor = today.replace(day=1)
		last_month = end_date.replace(day=1)
		while month_cursor <= last_month:
			year_month_pairs.append((month_cursor.year, month_cursor.month))
			month_cursor = _add_months(_combine_local_datetime(month_cursor, time(0, 0)), 1).date()

		selected_shift_kinds = [
			TeacherShiftKind.AM,
			TeacherShiftKind.PM,
			TeacherShiftKind.SATURDAY,
		]
		monthly_shift_set = {(y, m, k) for (y, m) in year_month_pairs for k in selected_shift_kinds}
		sessions = list(
			ClassSession.objects.filter(sede=sede, starts_at__gte=window_start, starts_at__lt=window_end).order_by("starts_at")
		)
		teacher_placeholder = request.user
		capacity_maps = _get_capacity_maps(sessions)
		attendance_records = list(
			ClassAttendance.objects.filter(class_session__in=sessions).select_related("user", "teacher")
		)
		attendance_by_session_user = {
			(record.class_session_id, record.user_id): record
			for record in attendance_records
		}
		notes_by_session = {
			note.class_session_id: note
			for note in TeacherSessionNote.objects.filter(class_session__in=sessions)
		}
		vista_days = []
		for session in sessions:
			local_start = _get_session_local_datetime(session.starts_at)
			local_end = _get_session_local_datetime(session.ends_at)
			if not _is_valid_schedule_slot(local_start, local_end, sede=session.sede):
				continue
			day_key = local_start.date()
			if not vista_days or vista_days[-1]["date"] != day_key:
				vista_days.append(
					{
						"date": day_key,
						"weekday": _get_spanish_weekday(local_start),
						"slots": [],
					}
				)
			student_reservations = capacity_maps["student_by_session"][session.id]
			single_bookings = capacity_maps["single_class_by_session"][session.id]
			present_count = sum(
				1
				for reservation in student_reservations
				if attendance_by_session_user.get((session.id, reservation.user_id))
				and attendance_by_session_user[(session.id, reservation.user_id)].present
			) + sum(
				1
				for booking in single_bookings
				if getattr(booking, "asistio", False)
			)
			attendees_list = []
			for reservation in student_reservations:
				attendance_record = attendance_by_session_user.get((session.id, reservation.user_id))
				attendees_list.append({
					"type": "Reserva",
					"name": reservation.user.get_full_name() or reservation.user.email,
					"email": reservation.user.email,
					"telefono": getattr(reservation.user, "telefono", "") or "",
					"note": reservation.nota or "",
					"present": attendance_record.present if attendance_record is not None else False,
				})
			for booking in single_bookings:
				is_blocked_spot = (
					getattr(booking, "tipo_clase", "") == "bloqueo"
					or getattr(booking, "tipo_clase", "") == SingleClassType.BLOQUEO
					or "cupo bloqueado" in (booking.nombre or "").lower()
					or (booking.email or "").startswith("bloqueo_")
				)
				attendees_list.append({
					"type": "Cupo bloqueado" if is_blocked_spot else "Clase suelta",
					"name": f"{booking.nombre or ''} {booking.apellido or ''}".strip() or booking.email,
					"email": "" if is_blocked_spot else (booking.email or ""),
					"telefono": getattr(booking, "telefono", "") or "",
					"note": getattr(booking, "notas", None) or "",
					"present": getattr(booking, "asistio", False),
					"is_blocked_spot": is_blocked_spot,
				})
			vista_days[-1]["slots"].append(
				{
					"session": session,
					"date_label": _get_spanish_date_label(local_start),
					"time_label": f"{local_start.strftime('%H:%M')} - {local_end.strftime('%H:%M')}",
					"time_key": local_start.strftime("%H:%M"),
					"date": day_key,
					"starts_at_local": local_start,
					"ends_at_local": local_end,
					"student_count": len(student_reservations),
					"single_class_count": len(capacity_maps["single_class_by_session"][session.id]),
					"total_count": capacity_maps["total_by_session"][session.id],
					"attendance_present_count": present_count,
					"capacity_left": max(session.capacidad_maxima - capacity_maps["total_by_session"][session.id], 0),
					"is_selected": selected_session_id == session.id,
					"teacher_note_preview": (notes_by_session.get(session.id).note[:80] if notes_by_session.get(session.id) else ""),
					"session_id": session.id,
					"is_blocked": session.is_blocked,
					"blocked_reason": _get_display_blocked_reason(session),
					"attendees_list": attendees_list,
					"attendees_list_json": json.dumps(attendees_list, ensure_ascii=False, default=str),
				}
			)

		vista_calendar_weeks = _build_calendar_weeks(vista_days)
		selected_session = next((session for session in sessions if session.id == selected_session_id), None)
		if selected_session is None and sessions:
			selected_session = sessions[0]
		selected_attendance = []
		selected_note = None
		selected_stats = {}
		if selected_session is not None:
			selected_note = notes_by_session.get(selected_session.id)
			selected_reservations = capacity_maps["student_by_session"][selected_session.id]
			selected_user_ids = [reservation.user_id for reservation in selected_reservations]
			user_attendance_totals = defaultdict(lambda: {"present": 0, "records": 0})
			for record in ClassAttendance.objects.filter(user_id__in=selected_user_ids):
				user_attendance_totals[record.user_id]["records"] += 1
				if record.present:
					user_attendance_totals[record.user_id]["present"] += 1
			selected_stats = {
				"student_count": len(selected_reservations),
				"single_class_count": len(capacity_maps["single_class_by_session"][selected_session.id]),
				"capacity_left": max(
					selected_session.capacidad_maxima - capacity_maps["total_by_session"][selected_session.id],
					0,
				),
				"total_count": capacity_maps["total_by_session"][selected_session.id],
			}
			for reservation in selected_reservations:
				attendance_record = attendance_by_session_user.get((selected_session.id, reservation.user_id))
				attendance_totals = user_attendance_totals[reservation.user_id]
				selected_attendance.append(
					{
						"reservation": reservation,
						"user": reservation.user,
						"is_present": attendance_record.present if attendance_record is not None else False,
						"marked_at": _get_safe_local_datetime(attendance_record.marked_at).strftime("%d/%m/%Y %H:%M")
						if attendance_record is not None and _get_safe_local_datetime(attendance_record.marked_at) is not None
						else "",
						"attendance_present_total": attendance_totals["present"],
						"attendance_record_total": attendance_totals["records"],
					}
				)

		month_metrics = {
			"scheduled_shift_day_count": 0,
			"month_label": selected_month_start.strftime("%B %Y").capitalize(),
			"effective_hours_label": _format_minutes_label(0),
			"effective_cutoff_label": today.strftime("%d/%m/%Y"),
			"adjustment_minutes": 0,
			"adjustment_label": "",
			"classes_with_students_count": 0,
			"attendance_marked_count": 0,
			"unique_students_count": 0,
		}
		month_start = selected_month_start
		next_month = _add_months(_combine_local_datetime(month_start, time(0, 0)), 1).date()
		month_window_start = _to_session_storage_datetime(_combine_local_datetime(month_start, time(0, 0)))
		month_window_end = _to_session_storage_datetime(_combine_local_datetime(next_month, time(0, 0)))
		all_month_sessions = [
			s for s in sessions
			if (
				_get_session_local_datetime(s.starts_at).year == selected_month_start.year
				and _get_session_local_datetime(s.starts_at).month == selected_month_start.month
			)
		]
		if all_month_sessions:
			all_month_capacity = _get_capacity_maps(all_month_sessions)
			attendance_month_records = list(
				ClassAttendance.objects.filter(class_session__in=all_month_sessions)
			)
			classes_with_students = 0
			attendance_marked = 0
			unique_students = set()
			total_effective_minutes = 0
			for s in all_month_sessions:
				student_count = len(all_month_capacity["student_by_session"][s.id])
				single_count = len(all_month_capacity["single_class_by_session"][s.id])
				if student_count + single_count > 0:
					classes_with_students += 1
				local_start = _get_session_local_datetime(s.starts_at)
				local_end = _get_session_local_datetime(s.ends_at)
				if student_count + single_count > 0:
					total_effective_minutes += _get_counted_session_minutes(local_start, local_end)
				for res in all_month_capacity["student_by_session"][s.id]:
					unique_students.add(res.user_id)
					if attendance_by_session_user.get((s.id, res.user_id)) and attendance_by_session_user[(s.id, res.user_id)].present:
						attendance_marked += 1
				for bk in all_month_capacity["single_class_by_session"][s.id]:
					if getattr(bk, "asistio", False):
						attendance_marked += 1
			month_metrics.update({
				"classes_with_students_count": classes_with_students,
				"attendance_marked_count": attendance_marked,
				"unique_students_count": len(unique_students),
				"effective_hours_label": _format_minutes_label(total_effective_minutes),
			})

		admin_teacher_view_context = {
			"selected_month": selected_month,
			"teacher_selected_month": selected_month_str,
			"teacher_selected_month_label": selected_month_start.strftime("%B %Y").capitalize(),
			"teacher_selected_shift_kinds": selected_shift_kinds,
			"calendar_weeks": vista_calendar_weeks,
			"default_calendar_week_index": _get_default_calendar_week_index(
				vista_calendar_weeks,
				preferred_session_id=selected_session.id if selected_session else None,
			),
			"selected_teacher_session": selected_session,
			"selected_teacher_session_local_start": _get_session_local_datetime(selected_session.starts_at) if selected_session else None,
			"selected_teacher_session_local_end": _get_session_local_datetime(selected_session.ends_at) if selected_session else None,
			"selected_teacher_session_students": selected_attendance,
			"selected_teacher_session_single_bookings": capacity_maps["single_class_by_session"][selected_session.id] if selected_session else [],
			"selected_teacher_note": selected_note.note if selected_note else "",
			"selected_teacher_stats": selected_stats,
			"teacher_month_metrics": month_metrics,
			"teacher_shift_choices": TeacherShiftKind.choices,
			"profile_photo_url": None,
		}

	return render(
		request,
		"core/dashboards/admin_schedule.html",
		{
			"calendar_weeks": calendar_weeks,
			"default_calendar_week_index": _get_default_calendar_week_index(calendar_weeks),
			"schedule_days": schedule_days,
			"blocked_sessions_count": blocked_sessions_count,
			"total_sessions_count": total_sessions_count,
			"show_teacher_view": show_teacher_view,
			"admin_teacher_view": admin_teacher_view_context,
			"admin_shift_choices": TeacherShiftKind.choices,
			"selected_sede": sede,
			"selected_sede_meta": _get_sede_meta(sede),
			"sede_list": [STUDIO_SEDES_META["puente_alto"], STUDIO_SEDES_META["san_miguel"]],
		},
	)


@login_required
@admin_required
def admin_plan_pricing_view(request):
	if request.method == "POST":
		action = request.POST.get("action")
		if action == "update_transfer_settings":
			active_account = request.POST.get("active_transfer_account", "principal").strip().lower()
			if active_account not in {"principal", "secundaria"}:
				active_account = "principal"
			SystemSetting.set_setting("active_transfer_account", active_account)

			# Principal details
			SystemSetting.set_setting("transfer_principal_nombre", (request.POST.get("principal_nombre") or "").strip())
			SystemSetting.set_setting("transfer_principal_rut", (request.POST.get("principal_rut") or "").strip())
			SystemSetting.set_setting("transfer_principal_banco", (request.POST.get("principal_banco") or "").strip())
			SystemSetting.set_setting("transfer_principal_tipo_cuenta", (request.POST.get("principal_tipo_cuenta") or "").strip())
			SystemSetting.set_setting("transfer_principal_numero_cuenta", (request.POST.get("principal_numero_cuenta") or "").strip())
			SystemSetting.set_setting("transfer_principal_email", (request.POST.get("principal_email") or "").strip())

			# Secundaria details
			SystemSetting.set_setting("transfer_secundaria_nombre", (request.POST.get("secundaria_nombre") or "").strip())
			SystemSetting.set_setting("transfer_secundaria_rut", (request.POST.get("secundaria_rut") or "").strip())
			SystemSetting.set_setting("transfer_secundaria_banco", (request.POST.get("secundaria_banco") or "").strip())
			SystemSetting.set_setting("transfer_secundaria_tipo_cuenta", (request.POST.get("secundaria_tipo_cuenta") or "").strip())
			SystemSetting.set_setting("transfer_secundaria_numero_cuenta", (request.POST.get("secundaria_numero_cuenta") or "").strip())
			SystemSetting.set_setting("transfer_secundaria_email", (request.POST.get("secundaria_email") or "").strip())

			_log_admin_action(
				request.user,
				AdminActionType.PLAN_PRICE_UPDATED,
				details=f"Cuentas de transferencia actualizadas. Cuenta activa: {active_account}",
			)
			acc_label = "Secundaria / Alternativa" if active_account == "secundaria" else "Principal"
			messages.success(request, f"Datos de transferencias actualizados exitosamente. Cuenta activa actual: {acc_label}.")
			return redirect("core:admin_plan_pricing")

		if action == "update_plan_prices":
			try:
				plan_id = int(request.POST.get("plan_id") or "")
			except (TypeError, ValueError):
				plan_id = None
			if plan_id is None:
				messages.error(request, "No encontramos el plan seleccionado.")
				return redirect("core:admin_plan_pricing")
			try:
				with transaction.atomic():
					plan = PlanCatalog.objects.select_for_update().get(pk=plan_id)
					plan.precio_mensual = int(request.POST.get("precio_mensual") or plan.precio_mensual)
					plan.precio_trimestral = int(request.POST.get("precio_trimestral") or plan.precio_trimestral)
					plan.precio_semestral = int(request.POST.get("precio_semestral") or plan.precio_semestral)
					if "link_pago" in request.POST:
						plan.link_pago = (request.POST.get("link_pago") or "").strip() or None
					if "link_pago_mensual" in request.POST:
						plan.link_pago_mensual = (request.POST.get("link_pago_mensual") or "").strip() or None
					if "link_pago_trimestral" in request.POST:
						plan.link_pago_trimestral = (request.POST.get("link_pago_trimestral") or "").strip() or None
					if "link_pago_semestral" in request.POST:
						plan.link_pago_semestral = (request.POST.get("link_pago_semestral") or "").strip() or None
					if "link_pago_prueba" in request.POST:
						plan.link_pago_prueba = (request.POST.get("link_pago_prueba") or "").strip() or None
					if "link_pago_suelta" in request.POST:
						plan.link_pago_suelta = (request.POST.get("link_pago_suelta") or "").strip() or None

					plan.save(update_fields=[
						"precio_mensual", "precio_trimestral", "precio_semestral",
						"link_pago", "link_pago_mensual", "link_pago_trimestral", "link_pago_semestral",
						"link_pago_prueba", "link_pago_suelta", "updated_at"
					])
					
					details_log = f"{plan.nombre}: ${plan.precio_mensual} / ${plan.precio_trimestral} / ${plan.precio_semestral}"
					_log_admin_action(
						request.user,
						AdminActionType.PLAN_PRICE_UPDATED,
						details=details_log,
					)
					messages.success(request, f"Los precios de {plan.nombre} fueron actualizados.")
			except (PlanCatalog.DoesNotExist, ValueError):
				messages.error(request, "No pudimos guardar los precios del plan.")
			return redirect("core:admin_plan_pricing")

	plans = list(PlanCatalog.objects.order_by("orden", "id"))
	context = {
		"plans": plans,
		"recent_price_updates": list(
			AdminActionLog.objects.filter(action_type=AdminActionType.PLAN_PRICE_UPDATED)
			.select_related("actor")
			.order_by("-created_at")[:12]
		),
	}
	context.update(_get_full_transfer_settings_context())
	return render(
		request,
		"core/dashboards/admin_plans.html",
		context,
	)


@login_required
@reception_required
def admin_remove_attendee(request):
	if request.method == "POST":
		session_id = request.POST.get("session_id")
		attendee_id = request.POST.get("attendee_id")
		attendee_type = request.POST.get("attendee_type")
		descontar_clase = request.POST.get("descontar_clase") == "1"

		if not session_id or not attendee_id or not attendee_type:
			messages.error(request, "Parámetros insuficientes.")
			return redirect("core:admin_schedule")

		try:
			session_id = int(session_id)
			attendee_id = int(attendee_id)
		except ValueError:
			messages.error(request, "Identificadores inválidos.")
			return redirect("core:admin_schedule")

		try:
			with transaction.atomic():
				class_session = ClassSession.objects.select_for_update().get(pk=session_id)
				if attendee_type == "regular":
					reservation = ClassReservation.objects.select_for_update().select_related("user").get(pk=attendee_id, class_session=class_session)
					user = reservation.user
					starts_at_local = _get_session_local_datetime(class_session.starts_at)
					starts_at_formatted = starts_at_local.strftime("%d/%m/%Y %H:%M")

					# If descontar_clase is True, they lose the class credit (remains deducted)
					if descontar_clase:
						active_plan_request = _get_active_plan_request(user)
						ClassCreditAdjustment.objects.create(
							user=user,
							plan_request=active_plan_request,
							cantidad=-1,
							motivo=f"Clase descontada tras ser removido/a de la clase del {starts_at_formatted} por administración."
						)
						messages.success(request, f"{user.get_full_name() or user.email} fue removida/o de la clase. La clase fue descontada de su plan.")
					else:
						messages.success(request, f"{user.get_full_name() or user.email} fue removida/o de la clase. La clase no fue descontada (crédito devuelto).")

					reservation.delete()

					_log_admin_action(
						request.user,
						AdminActionType.CLASS_REMOVED,
						target_user=user,
						class_session=class_session,
						details=f"Removida/o de la clase. Descontar clase: {'Sí' if descontar_clase else 'No'}"
					)

				elif attendee_type == "single":
					booking = SingleClassBooking.objects.select_for_update().get(pk=attendee_id, class_session=class_session)
					name = f"{booking.nombre} {booking.apellido or ''}".strip()
					is_blocked_spot = (
						getattr(booking, "tipo_clase", "") == "bloqueo"
						or getattr(booking, "tipo_clase", "") == SingleClassType.BLOQUEO
						or "cupo bloqueado" in (booking.nombre or "").lower()
						or (booking.email or "").startswith("bloqueo_")
					)
					booking.delete()
					if is_blocked_spot:
						messages.success(request, "El cupo bloqueado fue liberado exitosamente.")
						_log_admin_action(
							request.user,
							AdminActionType.CLASS_UNBLOCKED,
							class_session=class_session,
							details=f"Cupo bloqueado liberado por administración (#{attendee_id}).",
						)
					else:
						messages.success(request, f"Clase suelta de {name} fue removida de la clase.")
						_log_admin_action(
							request.user,
							AdminActionType.CLASS_REMOVED,
							class_session=class_session,
							details=f"Removida clase suelta de {name}."
						)
				else:
					messages.error(request, "Tipo de asistente desconocido.")

		except ClassSession.DoesNotExist:
			messages.error(request, "No se encontró la clase seleccionada.")
		except (ClassReservation.DoesNotExist, SingleClassBooking.DoesNotExist):
			messages.error(request, "No se encontró la reserva o clase suelta seleccionada.")
		except Exception as e:
			messages.error(request, f"Ocurrió un error: {str(e)}")

	return redirect("core:admin_schedule")


@login_required
@reception_required
def admin_confirm_single_class_payment(request):
	if request.method == "POST":
		session_id = request.POST.get("session_id")
		booking_id = request.POST.get("booking_id")

		if not session_id or not booking_id:
			messages.error(request, "Parámetros insuficientes.")
			return redirect("core:admin_schedule")

		try:
			session_id = int(session_id)
			booking_id = int(booking_id)
		except ValueError:
			messages.error(request, "Identificadores inválidos.")
			return redirect("core:admin_schedule")

		try:
			with transaction.atomic():
				booking = SingleClassBooking.objects.select_for_update().get(pk=booking_id, class_session_id=session_id)
				
				# Send confirmation email
				from .emails import send_single_class_confirmed_email
				class_type_name = "Clase de Prueba ($5.000)" if getattr(booking, "tipo_clase", "prueba") == "prueba" else "Clase Suelta ($9.990)"
				send_single_class_confirmed_email(
					booking.email,
					f"{booking.nombre} {booking.apellido or ''}".strip(),
					_format_session_label(booking.class_session),
					class_type_name=class_type_name,
				)
				
				if booking.estado == SingleClassBookingStatus.CONFIRMED:
					messages.success(request, f"Correo de confirmación reenviado a {booking.nombre}.")
				else:
					booking.estado = SingleClassBookingStatus.CONFIRMED
					booking.save(update_fields=["estado", "updated_at"])
					
					_log_admin_action(
						request.user,
						AdminActionType.CLASS_BOOKED,
						class_session=booking.class_session,
						details=f"Confirmada clase suelta de {booking.nombre} {booking.apellido or ''}.",
					)
					messages.success(request, f"Pago aprobado y correo de confirmación enviado a {booking.nombre}.")
		except SingleClassBooking.DoesNotExist:
			messages.error(request, "No se encontró la solicitud de clase suelta.")
		except Exception as e:
			messages.error(request, f"Ocurrió un error: {str(e)}")

	return redirect("core:admin_schedule")


def serve_media(request, path):
	import os
	from django.conf import settings
	from django.http import Http404, HttpResponse, JsonResponse
	from django.views.static import serve

	full_path = os.path.join(settings.MEDIA_ROOT, path)
	if os.path.exists(full_path) and os.path.isfile(full_path):
		return serve(request, path, document_root=settings.MEDIA_ROOT)

	ext = os.path.splitext(path)[1].lower()
	if ext in ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.pdf'):
		filename = os.path.basename(path)
		svg_content = f"""<svg xmlns="http://www.w3.org/2000/svg" width="700" height="450" viewBox="0 0 700 450">
  <rect width="700" height="450" fill="#F7F3EA"/>
  <rect x="24" y="24" width="652" height="402" rx="20" fill="#FFFFFF" stroke="#6F7A3E" stroke-width="2" stroke-dasharray="8 8"/>
  <circle cx="350" cy="130" r="45" fill="#F7F3EA" stroke="#6F7A3E" stroke-width="2"/>
  <text x="350" y="138" font-family="'Fraunces', Georgia, serif" font-size="30" font-weight="bold" fill="#3F5132" text-anchor="middle">📎</text>
  <text x="350" y="215" font-family="'Fraunces', Georgia, serif" font-size="22" font-weight="600" fill="#3F5132" text-anchor="middle">Comprobante de Producción</text>
  <text x="350" y="250" font-family="'Inter', sans-serif" font-size="14" fill="#6F7A3E" text-anchor="middle">El archivo no está presente en el almacenamiento local.</text>
  <rect x="100" y="275" width="500" height="36" rx="10" fill="#F7F3EA"/>
  <text x="350" y="298" font-family="monospace" font-size="12" fill="#212426" opacity="0.75" text-anchor="middle">Archivo: {filename}</text>
  <text x="350" y="355" font-family="'Inter', sans-serif" font-size="13" font-weight="600" fill="#3F5132" text-anchor="middle">✓ Los nuevos comprobantes que subas localmente se guardarán normalmente en media/</text>
</svg>"""
		return HttpResponse(svg_content, content_type="image/svg+xml")

	raise Http404(f"Media file {path} not found.")


def email_preview_renewal(request):
	from django.conf import settings
	if not settings.DEBUG:
		raise Http404()
	context = {
		"full_name": "Camila Pérez",
		"plan_name": "Plan AM",
		"period_label": "Exclusivo AM",
		"payment_link": "https://flow.cl/btn/cimapilates-am",
		"student_panel_url": f"{settings.SITE_URL}/dashboard/alumna/?open_plan=1#solicitud-plan",
		"site_url": settings.SITE_URL,
		"reply_to_email": settings.REPLY_TO_EMAIL,
	}
	return render(request, "emails/plan_renewal_reminder.html", context)


def email_preview_confirmed(request):
	from django.conf import settings
	if not settings.DEBUG:
		raise Http404()
	context = {
		"full_name": "Camila Pérez",
		"plan_name": "Plan AM",
		"period_label": "Exclusivo AM",
		"schedule_url": f"{settings.SITE_URL}/dashboard/alumna/#agenda",
		"site_url": settings.SITE_URL,
		"reply_to_email": settings.REPLY_TO_EMAIL,
	}
	return render(request, "emails/plan_confirmed.html", context)


def email_preview_benefit_coupon(request):
	from django.conf import settings
	if not settings.DEBUG:
		raise Http404()
	tipo = request.GET.get("tipo", "primera_clase_gratis")
	is_free_trial = (tipo != "descuento_10_plan")
	benefit_title = "Primera Clase de Prueba GRATIS" if is_free_trial else "10% de Descuento en cualquier Plan"
	action_url = (
		f"{settings.SITE_URL}/agenda/clase-suelta/?tipo=prueba"
		if is_free_trial
		else f"{settings.SITE_URL}/#planes"
	)
	context = {
		"full_name": "Valentina Soto",
		"coupon_code": "VN-826W-R7LD" if is_free_trial else "VN-XVE7-KBZA",
		"coupon_type": "primera_clase_gratis" if is_free_trial else "descuento_10_plan",
		"is_free_trial": is_free_trial,
		"benefit_title": benefit_title,
		"partner_name": "Style.plus x Cima.Pilates",
		"studio_partner": "Style.plus",
		"action_url": action_url,
		"site_url": settings.SITE_URL,
		"reply_to_email": settings.REPLY_TO_EMAIL,
	}
	return render(request, "emails/benefit_coupon.html", context)


def email_preview_student_styleplus(request):
	from django.conf import settings
	if not settings.DEBUG:
		raise Http404()
	reply_to = getattr(settings, "BENEFITS_REPLY_TO_EMAIL", "beneficios@cimapilates.cl")
	instagram_url = getattr(settings, "STYLEPLUS_INSTAGRAM_URL", "https://www.instagram.com/style.plus._/")
	context = {
		"full_name": "Camila Pérez",
		"student_email": "camila.perez@correo.cl",
		"coupon_code": "SP-9K4M-7X2W",
		"partner_name": "Style.plus x Cima.Pilates",
		"studio_partner": "Style.plus",
		"instagram_url": instagram_url,
		"site_url": settings.SITE_URL,
		"reply_to_email": reply_to,
	}
	return render(request, "emails/student_styleplus_benefit.html", context)


@beneficiary_required
def beneficiary_dashboard(request):
	ensure_coupon_pool(BenefitCouponType.FREE_TRIAL, target_count=COUPON_POOL_SIZE)
	ensure_coupon_pool(BenefitCouponType.DISCOUNT_10, target_count=COUPON_POOL_SIZE)

	validator_email = (request.GET.get("validar_correo") or "").strip().lower()
	validator_code = (request.GET.get("validar_codigo") or "").strip().upper()
	validated_student_coupon = None
	validator_searched = False

	if request.method == "POST":
		action = request.POST.get("action")
		if action == "check_student_coupon":
			validator_email = (request.POST.get("validator_email") or "").strip().lower()
			validator_code = (request.POST.get("validator_code") or "").strip().upper()
			validator_searched = True
			q = models.Q()
			if validator_email and validator_code:
				q = models.Q(email__iexact=validator_email, code__iexact=validator_code)
			elif validator_email:
				q = models.Q(email__iexact=validator_email)
			elif validator_code:
				q = models.Q(code__iexact=validator_code)
			if q:
				validated_student_coupon = StudentPartnerCoupon.objects.filter(q).first()
			if not validator_email and not validator_code:
				messages.error(request, "Ingresa el correo electrónico de la alumna o su código único (SP-XXXX-XXXX) para validar.")

		elif action == "redeem_student_coupon":
			coupon_id = request.POST.get("student_coupon_id")
			validator_email = (request.POST.get("validator_email") or "").strip().lower()
			validator_code = (request.POST.get("validator_code") or "").strip().upper()
			with transaction.atomic():
				target_coupon = None
				if coupon_id:
					try:
						target_coupon = StudentPartnerCoupon.objects.select_for_update().filter(pk=int(coupon_id)).first()
					except (TypeError, ValueError):
						target_coupon = None
				if target_coupon is None and (validator_email or validator_code):
					q = models.Q()
					if validator_email and validator_code:
						q = models.Q(email__iexact=validator_email, code__iexact=validator_code)
					elif validator_email:
						q = models.Q(email__iexact=validator_email)
					elif validator_code:
						q = models.Q(code__iexact=validator_code)
					target_coupon = StudentPartnerCoupon.objects.select_for_update().filter(q).first()

				if target_coupon is None:
					messages.error(request, "No se encontró ningún cupón de alumna asociado a ese correo o código.")
					return redirect("core:beneficiary_dashboard")

				if not target_coupon.is_active:
					used_label = target_coupon.used_at.strftime("%d/%m/%Y a las %H:%M") if target_coupon.used_at else "anteriormente"
					messages.error(
						request,
						f"El cupón {target_coupon.code} del correo {target_coupon.email} YA FUE UTILIZADO el {used_label} y se encuentra desactivado (1 solo uso por alumna).",
					)
					return redirect(f"{reverse('core:beneficiary_dashboard')}?validar_correo={target_coupon.email}#validador-alumnas")

				target_coupon.is_active = False
				target_coupon.used_at = timezone.now()
				target_coupon.validated_by = request.user
				target_coupon.save(update_fields=["is_active", "used_at", "validated_by"])

			messages.success(
				request,
				f"¡Cupón {target_coupon.code} de {target_coupon.nombre_alumna or target_coupon.email} ({target_coupon.email}) validado exitosamente! Se aplicó su 10% OFF en Style.plus y el código quedó apagado.",
			)
			return redirect(f"{reverse('core:beneficiary_dashboard')}?validar_correo={target_coupon.email}#validador-alumnas")

		elif action == "send_coupon":
			client_email = (request.POST.get("client_email") or "").strip().lower()
			client_name = (request.POST.get("client_name") or "").strip()
			coupon_type = (request.POST.get("coupon_type") or "").strip()
			specific_coupon_id = request.POST.get("coupon_id")

			if not client_email or coupon_type not in {BenefitCouponType.FREE_TRIAL, BenefitCouponType.DISCOUNT_10}:
				messages.error(request, "Por favor ingresa un correo electrónico válido y selecciona el tipo de beneficio.")
				return redirect("core:beneficiary_dashboard")

			benefit_label = "Primera Clase Gratis" if coupon_type == BenefitCouponType.FREE_TRIAL else "10% de Descuento en Plan"

			# Si es cupón de clase de prueba gratis, cruzar con la tabla de clases de prueba (correo y RUT si la usuaria existe)
			matched_user = User.objects.filter(email__iexact=client_email).first()
			client_rut = getattr(matched_user, "rut", None) if matched_user else None

			if coupon_type == BenefitCouponType.FREE_TRIAL:
				already_trial, _ = has_redeemed_trial_class(email=client_email, rut=client_rut)
				if already_trial:
					messages.error(
						request,
						f"La clienta ({client_email}) ya canjeó o tiene registrada su clase de prueba en Cima Pilates, por lo que no puede utilizar el cupón de Primera Clase Gratis (sí puedes enviarle el cupón de 10% OFF en planes).",
					)
					return redirect("core:beneficiary_dashboard")

			# Validar 1 cupón por persona/correo para cada tipo de beneficio
			if has_used_coupon_of_type(coupon_type, email=client_email, rut=client_rut, user=matched_user):
				messages.error(
					request,
					f"El correo {client_email} ya utilizó anteriormente un cupón de {benefit_label} (límite: 1 cupón de cada tipo por persona).",
				)
				return redirect("core:beneficiary_dashboard")

			already_sent = BenefitCoupon.objects.filter(
				coupon_type=coupon_type,
				sent_to_email__iexact=client_email,
			).first()
			if already_sent is not None:
				messages.error(
					request,
					f"Ya se envió anteriormente el cupón {already_sent.code} de {benefit_label} al correo {client_email} (máximo 1 por persona/correo para este beneficio).",
				)
				return redirect("core:beneficiary_dashboard")

			with transaction.atomic():
				coupon = None
				if specific_coupon_id:
					try:
						coupon = BenefitCoupon.objects.select_for_update().filter(
							pk=int(specific_coupon_id),
							coupon_type=coupon_type,
							is_active=True,
						).first()
					except (TypeError, ValueError):
						coupon = None

				if coupon is None:
					# Prefer an active coupon that hasn't been sent yet; fallback to any active coupon
					coupon = (
						BenefitCoupon.objects.select_for_update()
						.filter(coupon_type=coupon_type, is_active=True, sent_to_email__isnull=True)
						.order_by("created_at")
						.first()
					)
				if coupon is None:
					ensure_coupon_pool(coupon_type, target_count=COUPON_POOL_SIZE)
					coupon = (
						BenefitCoupon.objects.select_for_update()
						.filter(coupon_type=coupon_type, is_active=True)
						.order_by("-created_at")
						.first()
					)

				if coupon is None:
					messages.error(request, "No fue posible obtener un cupón disponible en este momento.")
					return redirect("core:beneficiary_dashboard")

				# Mark coupon as delivered/redeemed by salon and replenish pool of 30 active coupons
				coupon.sent_to_email = client_email
				coupon.sent_to_name = client_name or None
				coupon.sent_at = timezone.now()
				coupon.sent_by = request.user
				coupon.save(update_fields=["sent_to_email", "sent_to_name", "sent_at", "sent_by"])

				# Ensure we always keep 30 available unassigned coupons in the pool as well
				unassigned_active = BenefitCoupon.objects.filter(
					coupon_type=coupon_type,
					is_active=True,
					sent_to_email__isnull=True,
				).count()
				if unassigned_active < COUPON_POOL_SIZE:
					from .forms import generate_unique_coupon_code
					for _ in range(COUPON_POOL_SIZE - unassigned_active):
						BenefitCoupon.objects.create(
							code=generate_unique_coupon_code(),
							coupon_type=coupon_type,
							partner_name="Style.plus x Cima.Pilates",
							is_active=True,
						)

			send_benefit_coupon_email(
				email=client_email,
				full_name=client_name or client_email,
				coupon_code=coupon.code,
				coupon_type=coupon.coupon_type,
				partner_name="Style.plus x Cima.Pilates",
			)
			benefit_label = "Primera Clase Gratis" if coupon.coupon_type == BenefitCouponType.FREE_TRIAL else "10% de Descuento en Plan"
			messages.success(
				request,
				f"¡Cupón {coupon.code} ({benefit_label}) enviado exitosamente al correo {client_email}!",
			)
			return redirect("core:beneficiary_dashboard")

	free_trial_coupons = list(
		BenefitCoupon.objects.filter(
			coupon_type=BenefitCouponType.FREE_TRIAL,
			is_active=True,
			sent_to_email__isnull=True,
		).order_by("created_at")[:COUPON_POOL_SIZE]
	)
	discount_10_coupons = list(
		BenefitCoupon.objects.filter(
			coupon_type=BenefitCouponType.DISCOUNT_10,
			is_active=True,
			sent_to_email__isnull=True,
		).order_by("created_at")[:COUPON_POOL_SIZE]
	)
	sent_coupons = list(
		BenefitCoupon.objects.filter(sent_to_email__isnull=False)
		.order_by("-sent_at", "-created_at")[:50]
	)
	used_coupons = list(
		BenefitCoupon.objects.filter(is_active=False)
		.order_by("-used_at", "-created_at")[:50]
	)
	coupon_usage_logs = list(
		BenefitCouponUsage.objects.select_related("coupon")
		.order_by("-used_at")[:50]
	)
	if not validator_searched and (validator_email or validator_code):
		validator_searched = True
		q = models.Q()
		if validator_email and validator_code:
			q = models.Q(email__iexact=validator_email, code__iexact=validator_code)
		elif validator_email:
			q = models.Q(email__iexact=validator_email)
		elif validator_code:
			q = models.Q(code__iexact=validator_code)
		validated_student_coupon = StudentPartnerCoupon.objects.filter(q).first()

	used_student_styleplus_coupons = list(
		StudentPartnerCoupon.objects.filter(is_active=False)
		.order_by("-used_at", "-created_at")[:50]
	)

	context = {
		"partner_name": "Style.plus x Cima.Pilates",
		"studio_partner": "Style.plus",
		"free_trial_coupons": free_trial_coupons,
		"discount_10_coupons": discount_10_coupons,
		"free_trial_available_count": len(free_trial_coupons),
		"discount_10_available_count": len(discount_10_coupons),
		"sent_coupons": sent_coupons,
		"used_coupons": used_coupons,
		"coupon_usage_logs": coupon_usage_logs,
		"total_sent_count": BenefitCoupon.objects.filter(sent_to_email__isnull=False).count(),
		"total_used_count": BenefitCoupon.objects.filter(is_active=False).count(),
		"validator_email": validator_email,
		"validator_code": validator_code,
		"validator_searched": validator_searched,
		"validated_student_coupon": validated_student_coupon,
		"used_student_styleplus_coupons": used_student_styleplus_coupons,
	}
	return render(request, "core/dashboards/beneficiary.html", context)


def dev_switch_user(request):
	from django.conf import settings
	if not settings.DEBUG:
		raise Http404()
	from django.contrib.auth import login
	role = (request.GET.get("role", "profesor") or "profesor").strip().lower()
	if role == "recepcion":
		role = UserRole.RECEPTION
	user = User.objects.filter(role=role).first()
	if user:
		user.backend = "accounts.backends.EmailBackend"
		login(request, user)
		from urllib.parse import unquote
		sede_q = request.GET.get("sede", "").strip().lower()
		sede_suffix = f"?sede={sede_q}" if sede_q in STUDIO_SEDES_META else ""
		next_url = unquote(request.GET.get("next") or "")
		if next_url and next_url.startswith("/"):
			return redirect(next_url)
		if role in {"administrador", "recepcionista"}:
			return redirect(f"{reverse('core:admin_schedule')}{sede_suffix}")
		if role == UserRole.BENEFICIARY:
			return redirect("core:beneficiary_dashboard")
		if role == UserRole.STUDENT:
			if request.GET.get("open_plan") == "1":
				cupon_param = f"&cupon={request.GET.get('cupon')}" if request.GET.get("cupon") else ""
				return redirect(f"{reverse('core:student_dashboard')}?open_plan=1{cupon_param}")
			if sede_suffix:
				return redirect(f"{reverse('core:student_schedule')}{sede_suffix}")
			return redirect("core:student_dashboard")
		return redirect(f"{reverse('core:teacher_dashboard')}{sede_suffix}")
	return redirect("core:home")


def validate_plan_coupon_api(request):
	code = (request.GET.get("codigo") or request.POST.get("codigo") or "").strip().upper()
	if not code:
		return JsonResponse({"valid": False, "error": "Por favor ingresa un código de cupón."})

	# 1. Cupones de Style.plus (entregados a alumnas para canjear en Style.plus)
	if code.startswith("SP-") or StudentPartnerCoupon.objects.filter(code__iexact=code).exists():
		return JsonResponse({
			"valid": False,
			"error": "Este descuento corresponde para ser utilizado en Style.Plus.",
		})

	# 1.5 Cupones generales de Felices Fiestas (CIMA15, CIMA13, CIMA10 — máx 50 usos c/u, solo planes mensuales, hasta 15/01)
	is_promo, promo_info, promo_error = validate_holiday_promo_coupon(
		code,
		user=getattr(request, "user", None),
	)
	if is_promo:
		if promo_error:
			return JsonResponse({"valid": False, "error": promo_error})
		return JsonResponse({
			"valid": True,
			"discount_percent": promo_info["discount"],
			"monthly_only": True,
			"message": f"Cupón válido ({promo_info['discount']}% OFF en planes mensuales hasta el 15/01)",
		})

	# 2. Cupones de Primera Clase Gratis (solo aplican a agenda de clase suelta)
	free_trial_coupon = BenefitCoupon.objects.filter(
		code__iexact=code,
		coupon_type=BenefitCouponType.FREE_TRIAL,
	).first()
	if free_trial_coupon:
		return JsonResponse({
			"valid": False,
			"error": "Este cupón corresponde a una Primera Clase Gratis en Cima Pilates (no es aplicable para la compra de planes).",
		})

	# 3. Cupones de 10% de descuento en planes
	coupon = BenefitCoupon.objects.filter(
		code__iexact=code,
		coupon_type=BenefitCouponType.DISCOUNT_10,
	).first()

	if not coupon:
		return JsonResponse({
			"valid": False,
			"error": "El código de cupón ingresado no es válido o no existe.",
		})

	if not coupon.is_active:
		return JsonResponse({
			"valid": False,
			"error": "Este código de cupón ya fue utilizado y no se encuentra disponible.",
		})

	# 4. Validar si la persona ya usó un cupón de descuento en planes
	user = getattr(request, "user", None)
	if user and user.is_authenticated:
		if has_used_coupon_of_type(
			BenefitCouponType.DISCOUNT_10,
			email=getattr(user, "email", None),
			rut=getattr(user, "rut", None),
			user=user,
		):
			return JsonResponse({
				"valid": False,
				"error": "Ya has utilizado un cupón de 10% de descuento anteriormente. Solo se permite 1 cupón de descuento por persona.",
			})

	return JsonResponse({
		"valid": True,
		"message": "Cupón válido",
		"code": coupon.code,
		"discount_percentage": 10,
	})


def sede_landing_view(request, sede="puente_alto"):
	from django.conf import settings
	sede = _normalize_sede(sede)
	site_url = (getattr(settings, "SITE_URL", "") or request.build_absolute_uri("/")).rstrip("/")
	if sede == "san_miguel":
		context = {
			"sede_code": "san_miguel",
			"sede_schema_id": "sede-san-miguel",
			"schema_name": "Cima Pilates — Sede San Miguel",
			"sede_city": "San Miguel",
			"breadcrumb_label": "Pilates en San Miguel",
			"badge_label": "Nueva Sede San Miguel · Apertura Miércoles 09/12",
			"seo_title": "Pilates en San Miguel | Cima Pilates Reformer · Metro El Llano",
			"seo_description": "Clases de Pilates Reformer en San Miguel a pasos de Metro El Llano (Fernando Lazcano 1496-A, 2do Piso). Grupos reducidos de 5 personas por clase. Puertas Abiertas 09/12 al 12/12 con 1 clase gratis.",
			"seo_keywords": "Pilates en San Miguel, Pilates Reformer San Miguel, Pilates Metro El Llano, estudio pilates San Miguel, Cima Pilates San Miguel, clases pilates reformer San Miguel",
			"h1_title": "Pilates Reformer en San Miguel",
			"hero_paragraph": "Nuestro nuevo estudio boutique en San Miguel llega a pasos de Metro El Llano con 5 máquinas Reformer, grupos ultra reducidos de 5 personas por clase y atención personalizada. Además, puedes usar tu plan vigente tanto en San Miguel como en Puente Alto.",
			"street_address": "Fernando Lazcano 1496-A, 2do Piso",
			"metro_label": "Metro El Llano (Línea 2) · San Miguel",
			"capacity_headline": "5 personas por clase (5 Reformers)",
			"capacity_subtext": "Atención personalizada en grupos ultra reducidos · Apertura 09/12.",
			"hero_image": "img/hero-reformer.jpg",
			"canonical_url": f"{site_url}/pilates-san-miguel/",
			"opening_hours_json": json.dumps(["Mo,Fr 07:10-12:00", "Tu-Th 08:10-12:00", "Mo-Th 17:10-21:00", "Fr 16:10-21:00", "Sa 09:10-12:00"]),
			"schedule_lines": [
				{"label": "Mañana (AM)", "value": "Lunes y Viernes 07:10–12:00 hrs · Martes, Miércoles y Jueves 08:10–12:00 hrs"},
				{"label": "Tarde (PM)", "value": "Lunes a Jueves 17:10–21:00 hrs · Viernes 16:10–21:00 hrs"},
				{"label": "Sábado", "value": "09:10–12:00 hrs"},
			],
			"other_sede_name": "Pilates en Puente Alto",
			"other_sede_url": reverse("core:sede_puente_alto"),
			"faqs": [
				{
					"q": "¿Dónde queda Cima Pilates en San Miguel y cómo llegar en Metro?",
					"a": "Estamos ubicados en Fernando Lazcano 1496-A, 2do Piso, comuna de San Miguel, a pasos de la estación Metro El Llano (Línea 2).",
				},
				{
					"q": "¿Cuántas personas hay por clase en Pilates San Miguel?",
					"a": "Trabajamos en grupos ultra reducidos de máximo 5 personas por clase en 5 máquinas Reformer para asegurar corrección postural y guía cercana.",
				},
				{
					"q": "¿Cómo agendar una clase gratis o de prueba en San Miguel?",
					"a": "Durante nuestras jornadas de Puertas Abiertas (09/12 al 12/12) puedes agendar 1 clase gratis por persona directamente en nuestra agenda online, o tomar una Clase de Prueba ($5.000) o Clase Suelta ($9.990).",
				},
				{
					"q": "¿Puedo usar mi plan de Cima Pilates en San Miguel y Puente Alto?",
					"a": "Sí. Puedes utilizar tu plan vigente en cualquiera de nuestras dos sucursales (San Miguel y Puente Alto) desde tu panel de alumna.",
				},
			],
		}
	else:
		context = {
			"sede_code": "puente_alto",
			"sede_schema_id": "sede-puente-alto",
			"schema_name": "Cima Pilates — Sede Puente Alto",
			"sede_city": "Puente Alto",
			"breadcrumb_label": "Pilates en Puente Alto",
			"badge_label": "Sede Principal Puente Alto · Metro Sótero del Río",
			"seo_title": "Pilates en Puente Alto | Cima Pilates Reformer · Metro Sótero del Río",
			"seo_description": "Estudio boutique de Pilates Reformer en Puente Alto, Av. Concha y Toro 3346, Local 41 (4to Piso), a pasos de Metro Sótero del Río. 8 máquinas Reformer, clases guiadas y planes multi-sede.",
			"seo_keywords": "Pilates en Puente Alto, Pilates Reformer Puente Alto, Pilates Metro Sótero del Río, estudio pilates Puente Alto, Cima Pilates Puente Alto, clases pilates reformer Puente Alto",
			"h1_title": "Pilates Reformer en Puente Alto",
			"hero_paragraph": "Nuestro estudio boutique en el corazón de Puente Alto ofrece clases guiadas de Pilates Reformer en 8 estaciones individuales, enfocadas en fuerza, postura y bienestar integral. A pasos de Metro Sótero del Río.",
			"street_address": "Av. Concha y Toro 3346, Local 41 (4to Piso)",
			"metro_label": "Metro Sótero del Río (Línea 4) · Puente Alto",
			"capacity_headline": "8 máquinas Reformer",
			"capacity_subtext": "Grupos reducidos de máximo 8 personas por clase con guía personalizada.",
			"hero_image": "img/studio-room.jpg",
			"canonical_url": f"{site_url}/pilates-puente-alto/",
			"opening_hours_json": json.dumps(["Mo-Fr 07:10-12:00", "Mo-Fr 16:10-21:00", "Sa 09:10-14:00"]),
			"schedule_lines": [
				{"label": "Lunes a Viernes (AM)", "value": "07:10–12:00 hrs"},
				{"label": "Lunes a Viernes (PM)", "value": "16:10–21:00 hrs"},
				{"label": "Sábado", "value": "09:10–14:00 hrs"},
			],
			"other_sede_name": "Pilates en San Miguel",
			"other_sede_url": reverse("core:sede_san_miguel"),
			"faqs": [
				{
					"q": "¿Dónde queda Cima Pilates en Puente Alto?",
					"a": "Estamos en Av. Concha y Toro 3346, Local 41 (4to Piso), Puente Alto, a pasos de la estación Metro Sótero del Río (Línea 4).",
				},
				{
					"q": "¿Cuál es el valor de la Clase de Prueba y Clase Suelta en Puente Alto?",
					"a": "La primera Clase de Prueba tiene un valor de $5.000 (1 por persona) y la Clase Suelta $9.990. También contamos con planes mensuales, trimestrales y semestrales.",
				},
				{
					"q": "¿Qué debo llevar a mi clase de Pilates Reformer?",
					"a": "Te recomendamos asistir con ropa cómoda, llegar idealmente 10 minutos antes y traer calcetines antideslizantes (si no tienes, puedes adquirirlos en recepción).",
				},
				{
					"q": "¿Puedo usar mi plan de Puente Alto en la nueva sede San Miguel?",
					"a": "Sí. Tu plan vigente sirve para agendar clases tanto en Sede Puente Alto como en Sede San Miguel (Metro El Llano).",
				},
			],
		}
	return render(request, "core/sede_landing.html", context)


def robots_txt(request):
	from django.conf import settings
	site_url = (getattr(settings, "SITE_URL", "") or request.build_absolute_uri("/")).rstrip("/")
	lines = [
		"# robots.txt para Cima Pilates (SEO Local Puente Alto + San Miguel y Motores de IA)",
		"User-agent: *",
		"Allow: /",
		"Allow: /pilates-puente-alto/",
		"Allow: /pilates-san-miguel/",
		"Allow: /agenda/clase-suelta/",
		"Allow: /llms.txt",
		"Disallow: /dashboard/",
		"Disallow: /admin/",
		"Disallow: /dev-switch/",
		"Disallow: /email-preview/",
		"Disallow: /api/",
		"Disallow: /cuentas/perfil/",
		"Disallow: /cuentas/salir/",
		"",
		"# Buscadores principales (Google, Bing, Apple, DuckDuckGo)",
		"User-agent: Googlebot",
		"Allow: /",
		"Allow: /pilates-puente-alto/",
		"Allow: /pilates-san-miguel/",
		"",
		"User-agent: Bingbot",
		"Allow: /",
		"Allow: /pilates-puente-alto/",
		"Allow: /pilates-san-miguel/",
		"",
		"User-agent: Applebot",
		"Allow: /",
		"",
		"# Rastreadores y Motores de IA (ChatGPT, Claude, Perplexity, Gemini)",
		"User-agent: Google-Extended",
		"Allow: /",
		"",
		"User-agent: GPTBot",
		"Allow: /",
		"",
		"User-agent: OAI-SearchBot",
		"Allow: /",
		"",
		"User-agent: ChatGPT-User",
		"Allow: /",
		"",
		"User-agent: ClaudeBot",
		"Allow: /",
		"",
		"User-agent: PerplexityBot",
		"Allow: /",
		"",
		"User-agent: Applebot-Extended",
		"Allow: /",
		"",
		f"Sitemap: {site_url}/sitemap.xml",
		f"# Identificadores de sede: {site_url}/pilates-puente-alto/ | {site_url}/pilates-san-miguel/",
		f"# Información estructurada para IA: {site_url}/llms.txt",
		"",
	]
	return HttpResponse("\n".join(lines), content_type="text/plain; charset=utf-8")


def sitemap_xml(request):
	from django.conf import settings
	site_url = (getattr(settings, "SITE_URL", "") or request.build_absolute_uri("/")).rstrip("/")
	today_iso = timezone.localdate().isoformat()
	urls = [
		(f"{site_url}/", "daily", "1.0"),
		(f"{site_url}/pilates-puente-alto/", "daily", "0.95"),
		(f"{site_url}/pilates-san-miguel/", "daily", "0.95"),
		(f"{site_url}/agenda/clase-suelta/?tipo=prueba", "daily", "0.9"),
		(f"{site_url}/agenda/clase-suelta/?tipo=suelta", "daily", "0.85"),
		(f"{site_url}/agenda/clase-suelta/?tipo=gratis&amp;sede=san_miguel", "daily", "0.95"),
		(f"{site_url}/cuentas/registro/", "weekly", "0.8"),
		(f"{site_url}/cuentas/ingresar/", "monthly", "0.5"),
		(f"{site_url}/cuentas/terminos/", "monthly", "0.4"),
		(f"{site_url}/llms.txt", "weekly", "0.75"),
	]
	xml_items = []
	for loc, changefreq, priority in urls:
		xml_items.append(
			"  <url>\n"
			f"    <loc>{loc}</loc>\n"
			f"    <lastmod>{today_iso}</lastmod>\n"
			f"    <changefreq>{changefreq}</changefreq>\n"
			f"    <priority>{priority}</priority>\n"
			"  </url>"
		)
	xml_body = (
		'<?xml version="1.0" encoding="UTF-8"?>\n'
		'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
		+ "\n".join(xml_items)
		+ "\n</urlset>\n"
	)
	return HttpResponse(xml_body, content_type="application/xml; charset=utf-8")


def llms_txt(request):
	from django.conf import settings
	site_url = (getattr(settings, "SITE_URL", "") or request.build_absolute_uri("/")).rstrip("/")
	content = f"""# Cima Pilates SpA

> Estudios boutique de Pilates Reformer enfocados en el bienestar integral de la mujer en Santiago, Chile. Clases guiadas en grupos reducidos con atención personalizada. Los planes vigentes se pueden utilizar en cualquiera de nuestras dos sucursales.

## Sedes

### 1. Sede Puente Alto (Principal)
- **Dirección:** Av. Concha y Toro 3346, Local 41 (4to Piso), Puente Alto, Región Metropolitana, Chile.
- **Metro cercano:** Metro Sótero del Río (Línea 4).
- **Capacidad:** 8 máquinas Reformer (máximo 8 personas por clase).
- **Horarios:**
  - Lunes a Viernes: 07:10–12:00 hrs y 16:10–21:00 hrs.
  - Sábado: 09:10–14:00 hrs.

### 2. Sede San Miguel (Nueva Sede — Apertura Miércoles 09 de Diciembre)
- **Dirección:** Fernando Lazcano 1496-A, 2do Piso, San Miguel, Región Metropolitana, Chile.
- **Metro cercano:** Metro El Llano (Línea 2).
- **Capacidad:** 5 máquinas Reformer (grupos reducidos de máximo 5 personas por clase).
- **Puertas Abiertas:** Del 09/12 al 12/12 con 1 clase gratis por persona.
- **Horarios:**
  - AM: Lunes y Viernes 07:10–12:00 hrs · Martes, Miércoles y Jueves 08:10–12:00 hrs.
  - PM: Lunes a Jueves 17:10–21:00 hrs · Viernes 16:10–21:00 hrs.
  - Sábado: 09:10–12:00 hrs.

## Modalidades y Precios Referenciales
- **Clase de Prueba:** $5.000 CLP (1 por persona).
- **Clase Suelta:** $9.990 CLP.
- **Clase Gratis Puertas Abiertas San Miguel (09/12 al 12/12):** $0 CLP (1 por persona, exclusiva Sede San Miguel).
- **Planes Mensuales, Trimestrales y Semestrales:** Válidos para agendar en ambas sucursales (Puente Alto y San Miguel).

## Enlaces Principales
- Sitio Web: {site_url}/
- Pilates en Puente Alto (Sede Principal): {site_url}/pilates-puente-alto/
- Pilates en San Miguel (Nueva Sede Metro El Llano): {site_url}/pilates-san-miguel/
- Agendar Clase de Prueba: {site_url}/agenda/clase-suelta/?tipo=prueba
- Agendar Clase Suelta: {site_url}/agenda/clase-suelta/?tipo=suelta
- Agendar Clase Gratis Puertas Abiertas San Miguel (09/12–12/12): {site_url}/agenda/clase-suelta/?tipo=gratis&sede=san_miguel
- Registro de Alumnas: {site_url}/cuentas/registro/
- Términos y Condiciones: {site_url}/cuentas/terminos/
- Instagram: https://www.instagram.com/cima.pilates/
"""
	return HttpResponse(content, content_type="text/plain; charset=utf-8")


# ---------------------------------------------------------------------------
# Vistas Giftcard Digital, API de validación, Cron de cola y Previews de correo
# ---------------------------------------------------------------------------

def giftcard_purchase_view(request):
	if request.method != "POST":
		return JsonResponse({"ok": False, "error": "Método no permitido."}, status=405)

	form = GiftcardPurchaseForm(request.POST, request.FILES)
	if not form.is_valid():
		errors_map = {field: [str(err) for err in errs] for field, errs in form.errors.items()}
		first_error = next((errs[0] for errs in errors_map.values() if errs), "Revisa los datos ingresados.")
		return JsonResponse({"ok": False, "error": first_error, "errors": errors_map}, status=400)

	order = form.save()
	send_giftcard_buyer_received_email(order)
	return JsonResponse(
		{
			"ok": True,
			"order_id": order.id,
			"message": (
				f"¡Recibimos tu solicitud de Giftcard #{order.id}! "
				f"Te enviamos un correo de acuse de recibo a {order.buyer_email} y validaremos tu pago en los próximos minutos."
			),
		}
	)


@login_required
def validate_giftcard_api(request):
	raw_code = (request.GET.get("codigo") or "").strip().upper()
	if not raw_code:
		return JsonResponse({"valid": False, "message": "Ingresa el código de tu Giftcard."})

	coupon = BenefitCoupon.objects.filter(code__iexact=raw_code).first()
	if coupon is None:
		return JsonResponse({"valid": False, "message": "El código ingresado no existe. Verifica letras y guiones."})

	if coupon.coupon_type != BenefitCouponType.GIFTCARD:
		return JsonResponse(
			{
				"valid": False,
				"message": "Este código corresponde a un cupón de beneficio, no a una Giftcard. Usa la casilla 'Tengo un cupón'.",
			}
		)

	if not coupon.is_active:
		return JsonResponse({"valid": False, "message": "Esta Giftcard ya fue canjeada anteriormente."})

	order = GiftcardOrder.objects.select_related("plan").filter(coupon=coupon).first()
	if order is None or order.estado not in {GiftcardOrderStatus.APPROVED, GiftcardOrderStatus.SENT}:
		return JsonResponse({"valid": False, "message": "Esta Giftcard aún no está disponible para canje."})

	now = timezone.now()
	if order.expires_at and now > order.expires_at:
		return JsonResponse({"valid": False, "message": "El plazo de vigencia de 3 meses de esta Giftcard ha expirado."})

	expires_label = (
		order.expires_at.astimezone(get_chile_now().tzinfo).strftime("%d/%m/%Y")
		if order.expires_at
		else "3 meses desde el envío"
	)
	design = get_giftcard_design(order.design_key)
	return JsonResponse(
		{
			"valid": True,
			"code": coupon.code,
			"plan_name": order.plan.nombre,
			"base_classes": order.plan.clases_por_mes,
			"bonus_classes": order.bonus_classes,
			"total_classes": order.total_classes,
			"buyer_name": order.buyer_name,
			"recipient_name": order.recipient_name,
			"dedicatoria": order.dedicatoria or "",
			"design_name": design["name"],
			"expires_label": expires_label,
			"conditions": "Válida para agendar en Sede Puente Alto y Sede San Miguel como un plan regular. Total a pagar: $0.",
		}
	)


def cron_process_email_queue(request):
	from django.conf import settings as django_settings

	expected = (getattr(django_settings, "CRON_SECRET_TOKEN", "") or "").strip()
	provided = (request.GET.get("token") or request.headers.get("X-Cron-Token") or "").strip()
	is_admin = request.user.is_authenticated and getattr(request.user, "role", None) == UserRole.ADMIN
	if expected:
		if not (is_admin or (provided and secrets.compare_digest(provided, expected))):
			return JsonResponse({"ok": False, "error": "No autorizado."}, status=403)
	elif not is_admin and not django_settings.DEBUG:
		return JsonResponse({"ok": False, "error": "Configura CRON_SECRET_TOKEN para habilitar este endpoint."}, status=403)

	stats = process_pending_email_queue(limit=50)
	quota = get_daily_email_quota_snapshot()
	return JsonResponse(
		{
			"ok": True,
			"stats": stats,
			"quota": {
				"date_cl": str(quota["date_cl"]),
				"limit": quota["limit"],
				"sac": quota["sac"],
				"noreply": quota["noreply"],
				"pending_queue": quota["pending_queue"],
			},
		}
	)


def _build_mock_giftcard_preview_context(design_key: str = "design_1") -> dict:
	from types import SimpleNamespace
	from django.conf import settings as django_settings

	design = get_giftcard_design(design_key)
	site_url = django_settings.SITE_URL.rstrip("/")
	return {
		"buyer_name": "Camila Rojas",
		"buyer_email": "camila.rojas@ejemplo.cl",
		"recipient_name": "Valentina Soto",
		"recipient_email": "valentina.soto@ejemplo.cl",
		"full_name": "Valentina Soto",
		"plan_name": "Plan 8 Clases Mensual",
		"base_classes": 8,
		"bonus_classes": 2,
		"total_classes": 10,
		"precio_formateado": "59.990",
		"design_name": design["name"],
		"design_key": design["key"],
		"giftcard_image_url": f"{site_url}{django_settings.STATIC_URL}{design['static_path']}",
		"dedicatoria": "Feliz Navidad Vale ✨ Que este nuevo año esté lleno de salud, pausa y momentos solo para ti. ¡Te quiero mucho!",
		"coupon_code": "GC-X7K9-M4P2",
		"delivery_label": "24/12/2026 a las 20:00 hrs (hora Chile)",
		"redeem_login_url": f"{site_url}/cuentas/ingresar/?next=/dashboard/alumna/%3Fopen_plan%3D1%26giftcard%3D1",
		"register_url": f"{site_url}/cuentas/registrarse/?next=/dashboard/alumna/%3Fopen_plan%3D1%26giftcard%3D1",
		"schedule_url": f"{site_url}/dashboard/alumna/#agenda",
		"plans_url": f"{site_url}/#planes",
		"student_panel_url": f"{site_url}/dashboard/alumna/?open_plan=1#solicitud-plan",
		"site_url": site_url,
		"reply_to_email": django_settings.REPLY_TO_EMAIL,
		"order": SimpleNamespace(id=101),
	}


def email_preview_giftcard_received(request):
	ctx = _build_mock_giftcard_preview_context(request.GET.get("design", "design_1"))
	return render(request, "emails/giftcard_buyer_received.html", ctx)


def email_preview_giftcard_approved(request):
	ctx = _build_mock_giftcard_preview_context(request.GET.get("design", "design_1"))
	return render(request, "emails/giftcard_buyer_approved.html", ctx)


def email_preview_giftcard_recipient(request):
	ctx = _build_mock_giftcard_preview_context(request.GET.get("design", "design_1"))
	return render(request, "emails/giftcard_recipient.html", ctx)


def email_preview_giftcard_redeemed(request):
	ctx = _build_mock_giftcard_preview_context(request.GET.get("design", "design_1"))
	return render(request, "emails/giftcard_redeemed.html", ctx)


def email_preview_giftcard_last_class(request):
	ctx = _build_mock_giftcard_preview_context(request.GET.get("design", "design_1"))
	return render(request, "emails/giftcard_last_class.html", ctx)






