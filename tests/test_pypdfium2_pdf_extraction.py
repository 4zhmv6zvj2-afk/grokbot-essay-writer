"""Tests for pypdfium2-backed PDF text extraction, normalization, fallback, and safety caps."""

from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from helpers import open_sequence

from essay_writer.citations import cite_open
from essay_writer.citations.not_in_sources import read_gathered_text
from essay_writer.word.gates import unquoted_exact

_PDF_PAD = bytes.fromhex("28BF4E5E4E758A4164004E56FFFA01082E2E00B6D0683E802F0CA9FE6453697A")


def _rc4(key: bytes, data: bytes) -> bytes:
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 0xFF
        s[i], s[j] = s[j], s[i]
    out = bytearray()
    i = 0
    j = 0
    for byte in data:
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out.append(byte ^ s[(s[i] + s[j]) & 0xFF])
    return bytes(out)


def _assemble_pdf(
    objects: dict[int, bytes],
    *,
    root_id: int = 1,
    encrypt_id: int | None = None,
    file_id: bytes | None = None,
) -> bytes:
    """Assemble a valid PDF 1.6 document with an accurate byte-offset xref table."""
    max_id = max(objects)
    out = bytearray(b"%PDF-1.6\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for obj_id in range(1, max_id + 1):
        offsets[obj_id] = len(out)
        out.extend(f"{obj_id} 0 obj\n".encode("ascii"))
        out.extend(objects[obj_id])
        out.extend(b"\nendobj\n")
    xref_pos = len(out)
    out.extend(f"xref\n0 {max_id + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for obj_id in range(1, max_id + 1):
        out.extend(f"{offsets[obj_id]:010d} 00000 n \n".encode("ascii"))
    trailer_parts = [f"/Size {max_id + 1}", f"/Root {root_id} 0 R"]
    if encrypt_id is not None:
        trailer_parts.append(f"/Encrypt {encrypt_id} 0 R")
    if file_id is not None:
        hex_id = file_id.hex().upper()
        trailer_parts.append(f"/ID [<{hex_id}> <{hex_id}>]")
    out.extend(
        ("trailer\n<< " + " ".join(trailer_parts) + f" >>\nstartxref\n{xref_pos}\n%%EOF\n").encode(
            "ascii"
        )
    )
    return bytes(out)


def _tounicode_pdf(lines: list[str]) -> bytes:
    """Build a valid PDF using a custom ToUnicode CMap and hex glyph strings (no ASCII parens)."""
    unique_chars: list[str] = []
    char_to_code: dict[str, int] = {}
    for line in lines:
        for ch in line:
            if ch not in char_to_code:
                code = len(unique_chars) + 1
                assert code <= 0xFE, "too many unique characters for single-byte test CMap"
                char_to_code[ch] = code
                unique_chars.append(ch)

    bf_entries = "\n".join(f"<{code:02X}> <{ord(ch):04X}>" for ch, code in char_to_code.items())
    cmap = (
        "/CIDInit /ProcSet findresource begin\n"
        "12 dict begin\n"
        "begincmap\n"
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        "/CMapName /Adobe-Identity-UCS def\n"
        "/CMapType 2 def\n"
        "1 begincodespacerange\n"
        "<01> <FF>\n"
        "endcodespacerange\n"
        f"{len(char_to_code)} beginbfchar\n"
        f"{bf_entries}\n"
        "endbfchar\n"
        "endcmap\n"
        "CMapName currentdict /CMap defineresource pop\n"
        "end\n"
        "end\n"
    ).encode("ascii")

    stream_ops = ["BT", "/F1 12 Tf", "72 720 Td"]
    for idx, line in enumerate(lines):
        if idx > 0:
            stream_ops.append("0 -18 Td")
        hex_codes = "".join(f"{char_to_code[ch]:02X}" for ch in line)
        stream_ops.append(f"<{hex_codes}> Tj")
    stream_ops.append("ET")
    content_stream = "\n".join(stream_ops).encode("ascii")

    widths = " ".join("500" for _ in range(len(unique_chars)))
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 6 0 R >>"
        ),
        4: (
            f"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
            f"/FirstChar 1 /LastChar {len(unique_chars)} /Widths [{widths}] "
            f"/ToUnicode 5 0 R >>"
        ).encode("ascii"),
        5: f"<< /Length {len(cmap)} >>\nstream\n".encode("ascii") + cmap + b"\nendstream",
        6: (
            f"<< /Length {len(content_stream)} >>\nstream\n".encode("ascii")
            + content_stream
            + b"\nendstream"
        ),
    }
    return _assemble_pdf(objects)


def _standard_pages_pdf(pages: list[list[str]]) -> bytes:
    """Build a valid multi-page PDF with Helvetica font and explicit line positioning."""
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    }
    page_ids: list[int] = []
    next_id = 4
    for page_lines in pages:
        content_id = next_id
        page_id = next_id + 1
        next_id += 2
        page_ids.append(page_id)
        if page_lines:
            ops = ["BT", "/F1 12 Tf", "72 720 Td"]
            for idx, line in enumerate(page_lines):
                if idx > 0:
                    ops.append("0 -18 Td")
                escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
                ops.append(f"({escaped}) Tj")
            ops.append("ET")
            stream = "\n".join(ops).encode("latin-1")
        else:
            stream = b""
        objects[content_id] = (
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream"
        )
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode("ascii")
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[2] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
    return _assemble_pdf(objects)


def _tj_kerning_pdf(tj_array_expr: str) -> bytes:
    """Build a valid PDF with a TJ kerning array in its content stream."""
    stream = f"BT\n/F1 12 Tf\n72 720 Td\n{tj_array_expr} TJ\nET".encode("latin-1")
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        4: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        5: f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream",
    }
    return _assemble_pdf(objects)


def _aes128_encrypted_pdf(lines: list[str], *, user_password: bytes = b"") -> bytes:
    """Build an AES-128 (V=4, R=4) encrypted PDF with the given user password and owner lock."""
    file_id = b"0123456789abcdef"
    perms = -4  # All standard permissions except reserved bits

    owner_padded = (b"owner-lock" + _PDF_PAD)[:32]
    user_padded = (user_password + _PDF_PAD)[:32]
    owner_hash = hashlib.md5(owner_padded, usedforsecurity=False).digest()
    for _ in range(50):
        owner_hash = hashlib.md5(owner_hash, usedforsecurity=False).digest()
    owner_rc4_key = owner_hash[:16]
    o_val = _rc4(owner_rc4_key, user_padded)
    for i in range(1, 20):
        o_val = _rc4(bytes(b ^ i for b in owner_rc4_key), o_val)

    file_hash = hashlib.md5(
        user_padded + o_val + struct.pack("<i", perms) + file_id, usedforsecurity=False
    ).digest()
    for _ in range(50):
        file_hash = hashlib.md5(file_hash[:16], usedforsecurity=False).digest()
    file_key = file_hash[:16]

    u_hash = hashlib.md5(_PDF_PAD + file_id, usedforsecurity=False).digest()
    u_val = _rc4(file_key, u_hash)
    for i in range(1, 20):
        u_val = _rc4(bytes(b ^ i for b in file_key), u_val)
    u_val = u_val + b"\x00" * 16

    def _aes_encrypt_stream(obj_num: int, plaintext: bytes) -> bytes:
        obj_key = hashlib.md5(
            file_key + struct.pack("<I", obj_num)[:3] + struct.pack("<H", 0) + b"sAlT",
            usedforsecurity=False,
        ).digest()[:16]
        iv = b"fedcba9876543210"
        pad_len = 16 - (len(plaintext) % 16)
        padded = plaintext + bytes([pad_len] * pad_len)
        encryptor = Cipher(algorithms.AES(obj_key), modes.CBC(iv)).encryptor()
        return iv + encryptor.update(padded) + encryptor.finalize()

    ops = ["BT", "/F1 12 Tf", "72 720 Td"]
    for idx, line in enumerate(lines):
        if idx > 0:
            ops.append("0 -18 Td")
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(f"({escaped}) Tj")
    ops.append("ET")
    plain_stream = "\n".join(ops).encode("latin-1")
    enc_stream = _aes_encrypt_stream(5, plain_stream)

    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        4: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        5: (
            f"<< /Length {len(enc_stream)} >>\nstream\n".encode("ascii")
            + enc_stream
            + b"\nendstream"
        ),
        6: (
            f"<< /Filter /Standard /V 4 /R 4 /Length 128 /P {perms} "
            f"/O <{o_val.hex().upper()}> /U <{u_val.hex().upper()}> "
            f"/CF << /StdCF << /AuthEvent /DocOpen /CFM /AESV2 /Length 16 >> >> "
            f"/StmF /StdCF /StrF /StdCF >>"
        ).encode("ascii"),
    }
    return _assemble_pdf(objects, encrypt_id=6, file_id=file_id)


def test_tounicode_cmap_and_ligatures_extract_cleanly(tmp_path: Path) -> None:
    """CID/ToUnicode hex glyph streams and Unicode ligatures decode cleanly to searchable text."""
    pdf_bytes = _tounicode_pdf(
        [
            "Smith, J. (2023) Maritime supply chains",
            "Ef\ufb01cient \ufb02ows rely on o\ufb00shore bu\ufb00ers and tra\ufb03c ba\ufb04es.",
            "Soft\u00adhyphenated corridors stay unbroken.",
            "42",
        ]
    )
    pdf_path = tmp_path / "elsevier-cid.pdf"
    pdf_path.write_bytes(pdf_bytes)

    opened = cite_open.open_for_citation(pdf_path)
    assert "Smith, J. (2023) Maritime supply chains" in opened.text
    assert "Efficient flows rely on offshore buffers and traffic baffles." in opened.text
    assert "Softhyphenated corridors stay unbroken." in opened.text
    assert "\r" not in opened.text
    assert "\ufb01" not in opened.text
    assert "\ufb02" not in opened.text
    assert "\u00ad" not in opened.text
    assert opened.year == "2023"
    assert "42" in opened.printed_pages
    assert opened.unquoted is False


def test_tj_kerning_array_reconstructs_single_line_sentence(workspace: Path) -> None:
    """TJ kerning arrays stay intact so exact-sentence matching and read_gathered_text match 1:1."""
    module = "PDF1001AA"
    seq = open_sequence(module)
    folder = workspace / "uploads" / module
    folder.mkdir(parents=True, exist_ok=True)
    pdf_path = folder / "kerning.pdf"
    pdf_path.write_bytes(
        _tj_kerning_pdf("[(The ) -15 (Strait ) 10 (han) -20 (dles ) -5 (crude ) 15 (flows.)]")
    )

    sentence = "The Strait handles crude flows."
    opened = cite_open.open_for_citation(pdf_path, seq)
    gathered = read_gathered_text(pdf_path, seq)

    assert sentence in opened.text
    assert gathered == opened.text
    assert sentence in unquoted_exact(sentence, [gathered])


def test_aes128_empty_user_password_pdf_extracts_text(tmp_path: Path) -> None:
    """AES-128 owner-locked PDFs with an empty user password extract cleanly."""
    pdf_bytes = _aes128_encrypted_pdf(
        [
            "Alice Example (2022) Encrypted academic paper",
            "Regional terminals absorb seasonal congestion shocks.",
            "19",
        ],
        user_password=b"",
    )
    pdf_path = tmp_path / "encrypted.pdf"
    pdf_path.write_bytes(pdf_bytes)

    opened = cite_open.open_for_citation(pdf_path)
    assert "Regional terminals absorb seasonal congestion shocks." in opened.text
    assert opened.year == "2022"
    assert "19" in opened.printed_pages
    assert opened.unquoted is False


def test_aes128_nonempty_user_password_does_not_leak_ciphertext(tmp_path: Path) -> None:
    """A password-locked PDF requiring a user password records a gap instead of ciphertext noise."""
    pdf_bytes = _aes128_encrypted_pdf(
        ["Locked content should not leak as raw bytes."],
        user_password=b"reader-pass",
    )
    pdf_path = tmp_path / "locked.pdf"
    pdf_path.write_bytes(pdf_bytes)

    opened = cite_open.open_for_citation(pdf_path)
    assert opened.text == ""
    assert opened.unquoted is True
    gaps_path = tmp_path / cite_open.GAPS_NAME
    assert gaps_path.is_file()
    gaps = json.loads(gaps_path.read_text(encoding="utf-8"))["gaps"]
    assert any(
        gap.get("source") == "locked.pdf" and gap.get("reason") == "no extractable text"
        for gap in gaps
    )


def test_normalize_page_text_handles_ligatures_line_endings_and_diacritics() -> None:
    """Normalization cleans CRLF, ligatures, soft hyphens, NBSP, and diacritics without altering punctuation."""
    raw = (
        "Ef\ufb01cient\u00a0\ufb02ows\r\n"
        "o\ufb00shore tra\ufb03c ba\ufb04es\r"
        "Soft\u00adhyphen and M\u00a8uller and Mu\u0308ller \u2014 \u201cexact\u201d; it's 2\u00b2."
    )
    cleaned = cite_open._normalize_page_text(raw)
    assert cleaned == (
        "Efficient flows\n"
        "offshore traffic baffles\n"
        "Softhyphen and M\u00fcller and M\u00fcller \u2014 \u201cexact\u201d; it's 2\u00b2."
    )


def test_valid_xref_without_font_falls_back_and_image_only_with_metadata_stays_blank(
    tmp_path: Path,
) -> None:
    """Zero-text pypdfium2 docs fall back for real text streams only, keeping scanned PDFs blank."""
    stream = b"BT /F1 12 Tf 72 720 Td (Fallback recovered line) Tj ET"
    no_font_pdf = _assemble_pdf(
        {
            1: b"<< /Type /Catalog /Pages 2 0 R >>",
            2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>",
            4: f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream",
        }
    )
    no_font_path = tmp_path / "no-font.pdf"
    no_font_path.write_bytes(no_font_pdf)
    assert "Fallback recovered line" in cite_open.open_for_citation(no_font_path).text

    # An image-only PDF with metadata strings must stay blank and record a read gap.
    scanned_stream = b"q 612 0 0 792 0 0 cm /Im0 Do Q"
    scanned_pdf = _assemble_pdf(
        {
            1: b"<< /Type /Catalog /Pages 2 0 R >>",
            2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>",
            4: (
                f"<< /Length {len(scanned_stream)} >>\nstream\n".encode("ascii")
                + scanned_stream
                + b"\nendstream"
            ),
            5: b"<< /Producer (Scanner Utility 1.0) /Title (Scan Metadata) >>",
        }
    )
    scanned_path = tmp_path / "scanned.pdf"
    scanned_path.write_bytes(scanned_pdf)
    scanned = cite_open.open_for_citation(scanned_path)
    assert scanned.text == ""
    assert scanned.unquoted is True


def test_repeated_open_is_deterministic_and_matches_read_gathered_text(workspace: Path) -> None:
    """Repeated open_for_citation calls are deterministic and match read_gathered_text 1:1."""
    module = "PDF1002AA"
    seq = open_sequence(module)
    folder = workspace / "uploads" / module
    folder.mkdir(parents=True, exist_ok=True)
    pdf_path = folder / "tounicode-cache.pdf"
    pdf_path.write_bytes(
        _tounicode_pdf(
            [
                "Alice Example (2023) Port logistics",
                "Ef\ufb01cient berths reduce vessel queue delays.",
                "12",
            ]
        )
    )

    first = cite_open.open_for_citation(pdf_path, seq)
    second = cite_open.open_for_citation(pdf_path, seq)
    gathered = read_gathered_text(pdf_path, seq)
    assert first == second
    assert gathered == first.text
    assert "Efficient berths reduce vessel queue delays." in gathered


def test_minimal_synthetic_pdf_without_xref_falls_back_cleanly(tmp_path: Path) -> None:
    """Minimal synthetic PDFs lacking an xref table fall back to the lightweight stream parser."""
    stream = b"BT /F1 12 Tf 72 720 Td (Bob Example \\(2021\\) Synthetic note) Tj (7) Tj ET"
    synthetic = (
        b"%PDF-1.4\n1 0 obj<</Length "
        + str(len(stream)).encode("ascii")
        + b">>stream\n"
        + stream
        + b"\nendstream\nendobj\ntrailer<<>>\n%%EOF\n"
    )
    pdf_path = tmp_path / "synthetic.pdf"
    pdf_path.write_bytes(synthetic)

    opened = cite_open.open_for_citation(pdf_path)
    assert "Bob Example (2021) Synthetic note" in opened.text
    assert opened.year == "2021"
    assert "7" in opened.printed_pages


def test_blank_pages_recorded_in_pdf_read_gaps_and_unquoted(tmp_path: Path) -> None:
    """Image-only or blank pages in a multi-page PDF are recorded in pdf-read-gaps.json."""
    pdf_path = tmp_path / "mixed.pdf"
    pdf_path.write_bytes(
        _standard_pages_pdf(
            [
                ["Smith, J. (2024) Mixed layout", "1"],
                [],
                ["Closing discussion on throughput.", "3"],
            ]
        )
    )

    opened = cite_open.open_for_citation(pdf_path)
    assert "Mixed layout" in opened.text
    assert "Closing discussion on throughput." in opened.text
    assert opened.unquoted is True
    gaps_path = tmp_path / cite_open.GAPS_NAME
    assert gaps_path.is_file()
    gaps = json.loads(gaps_path.read_text(encoding="utf-8"))["gaps"]
    assert any(
        gap.get("source") == "mixed.pdf"
        and gap.get("part") == 2
        and gap.get("reason") == "no extractable text"
        for gap in gaps
    )


def test_page_and_char_caps_and_corrupted_bytes_are_bounded(tmp_path: Path, monkeypatch) -> None:
    """MAX_PDF_PAGES and MAX_DOC_TEXT_CHARS caps apply to pypdfium2 extraction, and corrupt bytes stay safe."""
    pdf_path = tmp_path / "five-pages.pdf"
    pdf_path.write_bytes(
        _standard_pages_pdf([[f"Page {i} body content for testing caps."] for i in range(1, 6)])
    )

    monkeypatch.setattr(cite_open, "MAX_PDF_PAGES", 3)
    pages = cite_open._page_texts(pdf_path.read_bytes())
    assert len(pages) == 3
    assert "Page 3" in pages[2]

    monkeypatch.setattr(cite_open, "MAX_PDF_PAGES", 512)
    monkeypatch.setattr(cite_open, "MAX_DOC_TEXT_CHARS", 25)
    capped_pages = cite_open._page_texts(pdf_path.read_bytes())
    assert sum(len(page) for page in capped_pages) <= 25

    corrupt_path = tmp_path / "corrupt.pdf"
    corrupt_path.write_bytes(b"%PDF-1.6\nnot-actually-valid-pdf-bytes\n")
    corrupt = cite_open.open_for_citation(corrupt_path)
    assert corrupt.text == ""
    assert corrupt.unquoted is True
