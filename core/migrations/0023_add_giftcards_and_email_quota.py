from django.db import migrations


def add_giftcards_and_email_quota_schema(apps, schema_editor):
    connection = schema_editor.connection
    vendor = connection.vendor

    with connection.cursor() as cursor:
        tables = set(connection.introspection.table_names(cursor))

    if "giftcards" not in tables:
        if vendor == "postgresql":
            schema_editor.execute(
                """
                CREATE TABLE giftcards (
                    id BIGSERIAL PRIMARY KEY,
                    coupon_id BIGINT UNIQUE REFERENCES cupones_beneficios(id) ON DELETE SET NULL,
                    plan_id BIGINT NOT NULL REFERENCES planes_catalogo(id) ON DELETE RESTRICT,
                    bonus_classes INTEGER NOT NULL DEFAULT 1,
                    precio_total INTEGER NOT NULL DEFAULT 0,
                    design_key VARCHAR(30) NOT NULL DEFAULT 'design_1',
                    dedicatoria TEXT,
                    buyer_name VARCHAR(150) NOT NULL,
                    buyer_rut VARCHAR(15) NOT NULL,
                    buyer_email VARCHAR(100) NOT NULL,
                    recipient_name VARCHAR(150) NOT NULL,
                    recipient_rut VARCHAR(15) NOT NULL,
                    recipient_email VARCHAR(100) NOT NULL,
                    send_immediately BOOLEAN NOT NULL DEFAULT FALSE,
                    scheduled_send_at TIMESTAMPTZ,
                    metodo_pago VARCHAR(20) NOT NULL DEFAULT 'transferencia',
                    comprobante_path VARCHAR(255),
                    estado VARCHAR(20) NOT NULL DEFAULT 'pendiente',
                    approved_by_id UUID REFERENCES usuarios(id) ON DELETE SET NULL,
                    approved_at TIMESTAMPTZ,
                    sent_at TIMESTAMPTZ,
                    expires_at TIMESTAMPTZ,
                    redeemed_by_id UUID REFERENCES usuarios(id) ON DELETE SET NULL,
                    redeemed_plan_request_id BIGINT REFERENCES solicitudes_planes(id) ON DELETE SET NULL,
                    redeemed_at TIMESTAMPTZ,
                    submission_token VARCHAR(64) UNIQUE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_giftcards_estado_sched ON giftcards(estado, scheduled_send_at);"
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_giftcards_buyer_email ON giftcards(buyer_email);"
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_giftcards_recipient_email ON giftcards(recipient_email);"
            )
        else:
            schema_editor.execute(
                """
                CREATE TABLE giftcards (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    coupon_id INTEGER UNIQUE,
                    plan_id INTEGER NOT NULL,
                    bonus_classes INTEGER NOT NULL DEFAULT 1,
                    precio_total INTEGER NOT NULL DEFAULT 0,
                    design_key VARCHAR(30) NOT NULL DEFAULT 'design_1',
                    dedicatoria TEXT,
                    buyer_name VARCHAR(150) NOT NULL,
                    buyer_rut VARCHAR(15) NOT NULL,
                    buyer_email VARCHAR(100) NOT NULL,
                    recipient_name VARCHAR(150) NOT NULL,
                    recipient_rut VARCHAR(15) NOT NULL,
                    recipient_email VARCHAR(100) NOT NULL,
                    send_immediately BOOLEAN NOT NULL DEFAULT 0,
                    scheduled_send_at DATETIME,
                    metodo_pago VARCHAR(20) NOT NULL DEFAULT 'transferencia',
                    comprobante_path VARCHAR(255),
                    estado VARCHAR(20) NOT NULL DEFAULT 'pendiente',
                    approved_by_id CHAR(32),
                    approved_at DATETIME,
                    sent_at DATETIME,
                    expires_at DATETIME,
                    redeemed_by_id CHAR(32),
                    redeemed_plan_request_id INTEGER,
                    redeemed_at DATETIME,
                    submission_token VARCHAR(64) UNIQUE,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

    if "email_daily_counters" not in tables:
        if vendor == "postgresql":
            schema_editor.execute(
                """
                CREATE TABLE email_daily_counters (
                    id BIGSERIAL PRIMARY KEY,
                    account_email VARCHAR(120) NOT NULL,
                    date_cl DATE NOT NULL,
                    sent_count INTEGER NOT NULL DEFAULT 0,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT uq_email_daily_account_date UNIQUE (account_email, date_cl)
                )
                """
            )
        else:
            schema_editor.execute(
                """
                CREATE TABLE email_daily_counters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_email VARCHAR(120) NOT NULL,
                    date_cl DATE NOT NULL,
                    sent_count INTEGER NOT NULL DEFAULT 0,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (account_email, date_cl)
                )
                """
            )

    if "email_delivery_queue" not in tables:
        if vendor == "postgresql":
            schema_editor.execute(
                """
                CREATE TABLE email_delivery_queue (
                    id BIGSERIAL PRIMARY KEY,
                    idempotency_key VARCHAR(120) NOT NULL UNIQUE,
                    category VARCHAR(40) NOT NULL DEFAULT 'general',
                    preferred_account VARCHAR(120) NOT NULL,
                    sent_from_account VARCHAR(120),
                    to_email VARCHAR(150) NOT NULL,
                    bcc_emails TEXT,
                    subject VARCHAR(255) NOT NULL,
                    text_body TEXT NOT NULL,
                    html_body TEXT NOT NULL,
                    scheduled_for TIMESTAMPTZ NOT NULL,
                    status VARCHAR(20) NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    last_error TEXT,
                    giftcard_id BIGINT REFERENCES giftcards(id) ON DELETE SET NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    sent_at TIMESTAMPTZ
                )
                """
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_email_queue_status_sched ON email_delivery_queue(status, scheduled_for);"
            )
        else:
            schema_editor.execute(
                """
                CREATE TABLE email_delivery_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    idempotency_key VARCHAR(120) NOT NULL UNIQUE,
                    category VARCHAR(40) NOT NULL DEFAULT 'general',
                    preferred_account VARCHAR(120) NOT NULL,
                    sent_from_account VARCHAR(120),
                    to_email VARCHAR(150) NOT NULL,
                    bcc_emails TEXT,
                    subject VARCHAR(255) NOT NULL,
                    text_body TEXT NOT NULL,
                    html_body TEXT NOT NULL,
                    scheduled_for DATETIME NOT NULL,
                    status VARCHAR(20) NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    last_error TEXT,
                    giftcard_id INTEGER,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    sent_at DATETIME
                )
                """
            )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0022_add_sede_to_agenda_clases"),
    ]

    operations = [
        migrations.RunPython(add_giftcards_and_email_quota_schema, migrations.RunPython.noop),
    ]
