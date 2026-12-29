from pathlib import Path
from uuid import uuid4
import secrets

from django import forms
from django.core.files.storage import default_storage
from django.db import models, transaction
from django.utils import timezone

from .models import (
	BenefitCoupon,
	BenefitCouponType,
	BenefitCouponUsage,
	ClassSession,
	GiftcardOrder,
	GiftcardOrderStatus,
	LandingLead,
	PaymentMethod,
	PlanBillingPeriod,
	PlanCatalog,
	PlanRequest,
	PlanRequestStatus,
	SingleClassBooking,
	SingleClassBookingStatus,
	StudentPartnerCoupon,
)
from utils.rut import normalize_rut, validate_rut_dv


COUPON_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
COUPON_POOL_SIZE = 30

# Cupones promocionales de Felices Fiestas (máximo 200 usos cada uno, solo planes mensuales, válidos hasta 15/01)
# Al llegar a 200 canjes, cada cupón se inactiva automáticamente de forma individual.
HOLIDAY_PROMO_COUPONS = {
	"TUCIMA15": {
		"code": "TuCima15",
		"discount": 15,
		"max_uses": 200,
		"label": "15% OFF Felices Fiestas (planes mensuales)",
	},
	"TUCIMA2027": {
		"code": "TuCima2027",
		"discount": 13,
		"max_uses": 200,
		"label": "13% OFF Felices Fiestas (planes mensuales)",
	},
	"ACTIVATE10": {
		"code": "Activate10",
		"discount": 10,
		"max_uses": 200,
		"label": "10% OFF Felices Fiestas (planes mensuales)",
	},
}


def validate_holiday_promo_coupon(code: str, user=None, periodo: str | None = None):
	"""
	Valida los 3 cupones generales de Felices Fiestas (CIMA15, CIMA13, CIMA10):
	- Vigentes hasta el 15/01 (hora Chile)
	- Máximo 50 usos por cupón (contados en PlanRequest excluyendo rechazados)
	- Solo aplicables a planes mensuales
	- Máximo 1 uso por usuaria del mismo cupón
	Retorna (is_promo_code, promo_info_or_None, error_msg_or_None).
	"""
	clean_code = (code or "").strip().upper()
	promo = HOLIDAY_PROMO_COUPONS.get(clean_code)
	if not promo:
		return False, None, None

	today_cl = timezone.localdate()
	# Válido en diciembre y hasta el 15 de enero inclusive
	if not (today_cl.month == 12 or (today_cl.month == 1 and today_cl.day <= 15)):
		return True, None, "Este cupón promocional de Felices Fiestas venció el 15/01."

	if periodo and periodo != PlanBillingPeriod.MONTHLY:
		return True, None, "Este cupón promocional es válido únicamente para planes mensuales (hasta el 15/01)."

	used_count = (
		PlanRequest.objects.filter(codigo_cupon__iexact=clean_code)
		.exclude(estado=PlanRequestStatus.REJECTED)
		.count()
	)
	if used_count >= promo["max_uses"]:
		return True, None, f"El cupón {promo['code']} alcanzó el máximo de {promo['max_uses']} canjes y ya se encuentra inactivo."

	if user is not None and getattr(user, "is_authenticated", False):
		already_used = (
			PlanRequest.objects.filter(user=user, codigo_cupon__iexact=clean_code)
			.exclude(estado=PlanRequestStatus.REJECTED)
			.exists()
		)
		if already_used:
			return True, None, "Ya utilizaste este cupón promocional en una solicitud anterior."

	return True, {**promo, "used_count": used_count, "remaining_uses": promo["max_uses"] - used_count}, None


def generate_unique_coupon_code(prefix: str = "VN") -> str:
	clean_prefix = (prefix or "VN").strip().upper()
	while True:
		part1 = "".join(secrets.choice(COUPON_ALPHABET) for _ in range(4))
		part2 = "".join(secrets.choice(COUPON_ALPHABET) for _ in range(4))
		code = f"{clean_prefix}-{part1}-{part2}"
		if not BenefitCoupon.objects.filter(code=code).exists():
			return code


def create_giftcard_coupon(order: GiftcardOrder) -> BenefitCoupon:
	"""Reutiliza el motor de cupones existente (BenefitCoupon) para emitir el código único de Giftcard."""
	if order.coupon_id and order.coupon:
		return order.coupon
	coupon = BenefitCoupon.objects.create(
		code=generate_unique_coupon_code(prefix="GC"),
		coupon_type=BenefitCouponType.GIFTCARD,
		partner_name="Giftcard Cima Pilates",
		is_active=True,
	)
	return coupon


def generate_unique_student_styleplus_code() -> str:
	while True:
		part1 = "".join(secrets.choice(COUPON_ALPHABET) for _ in range(4))
		part2 = "".join(secrets.choice(COUPON_ALPHABET) for _ in range(4))
		code = f"SP-{part1}-{part2}"
		if not StudentPartnerCoupon.objects.filter(code=code).exists() and not BenefitCoupon.objects.filter(code=code).exists():
			return code


def ensure_coupon_pool(coupon_type: str, target_count: int = COUPON_POOL_SIZE, partner_name: str = "Style.plus x Cima.Pilates") -> None:
	active_count = BenefitCoupon.objects.filter(coupon_type=coupon_type, is_active=True).count()
	missing = max(target_count - active_count, 0)
	for _ in range(missing):
		BenefitCoupon.objects.create(
			code=generate_unique_coupon_code(),
			coupon_type=coupon_type,
			partner_name=partner_name,
			is_active=True,
		)


def has_redeemed_trial_class(email: str | None = None, rut: str | None = None) -> tuple[bool, str]:
	"""
	Cruza con la tabla de clases de prueba (solicitudes_clase_suelta) validando por correo y RUT
	para verificar si la persona ya canjeó o tiene agendada su clase de prueba.
	"""
	active_statuses = (SingleClassBookingStatus.PENDING, SingleClassBookingStatus.CONFIRMED)
	if email:
		clean_email = email.strip().lower()
		if SingleClassBooking.objects.filter(
			email__iexact=clean_email,
			tipo_clase="prueba",
			estado__in=active_statuses,
		).exists():
			return True, "correo"
	if rut:
		clean_rut = normalize_rut(rut)
		raw_rut = rut.strip()
		if SingleClassBooking.objects.filter(
			models.Q(rut__iexact=clean_rut) | models.Q(rut__iexact=raw_rut),
			tipo_clase="prueba",
			estado__in=active_statuses,
		).exists():
			return True, "rut"
	return False, ""


def has_used_coupon_of_type(
	coupon_type: str,
	email: str | None = None,
	rut: str | None = None,
	user=None,
) -> bool:
	"""
	Verifica si una persona (por correo, RUT o usuario) ya utilizó un cupón del mismo tipo.
	Una persona sí puede utilizar 1 cupón de Primera Clase Gratis y luego 1 cupón de 10% OFF en Plan,
	pero solo 1 cupón de cada tipo por persona/correo/RUT.
	"""
	clean_email = email.strip().lower() if email else (user.email.strip().lower() if user and getattr(user, "email", None) else "")
	raw_rut = rut.strip() if rut else (getattr(user, "rut", "") or "").strip()
	clean_rut = normalize_rut(raw_rut) if raw_rut else ""

	# 1. Revisar en la tabla registro_uso_cupones
	usage_q = models.Q()
	if clean_email:
		usage_q |= models.Q(email__iexact=clean_email)
	if clean_rut:
		usage_q |= models.Q(rut__iexact=clean_rut) | models.Q(rut__iexact=raw_rut)
	if user is not None and getattr(user, "id", None):
		usage_q |= models.Q(user=user)
	if usage_q and BenefitCouponUsage.objects.filter(tipo_cupon=coupon_type).filter(usage_q).exists():
		return True

	# 2. Revisar en la tabla cupones_beneficios (cupones desactivados/usados de ese mismo tipo)
	coupon_q = models.Q()
	if clean_email:
		coupon_q |= models.Q(used_by_email__iexact=clean_email)
	if clean_rut:
		coupon_q |= models.Q(used_by_rut__iexact=clean_rut) | models.Q(used_by_rut__iexact=raw_rut)
	if coupon_q and BenefitCoupon.objects.filter(coupon_type=coupon_type, is_active=False).filter(coupon_q).exists():
		return True

	# 3. Cruzar con solicitudes_planes o solicitudes_clase_suelta según el tipo de cupón
	if coupon_type == BenefitCouponType.DISCOUNT_10:
		plan_q = models.Q()
		if user is not None and getattr(user, "id", None):
			plan_q |= models.Q(user=user)
		if clean_email:
			plan_q |= models.Q(user__email__iexact=clean_email)
		if clean_rut:
			plan_q |= models.Q(user__rut__iexact=clean_rut) | models.Q(user__rut__iexact=raw_rut)
		if plan_q and (
			PlanRequest.objects.filter(codigo_cupon__isnull=False)
			.exclude(codigo_cupon="")
			.exclude(estado=PlanRequestStatus.REJECTED)
			.filter(plan_q)
			.exists()
		):
			return True
	elif coupon_type == BenefitCouponType.FREE_TRIAL:
		trial_q = models.Q()
		if clean_email:
			trial_q |= models.Q(email__iexact=clean_email)
		if clean_rut:
			trial_q |= models.Q(rut__iexact=clean_rut) | models.Q(rut__iexact=raw_rut)
		if trial_q and (
			SingleClassBooking.objects.filter(codigo_cupon__isnull=False)
			.exclude(codigo_cupon="")
			.exclude(estado__in=(SingleClassBookingStatus.REJECTED, SingleClassBookingStatus.CANCELLED))
			.filter(trial_q)
			.exists()
		):
			return True

	return False


def consume_coupon_and_replenish(
	coupon: BenefitCoupon,
	used_by_email: str,
	used_by_rut: str | None = None,
	nombre: str | None = None,
	user=None,
	single_class_booking=None,
	plan_request=None,
) -> BenefitCoupon:
	clean_email = (used_by_email or "").strip().lower()
	clean_rut = normalize_rut(used_by_rut) if used_by_rut else None
	now = timezone.now()

	coupon.is_active = False
	coupon.used_by_email = clean_email
	coupon.used_by_rut = clean_rut
	coupon.used_at = now
	coupon.save(update_fields=["is_active", "used_by_email", "used_by_rut", "used_at"])

	# Registrar en la base de datos el tipo de cupón utilizado y los datos de la persona
	BenefitCouponUsage.objects.create(
		coupon=coupon,
		codigo_cupon=coupon.code,
		tipo_cupon=coupon.coupon_type,
		email=clean_email,
		rut=clean_rut,
		nombre=(nombre or "").strip() or None,
		user=user,
		single_class_booking=single_class_booking,
		plan_request=plan_request,
	)

	ensure_coupon_pool(coupon.coupon_type, target_count=COUPON_POOL_SIZE, partner_name=coupon.partner_name or "Style.plus x Cima.Pilates")
	return coupon


class LandingLeadForm(forms.Form):
	nombre = forms.CharField(max_length=100, label="Nombre Completo")
	rut = forms.CharField(max_length=15, label="RUT")
	email = forms.EmailField(max_length=100, label="Correo electrónico")
	telefono = forms.CharField(max_length=20, label="Teléfono")

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		field_classes = (
			"mt-2 block w-full rounded-2xl border border-olive/15 bg-ivory px-4 py-3 "
			"text-sm text-charcoal outline-none transition focus:border-olive focus:ring-2 focus:ring-olive/10"
		)
		self.fields["nombre"].widget.attrs.update({"class": field_classes, "autocomplete": "name"})
		self.fields["rut"].widget.attrs.update({"class": field_classes, "autocomplete": "off"})
		self.fields["email"].widget.attrs.update({"class": field_classes, "autocomplete": "email"})
		self.fields["telefono"].widget.attrs.update({"class": field_classes, "autocomplete": "tel"})

	def clean_rut(self):
		return normalize_rut(self.cleaned_data["rut"])

	def clean_email(self):
		email = self.cleaned_data["email"].strip().lower()
		if LandingLead.objects.filter(email__iexact=email).exists():
			raise forms.ValidationError("Este correo ya está registrado en la lista de espera.")
		return email

	def save(self):
		return LandingLead.objects.create(
			nombre=self.cleaned_data["nombre"].strip(),
			rut=self.cleaned_data["rut"],
			email=self.cleaned_data["email"].strip().lower(),
			telefono=self.cleaned_data["telefono"].strip(),
		)


ONLINE_PAYMENT_METHOD_CHOICES = [
	(PaymentMethod.TRANSFER, "Transferencia bancaria"),
	(PaymentMethod.LINK, "Link de pago (SumUp / Tarjetas)"),
]


class PlanRequestForm(forms.Form):
	plan_slug = forms.CharField(widget=forms.HiddenInput())
	periodo = forms.ChoiceField(
		label="Periodo del plan",
		choices=PlanBillingPeriod.choices,
		initial=PlanBillingPeriod.MONTHLY,
	)
	metodo_pago = forms.ChoiceField(
		label="Forma de pago",
		choices=ONLINE_PAYMENT_METHOD_CHOICES,
		initial=PaymentMethod.TRANSFER,
	)
	codigo_cupon = forms.CharField(
		label="Código de cupón de descuento (opcional)",
		max_length=32,
		required=False,
		widget=forms.TextInput(attrs={"placeholder": "Ej: VN-XXXX-XXXX"}),
	)
	notas = forms.CharField(
		label="Notas adicionales",
		required=False,
		widget=forms.Textarea(attrs={"rows": 3}),
	)
	comprobante = forms.FileField(
		label="Subir comprobante de pago",
		required=False,
	)

	def __init__(self, *args, user=None, **kwargs):
		self.user = user
		super().__init__(*args, **kwargs)
		field_classes = (
			"mt-2 block w-full rounded-2xl border border-olive/15 bg-ivory px-4 py-3 "
			"text-sm text-charcoal outline-none transition focus:border-olive focus:ring-2 focus:ring-olive/10"
		)
		self.fields["periodo"].widget.attrs.update({"class": field_classes})
		self.fields["metodo_pago"].choices = ONLINE_PAYMENT_METHOD_CHOICES
		self.fields["metodo_pago"].widget.attrs.update({"class": field_classes})
		self.fields["codigo_cupon"].widget.attrs.update({"class": field_classes, "autocomplete": "off"})
		self.fields["notas"].widget.attrs.update({"class": field_classes})
		self.fields["comprobante"].widget.attrs.update(
			{
				"class": "mt-2 block w-full rounded-2xl border border-dashed border-olive/20 bg-ivory px-4 py-3 text-sm text-charcoal",
				"accept": ".pdf,.png,.jpg,.jpeg,.webp",
			}
		)
		self.plan = None
		self.coupon_obj = None
		self.promo_coupon_info = None

	def clean_plan_slug(self):
		slug = self.cleaned_data["plan_slug"].strip()
		plan = PlanCatalog.objects.filter(slug=slug, activo=True, es_clase_suelta=False).first()
		if plan is None:
			raise forms.ValidationError("El plan seleccionado no está disponible.")
		self.plan = plan
		return slug

	def clean_codigo_cupon(self):
		code = (self.cleaned_data.get("codigo_cupon") or "").strip().upper()
		if not code:
			return ""
		if code.startswith("SP-") or StudentPartnerCoupon.objects.filter(code__iexact=code).exists():
			raise forms.ValidationError("Este descuento corresponde para ser utilizado en Style.Plus.")
		is_promo, promo_info, promo_error = validate_holiday_promo_coupon(code, user=self.user)
		if is_promo:
			if promo_error:
				raise forms.ValidationError(promo_error)
			self.promo_coupon_info = promo_info
			return promo_info["code"]
		coupon_free = BenefitCoupon.objects.filter(code__iexact=code, coupon_type=BenefitCouponType.FREE_TRIAL).first()
		if coupon_free:
			raise forms.ValidationError("Este cupón corresponde a una Primera Clase Gratis en Cima Pilates (no es aplicable para la compra de planes).")
		coupon = BenefitCoupon.objects.filter(
			code__iexact=code,
			coupon_type=BenefitCouponType.DISCOUNT_10,
			is_active=True,
		).first()
		if coupon is None:
			raise forms.ValidationError("El código de cupón ingresado no es válido, ya fue utilizado o no corresponde a un descuento de plan.")
		self.coupon_obj = coupon
		return coupon.code

	def clean_comprobante(self):
		return self.cleaned_data.get("comprobante")

	def clean(self):
		cleaned_data = super().clean()
		codigo_cupon = (cleaned_data.get("codigo_cupon") or "").strip()
		if self.promo_coupon_info and cleaned_data.get("periodo") != PlanBillingPeriod.MONTHLY:
			msg_periodo = "Los cupones promocionales de Felices Fiestas (TuCima15 / TuCima2027 / Activate10) aplican únicamente a planes mensuales."
			self.add_error("periodo", msg_periodo)
			self.add_error(None, msg_periodo)

		if (codigo_cupon or self.coupon_obj or self.promo_coupon_info) and cleaned_data.get("metodo_pago") == PaymentMethod.LINK:
			msg_pago = "Al utilizar un código promocional de descuento, el pago se realiza exclusivamente por transferencia bancaria (pago por SumUp inhabilitado)."
			self.add_error("metodo_pago", msg_pago)
			self.add_error(None, msg_pago)
		elif codigo_cupon or self.coupon_obj or self.promo_coupon_info:
			cleaned_data["metodo_pago"] = PaymentMethod.TRANSFER

		if self.user:
			if self.coupon_obj:
				if has_used_coupon_of_type(
					BenefitCouponType.DISCOUNT_10,
					email=getattr(self.user, "email", None),
					rut=getattr(self.user, "rut", None),
					user=self.user,
				):
					msg = (
						"Ya has utilizado un cupón de 10% de descuento anteriormente. "
						"Solo se permite 1 cupón de descuento de plan por persona/correo/RUT."
					)
					self.add_error("codigo_cupon", msg)
					self.add_error(None, msg)
					self.coupon_obj = None

			from django.utils import timezone
			from datetime import timedelta
			five_minutes_ago = timezone.now() - timedelta(minutes=5)
			if PlanRequest.objects.filter(user=self.user, created_at__gte=five_minutes_ago).exists():
				raise forms.ValidationError(
					"Ya has enviado una solicitud de plan recientemente. Por favor espera al menos 5 minutos entre cada solicitud."
				)
		return cleaned_data

	def save(self, user=None):
		target_user = user or self.user
		if not target_user:
			raise ValueError("User must be provided to save PlanRequestForm.")
		comprobante = self.files.get("comprobante")
		comprobante_path = None
		if comprobante:
			extension = Path(comprobante.name).suffix.lower()
			filename = f"comprobantes/{target_user.id}/{uuid4().hex}{extension}"
			comprobante_path = default_storage.save(filename, comprobante)

		codigo_cupon = self.cleaned_data.get("codigo_cupon") or None
		if self.promo_coupon_info:
			descuento_porcentaje = self.promo_coupon_info["discount"]
		elif self.coupon_obj:
			descuento_porcentaje = 10
		else:
			descuento_porcentaje = 0
		notas = (self.cleaned_data.get("notas") or "").strip()
		if self.promo_coupon_info:
			cupon_nota = f"[🎄 Descuento Felices Fiestas {descuento_porcentaje}% OFF aplicado: {self.promo_coupon_info['code']}]"
			notas = f"{cupon_nota} {notas}".strip()
		elif self.coupon_obj:
			cupon_nota = f"[💅 Beneficio Style.plus x Cima.Pilates 10% OFF aplicado: {self.coupon_obj.code}]"
			notas = f"{cupon_nota} {notas}".strip()

		plan_request = PlanRequest.objects.create(
			user=target_user,
			plan=self.plan,
			periodo=self.cleaned_data["periodo"],
			metodo_pago=self.cleaned_data["metodo_pago"],
			detalle_transferencia=None,
			notas=notas or None,
			comprobante_path=comprobante_path,
			codigo_cupon=codigo_cupon,
			descuento_porcentaje=descuento_porcentaje,
		)
		if self.coupon_obj:
			consume_coupon_and_replenish(
				self.coupon_obj,
				used_by_email=target_user.email,
				used_by_rut=getattr(target_user, "rut", None),
				nombre=target_user.get_full_name() or target_user.email,
				user=target_user,
				plan_request=plan_request,
			)
		return plan_request


class ClassReservationForm(forms.Form):
	session_id = forms.IntegerField(widget=forms.HiddenInput())
	nota = forms.CharField(
		label="Nota opcional",
		required=False,
		widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Si quieres, deja una observacion para esta reserva."}),
	)

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		self.fields["nota"].widget.attrs.update(
			{
				"class": "mt-2 block w-full rounded-2xl border border-olive/15 bg-ivory px-4 py-3 text-sm text-charcoal outline-none transition focus:border-olive focus:ring-2 focus:ring-olive/10",
			}
		)
		self.session = None

	def clean_session_id(self):
		session_id = self.cleaned_data["session_id"]
		self.session = ClassSession.objects.filter(pk=session_id).first()
		if self.session is None:
			raise forms.ValidationError("La clase seleccionada ya no esta disponible.")
		return session_id

	def clean_nota(self):
		return (self.cleaned_data.get("nota") or "").strip()


class SingleClassPublicBookingForm(forms.Form):
	session_id = forms.IntegerField(widget=forms.HiddenInput())
	tipo_clase = forms.CharField(widget=forms.HiddenInput(), initial="prueba", required=False)
	nombre = forms.CharField(max_length=100, label="Nombre")
	apellido = forms.CharField(max_length=100, label="Apellido", required=False)
	rut = forms.CharField(max_length=15, label="RUT")
	email = forms.EmailField(max_length=100, label="Correo electronico")
	telefono = forms.CharField(max_length=20, label="Telefono")
	edad = forms.IntegerField(
		label="Edad",
		required=True,
		min_value=1,
		widget=forms.NumberInput(attrs={"placeholder": "Ej: 28"}),
	)
	operaciones_lesiones = forms.CharField(
		label="¿Tienes operaciones o lesiones recientes?",
		required=False,
		widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Describe si has tenido cirugías, fracturas, hernias, etc."}),
	)
	condiciones_medicas = forms.CharField(
		label="Condiciones médicas o de salud importantes",
		required=False,
		widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Indica si tienes hipertensión, dolores crónicos, embarazo, etc."}),
	)
	metodo_pago = forms.ChoiceField(
		label="Forma de pago",
		choices=[
			("transferencia", "Transferencia bancaria"),
			("link_pago", "Link de pago (SumUp)"),
			("cupon", "Cupón de Beneficio (Primera Clase Gratis)"),
		],
		initial="transferencia",
		required=False,
	)
	codigo_cupon = forms.CharField(
		label="Código de cupón (Primera Clase Gratis)",
		max_length=32,
		required=False,
		widget=forms.TextInput(attrs={"placeholder": "Ej: VN-XXXX-XXXX"}),
	)
	notas = forms.CharField(
		label="Notas adicionales",
		required=False,
		widget=forms.Textarea(attrs={"rows": 3}),
	)
	comprobante = forms.FileField(label="Subir comprobante de pago", required=False)

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		field_classes = (
			"mt-2 block w-full rounded-2xl border border-olive/15 bg-ivory px-4 py-3 "
			"text-sm text-charcoal outline-none transition focus:border-olive focus:ring-2 focus:ring-olive/10"
		)
		for field_name in ("nombre", "apellido", "rut", "email", "telefono", "metodo_pago", "codigo_cupon", "notas", "edad", "operaciones_lesiones", "condiciones_medicas"):
			self.fields[field_name].widget.attrs.update({"class": field_classes})
		self.fields["metodo_pago"].widget.attrs.update({"x-model": "metodo"})
		self.fields["codigo_cupon"].widget.attrs.update({"x-model": "cuponInput", "autocomplete": "off"})
		self.fields["comprobante"].widget.attrs.update(
			{
				"class": "mt-2 block w-full rounded-2xl border border-dashed border-olive/20 bg-ivory px-4 py-3 text-sm text-charcoal",
				"accept": ".pdf,.png,.jpg,.jpeg,.webp",
			}
		)
		self.session = None
		self.coupon_obj = None
		initial_tipo = (
			(self.data.get("tipo_clase") if self.is_bound else None)
			or (self.initial.get("tipo_clase") if self.initial else None)
			or "prueba"
		).strip().lower()
		if initial_tipo == "suelta":
			self.fields["metodo_pago"].choices = [
				("transferencia", "Transferencia bancaria"),
				("link_pago", "Link de pago (SumUp)"),
			]

	def clean_session_id(self):
		session_id = self.cleaned_data["session_id"]
		self.session = ClassSession.objects.filter(pk=session_id).first()
		if self.session is None:
			raise forms.ValidationError("La clase seleccionada ya no esta disponible.")
		return session_id

	def clean_tipo_clase(self):
		tipo = (self.cleaned_data.get("tipo_clase") or "prueba").strip().lower()
		if tipo not in {"prueba", "suelta", "gratis"}:
			tipo = "prueba"
		return tipo

	def clean_rut(self):
		return normalize_rut(self.cleaned_data["rut"])

	def clean_email(self):
		return self.cleaned_data["email"].strip().lower()

	def clean_codigo_cupon(self):
		code = (self.cleaned_data.get("codigo_cupon") or "").strip().upper()
		if not code:
			return ""
		if code.startswith("SP-") or StudentPartnerCoupon.objects.filter(code__iexact=code).exists():
			raise forms.ValidationError("Este descuento corresponde para ser utilizado en Style.Plus.")
		coupon_plan = BenefitCoupon.objects.filter(code__iexact=code, coupon_type=BenefitCouponType.DISCOUNT_10).first()
		if coupon_plan:
			raise forms.ValidationError("Este cupón corresponde a un 10% de descuento en planes en Cima Pilates (no aplica a clases sueltas de prueba).")
		coupon = BenefitCoupon.objects.filter(
			code__iexact=code,
			coupon_type=BenefitCouponType.FREE_TRIAL,
			is_active=True,
		).first()
		if coupon is None:
			raise forms.ValidationError("El código de cupón ingresado no es válido, ya fue utilizado o no corresponde a una primera clase gratis.")
		self.coupon_obj = coupon
		return coupon.code

	def clean(self):
		cleaned_data = super().clean()
		if self.session is None:
			return cleaned_data
		email = cleaned_data.get("email")
		rut = cleaned_data.get("rut")
		tipo_clase = cleaned_data.get("tipo_clase") or "prueba"
		is_trial = (tipo_clase == "prueba")
		is_gratis = (tipo_clase == "gratis")
		codigo_cupon = (cleaned_data.get("codigo_cupon") or "").strip()
		metodo_pago = (cleaned_data.get("metodo_pago") or "").strip()

		if is_gratis:
			from datetime import date as dt_date, timezone as dt_timezone
			from django.utils import timezone
			session_dt = self.session.starts_at
			if timezone.is_naive(session_dt):
				session_local = timezone.localtime(session_dt.replace(tzinfo=dt_timezone.utc), timezone.get_current_timezone())
			else:
				session_local = timezone.localtime(session_dt, timezone.get_current_timezone())

			if getattr(self.session, "sede", "puente_alto") != "san_miguel":
				msg = "La Clase Gratis de Puertas Abiertas (09/12 al 12/12) es exclusiva para Sede San Miguel."
				self.add_error("session_id", msg)
				self.add_error(None, msg)
			elif not (dt_date(2026, 12, 9) <= session_local.date() <= dt_date(2026, 12, 12)):
				msg = "La Clase Gratis de Puertas Abiertas solo está disponible para bloques entre el 09/12 y el 12/12."
				self.add_error("session_id", msg)
				self.add_error(None, msg)

			cleaned_data["metodo_pago"] = PaymentMethod.IN_STUDIO
			cleaned_data["codigo_cupon"] = ""
			self.coupon_obj = None

			if email and SingleClassBooking.objects.filter(
				email__iexact=email,
				tipo_clase="gratis",
				estado__in=(SingleClassBookingStatus.PENDING, SingleClassBookingStatus.CONFIRMED),
			).exists():
				self.add_error("email", "La Clase Gratis de Puertas Abiertas está limitada a 1 por persona (ya registras una reserva con este correo).")
			if rut and SingleClassBooking.objects.filter(
				rut=rut,
				tipo_clase="gratis",
				estado__in=(SingleClassBookingStatus.PENDING, SingleClassBookingStatus.CONFIRMED),
			).exists():
				self.add_error("rut", "La Clase Gratis de Puertas Abiertas está limitada a 1 por persona (ya registras una reserva con este RUT).")
			return cleaned_data

		if codigo_cupon and not is_trial:
			self.add_error("codigo_cupon", "El cupón de Primera Clase Gratis solo es válido para agendar una Clase de Prueba.")

		if metodo_pago == PaymentMethod.COUPON and not codigo_cupon and not self.errors.get("codigo_cupon"):
			msg = "Es obligatorio ingresar el código de cupón para canjear tu Primera Clase Gratis."
			self.add_error("codigo_cupon", msg)
			self.add_error(None, msg)

		if self.coupon_obj and is_trial:
			cleaned_data["metodo_pago"] = PaymentMethod.COUPON
		elif metodo_pago != PaymentMethod.COUPON:
			if not cleaned_data.get("metodo_pago"):
				cleaned_data["metodo_pago"] = PaymentMethod.TRANSFER
			if (
				cleaned_data["metodo_pago"] == PaymentMethod.TRANSFER
				and not self.files.get("comprobante")
				and not cleaned_data.get("comprobante")
			):
				self.add_error("comprobante", "Debes adjuntar el comprobante de pago por transferencia bancaria (o elegir pago con SumUp / cupón).")

		if is_trial:
			from datetime import time, timezone as dt_timezone
			from django.utils import timezone
			from .models import SystemSetting
			allow_pm_trials = (SystemSetting.get_setting("allow_pm_trial_classes", "false").lower() == "true")
			session_dt = self.session.starts_at
			if timezone.is_naive(session_dt):
				session_local = timezone.localtime(session_dt.replace(tzinfo=dt_timezone.utc), timezone.get_current_timezone())
			else:
				session_local = timezone.localtime(session_dt, timezone.get_current_timezone())
			if session_local.weekday() < 5 and session_local.time() >= time(12, 0) and not allow_pm_trials:
				msg = "Las clases de prueba ($5.000) sólo están habilitadas para horario AM y Sábados."
				self.add_error("session_id", msg)
				self.add_error(None, msg)

		if email or rut:
			already_trial, matched_field = has_redeemed_trial_class(email=email, rut=rut)
			already_used_free_coupon = has_used_coupon_of_type(BenefitCouponType.FREE_TRIAL, email=email, rut=rut)

			if (self.coupon_obj or metodo_pago == PaymentMethod.COUPON) and (already_trial or already_used_free_coupon):
				msg_cupon = (
					"No puedes utilizar el cupón de Primera Clase Gratis porque ya registras una clase de prueba "
					"canjeada o agendada con este correo electrónico o RUT (máximo 1 por persona)."
				)
				self.add_error("codigo_cupon", msg_cupon)
				if matched_field == "correo":
					self.add_error("email", msg_cupon)
				elif matched_field == "rut":
					self.add_error("rut", msg_cupon)
				self.add_error(None, msg_cupon)
				self.coupon_obj = None

		if email:
			if is_trial:
				if SingleClassBooking.objects.filter(
					email__iexact=email,
					tipo_clase="prueba",
					estado__in=(SingleClassBookingStatus.PENDING, SingleClassBookingStatus.CONFIRMED),
				).exists():
					if not self.errors.get("email"):
						self.add_error("email", "La clase de prueba está limitada a 1 por correo electrónico (ya registras una clase de prueba previa).")
			else:
				if SingleClassBooking.objects.filter(
					class_session=self.session,
					email__iexact=email,
					estado__in=(SingleClassBookingStatus.PENDING, SingleClassBookingStatus.CONFIRMED),
				).exists():
					self.add_error("email", "Ya existe una solicitud activa para esta clase con este correo.")

		if rut:
			if is_trial:
				if SingleClassBooking.objects.filter(
					rut=rut,
					tipo_clase="prueba",
					estado__in=(SingleClassBookingStatus.PENDING, SingleClassBookingStatus.CONFIRMED),
				).exists():
					if not self.errors.get("rut"):
						self.add_error("rut", "La clase de prueba está limitada a 1 por RUT (ya registras una clase de prueba previa).")
			else:
				if SingleClassBooking.objects.filter(
					class_session=self.session,
					rut=rut,
					estado__in=(SingleClassBookingStatus.PENDING, SingleClassBookingStatus.CONFIRMED),
				).exists():
					self.add_error("rut", "Ya existe una solicitud activa para esta clase con este RUT.")
		return cleaned_data

	def save(self):
		comprobante = self.files.get("comprobante")
		comprobante_path = None
		if comprobante:
			extension = Path(comprobante.name).suffix.lower()
			filename = f"comprobantes/clase-suelta/{uuid4().hex}{extension}"
			comprobante_path = default_storage.save(filename, comprobante)

		codigo_cupon = self.cleaned_data.get("codigo_cupon") or None
		notas = (self.cleaned_data.get("notas") or "").strip()
		estado = SingleClassBookingStatus.PENDING
		metodo_pago = self.cleaned_data.get("metodo_pago") or PaymentMethod.TRANSFER
		tipo_clase = self.cleaned_data.get("tipo_clase") or "prueba"

		if tipo_clase == "gratis":
			metodo_pago = PaymentMethod.IN_STUDIO
			estado = SingleClassBookingStatus.CONFIRMED
			open_house_nota = "[✨ Puertas Abiertas San Miguel · Clase Gratis 09/12–12/12]"
			notas = f"{open_house_nota} {notas}".strip()
		elif self.coupon_obj:
			metodo_pago = PaymentMethod.COUPON
			estado = SingleClassBookingStatus.CONFIRMED
			cupon_nota = f"[💅 Beneficio Style.plus x Cima.Pilates Primera Clase Gratis canjeado: {self.coupon_obj.code}]"
			notas = f"{cupon_nota} {notas}".strip()

		booking = SingleClassBooking.objects.create(
			class_session=self.session,
			nombre=self.cleaned_data["nombre"].strip(),
			apellido=(self.cleaned_data.get("apellido") or "").strip() or None,
			rut=self.cleaned_data["rut"],
			email=self.cleaned_data["email"],
			telefono=self.cleaned_data["telefono"].strip(),
			edad=self.cleaned_data["edad"],
			operaciones_lesiones=(self.cleaned_data.get("operaciones_lesiones") or "").strip() or None,
			condiciones_medicas=(self.cleaned_data.get("condiciones_medicas") or "").strip() or None,
			metodo_pago=metodo_pago,
			notas=notas or None,
			comprobante_path=comprobante_path,
			codigo_cupon=codigo_cupon,
			tipo_clase=self.cleaned_data.get("tipo_clase") or "prueba",
			estado=estado,
		)
		if self.coupon_obj:
			from accounts.models import User
			matched_user = User.objects.filter(
				models.Q(email__iexact=booking.email) | models.Q(rut__iexact=booking.rut)
			).first()
			full_name = f"{booking.nombre} {booking.apellido or ''}".strip()
			consume_coupon_and_replenish(
				self.coupon_obj,
				used_by_email=booking.email,
				used_by_rut=booking.rut,
				nombre=full_name,
				user=matched_user,
				single_class_booking=booking,
			)
		return booking


class GiftcardPurchaseForm(forms.Form):
	design_key = forms.ChoiceField(
		choices=[
			("design_1", "Clásica Botánica"),
			("design_2", "Navidad Cima"),
			("design_3", "Minimal Crema"),
		]
	)
	plan_slug = forms.CharField(max_length=50)
	dedicatoria = forms.CharField(required=False, max_length=400)
	buyer_name = forms.CharField(max_length=150)
	buyer_rut = forms.CharField(max_length=20)
	buyer_email = forms.EmailField(max_length=100)
	recipient_name = forms.CharField(max_length=150)
	recipient_rut = forms.CharField(max_length=20)
	recipient_email = forms.EmailField(max_length=100)
	send_immediately = forms.BooleanField(required=False, initial=False)
	scheduled_send_at = forms.CharField(required=False, max_length=32)
	metodo_pago = forms.ChoiceField(
		choices=[
			(PaymentMethod.LINK, "Link de pago"),
			(PaymentMethod.TRANSFER, "Transferencia bancaria"),
		]
	)
	comprobante = forms.FileField(required=False)
	submission_token = forms.CharField(required=False, max_length=64)

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		self.plan = None
		self.parsed_scheduled_dt = None

	def clean_plan_slug(self):
		from .emails import GIFTCARD_BONUS_BY_CLASSES

		slug = (self.cleaned_data.get("plan_slug") or "").strip()
		plan = (
			PlanCatalog.objects.filter(
				slug=slug,
				activo=True,
				es_clase_suelta=False,
				clases_por_mes__in=list(GIFTCARD_BONUS_BY_CLASSES.keys()),
			)
			.exclude(slug="plan-am")
			.first()
		)
		if not plan:
			raise forms.ValidationError("Selecciona un plan mensual válido para la Giftcard.")
		self.plan = plan
		return slug

	def clean_buyer_rut(self):
		raw = (self.cleaned_data.get("buyer_rut") or "").strip()
		try:
			return validate_rut_dv(raw)
		except ValueError as exc:
			raise forms.ValidationError(str(exc))

	def clean_recipient_rut(self):
		raw = (self.cleaned_data.get("recipient_rut") or "").strip()
		try:
			return validate_rut_dv(raw)
		except ValueError as exc:
			raise forms.ValidationError(str(exc))

	def clean_buyer_email(self):
		return (self.cleaned_data.get("buyer_email") or "").strip().lower()

	def clean_recipient_email(self):
		return (self.cleaned_data.get("recipient_email") or "").strip().lower()

	def clean_dedicatoria(self):
		return (self.cleaned_data.get("dedicatoria") or "").strip()

	def clean_comprobante(self):
		uploaded = self.cleaned_data.get("comprobante")
		if not uploaded:
			return None
		ext = Path(uploaded.name).suffix.lower()
		allowed_exts = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
		if ext not in allowed_exts:
			raise forms.ValidationError("Formato de comprobante no válido. Usa JPG, PNG, WEBP o PDF.")
		if uploaded.size > 8 * 1024 * 1024:
			raise forms.ValidationError("El comprobante no puede superar los 8 MB.")
		return uploaded

	def clean(self):
		from datetime import datetime
		from .emails import CHILE_TZ, get_chile_now

		cleaned_data = super().clean()
		send_immediately = bool(cleaned_data.get("send_immediately"))
		raw_sched = (cleaned_data.get("scheduled_send_at") or "").strip()

		if not send_immediately:
			if not raw_sched:
				self.add_error(
					"scheduled_send_at",
					"Selecciona una fecha y hora de envío, o marca 'Deseo enviarla ahora'.",
				)
			else:
				parsed = None
				for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
					try:
						parsed = datetime.strptime(raw_sched, fmt)
						break
					except ValueError:
						continue
				if parsed is None:
					self.add_error("scheduled_send_at", "Formato de fecha y hora no válido.")
				else:
					local_dt = parsed.replace(tzinfo=CHILE_TZ)
					now_cl = get_chile_now()
					max_dt = datetime(now_cl.year, 12, 25, 0, 0, tzinfo=CHILE_TZ)
					min_dec = datetime(now_cl.year, 12, 1, 0, 0, tzinfo=CHILE_TZ)
					if local_dt < min_dec or local_dt > max_dt:
						self.add_error(
							"scheduled_send_at",
							f"El envío programado debe ser en diciembre, hasta el 25/12/{now_cl.year} a las 00:00 hrs.",
						)
					else:
						self.parsed_scheduled_dt = local_dt
		else:
			self.parsed_scheduled_dt = None

		metodo_pago = cleaned_data.get("metodo_pago")
		comprobante = cleaned_data.get("comprobante")
		if metodo_pago == PaymentMethod.TRANSFER and not comprobante:
			self.add_error(
				"comprobante",
				"Para pagos por transferencia debes adjuntar obligatoriamente el comprobante.",
			)

		return cleaned_data

	def save(self) -> GiftcardOrder:
		from .emails import GIFTCARD_BONUS_BY_CLASSES

		token = (self.cleaned_data.get("submission_token") or "").strip() or uuid4().hex
		existing = GiftcardOrder.objects.filter(submission_token=token).first()
		if existing:
			return existing

		comprobante = self.cleaned_data.get("comprobante")
		comprobante_path = None
		if comprobante:
			extension = Path(comprobante.name).suffix.lower()
			filename = f"giftcards/comprobantes/{uuid4().hex}{extension}"
			comprobante_path = default_storage.save(filename, comprobante)

		bonus_classes = GIFTCARD_BONUS_BY_CLASSES.get(self.plan.clases_por_mes, 1)
		order = GiftcardOrder.objects.create(
			plan=self.plan,
			bonus_classes=bonus_classes,
			precio_total=self.plan.precio_mensual,
			design_key=self.cleaned_data["design_key"],
			dedicatoria=self.cleaned_data.get("dedicatoria") or None,
			buyer_name=self.cleaned_data["buyer_name"].strip(),
			buyer_rut=self.cleaned_data["buyer_rut"],
			buyer_email=self.cleaned_data["buyer_email"],
			recipient_name=self.cleaned_data["recipient_name"].strip(),
			recipient_rut=self.cleaned_data["recipient_rut"],
			recipient_email=self.cleaned_data["recipient_email"],
			send_immediately=bool(self.cleaned_data.get("send_immediately")),
			scheduled_send_at=self.parsed_scheduled_dt,
			metodo_pago=self.cleaned_data["metodo_pago"],
			comprobante_path=comprobante_path,
			estado=GiftcardOrderStatus.PENDING,
			submission_token=token,
		)
		return order
