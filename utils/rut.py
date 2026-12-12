import re


def normalize_rut(value: str) -> str:
    cleaned = re.sub(r"[^0-9kK]", "", value or "").upper()
    if len(cleaned) < 2:
        raise ValueError("Ingresa un RUT valido.")
    return f"{cleaned[:-1]}-{cleaned[-1]}"


def validate_rut_dv(value: str) -> str:
    """Valida RUT chileno incluyendo dígito verificador (módulo 11) y retorna formato 12345678-K."""
    cleaned = re.sub(r"[^0-9kK]", "", value or "").upper()
    if len(cleaned) < 7 or len(cleaned) > 9:
        raise ValueError("Ingresa un RUT chileno válido (ej: 12.345.678-9).")
    body, dv = cleaned[:-1], cleaned[-1]
    if not body.isdigit():
        raise ValueError("El cuerpo del RUT debe contener solo números.")

    reversed_digits = map(int, reversed(body))
    factors = [2, 3, 4, 5, 6, 7]
    total = sum(d * factors[i % 6] for i, d in enumerate(reversed_digits))
    remainder = 11 - (total % 11)
    expected_dv = "0" if remainder == 11 else ("K" if remainder == 10 else str(remainder))
    if dv != expected_dv:
        raise ValueError("El RUT ingresado no es válido (dígito verificador incorrecto).")
    return f"{int(body)}-{dv}"
