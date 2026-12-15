"""Gerador mínimo de documentos PDF 1.4 válidos em Python puro (para mocks)."""

from collections.abc import Sequence
import unicodedata


def _escape_pdf_text(text: str) -> str:
    ascii_text = (
        unicodedata.normalize("NFKD", text)
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    return (
        ascii_text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )


def build_simple_pdf(title: str, lines: Sequence[str]) -> bytes:
    """Gera um PDF 1.4 sintaticamente válido contendo título e linhas de texto."""
    commands: list[str] = [
        "BT",
        "/F1 14 Tf",
        "50 790 Td",
        f"({_escape_pdf_text(title)}) Tj",
        "/F1 10 Tf",
        "0 -24 Td",
    ]
    for index, line in enumerate(lines):
        if index > 0:
            commands.append("0 -16 Td")
        commands.append(f"({_escape_pdf_text(line)}) Tj")
    commands.append("ET")

    stream_bytes = ("\n".join(commands) + "\n").encode("ascii")

    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        (
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"endstream"
        ),
    ]

    output = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj_number, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{obj_number} 0 obj\n".encode("ascii"))
        output.extend(body)
        output.extend(b"\nendobj\n")

    xref_offset = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))

    output.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(output)
