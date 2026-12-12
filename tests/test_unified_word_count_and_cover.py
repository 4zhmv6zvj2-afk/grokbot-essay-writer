"""Regression tests for unified pre-Word/Stage-9 word counts and anonymous cover-page fields."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any

from docx import Document
from helpers import (
    card_digest_for,
    mark_stage7_edited,
    open_sequence,
    plant_stage6_pass_record,
    write_upload,
)

from essay_writer.brief.assignment_gate import assignment_requirements
from essay_writer.brief.cover_spec import title_page_spec
from essay_writer.research.research import essay_research_summary
from essay_writer.word.gates import essay_gates
from essay_writer.word.review import (
    _missed_cover_fields,
    essay_review,
    open_finished_word,
    opened_word_gate,
)
from essay_writer.word.validate import essay_pack_validate
from essay_writer.word.word import essay_pack_render_word, render_word
from essay_writer.workspace.paths import essay_dir, module_code, work_dir

MODULE = "URB7010"
QUESTION = "Critically evaluate transit-oriented development in post-industrial cities."
TITLE = "Transit-Oriented Development in Post-Industrial Cities"
SENTINEL_NAME = "Alex Example"
SENTINEL_ID = "99887766"
QUOTE_1 = "Transit-oriented development in post-industrial cities increases rail ridership across compact precincts."
QUOTE_2 = "Transit-oriented development in post-industrial cities reshapes housing affordability around hubs."
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*")


def _write_brief(module: str, text: str) -> None:
    folder = essay_dir(module)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "brief.md").write_text(text, encoding="utf-8")


def _plant_sources(
    workspace: Path,
    seq: str,
    *,
    undated_org: bool = False,
) -> list[dict[str, Any]]:
    mod = module_code(seq)
    write_upload(
        workspace,
        mod,
        "dept.md",
        "Department for Transport and Regional Planning. Transit corridors and compact stations.\n"
        f"{'' if undated_org else '2023. '}{QUOTE_1}\n",
    )
    write_upload(
        workspace,
        mod,
        "smith.md",
        f"Smith, J. and Jones, A. (2022) Urban zoning and housing affordability.\n{QUOTE_2}\n",
    )
    research_sources = [
        {
            "id": "src-1",
            "origin": "upload",
            "locator": f"uploads/{mod}/dept.md",
            "author": "Department for Transport and Regional Planning",
            "year": "" if undated_org else "2023",
            "title": "Transit corridors and compact stations",
            "quote": QUOTE_1,
        },
        {
            "id": "src-2",
            "origin": "upload",
            "locator": f"uploads/{mod}/smith.md",
            "author": "Smith, J. and Jones, A.",
            "year": "2022",
            "title": "Urban zoning and housing affordability",
            "quote": QUOTE_2,
        },
    ]
    preview = essay_research_summary(seq, QUESTION, "preview", research_sources)
    assert preview["ok"] is True, preview
    saved = essay_research_summary(
        seq,
        QUESTION,
        "save",
        research_sources,
        previewFingerprint=card_digest_for(seq, "essay_research_summary"),
    )
    assert saved["ok"] is True, saved

    entries: list[dict[str, Any]] = [
        {
            "source_id": "org:dft-transit",
            "short_id": "S1",
            "locator": f"uploads/{mod}/dept.md",
            "author": "Department for Transport and Regional Planning",
            "organisation": True,
            "year": "" if undated_org else "2023",
            "title": "Transit corridors and compact stations",
            "authors": [{"organisation": "Department for Transport and Regional Planning"}],
            "in_text": ""
            if undated_org
            else "(Department for Transport and Regional Planning, 2023)",
            "reference": (
                "Department for Transport and Regional Planning "
                f"({'no date' if undated_org else '2023'}) 'Transit corridors and compact stations'."
            ),
        },
        {
            "source_id": "doi:10.1000/urb7010-smith",
            "short_id": "S2",
            "locator": f"uploads/{mod}/smith.md",
            "author": "Smith, J. and Jones, A.",
            "year": "2022",
            "title": "Urban zoning and housing affordability",
            "authors": [
                {"family": "Smith", "given": "J."},
                {"family": "Jones", "given": "A."},
            ],
            "in_text": "(Smith and Jones, 2022)",
            "reference": (
                "Smith, J. and Jones, A. (2022) 'Urban zoning and housing affordability'. "
                "Available at: doi:10.1000/urb7010-smith."
            ),
        },
    ]
    sources_path = work_dir(seq) / "sources.json"
    sources_path.parent.mkdir(parents=True, exist_ok=True)
    sources_path.write_text(
        json.dumps({"written": True, "entries": entries}, indent=2), encoding="utf-8"
    )
    return research_sources


def _filler_sentences(count: int, *, prefix: str = "urban") -> str:
    """Deterministic multi-sentence filler with an exact word count."""
    words = [f"{prefix}{idx}" for idx in range(count)]
    chunks: list[str] = []
    for start in range(0, len(words), 15):
        part = words[start : start + 15]
        chunks.append(" ".join(part) + ".")
    return " ".join(chunks)


def _count_tokens(text: str) -> int:
    return len(_WORD_RE.findall(text))


def _make_pack(
    seq: str,
    sources: list[dict[str, Any]],
    sections: list[dict[str, str]],
    **extra: Any,
) -> dict[str, Any]:
    pack: dict[str, Any] = {
        "essay_id": seq,
        "title": TITLE,
        "genre": "essay",
        "referencing": "harvard",
        "assessment": "Individual essay",
        "conclusion": "open",
        "sections": sections,
        "sources": sources,
    }
    pack.update(extra)
    return pack


def _cover_lines_from_docx(path_or_bytes: Path | bytes) -> list[str]:
    doc = (
        Document(io.BytesIO(path_or_bytes))
        if isinstance(path_or_bytes, bytes)
        else Document(str(path_or_bytes))
    )
    lines: list[str] = []
    for para in doc.paragraphs:
        style = para.style.name if para.style is not None else ""
        if style.startswith("Heading"):
            break
        text = para.text.strip()
        if text:
            lines.append(text)
    return lines


def _cover_word_count(path: Path) -> int:
    for line in _cover_lines_from_docx(path):
        match = re.match(r"^Word count:\s*(\d+)$", line)
        if match:
            return int(match.group(1))
    raise AssertionError(f"No Word count line found in {_cover_lines_from_docx(path)}")


def test_expanded_citations_crossing_upper_band_are_caught_before_saving_word(
    workspace: Path,
) -> None:
    """Draft whose expanded Harvard citations push it to 2,201 words is refused before Word save."""
    _write_brief(
        MODULE,
        f"Module: {MODULE} Urban Regeneration\n"
        "Genre: essay\n"
        f"Question: {QUESTION}\n"
        "Word count: 2,000 words (1,800 to 2,200).\n"
        "Use at least 2 sources.\n"
        "Cover page: Anonymous cover page with title, module code, and word count. "
        "Do not include your name or student ID.\n",
    )
    seq = open_sequence(MODULE)
    sources = _plant_sources(workspace, seq, undated_org=True)

    # Each [@S1] expands to "(Department for Transport and Regional Planning, no date)" = 8 words,
    # whereas unexpanded/short_form treats undated [@S1] as "(S1)" = 1 word (+7 words each).
    # 10 occurrences of [@S1] add +70 words on render:
    # pre-expansion = 2,131 (inside 1,800-2,200), rendered = 2,201 (outside 1,800-2,200!).
    opener = (
        "This essay critically evaluates transit-oriented development in post-industrial cities "
        "across metropolitan corridors."
    )
    cite_sentence = "Rail patronage rose 18 percent around compact station precincts [@S1]."
    cited_chunk = " ".join(cite_sentence for _ in range(10))
    sec2_body = "Zoning reform around transit hubs lifted housing supply by 12 percent [@S2]."
    # Exact rendered count of sec1 prose + expanded citations + sec2 prose + expanded citation:
    opener_w = _count_tokens(opener)
    cited_prose_w = 10 * _count_tokens(cite_sentence.replace("[@S1]", ""))
    cited_expanded_w = 10 * 8  # "(Department for Transport and Regional Planning, no date)"
    sec2_rendered_w = _count_tokens(sec2_body.replace("[@S2]", "(Smith and Jones, 2022)"))
    remaining = 2201 - opener_w - cited_prose_w - cited_expanded_w - sec2_rendered_w
    body_text = f"{opener} {cited_chunk} {_filler_sentences(remaining)}"
    pack = _make_pack(
        seq,
        sources,
        [
            {"heading": "Introduction and Policy Context", "body": body_text},
            {"heading": "Conclusion", "body": sec2_body},
        ],
    )

    # Mechanical gate 8 must see the exact rendered count (2,201) and fail.
    gate_report = essay_gates(seq, pack)
    band_gate = next(g for g in gate_report["gates"] if g["name"] == "word-band")
    assert band_gate["passed"] is False, band_gate
    assert "2201 counted" in band_gate["reason"], band_gate

    # Stage 6 render-word preview must also refuse before writing any .docx.
    plant_stage6_pass_record(seq, look=body_text)
    preview = essay_pack_render_word(seq, pack, "preview", stage="6")
    assert preview["ok"] is False, preview
    assert preview["wrote"] is False
    assert preview["word_count"]["counted"] == 2201
    assert preview["word_count"]["inside"] is False
    assert not (work_dir(seq) / "output" / f"{seq}.docx").exists()

    # Stage 7 render-word save must refuse before writing .docx as well.
    mark_stage7_edited(seq)
    essay_pack_validate(seq, pack, "preview")
    essay_pack_validate(seq, pack, "save")
    preview7 = essay_pack_render_word(seq, pack, "preview", stage="7")
    assert preview7["word_count"]["counted"] == 2201
    assert preview7["word_count"]["inside"] is False
    save7 = essay_pack_render_word(seq, pack, "save", stage="7")
    assert save7["ok"] is False, save7
    assert save7["wrote"] is False
    assert not (work_dir(seq) / "output" / f"{seq}.docx").exists()


def test_headings_do_not_cause_stage9_to_reject_an_in_band_rendered_essay(
    workspace: Path,
) -> None:
    """An essay with 2,190 rendered body words and 25 words of headings passes pre-Word and Stage 9."""
    _write_brief(
        MODULE,
        f"Module: {MODULE} Urban Regeneration\n"
        "Genre: essay\n"
        f"Question: {QUESTION}\n"
        "Word count: 2,000 words (1,800 to 2,200).\n"
        "Use at least 2 sources.\n"
        "Cover page: Anonymous cover page with title, module code, and word count. "
        "Do not include your name or student ID.\n",
    )
    seq = open_sequence(MODULE)
    sources = _plant_sources(workspace, seq, undated_org=False)

    opener = (
        "This essay critically evaluates transit-oriented development in post-industrial cities "
        "where station ridership rose 18 percent [@S1]."
    )
    sec2_body = "Zoning reform around transit hubs lifted housing supply by 12 percent [@S2]."
    opener_rendered = _count_tokens(
        opener.replace("[@S1]", "(Department for Transport and Regional Planning, 2023)")
    )
    sec2_rendered = _count_tokens(sec2_body.replace("[@S2]", "(Smith and Jones, 2022)"))
    sec1_body = f"{opener} {_filler_sentences(2190 - opener_rendered - sec2_rendered)}"
    pack = _make_pack(
        seq,
        sources,
        [
            {
                "heading": "Introduction to Post-Industrial Transit-Oriented Urban Regeneration Policy",
                "body": sec1_body,
            },
            {
                "heading": "Zoning Reform Housing Affordability and Metropolitan Governance Outcomes",
                "body": sec2_body,
            },
        ],
    )

    gate_report = essay_gates(seq, pack)
    band_gate = next(g for g in gate_report["gates"] if g["name"] == "word-band")
    assert band_gate["passed"] is True, band_gate

    val_prev = essay_pack_validate(seq, pack, "preview")
    assert val_prev["ok"] is True, val_prev
    assert essay_pack_validate(seq, pack, "save")["ok"] is True

    mark_stage7_edited(seq)
    plant_stage6_pass_record(seq, look=f"{sec1_body}\n\n{sec2_body}")
    prev7 = essay_pack_render_word(seq, pack, "preview", stage="7")
    assert prev7["ok"] is True, prev7
    assert prev7["word_count"]["counted"] == 2190
    saved7 = essay_pack_render_word(seq, pack, "save", stage="7")
    assert saved7["ok"] is True and saved7["wrote"] is True, saved7

    docx_path = work_dir(seq) / "output" / f"{seq}.docx"
    assert _cover_word_count(docx_path) == 2190
    assert MODULE in _cover_lines_from_docx(docx_path)

    # Stage 9 independent review must agree (2,190 inside 1,800-2,200) and NOT reject for headings or cover.
    review_prev = essay_review(seq, "9", "PASS", "preview")
    assert review_prev["ok"] is True, review_prev


def test_exclude_in_text_citations_agrees_between_pre_word_cover_and_stage9(
    workspace: Path,
) -> None:
    """When brief excludes in-text citations, pre-Word, cover Word count, and Stage 9 all exclude CITATION fields."""
    _write_brief(
        MODULE,
        f"Module: {MODULE} Urban Regeneration\n"
        "Genre: essay\n"
        f"Question: {QUESTION}\n"
        "Word count: 2,000 words (1,800 to 2,200). In-text citations do not count.\n"
        "Use at least 2 sources.\n"
        "Cover page: Anonymous cover page with title, module code, and word count. "
        "Do not include your name or student ID.\n",
    )
    seq = open_sequence(MODULE)
    sources = _plant_sources(workspace, seq, undated_org=False)

    # 50 citations of [@S1] expand to 50 * 7 = 350 citation words in the .docx.
    # Keep prose words = 1,950 (inside 1,800-2,200), while prose + citations = 2,300 (outside 2,200).
    opener = (
        "This essay critically evaluates transit-oriented development in post-industrial cities."
    )
    cite_sentence = "Rail patronage rose 18 percent around compact station precincts [@S1]."
    cited_chunk = " ".join(cite_sentence for _ in range(50))
    sec2_body = "Zoning reform around transit hubs lifted housing supply by 12 percent [@S2]."
    opener_w = _count_tokens(opener)
    cited_prose_w = 50 * _count_tokens(cite_sentence.replace("[@S1]", ""))
    sec2_prose_w = _count_tokens(sec2_body.replace("[@S2]", ""))
    remaining = 1950 - opener_w - cited_prose_w - sec2_prose_w
    sec1_body = f"{opener} {cited_chunk} {_filler_sentences(remaining)}"
    pack = _make_pack(
        seq,
        sources,
        [
            {"heading": "Introduction", "body": sec1_body},
            {"heading": "Conclusion", "body": sec2_body},
        ],
    )

    gate_report = essay_gates(seq, pack)
    band_gate = next(g for g in gate_report["gates"] if g["name"] == "word-band")
    assert band_gate["passed"] is True, band_gate

    val_prev = essay_pack_validate(seq, pack, "preview")
    assert val_prev["ok"] is True, val_prev
    assert essay_pack_validate(seq, pack, "save")["ok"] is True

    mark_stage7_edited(seq)
    plant_stage6_pass_record(seq, look=f"{sec1_body}\n\n{sec2_body}")
    assert essay_pack_render_word(seq, pack, "preview", stage="7")["ok"] is True
    saved7 = essay_pack_render_word(seq, pack, "save", stage="7")
    assert saved7["ok"] is True and saved7["wrote"] is True, saved7

    docx_path = work_dir(seq) / "output" / f"{seq}.docx"
    assert _cover_word_count(docx_path) == 1950

    review_prev = essay_review(seq, "9", "PASS", "preview")
    assert review_prev["ok"] is True, review_prev


def test_word_count_acknowledged_allows_out_of_band_draft_through_render_and_stage9(
    workspace: Path,
) -> None:
    """Explicit word_count_acknowledged=True lets an out-of-band draft pass gates, render-word, and Stage 9."""
    _write_brief(
        MODULE,
        f"Module: {MODULE} Urban Regeneration\n"
        "Genre: essay\n"
        f"Question: {QUESTION}\n"
        "Word count: 2,000 words (1,800 to 2,200).\n"
        "Use at least 2 sources.\n"
        "Cover page: Anonymous cover page with title, module code, and word count. "
        "Do not include your name or student ID.\n",
    )
    seq = open_sequence(MODULE)
    sources = _plant_sources(workspace, seq, undated_org=False)

    opener = (
        "This essay critically evaluates transit-oriented development in post-industrial cities "
        "where station ridership rose 18 percent [@S1] and housing supply rose 12 percent [@S2]."
    )
    body = f"{opener} {_filler_sentences(2240)}"
    pack = _make_pack(
        seq,
        sources,
        [{"heading": "Introduction", "body": body}],
        word_count_acknowledged=True,
    )

    gate_report = essay_gates(seq, pack)
    band_gate = next(g for g in gate_report["gates"] if g["name"] == "word-band")
    assert band_gate["passed"] is True, band_gate

    val_prev = essay_pack_validate(seq, pack, "preview")
    assert val_prev["ok"] is True, val_prev
    assert essay_pack_validate(seq, pack, "save")["ok"] is True

    mark_stage7_edited(seq)
    plant_stage6_pass_record(seq, look=body)
    assert essay_pack_render_word(seq, pack, "preview", stage="7")["ok"] is True
    saved7 = essay_pack_render_word(seq, pack, "save", stage="7")
    assert saved7["ok"] is True and saved7["wrote"] is True, saved7

    docx_path = work_dir(seq) / "output" / f"{seq}.docx"
    assert _cover_word_count(docx_path) > 2200

    review_prev = essay_review(seq, "9", "PASS", "preview")
    assert review_prev["ok"] is True, review_prev


def test_anonymous_cover_page_parses_and_renders_module_code_consistently(
    workspace: Path,
) -> None:
    """Standard URB7010 anonymous cover phrasings render title, module code, and word count without identity."""
    phrasings = (
        "Cover page: Anonymous cover page with title, module code, and word count. "
        "Do not include your name or student ID.",
        "## Cover page\n- Essay title\n- Module code\n- Word count\nDo not include your name or student ID.",
        "The cover page must include the title, module code, and word count. "
        "Submissions are marked anonymously; do not include your name or student number.",
        "Include an anonymous cover page showing title, module code, and word count.",
        "Cover page (anonymous): title, module code, word count.",
        "Use an anonymous cover sheet with title, module code, and word count.",
        "On the anonymous cover page, include the essay title, module code, and word count.",
    )
    for idx, phrasing in enumerate(phrasings):
        mod = f"URB701{idx}"
        brief = (
            f"Module: {mod} Urban Regeneration\n"
            "Genre: essay\n"
            f"Question: {QUESTION}\n"
            "Word count: 2,000 words (1,800 to 2,200).\n"
            f"{phrasing}\n"
        )
        spec = title_page_spec(brief)
        assert "module_code" in spec["fields"], (phrasing, spec)
        assert "assignment_title" in spec["fields"], (phrasing, spec)
        assert "word_count" in spec["fields"], (phrasing, spec)
        assert "registration" not in spec["fields"], (phrasing, spec)
        assert spec["registration"] is False, (phrasing, spec)
        assert spec["name"] == "forbidden", (phrasing, spec)
        assert spec["labels"] == [], (phrasing, spec)

        _write_brief(mod, brief)
        seq = open_sequence(mod)
        req = dict(assignment_requirements(seq))
        assert req.get("module_code") == mod, (phrasing, req)

        draft = {
            "title": TITLE,
            "sections": [
                {
                    "heading": "Introduction",
                    "paragraphs": [
                        "This essay critically evaluates transit-oriented development in post-industrial cities."
                    ],
                }
            ],
        }
        req_with_identity = {
            **req,
            "student_name": SENTINEL_NAME,
            "student_number": SENTINEL_ID,
            "registration_number": SENTINEL_ID,
        }
        render_a = render_word(draft, [], req_with_identity)
        render_b = render_word(draft, [], req_with_identity)
        cover_a = _cover_lines_from_docx(render_a)
        cover_b = _cover_lines_from_docx(render_b)
        assert cover_a == cover_b, (phrasing, cover_a, cover_b)
        assert cover_a == [TITLE, mod, "Word count: 9"], (phrasing, cover_a)
        assert SENTINEL_NAME not in "\n".join(cover_a)
        assert SENTINEL_ID not in "\n".join(cover_a)

        # Stage 9 cover-field check passes when rendered cover has title, module code, and word count,
        # and still catches missing module code.
        docx_path = work_dir(seq) / "output" / f"{seq}.docx"
        docx_path.parent.mkdir(parents=True, exist_ok=True)
        docx_path.write_bytes(render_a)
        opened = open_finished_word(seq)
        assert _missed_cover_fields(seq, opened["text"]) == [], (phrasing, opened["text"])
        without_code = opened["text"].replace(mod, "")
        assert mod in _missed_cover_fields(seq, without_code), phrasing
        assert opened_word_gate(seq, without_code) is not None
