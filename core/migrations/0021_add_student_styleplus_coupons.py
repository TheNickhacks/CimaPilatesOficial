from django.db import migrations


def add_student_styleplus_coupons_schema(apps, schema_editor):
    connection = schema_editor.connection
    vendor = connection.vendor

    with connection.cursor() as cursor:
        tables = set(connection.introspection.table_names(cursor))

    if "cupones_alumnas_styleplus" not in tables:
        if vendor == "postgresql":
            schema_editor.execute(
                """
                CREATE TABLE cupones_alumnas_styleplus (
                    id BIGSERIAL PRIMARY KEY,
                    user_id UUID NOT NULL UNIQUE REFERENCES usuarios(id) ON DELETE CASCADE,
                    plan_request_id BIGINT REFERENCES solicitudes_planes(id) ON DELETE SET NULL,
                    email VARCHAR(100) NOT NULL,
                    rut VARCHAR(15),
                    nombre_alumna VARCHAR(150),
                    code VARCHAR(32) NOT NULL UNIQUE,
                    descuento_porcentaje INTEGER NOT NULL DEFAULT 10,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    email_sent BOOLEAN NOT NULL DEFAULT FALSE,
                    sent_at TIMESTAMPTZ,
                    used_at TIMESTAMPTZ,
                    validated_by_id UUID REFERENCES usuarios(id) ON DELETE SET NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_cupones_alumnas_styleplus_email ON cupones_alumnas_styleplus(email);"
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_cupones_alumnas_styleplus_code ON cupones_alumnas_styleplus(code);"
            )
        else:
            schema_editor.execute(
                """
                CREATE TABLE cupones_alumnas_styleplus (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id CHAR(32) NOT NULL UNIQUE,
                    plan_request_id INTEGER,
                    email VARCHAR(100) NOT NULL,
                    rut VARCHAR(15),
                    nombre_alumna VARCHAR(150),
                    code VARCHAR(32) NOT NULL UNIQUE,
                    descuento_porcentaje INTEGER NOT NULL DEFAULT 10,
                    is_active BOOLEAN NOT NULL DEFAULT 1,
                    email_sent BOOLEAN NOT NULL DEFAULT 0,
                    sent_at DATETIME,
                    used_at DATETIME,
                    validated_by_id CHAR(32),
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_cupones_alumnas_styleplus_email ON cupones_alumnas_styleplus(email);"
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_cupones_alumnas_styleplus_code ON cupones_alumnas_styleplus(code);"
            )


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0020_add_coupon_usage_log"),
    ]

    operations = [
        migrations.RunPython(add_student_styleplus_coupons_schema, migrations.RunPython.noop),
    ]

