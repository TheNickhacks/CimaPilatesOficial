"""Core app models mapped to existing Neon tables."""

from django.db import models


class LandingLead(models.Model):
	id = models.BigAutoField(primary_key=True)
	nombre = models.CharField(max_length=100)
	rut = models.CharField(max_length=15, null=True, blank=True)
	email = models.EmailField(max_length=100)
	telefono = models.CharField(max_length=20)
	registered_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		managed = False
		db_table = "landing_leads"

	def __str__(self) -> str:
		return f"{self.nombre} <{self.email}>"


class PlanCatalog(models.Model):
	id = models.BigAutoField(primary_key=True)
	slug = models.SlugField(max_length=50, unique=True)
	nombre = models.CharField(max_length=100)
	icono = models.CharField(max_length=10)
	clases_por_mes = models.PositiveIntegerField()
	frecuencia = models.CharField(max_length=60)
	precio_mensual = models.PositiveIntegerField()
	precio_trimestral = models.PositiveIntegerField()
	precio_semestral = models.PositiveIntegerField()
	link_pago = models.CharField(max_length=500, null=True, blank=True)
	link_pago_mensual = models.CharField(max_length=500, null=True, blank=True)
	link_pago_trimestral = models.CharField(max_length=500, null=True, blank=True)
	link_pago_semestral = models.CharField(max_length=500, null=True, blank=True)
	link_pago_prueba = models.CharField(max_length=500, null=True, blank=True)
	link_pago_suelta = models.CharField(max_length=500, null=True, blank=True)
	es_clase_suelta = models.BooleanField(default=False)
	destacado = models.BooleanField(default=False)
	descripcion = models.CharField(max_length=255, null=True, blank=True)
	activo = models.BooleanField(default=True)
	orden = models.PositiveIntegerField(default=0)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		managed = False
		db_table = "planes_catalogo"
		ordering = ("orden", "id")

	def __str__(self) -> str:
		return self.nombre

	@property
	def weekly_class_limit(self) -> int:
		if self.es_clase_suelta:
			return 1
		return max(self.clases_por_mes // 4, 1)

	@property
	def precio_mensual_formateado(self) -> str:
		return f"{self.precio_mensual:,}".replace(",", ".")

	@property
	def precio_trimestral_formateado(self) -> str:
		return f"{self.precio_trimestral:,}".replace(",", ".")

	@property
	def precio_semestral_formateado(self) -> str:
		return f"{self.precio_semestral:,}".replace(",", ".")


class PlanRequestStatus(models.TextChoices):
	PENDING = "pendiente", "Pendiente"
	UNDER_REVIEW = "en_revision", "En revision"
	CONFIRMED = "confirmado", "Confirmado"
	REJECTED = "rechazado", "Rechazado"


class PlanBillingPeriod(models.TextChoices):
	MONTHLY = "monthly", "Mensual"
	QUARTERLY = "quarterly", "Trimestral"
	SEMESTER = "semester", "Semestral"


class PaymentMethod(models.TextChoices):
	IN_STUDIO = "presencial", "Pago en estudio"
	TRANSFER = "transferencia", "Transferencia"
	LINK = "link_pago", "Link de pago"
	COUPON = "cupon", "Cupón beneficio"


class PlanRequest(models.Model):
	id = models.BigAutoField(primary_key=True)
	user = models.ForeignKey(
		"accounts.User",
		on_delete=models.CASCADE,
		db_column="user_id",
		related_name="plan_requests",
	)
	plan = models.ForeignKey(
		PlanCatalog,
		on_delete=models.PROTECT,
		db_column="plan_id",
		related_name="requests",
	)
	periodo = models.CharField(max_length=20, choices=PlanBillingPeriod.choices)
	metodo_pago = models.CharField(max_length=20, choices=PaymentMethod.choices, default=PaymentMethod.IN_STUDIO)
	detalle_transferencia = models.TextField(null=True, blank=True)
	notas = models.TextField(null=True, blank=True)
	comprobante_path = models.CharField(max_length=255, null=True, blank=True)
	codigo_cupon = models.CharField(max_length=32, null=True, blank=True)
	descuento_porcentaje = models.PositiveIntegerField(default=0)
	estado = models.CharField(max_length=20, choices=PlanRequestStatus.choices, default=PlanRequestStatus.PENDING)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		managed = False
		db_table = "solicitudes_planes"
		ordering = ("-created_at",)

	@property
	def comprobante_url(self) -> str | None:
		if not self.comprobante_path:
			return None
		path = str(self.comprobante_path).strip()
		if not path:
			return None
		if path.startswith("http://") or path.startswith("https://"):
			return path
		if path.startswith("/media/"):
			return path
		if path.startswith("media/"):
			return f"/{path}"
		if path.startswith("/"):
			return path
		from django.conf import settings
		media_url = settings.MEDIA_URL.rstrip('/')
		return f"{media_url}/{path}"

	@property
	def precio_base(self) -> int:
		if self.periodo == PlanBillingPeriod.MONTHLY:
			return int(self.plan.precio_mensual or 0)
		if self.periodo == PlanBillingPeriod.QUARTERLY:
			return int(self.plan.precio_trimestral or 0)
		return int(self.plan.precio_semestral or 0)

	@property
	def monto_descuento(self) -> int:
		pct = int(self.descuento_porcentaje or 0)
		if pct <= 0:
			return 0
		return int(round(self.precio_base * (pct / 100.0)))

	@property
	def precio_final(self) -> int:
		return max(self.precio_base - self.monto_descuento, 0)

	def __str__(self) -> str:
		return f"{self.user_id} - {self.plan.nombre} ({self.get_estado_display()})"


class ClassSession(models.Model):
	id = models.BigAutoField(primary_key=True)
	sede = models.CharField(
		max_length=30,
		choices=(
			("puente_alto", "Puente Alto"),
			("san_miguel", "San Miguel"),
		),
		default="puente_alto",
		db_column="sede",
	)
	starts_at = models.DateTimeField()
	ends_at = models.DateTimeField()
	capacidad_maxima = models.PositiveIntegerField(default=8)
	is_blocked = models.BooleanField(default=False)
	blocked_reason = models.TextField(null=True, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		managed = False
		db_table = "agenda_clases"
		ordering = ("starts_at",)
		unique_together = (("sede", "starts_at"),)

	@property
	def sede_label(self) -> str:
		return "San Miguel" if self.sede == "san_miguel" else "Puente Alto"

	@property
	def sede_address(self) -> str:
		if self.sede == "san_miguel":
			return "Fernando Lazcano 1496-A, 2do Piso, San Miguel (Metro El Llano)"
		return "Av. Concha y Toro 3346, Local 41 (4to Piso), Puente Alto"

	def __str__(self) -> str:
		return f"Clase {self.sede_label} · {self.starts_at}"


class ClassReservation(models.Model):
	id = models.BigAutoField(primary_key=True)
	class_session = models.ForeignKey(
		ClassSession,
		on_delete=models.CASCADE,
		db_column="class_session_id",
		related_name="reservations",
	)
	user = models.ForeignKey(
		"accounts.User",
		on_delete=models.CASCADE,
		db_column="user_id",
		related_name="class_reservations",
	)
	nota = models.TextField(null=True, blank=True)
	confirmation_requested_at = models.DateTimeField(null=True, blank=True)
	confirmed_at = models.DateTimeField(null=True, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		managed = False
		db_table = "reservas_clases"
		ordering = ("class_session__starts_at",)
		unique_together = (("class_session", "user"),)

	def __str__(self) -> str:
		return f"{self.user_id} - {self.class_session_id}"


class SingleClassBookingStatus(models.TextChoices):
	PENDING = "pendiente", "Pendiente"
	CONFIRMED = "confirmada", "Confirmada"
	REJECTED = "rechazada", "Rechazada"
	CANCELLED = "cancelada", "Cancelada"


class SingleClassType(models.TextChoices):
	PRUEBA = "prueba", "Clase de Prueba ($5.000)"
	SUELTA = "suelta", "Clase Suelta ($9.990)"
	GRATIS = "gratis", "Clase Gratis Puertas Abiertas ($0)"
	BLOQUEO = "bloqueo", "Cupo Bloqueado"



class SingleClassBooking(models.Model):
	id = models.BigAutoField(primary_key=True)
	class_session = models.ForeignKey(
		ClassSession,
		on_delete=models.CASCADE,
		db_column="class_session_id",
		related_name="single_class_bookings",
	)
	nombre = models.CharField(max_length=100)
	apellido = models.CharField(max_length=100, null=True, blank=True)
	rut = models.CharField(max_length=15)
	email = models.EmailField(max_length=100)
	telefono = models.CharField(max_length=20)
	edad = models.IntegerField(null=True, blank=True)
	operaciones_lesiones = models.TextField(null=True, blank=True)
	condiciones_medicas = models.TextField(null=True, blank=True)
	metodo_pago = models.CharField(max_length=20, choices=PaymentMethod.choices, default=PaymentMethod.IN_STUDIO)
	notas = models.TextField(null=True, blank=True)
	comprobante_path = models.CharField(max_length=255, null=True, blank=True)
	codigo_cupon = models.CharField(max_length=32, null=True, blank=True)
	tipo_clase = models.CharField(
		max_length=30,
		choices=SingleClassType.choices,
		default=SingleClassType.PRUEBA,
	)
	estado = models.CharField(max_length=20, choices=SingleClassBookingStatus.choices, default=SingleClassBookingStatus.PENDING)
	asistio = models.BooleanField(default=False)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		managed = False
		db_table = "solicitudes_clase_suelta"
		ordering = ("-created_at",)

	@property
	def comprobante_url(self) -> str | None:
		if not self.comprobante_path:
			return None
		path = str(self.comprobante_path).strip()
		if not path:
			return None
		if path.startswith("http://") or path.startswith("https://"):
			return path
		if path.startswith("/media/"):
			return path
		if path.startswith("media/"):
			return f"/{path}"
		if path.startswith("/"):
			return path
		from django.conf import settings
		media_url = settings.MEDIA_URL.rstrip('/')
		return f"{media_url}/{path}"

	def __str__(self) -> str:
		return f"{self.nombre} {self.apellido or ''} - {self.class_session_id}".strip()


class ClassCreditAdjustment(models.Model):
	id = models.BigAutoField(primary_key=True)
	user = models.ForeignKey(
		"accounts.User",
		on_delete=models.CASCADE,
		db_column="user_id",
		related_name="class_credit_adjustments",
	)
	plan_request = models.ForeignKey(
		PlanRequest,
		on_delete=models.CASCADE,
		db_column="plan_request_id",
		related_name="class_credit_adjustments",
		null=True,
		blank=True,
	)
	cantidad = models.IntegerField()
	motivo = models.TextField(null=True, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		managed = False
		db_table = "ajustes_clases"
		ordering = ("-created_at",)

	def __str__(self) -> str:
		return f"{self.user_id} +{self.cantidad}"


class TeacherShiftKind(models.TextChoices):
	AM = "am", "AM"
	PM = "pm", "PM"
	SATURDAY = "sabado", "Sabado"


class TeacherWorkShift(models.Model):
	id = models.BigAutoField(primary_key=True)
	teacher = models.ForeignKey(
		"accounts.User",
		on_delete=models.CASCADE,
		db_column="teacher_id",
		related_name="teacher_work_shifts",
	)
	shift_date = models.DateField()
	shift_kind = models.CharField(max_length=20, choices=TeacherShiftKind.choices)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		managed = False
		db_table = "turnos_profesoras"
		ordering = ("shift_date", "shift_kind")
		unique_together = (("teacher", "shift_date", "shift_kind"),)

	def __str__(self) -> str:
		return f"{self.teacher_id} - {self.shift_date} - {self.shift_kind}"


class TeacherMonthlyShift(models.Model):
	id = models.BigAutoField(primary_key=True)
	teacher = models.ForeignKey(
		"accounts.User",
		on_delete=models.CASCADE,
		db_column="teacher_id",
		related_name="teacher_monthly_shifts",
	)
	year = models.PositiveIntegerField()
	month = models.PositiveIntegerField()
	shift_kind = models.CharField(max_length=20, choices=TeacherShiftKind.choices)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		managed = False
		db_table = "turnos_profesoras_mensual"
		ordering = ("year", "month", "shift_kind")
		unique_together = (("teacher", "year", "month", "shift_kind"),)

	def __str__(self) -> str:
		return f"{self.teacher_id} - {self.year}-{self.month:02d} - {self.shift_kind}"


class TeacherHoursAdjustment(models.Model):
	id = models.BigAutoField(primary_key=True)
	teacher = models.ForeignKey(
		"accounts.User",
		on_delete=models.CASCADE,
		db_column="teacher_id",
		related_name="teacher_hours_adjustments",
	)
	year = models.PositiveIntegerField()
	month = models.PositiveIntegerField()
	minutes_delta = models.IntegerField()
	reason = models.TextField(null=True, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		managed = False
		db_table = "ajustes_horas_profesoras"
		ordering = ("-created_at",)

	def __str__(self) -> str:
		return f"{self.teacher_id} {self.year}-{self.month:02d} {self.minutes_delta}m"


class ClassAttendance(models.Model):
	id = models.BigAutoField(primary_key=True)
	class_session = models.ForeignKey(
		ClassSession,
		on_delete=models.CASCADE,
		db_column="class_session_id",
		related_name="attendance_records",
	)
	user = models.ForeignKey(
		"accounts.User",
		on_delete=models.CASCADE,
		db_column="user_id",
		related_name="class_attendance_records",
	)
	teacher = models.ForeignKey(
		"accounts.User",
		on_delete=models.SET_NULL,
		db_column="teacher_id",
		related_name="marked_attendance_records",
		null=True,
		blank=True,
	)
	present = models.BooleanField(default=False)
	marked_at = models.DateTimeField(auto_now=True)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		managed = False
		db_table = "asistencias_clases"
		ordering = ("class_session__starts_at", "user__nombre", "user__apellido")
		unique_together = (("class_session", "user"),)

	def __str__(self) -> str:
		return f"{self.class_session_id} - {self.user_id} - {self.present}"


class TeacherSessionNote(models.Model):
	id = models.BigAutoField(primary_key=True)
	class_session = models.ForeignKey(
		ClassSession,
		on_delete=models.CASCADE,
		db_column="class_session_id",
		related_name="teacher_session_notes",
	)
	teacher = models.ForeignKey(
		"accounts.User",
		on_delete=models.CASCADE,
		db_column="teacher_id",
		related_name="teacher_session_notes",
	)
	note = models.TextField()
	updated_at = models.DateTimeField(auto_now=True)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		managed = False
		db_table = "notas_profesoras_clases"
		ordering = ("-updated_at",)
		unique_together = (("class_session", "teacher"),)

	def __str__(self) -> str:
		return f"{self.teacher_id} - {self.class_session_id}"


class AdminActionType(models.TextChoices):
	PLAN_CONFIRMED = "plan_confirmado", "Plan confirmado"
	PLAN_REJECTED = "plan_rechazado", "Plan rechazado"
	PLAN_PRICE_UPDATED = "precio_plan_actualizado", "Precio de plan actualizado"
	CLASS_BOOKED = "clase_agendada", "Clase agendada"
	CLASS_BLOCKED = "clase_bloqueada", "Clase bloqueada"
	CLASS_UNBLOCKED = "clase_desbloqueada", "Clase desbloqueada"
	TEACHER_HOURS_ADJUSTED = "horas_profesora_ajustadas", "Horas de profesora ajustadas"
	BONUS_CLASSES_ADDED = "clases_extra_agregadas", "Clases extra agregadas"
	CLASS_REMOVED = "clase_removida", "Clase removida por administración"


class AdminActionLog(models.Model):
    id = models.BigAutoField(primary_key=True)
    actor = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        db_column="actor_id",
        related_name="admin_actions",
        null=True,
        blank=True,
    )
    action_type = models.CharField(max_length=50, choices=AdminActionType.choices)
    target_user = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        db_column="target_user_id",
        related_name="targeted_admin_actions",
        null=True,
        blank=True,
    )
    plan_request = models.ForeignKey(
        PlanRequest,
        on_delete=models.SET_NULL,
        db_column="plan_request_id",
        related_name="admin_action_logs",
        null=True,
        blank=True,
    )
    class_session = models.ForeignKey(
        ClassSession,
        on_delete=models.SET_NULL,
        db_column="class_session_id",
        related_name="admin_action_logs",
        null=True,
        blank=True,
    )
    details = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "registro_admin_acciones"
        ordering = ("-created_at",)

    def __str__(self) -> str:
        return f"{self.get_action_type_display()} - {self.created_at:%Y-%m-%d %H:%M}"


class SystemSetting(models.Model):
	id = models.BigAutoField(primary_key=True)
	key = models.CharField(max_length=100, unique=True)
	value = models.TextField(null=True, blank=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		managed = False
		db_table = "configuraciones_sistema"

	def __str__(self) -> str:
		return f"{self.key} = {self.value}"

	@classmethod
	def get_setting(cls, key: str, default: str = "") -> str:
		from django.core.cache import cache

		cache_key = f"cima_sys_setting_{key}"
		cached = cache.get(cache_key)
		if cached is not None:
			return default if cached == "__MISSING__" else cached
		try:
			obj = cls.objects.filter(key=key).first()
			if obj and obj.value is not None:
				cache.set(cache_key, obj.value, timeout=60)
				return obj.value
			cache.set(cache_key, "__MISSING__", timeout=60)
		except Exception:
			pass
		return default

	@classmethod
	def set_setting(cls, key: str, value: str) -> None:
		from django.core.cache import cache

		try:
			obj, _ = cls.objects.get_or_create(key=key)
			obj.value = str(value)
			obj.save()
			cache.set(f"cima_sys_setting_{key}", str(value), timeout=60)
		except Exception:
			pass


class BenefitCouponType(models.TextChoices):
	FREE_TRIAL = "primera_clase_gratis", "Primera Clase Gratis"
	DISCOUNT_10 = "descuento_10_plan", "10% de Descuento en Plan"
	GIFTCARD = "giftcard", "Giftcard Digital"


class BenefitCoupon(models.Model):
	id = models.BigAutoField(primary_key=True)
	code = models.CharField(max_length=32, unique=True)
	coupon_type = models.CharField(max_length=30, choices=BenefitCouponType.choices)
	partner_name = models.CharField(max_length=100, default="Style.plus x Cima.Pilates")
	is_active = models.BooleanField(default=True)
	sent_to_email = models.EmailField(max_length=100, null=True, blank=True)
	sent_to_name = models.CharField(max_length=100, null=True, blank=True)
	sent_at = models.DateTimeField(null=True, blank=True)
	sent_by = models.ForeignKey(
		"accounts.User",
		on_delete=models.SET_NULL,
		db_column="sent_by_id",
		related_name="sent_benefit_coupons",
		null=True,
		blank=True,
	)
	used_by_email = models.EmailField(max_length=100, null=True, blank=True)
	used_by_rut = models.CharField(max_length=15, null=True, blank=True)
	used_at = models.DateTimeField(null=True, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		managed = False
		db_table = "cupones_beneficios"
		ordering = ("-created_at",)

	def __str__(self) -> str:
		return f"{self.code} ({self.get_coupon_type_display()})"


class BenefitCouponUsage(models.Model):
	id = models.BigAutoField(primary_key=True)
	coupon = models.ForeignKey(
		BenefitCoupon,
		on_delete=models.CASCADE,
		db_column="coupon_id",
		related_name="usages",
	)
	codigo_cupon = models.CharField(max_length=32)
	tipo_cupon = models.CharField(max_length=30, choices=BenefitCouponType.choices)
	email = models.EmailField(max_length=100)
	rut = models.CharField(max_length=15, null=True, blank=True)
	nombre = models.CharField(max_length=150, null=True, blank=True)
	user = models.ForeignKey(
		"accounts.User",
		on_delete=models.SET_NULL,
		db_column="user_id",
		related_name="benefit_coupon_usages",
		null=True,
		blank=True,
	)
	single_class_booking = models.ForeignKey(
		SingleClassBooking,
		on_delete=models.SET_NULL,
		db_column="single_class_booking_id",
		related_name="benefit_coupon_usages",
		null=True,
		blank=True,
	)
	plan_request = models.ForeignKey(
		PlanRequest,
		on_delete=models.SET_NULL,
		db_column="plan_request_id",
		related_name="benefit_coupon_usages",
		null=True,
		blank=True,
	)
	used_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		managed = False
		db_table = "registro_uso_cupones"
		ordering = ("-used_at",)

	def __str__(self) -> str:
		return f"{self.codigo_cupon} ({self.get_tipo_cupon_display()}) - {self.email}"


class StudentPartnerCoupon(models.Model):
	id = models.BigAutoField(primary_key=True)
	user = models.OneToOneField(
		"accounts.User",
		on_delete=models.CASCADE,
		db_column="user_id",
		related_name="styleplus_coupon",
	)
	plan_request = models.ForeignKey(
		PlanRequest,
		on_delete=models.SET_NULL,
		db_column="plan_request_id",
		related_name="styleplus_coupons",
		null=True,
		blank=True,
	)
	email = models.EmailField(max_length=100)
	rut = models.CharField(max_length=15, null=True, blank=True)
	nombre_alumna = models.CharField(max_length=150, null=True, blank=True)
	code = models.CharField(max_length=32, unique=True)
	descuento_porcentaje = models.PositiveIntegerField(default=10)
	is_active = models.BooleanField(default=True)
	email_sent = models.BooleanField(default=False)
	sent_at = models.DateTimeField(null=True, blank=True)
	used_at = models.DateTimeField(null=True, blank=True)
	validated_by = models.ForeignKey(
		"accounts.User",
		on_delete=models.SET_NULL,
		db_column="validated_by_id",
		related_name="validated_styleplus_coupons",
		null=True,
		blank=True,
	)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		managed = False
		db_table = "cupones_alumnas_styleplus"
		ordering = ("-created_at",)

	def __str__(self) -> str:
		return f"{self.code} - {self.email} ({'Activo' if self.is_active else 'Usado'})"


class GiftcardOrderStatus(models.TextChoices):
	PENDING = "pendiente", "Pendiente"
	APPROVED = "aprobada", "Aprobada (por enviar)"
	SENT = "enviada", "Enviada"
	REDEEMED = "canjeada", "Canjeada"
	REJECTED = "rechazada", "Rechazada"


class GiftcardOrder(models.Model):
	id = models.BigAutoField(primary_key=True)
	coupon = models.OneToOneField(
		BenefitCoupon,
		on_delete=models.SET_NULL,
		db_column="coupon_id",
		related_name="giftcard_order",
		null=True,
		blank=True,
	)
	plan = models.ForeignKey(
		PlanCatalog,
		on_delete=models.PROTECT,
		db_column="plan_id",
		related_name="giftcard_orders",
	)
	bonus_classes = models.PositiveIntegerField(default=1)
	precio_total = models.PositiveIntegerField(default=0)
	design_key = models.CharField(max_length=30, default="design_1")
	dedicatoria = models.TextField(null=True, blank=True)
	buyer_name = models.CharField(max_length=150)
	buyer_rut = models.CharField(max_length=15)
	buyer_email = models.EmailField(max_length=100)
	recipient_name = models.CharField(max_length=150)
	recipient_rut = models.CharField(max_length=15)
	recipient_email = models.EmailField(max_length=100)
	send_immediately = models.BooleanField(default=False)
	scheduled_send_at = models.DateTimeField(null=True, blank=True)
	metodo_pago = models.CharField(max_length=20, choices=PaymentMethod.choices, default=PaymentMethod.TRANSFER)
	comprobante_path = models.CharField(max_length=255, null=True, blank=True)
	estado = models.CharField(max_length=20, choices=GiftcardOrderStatus.choices, default=GiftcardOrderStatus.PENDING)
	approved_by = models.ForeignKey(
		"accounts.User",
		on_delete=models.SET_NULL,
		db_column="approved_by_id",
		related_name="approved_giftcards",
		null=True,
		blank=True,
	)
	approved_at = models.DateTimeField(null=True, blank=True)
	sent_at = models.DateTimeField(null=True, blank=True)
	expires_at = models.DateTimeField(null=True, blank=True)
	redeemed_by = models.ForeignKey(
		"accounts.User",
		on_delete=models.SET_NULL,
		db_column="redeemed_by_id",
		related_name="redeemed_giftcards",
		null=True,
		blank=True,
	)
	redeemed_plan_request = models.ForeignKey(
		PlanRequest,
		on_delete=models.SET_NULL,
		db_column="redeemed_plan_request_id",
		related_name="giftcard_orders",
		null=True,
		blank=True,
	)
	redeemed_at = models.DateTimeField(null=True, blank=True)
	submission_token = models.CharField(max_length=64, unique=True, null=True, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		managed = False
		db_table = "giftcards"
		ordering = ("-created_at",)

	@property
	def total_classes(self) -> int:
		return int(self.plan.clases_por_mes or 0) + int(self.bonus_classes or 0)

	@property
	def precio_formateado(self) -> str:
		return f"{int(self.precio_total or 0):,}".replace(",", ".")

	@property
	def design_image_static_path(self) -> str:
		mapping = {
			"design_1": "img/giftcards/giftcard-1.png",
			"design_2": "img/giftcards/giftcard-2.png",
			"design_3": "img/giftcards/giftcard-3.png",
			"design_4": "img/giftcards/giftcard-4.png",
		}
		return mapping.get(self.design_key, "img/giftcards/giftcard-1.png")

	@property
	def comprobante_url(self) -> str | None:
		if not self.comprobante_path:
			return None
		path = str(self.comprobante_path).strip()
		if not path:
			return None
		if path.startswith("http://") or path.startswith("https://") or path.startswith("/media/") or path.startswith("/"):
			return path
		if path.startswith("media/"):
			return f"/{path}"
		from django.conf import settings
		media_url = settings.MEDIA_URL.rstrip("/")
		return f"{media_url}/{path}"

	def __str__(self) -> str:
		code = self.coupon.code if self.coupon_id else "SIN-CODIGO"
		return f"Giftcard #{self.id} ({code}) · {self.plan.nombre} +{self.bonus_classes} → {self.recipient_email}"


class EmailDailyCounter(models.Model):
	id = models.BigAutoField(primary_key=True)
	account_email = models.CharField(max_length=120)
	date_cl = models.DateField()
	sent_count = models.PositiveIntegerField(default=0)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		managed = False
		db_table = "email_daily_counters"
		unique_together = (("account_email", "date_cl"),)

	def __str__(self) -> str:
		return f"{self.account_email} ({self.date_cl}): {self.sent_count}/99"


class EmailQueueStatus(models.TextChoices):
	PENDING = "pending", "Pendiente"
	PROCESSING = "processing", "Procesando"
	SENT = "sent", "Enviado"
	FAILED = "failed", "Fallido"


class EmailDeliveryQueue(models.Model):
	id = models.BigAutoField(primary_key=True)
	idempotency_key = models.CharField(max_length=120, unique=True)
	category = models.CharField(max_length=40, default="general")
	preferred_account = models.CharField(max_length=120)
	sent_from_account = models.CharField(max_length=120, null=True, blank=True)
	to_email = models.EmailField(max_length=150)
	bcc_emails = models.TextField(null=True, blank=True)
	subject = models.CharField(max_length=255)
	text_body = models.TextField()
	html_body = models.TextField()
	scheduled_for = models.DateTimeField()
	status = models.CharField(max_length=20, choices=EmailQueueStatus.choices, default=EmailQueueStatus.PENDING)
	attempts = models.PositiveIntegerField(default=0)
	max_attempts = models.PositiveIntegerField(default=5)
	last_error = models.TextField(null=True, blank=True)
	giftcard = models.ForeignKey(
		GiftcardOrder,
		on_delete=models.SET_NULL,
		db_column="giftcard_id",
		related_name="queued_emails",
		null=True,
		blank=True,
	)
	created_at = models.DateTimeField(auto_now_add=True)
	sent_at = models.DateTimeField(null=True, blank=True)

	class Meta:
		managed = False
		db_table = "email_delivery_queue"
		ordering = ("scheduled_for", "id")

	def __str__(self) -> str:
		return f"[{self.status}] {self.category} -> {self.to_email} ({self.scheduled_for})"



