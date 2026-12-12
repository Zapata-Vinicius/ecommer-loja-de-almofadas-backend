from dataclasses import dataclass
import io
from pathlib import PurePosixPath
import uuid
import warnings

from fastapi import HTTPException, UploadFile, status
from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.product import PrintMode, Product
from app.models.user import User
from app.schemas.upload import PrintUploadResponse
from app.services.storage_service import StorageAdapter

CHUNK_SIZE = 64 * 1024  # 64 KiB
MAX_IMAGE_PIXELS = 40_000_000  # 40 MP explicit pixel cap against decompression bombs


@dataclass(frozen=True)
class ImageFormatSpec:
    content_type: str
    canonical_ext: str
    pillow_format: str
    allowed_extensions: frozenset[str]


PNG_SPEC = ImageFormatSpec(
    content_type="image/png",
    canonical_ext="png",
    pillow_format="PNG",
    allowed_extensions=frozenset({".png"}),
)
JPEG_SPEC = ImageFormatSpec(
    content_type="image/jpeg",
    canonical_ext="jpg",
    pillow_format="JPEG",
    allowed_extensions=frozenset({".jpg", ".jpeg"}),
)
WEBP_SPEC = ImageFormatSpec(
    content_type="image/webp",
    canonical_ext="webp",
    pillow_format="WEBP",
    allowed_extensions=frozenset({".webp"}),
)


def detect_image_format_by_magic_bytes(data: bytes) -> ImageFormatSpec | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG_SPEC
    if data.startswith(b"\xff\xd8\xff"):
        return JPEG_SPEC
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return WEBP_SPEC
    return None


def _extract_client_extension(filename: str | None) -> str:
    if not filename:
        return ""
    sanitized = filename.replace("\\", "/")
    return PurePosixPath(sanitized).suffix.lower()


async def read_upload_bounded(file: UploadFile, max_size_bytes: int) -> bytes:
    """Read upload stream in chunks enforcing a hard byte limit without trusting Content-Length."""
    buffer = bytearray()
    while True:
        chunk = await file.read(CHUNK_SIZE)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > max_size_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="File exceeds maximum allowed size of 10 MiB",
            )
    return bytes(buffer)


def validate_image_payload(data: bytes, filename: str | None) -> ImageFormatSpec:
    if not data:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Empty file is not allowed",
        )

    spec = detect_image_format_by_magic_bytes(data)
    if spec is None:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Unsupported file format. Only PNG, JPEG, and WEBP images are accepted",
        )

    client_ext = _extract_client_extension(filename)
    if client_ext and client_ext not in spec.allowed_extensions:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="File extension does not match actual image content",
        )

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as img:
                width, height = img.size
                if width <= 0 or height <= 0 or (width * height) > MAX_IMAGE_PIXELS:
                    raise HTTPException(
                        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                        detail="Image dimensions exceed maximum allowed pixel limit",
                    )
                detected_format = img.format
                img.verify()
    except HTTPException:
        raise
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        OSError,
        ValueError,
        SyntaxError,
    ):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Corrupted or invalid image file",
        )

    if detected_format != spec.pillow_format:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Image structure does not match detected format",
        )

    return spec


def validate_customizable_product(db: Session, product_id: uuid.UUID) -> Product:
    product = db.scalar(
        select(Product).where(Product.id == product_id, Product.active.is_(True))
    )
    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )
    if product.print_mode not in (PrintMode.CUSTOM, PrintMode.BOTH):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Product does not support custom prints",
        )
    return product


async def upload_custom_print(
    *,
    db: Session,
    user: User,
    product_id: uuid.UUID,
    file: UploadFile,
    storage: StorageAdapter,
    max_size_bytes: int | None = None,
) -> PrintUploadResponse:
    validate_customizable_product(db, product_id)

    limit = max_size_bytes if max_size_bytes is not None else settings.upload_max_size_bytes
    data = await read_upload_bounded(file, limit)
    spec = validate_image_payload(data, file.filename)

    file_key = f"uploads/prints/{user.id}/{uuid.uuid4()}.{spec.canonical_ext}"
    saved_key = storage.save(
        file_key=file_key,
        data=data,
        content_type=spec.content_type,
    )

    return PrintUploadResponse(
        file_key=saved_key,
        content_type=spec.content_type,
        size_bytes=len(data),
    )
