from django.db import migrations


def add_sede_preferencia_to_usuarios(apps, schema_editor):
    connection = schema_editor.connection
    vendor = connection.vendor

    with connection.cursor() as cursor:
        tables = set(connection.introspection.table_names(cursor))

    if "usuarios" not in tables:
        return

    with connection.cursor() as cursor:
        description = connection.introspection.get_table_description(cursor, "usuarios")
        columns = {column.name for column in description}

    if "sede_preferencia" not in columns:
        schema_editor.execute(
            "ALTER TABLE usuarios ADD COLUMN sede_preferencia VARCHAR(30) NOT NULL DEFAULT 'puente_alto'"
        )

    schema_editor.execute(
        "UPDATE usuarios SET sede_preferencia = 'puente_alto' WHERE sede_preferencia IS NULL OR sede_preferencia = ''"
    )

    if vendor == "postgresql":
        schema_editor.execute(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'check_sede_preferencia') THEN
                    ALTER TABLE usuarios
                    ADD CONSTRAINT check_sede_preferencia
                    CHECK (sede_preferencia IN ('puente_alto', 'san_miguel'));
                END IF;
            END $$;
            """
        )


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0007_remove_remaining_profile_photo_fields"),
    ]

    operations = [
        migrations.RunPython(add_sede_preferencia_to_usuarios, migrations.RunPython.noop),
    ]
