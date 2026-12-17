import io
import uuid
from datetime import UTC, datetime

from fastapi import UploadFile
from PIL import Image, UnidentifiedImageError
from sqlalchemy import desc, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.database import on_commit, on_rollback
from app.core.enums import ProductCategory
from app.core.sku import (
    CATEGORY_PREFIX,
    SKU_RULE_MESSAGE,
    format_sku,
    is_valid_sku,
    next_sequence,
    normalize_sku,
)
from app.exceptions import ConflictError, InsufficientStockError, NotFoundError, UnprocessableError
from app.models.product import Product
from app.models.stock_adjustment import StockAdjustment
from app.models.user import User
from app.repositories.product_repository import ProductRepository
from app.schemas.product import ProductInput, ProductPatchInput
from app.storage.local import LocalStorage

# Pillow re-encode: strips EXIF/payloads and guarantees a real image (magic-bytes alone
# can be spoofed; decoding+saving via Pillow is the practical content check).
_ALLOWED_FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
_MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB
_READ_CHUNK = 64 * 1024


class ProductService:
    def __init__(self, db: Session, storage: LocalStorage | None = None) -> None:
        self._repo = ProductRepository(db)
        self._db = db
        self._storage = storage or LocalStorage()

    # ── Read ──────────────────────────────────────────────────────────────────

    def list_filtered(
        self,
        *,
        skip: int = 0,
        limit: int = 100,
        q: str | None = None,
        category: str | None = None,
        is_active: bool | None = True,
        in_stock: bool | None = None,
        sort: str | None = None,
    ) -> tuple[list[Product], int]:
        return self._repo.list_filtered(
            skip=skip,
            limit=limit,
            q=q,
            category=category,
            is_active=is_active,
            in_stock=in_stock,
            sort=sort,
        )

    def list_all(self, skip: int = 0, limit: int = 100) -> list[Product]:
        items, _ = self.list_filtered(skip=skip, limit=limit, is_active=True)
        return items

    def get_by_id(self, product_id: str) -> Product:
        product = self._repo.get_by_id(product_id)
        if product is None:
            raise NotFoundError(f"Produto com id '{product_id}' não encontrado.")
        return product

    def get_public_by_id(self, product_id: str) -> Product:
        product = self.get_by_id(product_id)
        if not product.is_active:
            raise NotFoundError(f"Produto com id '{product_id}' não encontrado.")
        return product

    # ── Create ────────────────────────────────────────────────────────────────

    def get_by_sku(self, sku: str) -> Product:
        """Busca exata (leitor de código de barras). Inclui inativos: a tela decide."""
        product = self._repo.get_by_sku(normalize_sku(sku))
        if product is None:
            raise NotFoundError(f"Nenhum produto com o código '{normalize_sku(sku)}'.")
        return product

    def generate_sku(self, category: ProductCategory) -> str:
        """Próximo SKU livre da categoria: CAM-0001, CAM-0002…"""
        prefix = CATEGORY_PREFIX[ProductCategory(category)]
        number = next_sequence(prefix, self._repo.list_skus_with_prefix(prefix))
        candidate = format_sku(prefix, number)
        while self._repo.get_by_sku(candidate) is not None:
            number += 1
            candidate = format_sku(prefix, number)
        return candidate

    def create(self, data: ProductInput) -> Product:
        sku = data.sku or self.generate_sku(data.category)
        if self._repo.get_by_sku(sku) is not None:
            raise ConflictError(f"Já existe um produto com o SKU '{sku}'.")
        now = datetime.now(UTC)
        product = Product(
            id=str(uuid.uuid4()),
            sku=sku,
            name=data.name,
            description=data.description,
            category=data.category,
            sizes=data.sizes,
            colors=data.colors,
            price=data.price,
            promo_price=data.promo_price,
            cost_price=data.cost_price,
            quantity=data.quantity,
            image_url=data.image_url,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        self._repo.create(product)
        return product

    # ── Update (partial) ──────────────────────────────────────────────────────

    def patch(self, product_id: str, data: ProductPatchInput) -> Product:
        product = self.get_by_id(product_id)
        updates = data.model_dump(exclude_unset=True)
        if "sku" in updates and updates["sku"] != product.sku:
            if not is_valid_sku(updates["sku"]):
                raise UnprocessableError(SKU_RULE_MESSAGE)
            if self._repo.get_by_sku(updates["sku"]) is not None:
                raise ConflictError(f"Já existe um produto com o SKU '{updates['sku']}'.")

        # Cross-field promo vs price when only one side is patched
        new_price = updates.get("price", product.price)
        new_promo = updates.get("promo_price", product.promo_price)
        if "promo_price" in updates or "price" in updates:
            if new_promo is not None and new_promo > new_price:
                raise UnprocessableError("Preço promocional não pode ser maior que o preço")

        for field, value in updates.items():
            setattr(product, field, value)
        self._repo.update(product)
        return product

    # ── Soft delete ───────────────────────────────────────────────────────────

    def soft_delete(self, product_id: str) -> None:
        product = self.get_by_id(product_id)
        if not product.is_active:
            return
        self._repo.soft_delete(product)

    # ── Stock patch ───────────────────────────────────────────────────────────

    def patch_stock(
        self,
        product_id: str,
        delta: int,
        *,
        actor: User,
        reason: str | None = None,
    ) -> Product:
        """Ajuste manual (admin) com registro de auditoria na mesma transação.

        Vendas e cancelamentos mexem no estoque pelo repositório, sem passar aqui.
        """
        product = self.get_by_id(product_id)
        updated = self._repo.update_stock(product_id, delta)
        if updated is None:
            raise InsufficientStockError(
                f"Estoque insuficiente para ajuste. "
                f"Disponível: {product.quantity}, ajuste solicitado: {delta}."
            )
        # UPDATE atômico aplica exatamente `delta`: o "antes" sai do "depois".
        quantity_after = updated.quantity
        cleaned_reason = (reason or "").strip() or None
        self._db.add(
            StockAdjustment(
                id=str(uuid.uuid4()),
                product_id=updated.id,
                product_name=updated.name,
                user_id=actor.id,
                user_email=actor.email,
                delta=delta,
                quantity_before=quantity_after - delta,
                quantity_after=quantity_after,
                reason=cleaned_reason,
                created_at=datetime.now(UTC),
            )
        )
        self._db.flush()
        return updated

    def list_stock_adjustments(self, product_id: str, limit: int = 100) -> list[StockAdjustment]:
        self.get_by_id(product_id)
        stmt = (
            select(StockAdjustment)
            .where(StockAdjustment.product_id == product_id)
            .order_by(desc(StockAdjustment.created_at))
            .limit(limit)
        )
        return list(self._db.scalars(stmt).all())

    # ── Image upload ──────────────────────────────────────────────────────────

    async def _read_with_limit(self, file: UploadFile) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await file.read(_READ_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > _MAX_IMAGE_BYTES:
                raise UnprocessableError("Arquivo muito grande. Tamanho máximo: 5 MB.")
            chunks.append(chunk)
        return b"".join(chunks)

    @staticmethod
    def _reencode_image(raw: bytes, max_pixels: int) -> tuple[bytes, str]:
        try:
            # Image.open only parses the header; size is known before any pixel decoding.
            with Image.open(io.BytesIO(raw)) as img:
                fmt = (img.format or "").upper()
                if fmt not in _ALLOWED_FORMATS:
                    raise UnprocessableError(
                        "Tipo de arquivo não permitido. Use: jpeg, png ou webp."
                    )
                width, height = img.size
                if width * height > max_pixels:
                    raise UnprocessableError(
                        f"Imagem com resolução muito alta ({width}x{height}). "
                        f"Máximo: {max_pixels // 1_000_000} megapixels."
                    )
                # Normalize mode for JPEG (no alpha). convert() returns Image, not ImageFile.
                working: Image.Image = img
                if fmt == "JPEG" and working.mode in ("RGBA", "P"):
                    working = working.convert("RGB")
                elif working.mode == "P":
                    working = working.convert("RGBA")
                buf = io.BytesIO()
                save_kwargs: dict = {"format": fmt}
                if fmt == "JPEG":
                    save_kwargs["quality"] = 90
                    save_kwargs["optimize"] = True
                working.save(buf, **save_kwargs)
                return buf.getvalue(), _ALLOWED_FORMATS[fmt]
        except UnprocessableError:
            raise
        except Image.DecompressionBombError as exc:
            raise UnprocessableError("Imagem com resolução muito alta.") from exc
        except UnidentifiedImageError as exc:
            raise UnprocessableError("Arquivo de imagem inválido. Use: jpeg, png ou webp.") from exc
        except OSError as exc:
            raise UnprocessableError("Não foi possível processar a imagem enviada.") from exc

    async def upload_image(self, product_id: str, file: UploadFile) -> Product:
        product = self.get_by_id(product_id)
        raw = await self._read_with_limit(file)
        if not raw:
            raise UnprocessableError("Arquivo vazio.")

        encoded, ext = await run_in_threadpool(
            self._reencode_image, raw, get_settings().MAX_IMAGE_PIXELS
        )
        filename = f"{uuid.uuid4()}.{ext}"
        relative = f"products/{filename}"

        old_image = product.image_url
        stored_path = await run_in_threadpool(self._storage.save, relative, encoded)

        product.image_url = stored_path
        self._repo.update(product)

        # The request UoW commits later: keep the old file until the new path is durable,
        # and drop the new file if the transaction never commits.
        storage = self._storage
        if old_image and old_image != stored_path:
            on_commit(self._db, lambda: storage.delete(old_image))
        on_rollback(self._db, lambda: storage.delete(stored_path))

        return product
