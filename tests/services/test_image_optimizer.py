from io import BytesIO

from fastapi import HTTPException
from PIL import Image
import pytest

from app.services.image_optimizer import (
    COLLECTION_MAX_SIDE,
    PRODUCT_MAX_SIDE,
    optimize_catalog_image,
)


def encode(image: Image.Image, image_format: str, **options) -> bytes:
    output = BytesIO()
    image.save(output, format=image_format, **options)
    return output.getvalue()


@pytest.mark.parametrize("limit, expected", [(PRODUCT_MAX_SIDE, (1400, 700)), (COLLECTION_MAX_SIDE, (1920, 960))])
def test_resize_proportionally(limit, expected) -> None:
    data = encode(Image.new("RGB", (2400, 1200)), "PNG")
    result = optimize_catalog_image(data, "large.png", "image/png", max_side=limit)
    with Image.open(BytesIO(result)) as image:
        assert image.format == "WEBP"
        assert image.size == expected


@pytest.mark.parametrize("mode", ["RGBA", "LA", "P"])
def test_preserves_alpha_without_upscaling(mode: str) -> None:
    image = Image.new("RGBA", (24, 32), (100, 50, 20, 0)).convert(mode)
    data = encode(image, "PNG", **({"transparency": 0} if mode == "P" else {}))
    result = optimize_catalog_image(data, "small.png", "image/png", max_side=PRODUCT_MAX_SIDE)
    with Image.open(BytesIO(result)) as optimized:
        assert optimized.format == "WEBP"
        assert optimized.size == (24, 32)
        assert optimized.mode == "RGBA"
        assert optimized.getpixel((0, 0))[3] == 0


def test_exif_rotation_and_metadata_removal() -> None:
    image = Image.new("RGB", (40, 20))
    exif = Image.Exif()
    exif[274] = 6
    exif[34853] = {1: "N", 2: (1.0, 2.0, 3.0)}
    data = encode(image, "JPEG", exif=exif)
    result = optimize_catalog_image(data, "phone.jpeg", "image/jpeg", max_side=1920)
    with Image.open(BytesIO(result)) as optimized:
        assert optimized.size == (20, 40)
        assert not optimized.getexif()
        assert "exif" not in optimized.info


def test_rejects_invalid_truncated_and_mislabeled_files() -> None:
    jpeg = encode(Image.new("RGB", (64, 64)), "JPEG")
    for payload, name, mime in [
        (b"<svg/>", "fake.png", "image/png"),
        (jpeg[:-50], "truncated.jpg", "image/jpeg"),
        (jpeg, "fake.png", "image/jpeg"),
        (jpeg, "fake.jpg", "image/png"),
    ]:
        with pytest.raises(HTTPException) as caught:
            optimize_catalog_image(payload, name, mime, max_side=1400)
        assert caught.value.status_code == 400


def test_rejects_animation() -> None:
    animated = encode(
        Image.new("RGB", (8, 8), "red"),
        "PNG",
        save_all=True,
        append_images=[Image.new("RGB", (8, 8), "blue")],
    )
    with pytest.raises(HTTPException, match="Animated"):
        optimize_catalog_image(animated, "movie.png", "image/png", max_side=1400)


def test_checks_pixel_limit_before_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    data = encode(Image.new("1", (5000, 5001)), "PNG")

    def fail_load(*args, **kwargs):
        pytest.fail("Image decode should not run for an oversized header")

    monkeypatch.setattr(Image.Image, "load", fail_load)
    with pytest.raises(HTTPException, match="pixel limit"):
        optimize_catalog_image(data, "large.png", "image/png", max_side=1400)


@pytest.mark.parametrize(
    "image, options, chunk",
    [
        (Image.new("RGB", (8, 8)), {}, b"VP8 "),
        (Image.new("RGB", (8, 8)), {"lossless": True}, b"VP8L"),
        (Image.new("RGBA", (8, 8)), {}, b"VP8X"),
    ],
)
def test_supported_webp_headers(image, options, chunk) -> None:
    data = encode(image, "WEBP", **options)
    assert data[12:16] == chunk
    result = optimize_catalog_image(data, "sample.webp", "image/webp", max_side=1400)
    with Image.open(BytesIO(result)) as optimized:
        assert optimized.size == (8, 8)


def webp_header(chunk: bytes, content: bytes) -> bytes:
    body = b"WEBP" + chunk + len(content).to_bytes(4, "little") + content
    body += b"\x00" * (len(content) % 2)
    return b"RIFF" + len(body).to_bytes(4, "little") + body


@pytest.mark.parametrize(
    "data",
    [
        webp_header(b"VP8X", b"\x00" * 4 + (5999).to_bytes(3, "little") + (4999).to_bytes(3, "little")),
        webp_header(b"VP8L", b"\x2f" + (5999 | (4999 << 14)).to_bytes(4, "little")),
        webp_header(b"VP8 ", b"\x00" * 3 + b"\x9d\x01\x2a" + (6000).to_bytes(2, "little") + (5000).to_bytes(2, "little")),
        webp_header(b"VP8 ", b"\x00" * 3 + b"\x9d\x01\x2a" + b"\x00\x00\x01\x00"),
        webp_header(b"VP8X", b"\x00" * 10)[:-1],
        webp_header(b"VP8L", b"\x00" * 5),
    ],
)
def test_invalid_webp_never_initializes_pillow(monkeypatch, data: bytes) -> None:
    def unexpected_open(*args, **kwargs):
        pytest.fail("Pillow opened a WebP before the header passed validation")

    monkeypatch.setattr(Image, "open", unexpected_open)
    with pytest.raises(HTTPException) as caught:
        optimize_catalog_image(data, "invalid.webp", "image/webp", max_side=1400)
    assert caught.value.status_code == 400
