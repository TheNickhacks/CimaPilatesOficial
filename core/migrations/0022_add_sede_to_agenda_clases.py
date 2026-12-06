from django.db import migrations


def add_sede_to_agenda_clases(apps, schema_editor):
    connection = schema_editor.connection
    vendor = connection.vendor

    with connection.cursor() as cursor:
        tables = set(connection.introspection.table_names(cursor))

    if "agenda_clases" not in tables:
        return

    with connection.cursor() as cursor:
        description = connection.introspection.get_table_description(cursor, "agenda_clases")
        columns = {column.name for column in description}

    if "sede" not in columns:
        schema_editor.execute(
            "ALTER TABLE agenda_clases ADD COLUMN sede VARCHAR(30) NOT NULL DEFAULT 'puente_alto'"
        )

    schema_editor.execute(
        "UPDATE agenda_clases SET sede = 'puente_alto' WHERE sede IS NULL OR sede = ''"
    )

    if vendor == "postgresql":
        schema_editor.execute(
            "ALTER TABLE agenda_clases DROP CONSTRAINT IF EXISTS agenda_clases_starts_at_key"
        )
        schema_editor.execute(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'agenda_clases_sede_starts_at_key') THEN
                    ALTER TABLE agenda_clases
                    ADD CONSTRAINT agenda_clases_sede_starts_at_key
                    UNIQUE (sede, starts_at);
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'check_agenda_sede') THEN
                    ALTER TABLE agenda_clases
                    ADD CONSTRAINT check_agenda_sede
                    CHECK (sede IN ('puente_alto', 'san_miguel'));
                END IF;
            END $$;
            """
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0021_add_student_styleplus_coupons"),
    ]

    operations = [
        migrations.RunPython(add_sede_to_agenda_clases, migrations.RunPython.noop),
    ]
