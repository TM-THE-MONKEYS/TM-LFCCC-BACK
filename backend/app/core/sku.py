"""Regras de SKU — o SKU é impresso como código de barras (Code 128) na etiqueta.

Regra: até 10 caracteres, só letras A-Z (sem acento), números e hífen.
Assim o código cabe na etiqueta de 40 mm e o leitor (que "digita" como teclado)
não depende de acentos nem do layout do teclado.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from app.core.enums import ProductCategory

SKU_MAX_LENGTH = 10
SKU_PATTERN = re.compile(rf"^[A-Z0-9-]{{1,{SKU_MAX_LENGTH}}}$")
SKU_RULE_MESSAGE = (
    f"SKU inválido: use até {SKU_MAX_LENGTH} caracteres, só letras sem acento, "
    "números e hífen (ex.: CAM-0042)."
)

CATEGORY_PREFIX: dict[ProductCategory, str] = {
    ProductCategory.camiseta: "CAM",
    ProductCategory.calca: "CAL",
    ProductCategory.vestido: "VES",
    ProductCategory.saia: "SAI",
    ProductCategory.jaqueta: "JAQ",
    ProductCategory.calcado: "CAF",
    ProductCategory.acessorio: "ACE",
    ProductCategory.outro: "OUT",
}


def normalize_sku(value: str) -> str:
    return value.strip().upper()


def is_valid_sku(value: str) -> bool:
    return bool(SKU_PATTERN.match(value))


def next_sequence(prefix: str, existing_skus: Iterable[str]) -> int:
    """Maior número já usado com o prefixo (ex.: CAM-0041 → 41) + 1."""
    pattern = re.compile(rf"^{re.escape(prefix)}-(\d+)$")
    highest = 0
    for sku in existing_skus:
        match = pattern.match(sku)
        if match:
            highest = max(highest, int(match.group(1)))
    return highest + 1


def format_sku(prefix: str, number: int) -> str:
    return f"{prefix}-{number:04d}"
