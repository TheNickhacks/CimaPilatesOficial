import secrets
from django.db import migrations


COUPON_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _generate_random_code(existing_codes):
    while True:
        part1 = "".join(secrets.choice(COUPON_ALPHABET) for _ in range(4))
        part2 = "".join(secrets.choice(COUPON_ALPHABET) for _ in range(4))
        code = f"VN-{part1}-{part2}"
        if code not in existing_codes:
            existing_codes.add(code)
            return code


def _column_names(connection, table_name):
    with connection.cursor() as cursor:
        description = connection.introspection.get_table_description(cursor, table_name)
    return {column.name for column in description}


def add_benefit_coupons_schema(apps, schema_editor):
    connection = schema_editor.connection
    vendor = connection.vendor

    with connection.cursor() as cursor:
        tables = set(connection.introspection.table_names(cursor))

    if "cupones_beneficios" not in tables:
        if vendor == "postgresql":
            schema_editor.execute(
                """
                CREATE TABLE cupones_beneficios (
                    id BIGSERIAL PRIMARY KEY,
                    code VARCHAR(32) NOT NULL UNIQUE,
                    coupon_type VARCHAR(30) NOT NULL,
                    partner_name VARCHAR(100) NOT NULL DEFAULT 'Vale Nails',
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    sent_to_email VARCHAR(100),
                    sent_to_name VARCHAR(100),
                    sent_at TIMESTAMPTZ,
                    sent_by_id UUID REFERENCES usuarios(id) ON DELETE SET NULL,
                    used_by_email VARCHAR(100),
                    used_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_cupones_beneficios_type_active ON cupones_beneficios(coupon_type, is_active);"
            )
        else:
            schema_editor.execute(
                """
                CREATE TABLE cupones_beneficios (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code VARCHAR(32) NOT NULL UNIQUE,
                    coupon_type VARCHAR(30) NOT NULL,
                    partner_name VARCHAR(100) NOT NULL DEFAULT 'Vale Nails',
                    is_active BOOLEAN NOT NULL DEFAULT 1,
                    sent_to_email VARCHAR(100),
                    sent_to_name VARCHAR(100),
                    sent_at DATETIME,
                    sent_by_id CHAR(32),
                    used_by_email VARCHAR(100),
                    used_at DATETIME,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            schema_editor.execute(
                "CREATE INDEX IF NOT EXISTS idx_cupones_beneficios_type_active ON cupones_beneficios(coupon_type, is_active);"
            )

    if "solicitudes_clase_suelta" in tables:
        cols_single = _column_names(connection, "solicitudes_clase_suelta")
        if "codigo_cupon" not in cols_single:
            schema_editor.execute("ALTER TABLE solicitudes_clase_suelta ADD COLUMN codigo_cupon VARCHAR(32)")

    if "solicitudes_planes" in tables:
        cols_plan = _column_names(connection, "solicitudes_planes")
        if "codigo_cupon" not in cols_plan:
            schema_editor.execute("ALTER TABLE solicitudes_planes ADD COLUMN codigo_cupon VARCHAR(32)")
        if "descuento_porcentaje" not in cols_plan:
            schema_editor.execute("ALTER TABLE solicitudes_planes ADD COLUMN descuento_porcentaje INTEGER DEFAULT 0")

    # Seed initial pool of 30 active coupons for each type
    with connection.cursor() as cursor:
        cursor.execute("SELECT code FROM cupones_beneficios")
        existing_codes = {row[0] for row in cursor.fetchall()}

        for ctype in ("primera_clase_gratis", "descuento_10_plan"):
            cursor.execute(
                "SELECT COUNT(*) FROM cupones_beneficios WHERE coupon_type = %s AND is_active = %s",
                [ctype, True],
            )
            active_count = cursor.fetchone()[0] or 0
            missing = max(30 - active_count, 0)
            for _ in range(missing):
                code = _generate_random_code(existing_codes)
                cursor.execute(
                    """
                    INSERT INTO cupones_beneficios (code, coupon_type, partner_name, is_active)
                    VALUES (%s, %s, %s, %s)
                    """,
                    [code, ctype, "Vale Nails", True],
                )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0018_add_plan_am"),
    ]

    operations = [
        migrations.RunPython(add_benefit_coupons_schema, migrations.RunPython.noop),
    ]

