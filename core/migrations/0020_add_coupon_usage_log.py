from django.db import migrations


def _column_names(connection, table_name):
    with connection.cursor() as cursor:
        description = connection.introspection.get_table_description(cursor, table_name)
    return {column.name for column in description}


def add_coupon_usage_schema(apps, schema_editor):
    connection = schema_editor.connection
    vendor = connection.vendor

    with connection.cursor() as cursor:
        tables = set(connection.introspection.table_names(cursor))

    if "cupones_beneficios" in tables:
        cols_coupons = _column_names(connection, "cupones_beneficios")
        if "used_by_rut" not in cols_coupons:
            schema_editor.execute("ALTER TABLE cupones_beneficios ADD COLUMN used_by_rut VARCHAR(15)")

    if "registro_uso_cupones" not in tables:
        if vendor == "postgresql":
            schema_editor.execute(
                """
                CREATE TABLE registro_uso_cupones (
                    id BIGSERIAL PRIMARY KEY,
                    coupon_id BIGINT NOT NULL REFERENCES cupones_beneficios(id) ON DELETE CASCADE,
                    codigo_cupon VARCHAR(32) NOT NULL,
                    tipo_cupon VARCHAR(30) NOT NULL,
                    email VARCHAR(100) NOT NULL,
                    rut VARCHAR(15),
                    nombre VARCHAR(150),
                    user_id UUID REFERENCES usuarios(id) ON DELETE SET NULL,
                    single_class_booking_id BIGINT REFERENCES solicitudes_clase_suelta(id) ON DELETE SET NULL,
                    plan_request_id BIGINT REFERENCES solicitudes_planes(id) ON DELETE SET NULL,
                    used_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_registro_uso_cupones_email_tipo ON registro_uso_cupones(email, tipo_cupon);"
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_registro_uso_cupones_rut_tipo ON registro_uso_cupones(rut, tipo_cupon);"
            )
        else:
            schema_editor.execute(
                """
                CREATE TABLE registro_uso_cupones (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    coupon_id INTEGER NOT NULL REFERENCES cupones_beneficios(id) ON DELETE CASCADE,
                    codigo_cupon VARCHAR(32) NOT NULL,
                    tipo_cupon VARCHAR(30) NOT NULL,
                    email VARCHAR(100) NOT NULL,
                    rut VARCHAR(15),
                    nombre VARCHAR(150),
                    user_id CHAR(32),
                    single_class_booking_id INTEGER,
                    plan_request_id INTEGER,
                    used_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_registro_uso_cupones_email_tipo ON registro_uso_cupones(email, tipo_cupon);"
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_registro_uso_cupones_rut_tipo ON registro_uso_cupones(rut, tipo_cupon);"
            )


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0019_add_benefit_coupons"),
    ]

    operations = [
        migrations.RunPython(add_coupon_usage_schema, migrations.RunPython.noop),
    ]

