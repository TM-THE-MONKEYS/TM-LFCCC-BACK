"""Verifica (e, se pedido, corrige) SKUs fora da regra da etiqueta.

Uso (no servidor, dentro do container da API):
    python -m app.sku_tools check          # só lista, não altera nada
    python -m app.sku_tools fix            # mostra o que mudaria (simulação)
    python -m app.sku_tools fix --apply    # renomeia e imprime "antigo -> novo"

As vendas antigas guardam o SKU da época (product_sku) e não são alteradas.
Depois do fix, reimprima as etiquetas dos produtos da lista.
"""

from __future__ import annotations

import argparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.sku import is_valid_sku
from app.models.product import Product
from app.services.product_service import ProductService


def invalid_products(db: Session) -> list[Product]:
    products = db.scalars(select(Product).order_by(Product.created_at)).all()
    return [p for p in products if not is_valid_sku(p.sku)]


def fix_invalid(db: Session) -> list[tuple[Product, str]]:
    """Gera um SKU novo para cada produto fora da regra (na sessão; quem chama faz commit)."""
    service = ProductService(db)
    changes: list[tuple[Product, str]] = []
    for product in invalid_products(db):
        old = product.sku
        product.sku = service.generate_sku(product.category)
        db.flush()
        changes.append((product, old))
    return changes


def _cmd_check(_: argparse.Namespace) -> None:
    db = SessionLocal()
    try:
        bad = invalid_products(db)
        if not bad:
            print("Todos os SKUs seguem a regra.")
            return
        print(f"{len(bad)} produto(s) com SKU fora da regra:")
        for p in bad:
            status = "ativo" if p.is_active else "inativo"
            print(f"  {p.sku!r:<30} {p.name} ({status})")
    finally:
        db.close()


def _cmd_fix(args: argparse.Namespace) -> None:
    db = SessionLocal()
    try:
        changes = fix_invalid(db)
        if not changes:
            print("Nada a corrigir.")
            db.rollback()
            return
        for product, old in changes:
            print(f"  {old!r:<30} -> {product.sku}  {product.name}")
        if args.apply:
            db.commit()
            print(f"{len(changes)} SKU(s) alterado(s). Reimprima as etiquetas desses produtos.")
        else:
            db.rollback()
            print("Simulação: nada foi alterado. Rode com --apply para gravar.")
    finally:
        db.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.sku_tools", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="Lista SKUs fora da regra").set_defaults(func=_cmd_check)
    fix = sub.add_parser("fix", help="Gera SKUs novos para os fora da regra")
    fix.add_argument("--apply", action="store_true", help="Grava as mudanças")
    fix.set_defaults(func=_cmd_fix)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
