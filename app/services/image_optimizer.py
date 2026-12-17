from io import BytesIO
from struct import error as StructError
import warnings

from fastapi import HTTPException, status
from PIL import Image, ImageOps

from app.services.upload_service import (
    MAX_IMAGE_PIXELS,
    WEBP_SPEC,
    detect_image_format_by_magic_bytes,
    extract_client_extension,
    validate_webp_dimensions,
)


PRODUCT_MAX_SIDE = 1400
COLLECTION_MAX_SIDE = 1920


def optimize_catalog_image(
    data: bytes, filename: str | None, content_type: str | None, *, max_side: int
) -> bytes:
    """Sanitize a byte-limited catalog upload and encode a static WebP."""
    spec = detect_image_format_by_magic_bytes(data)
    if (
        spec is None
        or extract_client_extension(filename) not in spec.allowed_extensions
        or content_type != spec.content_type
    ):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Expected a PNG, JPEG or WebP matching its extension and MIME type"
        )

    try:
        if spec == WEBP_SPEC:
            validate_webp_dimensions(data)
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data), formats=[spec.pillow_format]) as image:
                width, height = image.size
                if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                    raise HTTPException(status.HTTP_400_BAD_REQUEST, "Image exceeds the pixel limit")
                if getattr(image, "is_animated", False):
                    raise HTTPException(status.HTTP_400_BAD_REQUEST, "Animated images are not supported")
                image.verify()

            with Image.open(BytesIO(data), formats=[spec.pillow_format]) as image:
                image.load()
                ImageOps.exif_transpose(image, in_place=True)
                if "A" in image.getbands() or "transparency" in image.info:
                    normalized = image if image.mode == "RGBA" else image.convert("RGBA")
                    if normalized.getextrema()[3] == (255, 255):
                        normalized = normalized.convert("RGB")
                else:
                    normalized = image if image.mode == "RGB" else image.convert("RGB")
                normalized.info.clear()
                normalized.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
                output = BytesIO()
                normalized.save(output, format=WEBP_SPEC.pillow_format, quality=82, method=4)
                return output.getvalue()
    except Image.DecompressionBombWarning as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Image exceeds the pixel limit") from exc
    except (
        Image.DecompressionBombError,
        OSError,
        ValueError,
        SyntaxError,
        StructError,
        EOFError,
    ) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Corrupted or invalid image file") from exc
