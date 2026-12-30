import asyncio
import io
import re
import time
import zipfile
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.datastructures import UploadFile

import aqda.db as db_module
from aqda.routers import documents, projects
from aqda.services.transcription import INSTALL_EXTENSION


def upload(data: bytes, name: str) -> UploadFile:
    return UploadFile(filename=name, file=io.BytesIO(data))


TRANSITIONAL = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
STRICT = "http://purl.oclc.org/ooxml/wordprocessingml/main"


def make_docx(paragraphs: list[str], namespace: str = TRANSITIONAL, body: str | None = None) -> bytes:
    body = body if body is not None else "".join(
        f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{namespace}" '
            'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
            f"<w:body>{body}</w:body></w:document>",
        )
    return buf.getvalue()


# The text of a Word file, without the note on what was left out.
def docx_text(content: bytes) -> str:
    return documents._extract_docx_text_sync(content)[0]


def test_docx_parser_handles_strict_namespace_text_boxes_and_size_limits(monkeypatch):
    assert docx_text(make_docx(["Strict"], namespace=STRICT)) == "Strict"

    # A text box: the outer paragraph holds a nested paragraph inside an
    # AlternateContent whose Fallback repeats the Choice content.
    text_box = (
        "<w:p><w:r><w:t>Outside</w:t></w:r>"
        "<mc:AlternateContent><mc:Choice><w:txbxContent>"
        "<w:p><w:r><w:t>Inside</w:t></w:r></w:p></w:txbxContent></mc:Choice>"
        "<mc:Fallback><w:txbxContent><w:p><w:r><w:t>Inside</w:t></w:r></w:p></w:txbxContent>"
        "</mc:Fallback></mc:AlternateContent></w:p>"
        "<w:p><w:r><w:t>After</w:t></w:r><w:tab/><w:r><w:t>tab</w:t></w:r></w:p>"
    )
    assert docx_text(make_docx([], body=text_box)) == "Outside\nInside\nAfter\ttab"

    with pytest.raises(ValueError):
        documents._extract_docx_text_sync(
            make_docx(["x"], namespace="http://example.com/not-word")
        )
    monkeypatch.setattr(documents, "MAX_DOCX_XML_BYTES", 64)
    with pytest.raises(ValueError, match="too large"):
        documents._extract_docx_text_sync(make_docx(["y" * 200]))


# Alternative representations of the same Word content must be imported only once.
@pytest.mark.parametrize("nested", [False, True])
def test_docx_alternative_choices_do_not_duplicate_text(nested):
    text = "<w:r><w:t>Inside</w:t></w:r>"
    if nested:
        text = f"<w:txbxContent><w:p>{text}</w:p></w:txbxContent>"
    body = (
        "<w:p><mc:AlternateContent>"
        f'<mc:Choice Requires="w">{text}</mc:Choice>'
        f'<mc:Choice Requires="w">{text}</mc:Choice>'
        f"<mc:Fallback>{text}</mc:Fallback>"
        "</mc:AlternateContent></w:p>"
    )
    assert docx_text(make_docx([], body=body)).strip() == "Inside"


# A Word file with tracked changes is imported as its "Simple Markup" view shows it: what was
# inserted is there, what was deleted or moved away is not, and nothing is left of a deleted
# paragraph or table row.
def test_docx_tracked_changes_count_as_accepted():
    def run(text: str, kind: str = "t") -> str:
        return f'<w:r><w:{kind} xml:space="preserve">{text}</w:{kind}></w:r>'

    who = 'w:id="1" w:author="A" w:date="2026-12-01T10:00:00Z"'
    moved = "The moved sentence."
    body = (
        # A word replaced inside a paragraph, with a tab and a line break deleted too.
        f'<w:p>{run("We ")}<w:del {who}>{run("had", "delText")}<w:r><w:tab/><w:br/></w:r></w:del>'
        f'<w:ins {who}>{run("got")}</w:ins>{run(" two scanners.")}</w:p>'
        # A paragraph moved down: its text and its end are marked at the old place.
        f'<w:p><w:pPr><w:rPr><w:moveFrom {who}/></w:rPr></w:pPr>'
        f'<w:moveFromRangeStart w:id="2" w:name="move1"/><w:moveFrom {who}>{run(moved)}</w:moveFrom>'
        '<w:moveFromRangeEnd w:id="2"/></w:p>'
        # A whole paragraph deleted.
        f'<w:p><w:pPr><w:rPr><w:del {who}/></w:rPr></w:pPr>'
        f'<w:del {who}>{run("Gone.", "delText")}</w:del></w:p>'
        # Only the end of a paragraph deleted: it runs on into the next one.
        f'<w:p><w:pPr><w:rPr><w:del {who}/></w:rPr></w:pPr>{run("First half, ")}</w:p>'
        f'<w:p>{run("second half.")}</w:p>'
        f'<w:p><w:moveTo {who}>{run(moved)}</w:moveTo></w:p>'
        # A deleted table row beside one that stays.
        f'<w:tbl><w:tr><w:trPr><w:del {who}/></w:trPr><w:tc><w:p><w:del {who}>'
        f'{run("Old row", "delText")}</w:del></w:p></w:tc></w:tr>'
        f'<w:tr><w:tc><w:p>{run("New row")}</w:p></w:tc></w:tr></w:tbl>'
    )
    text, note = documents._extract_docx_text_sync(make_docx([], body=body))
    assert text.split("\n") == [
        "We got two scanners.", "First half, second half.", moved, "New row",
    ]
    assert note == "Its tracked changes were taken as accepted."


# A paragraph whose end was deleted runs on into the next one beside it: not into a text box
# attached to it, and not into the next cell of a table.
def test_docx_joined_paragraphs_stay_in_their_box_or_cell():
    def paragraph(text: str, joined: bool = False, inside: str = "") -> str:
        end = '<w:pPr><w:rPr><w:del w:id="1"/></w:rPr></w:pPr>' if joined else ""
        return f'<w:p>{end}<w:r><w:t xml:space="preserve">{text}</w:t></w:r>{inside}</w:p>'

    box = "<w:r><w:pict><w:txbxContent>{}</w:txbxContent></w:pict></w:r>"
    note = box.format(paragraph("Box, ", joined=True) + paragraph("joined."))
    assert docx_text(make_docx([], body=(
        paragraph("One, ", joined=True, inside=note) + paragraph("two, ", joined=True)
        + paragraph("three.") + paragraph("After.")
    ))).split("\n") == ["One, two, three.", "Box, joined.", "After."]

    cells = "".join(
        f"<w:tc>{content}</w:tc>" for content in (paragraph("Cell 1", joined=True), paragraph("Cell 2"))
    )
    table = f"<w:tbl><w:tr>{cells}</w:tr></w:tbl>"
    assert docx_text(make_docx([], body=table)).split("\n") == ["Cell 1", "Cell 2"]
    before_table = paragraph("Before.", joined=True) + table + paragraph("After.")
    assert docx_text(make_docx([], body=before_table)).split("\n") == [
        "Before.", "Cell 1", "Cell 2", "After.",
    ]


# Footnotes and comments are not part of the text; the researcher is told.
def test_docx_names_the_footnotes_and_comments_it_leaves_out():
    body = (
        '<w:p><w:r><w:t>Text</w:t></w:r><w:r><w:footnoteReference w:id="2"/></w:r>'
        '<w:r><w:endnoteReference w:id="2"/></w:r><w:r><w:commentReference w:id="0"/></w:r></w:p>'
    )
    assert documents._extract_docx_text_sync(make_docx([], body=body)) == (
        "Text", "2 footnotes and 1 comment were left out.",
    )
    one = '<w:p><w:r><w:t>Text</w:t></w:r><w:r><w:commentReference w:id="0"/></w:r></w:p>'
    assert documents._extract_docx_text_sync(make_docx([], body=one))[1] == "1 comment was left out."
    # Each once: Word writes a text box twice, and one in a deleted passage is gone with it.
    mark = '<w:r><w:footnoteReference w:id="2"/></w:r>'
    twice = (
        "<w:p><w:r><mc:AlternateContent>"
        f'<mc:Choice Requires="w"><w:txbxContent><w:p>{mark}<w:r><w:t>Box</w:t></w:r></w:p>'
        f"</w:txbxContent></mc:Choice><mc:Fallback><w:txbxContent><w:p>{mark}</w:p>"
        f'</w:txbxContent></mc:Fallback></mc:AlternateContent></w:r><w:del w:id="1">{mark}</w:del></w:p>'
    )
    assert documents._extract_docx_text_sync(make_docx([], body=twice))[1] == (
        "Its tracked changes were taken as accepted. 1 footnote was left out."
    )
    assert documents._extract_docx_text_sync(make_docx(["Plain"])) == ("Plain", "")


# The tab stops of a paragraph (a hanging indent for the speakers' names) are not tabs.
def test_docx_tab_stops_are_not_part_of_the_text():
    body = (
        '<w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="1418"/><w:tab w:val="left" w:pos="2000"/>'
        "</w:tabs></w:pPr><w:r><w:t>I:</w:t></w:r><w:r><w:tab/><w:t>How did it start?</w:t></w:r></w:p>"
    )
    assert docx_text(make_docx([], body=body)) == "I:\tHow did it start?"


# Keep fallback text when the preferred representation has no extractable Word text.
def test_docx_uses_text_fallback_for_nontext_choice():
    body = (
        "<w:p><mc:AlternateContent>"
        '<mc:Choice Requires="w"><w:drawing/></mc:Choice>'
        "<mc:Fallback><w:r><w:t>Fallback text</w:t></w:r></mc:Fallback>"
        "</mc:AlternateContent></w:p>"
    )
    assert docx_text(make_docx([], body=body)) == "Fallback text"


@pytest.mark.asyncio
async def test_docx_imports_as_text_and_other_office_formats_are_refused(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "docx")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Word"))

    doc = await documents.upload_document(
        project_id=project["id"],
        file=upload(make_docx(["First paragraph.", "Second one."]), "interview.docx"),
    )
    assert doc["source_type"] == "text"
    stored = await documents.get_document(doc["id"])
    assert stored["content"] == "First paragraph.\nSecond one."

    with pytest.raises(HTTPException) as refused:
        await documents.upload_document(
            project_id=project["id"], file=upload(b"\xd0\xcf\x11\xe0 legacy", "notes.doc")
        )
    assert refused.value.status_code == 400
    assert "docx" in refused.value.detail

    result = await documents.upload_documents_bulk(
        project_id=project["id"],
        files=[
            upload(make_docx(["Bulk paragraph."]), "bulk.docx"),
            upload(b"not really a word file", "broken.docx"),
            upload(b"{\\rtf1 hello}", "old.rtf"),
        ],
    )
    assert [(d["name"], d["note"]) for d in result["documents"]] == [("bulk.docx", "")]
    assert {s["name"]: s["reason"] for s in result["skipped"]} == {
        "broken.docx": "could not be read",
        "old.rtf": documents.UNSUPPORTED_MESSAGE,
    }


# Deleting a document removes its codings but keeps memos written about it.
@pytest.mark.asyncio
async def test_document_delete_reports_impact_and_keeps_memos(tmp_path, use_data_dir):
    from aqda.routers import codes, codings, memos

    use_data_dir(tmp_path / "delete")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Delete"))
    doc = await documents.upload_document(
        project_id=project["id"], file=upload(b"Some interview text.", "interview.txt")
    )
    other = await documents.upload_document(
        project_id=project["id"], file=upload(b"Another text.", "other.txt")
    )
    code = await codes.create_code(codes.CodeCreate(project_id=project["id"], name="Theme"))
    coding = await codings.create_coding(codings.CodingCreate(
        document_id=doc["id"], code_id=code["id"], start_pos=0, end_pos=4, selected_text="Some",
    ))
    passage_memo = await memos.create_memo(memos.MemoCreate(
        project_id=project["id"], document_id=doc["id"], coding_id=coding["id"],
        start_pos=0, end_pos=4, title="Passage", content="Analytic note",
    ))
    doc_memo = await memos.create_memo(memos.MemoCreate(
        project_id=project["id"], document_id=doc["id"], title="Document", content="About it",
    ))

    impact = await documents.documents_delete_impact(documents.BulkDeleteRequest(ids=[doc["id"]]))
    assert impact == {
        "document_count": 1, "coding_count": 1, "trashed_coding_count": 0, "memo_count": 2,
    }

    await documents.delete_document(doc["id"])
    remaining = {m["id"]: m for m in await memos.list_memos(project_id=project["id"])}
    assert set(remaining) == {passage_memo["id"], doc_memo["id"]}
    for memo in remaining.values():
        assert memo["document_id"] is None
        assert memo["coding_id"] is None
        assert memo["start_pos"] is None and memo["end_pos"] is None
    # Each kept memo says at the top which deleted document (and passage) it was about.
    assert remaining[passage_memo["id"]]["content"].startswith(
        "[This memo was linked to a passage in the document “interview.txt”, deleted on "
    )
    assert "“Some”]\n\nAnalytic note" in remaining[passage_memo["id"]]["content"]
    assert remaining[doc_memo["id"]]["content"].startswith(
        "[This memo was linked to the document “interview.txt”, deleted on "
    )
    assert remaining[doc_memo["id"]]["content"].endswith("]\n\nAbout it")
    assert await codings.list_codings(project_id=project["id"]) == []

    # Bulk deletion detaches memos in the same way.
    await memos.create_memo(memos.MemoCreate(
        project_id=project["id"], document_id=other["id"], title="Other", content="Kept",
    ))
    await documents.delete_documents_bulk(documents.BulkDeleteRequest(ids=[other["id"]]))
    assert len(await memos.list_memos(project_id=project["id"])) == 3


# The AI panel sets a project's exclusions in one step; unchanged choices change nothing.
@pytest.mark.asyncio
async def test_ai_exclusions_are_set_exactly_per_project(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "exclusions")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Exclusions"))
    elsewhere = await projects.create_project(projects.ProjectCreate(name="Elsewhere"))
    guide = await documents.upload_document(
        project_id=project["id"], file=upload(b"Question one?", "guide.txt")
    )
    interview = await documents.upload_document(
        project_id=project["id"], file=upload(b"Answer.", "interview.txt")
    )
    foreign = await documents.upload_document(
        project_id=elsewhere["id"], file=upload(b"Other project.", "foreign.txt")
    )

    listed = [guide["id"], interview["id"]]

    # A choice naming documents outside the project (e.g. replaced ones) is refused whole.
    with pytest.raises(HTTPException) as stale:
        await documents.set_ai_exclusions(documents.AiExclusionUpdate(
            project_id=project["id"], excluded_ids=[guide["id"], foreign["id"]],
            listed_ids=listed,
        ))
    assert stale.value.status_code == 409

    result = await documents.set_ai_exclusions(documents.AiExclusionUpdate(
        project_id=project["id"], excluded_ids=[guide["id"]], listed_ids=listed,
    ))
    assert result == {"excluded_ids": [guide["id"]]}
    flags = {d["id"]: d["exclude_from_ai"] for d in await documents.list_documents(project["id"])}
    assert flags == {guide["id"]: 1, interview["id"]: 0}
    assert (await documents.list_documents(elsewhere["id"]))[0]["exclude_from_ai"] == 0

    revision = (await projects.get_project(project["id"]))["revision"]
    await documents.set_ai_exclusions(documents.AiExclusionUpdate(
        project_id=project["id"], excluded_ids=[guide["id"]], listed_ids=listed,
    ))
    assert (await projects.get_project(project["id"]))["revision"] == revision

    # An empty choice made on an outdated list must not clear the current exclusions.
    with pytest.raises(HTTPException) as outdated:
        await documents.set_ai_exclusions(documents.AiExclusionUpdate(
            project_id=project["id"], excluded_ids=[], listed_ids=[interview["id"]],
        ))
    assert outdated.value.status_code == 409
    assert (await documents.list_documents(project["id"]))[0]["exclude_from_ai"] == 1

    await documents.set_ai_exclusions(documents.AiExclusionUpdate(
        project_id=project["id"], excluded_ids=[interview["id"]], listed_ids=listed,
    ))
    flags = {d["id"]: d["exclude_from_ai"] for d in await documents.list_documents(project["id"])}
    assert flags == {guide["id"]: 0, interview["id"]: 1}


# The speech model is one of the offered models, and the interface offers the same ones.
@pytest.mark.asyncio
async def test_speech_model_setting_accepts_only_offered_models(tmp_path, use_data_dir):
    from aqda.routers import settings as settings_router

    use_data_dir(tmp_path / "whisper")
    await db_module.init_db()
    assert (await settings_router.get_settings())["whisper_model"] == settings_router.SPEECH_MODELS[0]
    saved = await settings_router.update_settings(
        [settings_router.SettingUpdate(key="whisper_model", value="large-v3-turbo")]
    )
    assert saved["whisper_model"] == "large-v3-turbo"
    with pytest.raises(HTTPException) as refused:
        await settings_router.update_settings(
            [settings_router.SettingUpdate(key="whisper_model", value="../some/path")]
        )
    assert refused.value.status_code == 422
    assert (await settings_router.get_settings())["whisper_model"] == "large-v3-turbo"

    listed = Path(__file__).resolve().parents[1] / "aqda/frontend/src/components/speechModels.ts"
    block = listed.read_text(encoding="utf-8").split("const SPEECH_MODELS", 1)[1].split("\n];", 1)[0]
    assert re.findall(r"name: '([^']+)'", block) == settings_router.SPEECH_MODELS
    # Both name the same command for installing the transcription extension.
    assert f"INSTALL_EXTENSION = '{INSTALL_EXTENSION}'" in listed.read_text(encoding="utf-8")


# Without the audio extension the Settings page is told so; with it, only models that the
# installed version can run are offered: an older one has no library for Cohere's models.
@pytest.mark.asyncio
async def test_status_reports_usable_speech_models(tmp_path, use_data_dir, monkeypatch):
    import sys
    import types
    from importlib.machinery import ModuleSpec

    from aqda.routers import settings as settings_router

    use_data_dir(tmp_path / "status")
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", None)
    monkeypatch.setattr(settings_router, "compression_available", lambda: False)
    assert await settings_router.speech_models() == {
        "installed": False, "models": [], "downloaded": [], "speaker_labels": False,
        "compression": False,
    }

    old = types.ModuleType("faster_whisper.utils")
    old.available_models = lambda: ["tiny", "base", "small", "medium", "large-v2", "large-v3"]
    monkeypatch.setitem(sys.modules, "faster_whisper", types.ModuleType("faster_whisper"))
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", old)
    monkeypatch.setattr(settings_router, "speaker_labels_installed", lambda: True)
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    whisper = ["tiny", "base", "small", "medium", "large-v3"]
    assert await settings_router.speech_models() == {
        "installed": True, "models": whisper,
        "downloaded": [], "speaker_labels": True, "compression": False,
    }
    monkeypatch.setattr("importlib.util.find_spec", lambda name: ModuleSpec(name, None))
    status = await settings_router.speech_models()
    assert status["models"] == [
        "cohere-transcribe-2.0-nano", "cohere-transcribe-2.0", *whisper
    ]


# A stand-in for faster-whisper that "hears" a fixed text, so transcription can be tested.
def fake_whisper(monkeypatch, texts: list[str]):
    import sys
    import types

    class Segment:
        def __init__(self, number, text):
            # Every sentence takes five seconds.
            self.start, self.end, self.text, self.words = number * 5.0, number * 5.0 + 5, text, None

    class WhisperModel:
        def __init__(self, name, **kwargs):
            self.name = name

        def transcribe(self, path, **options):
            return [Segment(number, text) for number, text in enumerate(texts)], None

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = WhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", module)


# A recording can be transcribed again, but only on request: the new text replaces the old
# one, codings on the old text go, a passage memo stays with a note, and a backup is made.
@pytest.mark.asyncio
async def test_transcribing_again_replaces_the_transcript_and_what_pointed_into_it(
    tmp_path, use_data_dir, monkeypatch
):
    from aqda.routers import codes, codings, memos

    use_data_dir(tmp_path / "again")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Audio"))
    db = await db_module.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO document (project_id, name, content, source_type) "
            "VALUES (?, 'Recording', 'data:audio/wav;base64,AAAA', 'audio')",
            (project["id"],),
        )
        await db.commit()
        doc_id = cursor.lastrowid
    finally:
        await db.close()

    fake_whisper(monkeypatch, ["The council promised housing.", "Nobody believed it."])
    first = await documents.transcribe_audio(doc_id, model="base")
    assert first["transcript"] == "The council promised housing. Nobody believed it."
    assert "replaced" not in first
    # Beside the text: the model, and where the paragraph sits in the text and in time.
    assert first["transcript_info"] == {
        "version": 1, "model": "base", "speakers": [],
        "paragraphs": [{"start": 0, "end": 49, "t0": 0.0, "t1": 10.0, "speaker": None}],
    }
    assert await documents.transcribe_impact(doc_id) == {
        "has_transcript": True, "coding_count": 0, "trashed_coding_count": 0, "memo_count": 0,
    }

    code = await codes.create_code(codes.CodeCreate(project_id=project["id"], name="Trust"))
    await codings.create_coding(codings.CodingCreate(
        document_id=doc_id, code_id=code["id"], start_pos=30, end_pos=49,
        selected_text="Nobody believed it.",
    ))
    await memos.create_memo(memos.MemoCreate(
        project_id=project["id"], document_id=doc_id, start_pos=4, end_pos=11,
        title="Who", content="Which council?",
    ))
    await memos.create_memo(memos.MemoCreate(
        project_id=project["id"], document_id=doc_id, title="Whole", content="About the recording",
    ))
    assert await documents.transcribe_impact(doc_id) == {
        "has_transcript": True, "coding_count": 1, "trashed_coding_count": 0, "memo_count": 1,
    }

    # Without the explicit request nothing happens to the transcript or the coding.
    fake_whisper(monkeypatch, ["A better transcript."])
    with pytest.raises(HTTPException) as refused:
        await documents.transcribe_audio(doc_id, model="base")
    assert refused.value.status_code == 409
    assert len(await codings.list_codings(document_id=doc_id)) == 1

    again = await documents.transcribe_audio(doc_id, replace=True, model="base")
    assert again["transcript"] == "A better transcript."
    assert again["replaced"]["coding_count"] == 1 and again["replaced"]["memo_count"] == 1
    assert (tmp_path / "again" / "backups" / again["replaced"]["backup"]).exists()
    assert await codings.list_codings(document_id=doc_id) == []
    kept = {m["title"]: m for m in await memos.list_memos(project_id=project["id"])}
    assert kept["Who"]["document_id"] == doc_id and kept["Who"]["start_pos"] is None
    assert "earlier transcript" in kept["Who"]["content"] and "“council”" in kept["Who"]["content"]
    assert kept["Who"]["content"].endswith("Which council?")
    assert kept["Whole"]["content"] == "About the recording"

    # Nothing coded on it: replaced without a backup.
    fake_whisper(monkeypatch, ["A third transcript."])
    third = await documents.transcribe_audio(doc_id, replace=True, model="base")
    assert third["transcript"] == "A third transcript."
    assert third["replaced"] == {"coding_count": 0, "trashed_coding_count": 0, "memo_count": 0}
    assert third["transcript_info"]["model"] == "base"

    # The model can be given with the request; an unknown one is refused.
    fourth = await documents.transcribe_audio(doc_id, replace=True, model="small")
    assert fourth["transcript_info"]["model"] == "small"
    with pytest.raises(HTTPException) as unknown:
        await documents.transcribe_audio(doc_id, replace=True, model="../path")
    assert unknown.value.status_code == 400


async def make_recording(project_id: int, transcript: str | None = None) -> int:
    db = await db_module.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO document (project_id, name, content, source_type, transcript) "
            "VALUES (?, 'Recording', 'data:audio/wav;base64,AAAA', 'audio', ?)",
            (project_id, transcript),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


# Two transcriptions of one recording at once (a reload during a long run, a second tab):
# the one that finishes later must not replace the transcript, or remove what was coded on
# it in the meantime, because nobody asked for a replacement.
@pytest.mark.asyncio
async def test_a_late_second_transcription_does_not_replace_the_first(
    tmp_path, use_data_dir, monkeypatch
):
    import sqlite3

    from aqda.routers import codes, codings
    from aqda.services import transcription

    use_data_dir(tmp_path / "late")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    doc_id = await make_recording(project)
    code = (await codes.create_code(codes.CodeCreate(project_id=project, name="Trust")))["id"]
    fake_whisper(monkeypatch, [])

    def second_request(path, model, speakers, folder, *more):
        # While this request was transcribing, the first one finished and was coded.
        con = sqlite3.connect(db_module._db_path())
        con.execute("UPDATE document SET transcript='First transcript.' WHERE id=?", (doc_id,))
        con.execute(
            "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text) "
            "VALUES (?, ?, 0, 5, 'First')", (doc_id, code),
        )
        con.commit()
        con.close()
        return "Second transcript.", transcription.transcript_info(model, 0, [])

    monkeypatch.setattr(documents, "transcribe_recording", second_request)
    with pytest.raises(HTTPException) as refused:
        await documents.transcribe_audio(doc_id, model="base")
    assert refused.value.status_code == 409
    assert (await documents.get_document(doc_id))["transcript"] == "First transcript."
    assert len(await codings.list_codings(document_id=doc_id)) == 1
    # Afterwards the recording is free again, and so is its project for collaborators' updates.
    assert doc_id not in documents._TRANSCRIBING
    assert not transcription.transcription_in_progress(project)

    # A recording that is being transcribed is not started a second time.
    other = await make_recording(project)
    documents._TRANSCRIBING.add(other)
    try:
        with pytest.raises(HTTPException) as busy:
            await documents.transcribe_audio(other, model="base")
        assert busy.value.status_code == 409 and "already being transcribed" in busy.value.detail
    finally:
        documents._TRANSCRIBING.discard(other)


# Codings in the code trash can still be restored. A new transcript ends that, so the
# confirmation counts them and a backup is made even when nothing else is coded.
@pytest.mark.asyncio
async def test_replacing_a_transcript_counts_and_backs_up_codings_in_the_trash(
    tmp_path, use_data_dir, monkeypatch
):
    from aqda.routers import codes, codings

    use_data_dir(tmp_path / "trash")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    doc_id = await make_recording(project, "Old transcript text.")
    code = (await codes.create_code(codes.CodeCreate(project_id=project, name="Trust")))["id"]
    await codings.create_coding(codings.CodingCreate(
        document_id=doc_id, code_id=code, start_pos=0, end_pos=3, selected_text="Old",
    ))
    await codes.delete_code(code)
    assert await documents.transcribe_impact(doc_id) == {
        "has_transcript": True, "coding_count": 0, "trashed_coding_count": 1, "memo_count": 0,
    }

    fake_whisper(monkeypatch, ["A new transcript."])
    again = await documents.transcribe_audio(doc_id, replace=True, model="base")
    assert again["replaced"]["trashed_coding_count"] == 1
    assert (tmp_path / "trash" / "backups" / again["replaced"]["backup"]).exists()


# The analysis export gives a transcript's times and speakers as data, not as text to parse.
@pytest.mark.asyncio
async def test_json_export_holds_transcript_times_as_data(tmp_path, use_data_dir, monkeypatch):
    import json

    from aqda.routers import export

    use_data_dir(tmp_path / "json")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    doc_id = await make_recording(project)
    fake_whisper(monkeypatch, ["One sentence.", "Another one."])
    await documents.transcribe_audio(doc_id, model="base")

    response = await export.export_json(project)
    chunks = [chunk async for chunk in response.body_iterator]
    body = b"".join(c if isinstance(c, bytes) else c.encode() for c in chunks)
    info = json.loads(body)["documents"][0]["transcript_info"]
    assert info["model"] == "base" and info["paragraphs"][0]["t0"] == 0.0


# A running transcription says how far it is and can be stopped; stopping changes nothing.
@pytest.mark.asyncio
async def test_a_transcription_shows_progress_and_can_be_stopped(
    tmp_path, use_data_dir, monkeypatch
):
    import asyncio
    import threading

    from aqda.services import transcription

    use_data_dir(tmp_path / "progress")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    doc_id = await make_recording(project)
    fake_whisper(monkeypatch, [])
    assert await documents.transcribe_progress(doc_id) == {"running": False, "failed": None}
    assert await documents.cancel_transcription(doc_id) == {"running": False}

    at_work = threading.Event()

    def long_transcription(path, model, speakers, folder, report, cancelled):
        report("transcribing", 0.4)
        at_work.set()
        while not cancelled():
            threading.Event().wait(0.01)
        raise transcription.TranscriptionCancelled()

    monkeypatch.setattr(documents, "transcribe_recording", long_transcription)
    request = asyncio.create_task(documents.transcribe_audio(doc_id, model="base"))
    while not at_work.is_set():
        await asyncio.sleep(0.01)
    progress = await documents.transcribe_progress(doc_id)
    assert (progress["running"], progress["stage"], progress["percent"]) == (True, "transcribing", 40)
    assert progress["stopping"] is False

    assert await documents.cancel_transcription(doc_id) == {"running": True, "stopping": True}
    with pytest.raises(HTTPException) as stopped:
        await request
    assert stopped.value.status_code == 409 and "stopped" in stopped.value.detail
    assert (await documents.get_document(doc_id))["transcript"] is None
    assert await documents.transcribe_progress(doc_id) == {"running": False, "failed": None}

    # The next recording gets its turn: the one that was stopped does not hold up the queue.
    monkeypatch.setattr(
        documents, "transcribe_recording",
        lambda *args: ("Done.", transcription.transcript_info("base", 0, [])),
    )
    assert (await documents.transcribe_audio(doc_id, model="base"))["transcript"] == "Done."


# Closing AQDA ends a transcription, but only when the researcher has agreed: the program
# would otherwise go on after "AQDA is closed" and store the transcript in the end.
@pytest.mark.asyncio
async def test_closing_aqda_stops_a_transcription(tmp_path, use_data_dir, monkeypatch):
    from types import SimpleNamespace

    from aqda.routers import system
    from aqda.services import transcription

    use_data_dir(tmp_path / "closing")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    doc_id = await make_recording(project, "The old transcript.")
    fake_whisper(monkeypatch, [])

    def work(path, model, speakers, folder, report, cancelled):
        report("transcribing", 0.4)
        while not cancelled():
            time.sleep(0.01)
        return "Finished in spite of that.", transcription.transcript_info(model, 0, [])

    monkeypatch.setattr(documents, "transcribe_recording", work)
    server = SimpleNamespace(should_exit=False)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(uvicorn_server=server)))
    running = asyncio.create_task(
        documents.transcribe_audio(doc_id, replace=True, model="base", request=request)
    )
    while not (await documents.transcribe_progress(doc_id)).get("stage") == "transcribing":
        await asyncio.sleep(0.01)

    answer = await system.shutdown_aqda(request)
    await asyncio.sleep(0.3)
    assert (answer["closing"], answer["transcribing"], server.should_exit) == (False, True, False)
    assert not running.done()

    assert (await system.shutdown_aqda(request, stop_transcription=True))["closing"] is True
    with pytest.raises(HTTPException) as stopped:
        await asyncio.wait_for(running, timeout=5)
    assert stopped.value.detail == documents.STOPPED_MESSAGE
    assert (await documents.get_document(doc_id))["transcript"] == "The old transcript."


# Why a transcription failed can still be learned after the page was loaded again, until the
# next one begins. One that was stopped has not failed.
@pytest.mark.asyncio
async def test_a_failed_transcription_is_remembered(tmp_path, use_data_dir, monkeypatch):
    from aqda.services import transcription

    use_data_dir(tmp_path / "failed")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    doc_id = await make_recording(project)
    fake_whisper(monkeypatch, [])
    asked = []

    def work(path, model, *more):
        asked.append(model)
        raise outcome

    monkeypatch.setattr(documents, "transcribe_recording", work)

    async def attempt() -> str | None:
        with pytest.raises(HTTPException):
            await documents.transcribe_audio(doc_id)
        return (await documents.transcribe_progress(doc_id))["failed"]

    outcome = transcription.TranscriptionError("No internet connection.")
    assert await attempt() == "No internet connection."
    outcome = transcription.TranscriptionCancelled()
    assert await attempt() is None

    # A model that AQDA no longer offers is not looked for: the first of the list is taken.
    db = await db_module.get_db()
    try:
        await db.execute("UPDATE setting SET value='large-v1' WHERE key='whisper_model'")
        await db.commit()
    finally:
        await db.close()
    await attempt()
    assert asked == [transcription.SPEECH_MODELS[0]] * 3


# Windows line ends become single line ends on import, so positions count one per line end.
def test_text_import_uses_one_kind_of_line_end():
    assert documents._decode_text_bytes(b"One\r\nTwo\rThree\n") == "One\nTwo\nThree\n"


# A file of 0 bytes (typically a cloud placeholder that is not downloaded) is refused with a
# hint, also when it is a recording or a picture.
@pytest.mark.asyncio
async def test_an_empty_file_is_refused_with_a_hint():
    for name in ("recording.mp3", "picture.png", "notes.txt"):
        with pytest.raises(ValueError) as refused:
            await documents._read_upload_text(name, b"")
        assert "0 bytes" in str(refused.value)


# The analysis export says it holds no source text; that includes a recording's transcript.
@pytest.mark.asyncio
async def test_json_export_holds_no_transcript_text(tmp_path, use_data_dir, monkeypatch):
    import json

    from aqda.routers import export

    use_data_dir(tmp_path / "nosource")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    doc_id = await make_recording(project)
    fake_whisper(monkeypatch, ["A sentence nobody else should read."])
    await documents.transcribe_audio(doc_id, model="base")
    response = await export.export_json(project)
    body = b"".join([c if isinstance(c, bytes) else c.encode() async for c in response.body_iterator])
    assert b"nobody else should read" not in body
    exported = json.loads(body)["documents"][0]
    assert "transcript" not in exported and "content" not in exported
    assert exported["transcript_info"]["paragraphs"]


# Stop asked for while the last of the work was being done: the new transcript is not put
# in place, so the old one and what is coded on it stay. Once the transcript is being put in
# place, Stop is answered with "too late" instead of pretending.
@pytest.mark.asyncio
async def test_a_late_stop_keeps_the_old_transcript_and_its_codings(
    tmp_path, use_data_dir, monkeypatch
):
    from aqda.routers import codes, codings
    from aqda.services import transcription

    use_data_dir(tmp_path / "latestop")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    doc_id = await make_recording(project, "Old transcript text.")
    code = (await codes.create_code(codes.CodeCreate(project_id=project, name="Trust")))["id"]
    await codings.create_coding(codings.CodingCreate(
        document_id=doc_id, code_id=code, start_pos=0, end_pos=3, selected_text="Old",
    ))
    fake_whisper(monkeypatch, [])

    def finishes_while_stop_is_asked(path, model, speakers, folder, report, cancelled):
        documents._PROGRESS[doc_id]["cancel"] = True  # Stop, during the final work
        return "A new transcript.", transcription.transcript_info(model, 0, [])

    monkeypatch.setattr(documents, "transcribe_recording", finishes_while_stop_is_asked)
    with pytest.raises(HTTPException) as stopped:
        await documents.transcribe_audio(doc_id, replace=True, model="base")
    assert stopped.value.status_code == 409 and "stopped" in stopped.value.detail
    assert (await documents.get_document(doc_id))["transcript"] == "Old transcript text."
    assert len(await codings.list_codings(document_id=doc_id)) == 1

    documents._PROGRESS[doc_id] = {"stage": "saving", "fraction": None, "started": 0.0, "cancel": False}
    try:
        assert await documents.cancel_transcription(doc_id) == {"running": True, "stopping": False}
        assert documents._PROGRESS[doc_id]["cancel"] is False
    finally:
        documents._PROGRESS.pop(doc_id, None)


# The model list marks the speech models that are already on this computer.
@pytest.mark.asyncio
async def test_downloaded_speech_models_are_reported(tmp_path, use_data_dir, monkeypatch):
    import sys
    import types

    from aqda.routers import settings as settings_router

    utils = types.ModuleType("faster_whisper.utils")
    utils.available_models = lambda: ["tiny", "base", "small"]
    utils._MODELS = {"tiny": "org/tiny", "base": "org/base", "small": "org/small"}
    hub = types.ModuleType("huggingface_hub")
    # Present: a path. Looked for and absent, or never looked for: not a path.
    hub.try_to_load_from_cache = lambda repository, filename: (
        "/cache/model.bin" if repository == "org/base" else None
    )
    monkeypatch.setitem(sys.modules, "faster_whisper", types.ModuleType("faster_whisper"))
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", utils)
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.setattr(settings_router, "speaker_labels_installed", lambda: False)
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    models = use_data_dir(tmp_path / "models-here") / "models"
    models.mkdir()
    (models / "cohere-transcribe-2.0.part").write_bytes(b"half of it")
    status = await settings_router.speech_models()
    assert status["models"] == ["tiny", "base", "small"] and status["downloaded"] == ["base"]
    (models / "cohere-transcribe-2.0-nano.gguf").write_bytes(b"model")
    status = await settings_router.speech_models()
    assert status["downloaded"] == ["cohere-transcribe-2.0-nano", "base"]


# A memo cannot be put on a "passage" of an image, which has no text.
@pytest.mark.asyncio
async def test_an_image_has_no_passages_for_memos(tmp_path, use_data_dir):
    from aqda.routers import memos

    use_data_dir(tmp_path / "imagememo")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Images")))["id"]
    db = await db_module.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO document (project_id, name, content, source_type) "
            "VALUES (?, 'Picture', 'data:image/png;base64,AAAAAAAAAAAA', 'image')", (project,),
        )
        await db.commit()
        image = cursor.lastrowid
    finally:
        await db.close()
    with pytest.raises(HTTPException) as refused:
        await memos.create_memo(memos.MemoCreate(
            project_id=project, document_id=image, start_pos=0, end_pos=4, title="x",
        ))
    assert refused.value.status_code == 422


# A memo linked only to a coded passage (not also to its document) is kept with a note when
# the document goes, and counted in what the confirmation shows. Before, it silently lost
# its link.
@pytest.mark.asyncio
async def test_a_memo_linked_only_to_a_coding_survives_its_document(tmp_path, use_data_dir):
    from aqda.routers import codes, codings, memos

    use_data_dir(tmp_path / "coding-memo")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Delete"))
    doc = await documents.upload_document(
        project_id=project["id"], file=upload(b"Some interview text.", "interview.txt")
    )
    code = await codes.create_code(codes.CodeCreate(project_id=project["id"], name="Theme"))
    coding = await codings.create_coding(codings.CodingCreate(
        document_id=doc["id"], code_id=code["id"], start_pos=5, end_pos=14,
        selected_text="interview",
    ))
    memo = await memos.create_memo(memos.MemoCreate(
        project_id=project["id"], coding_id=coding["id"], title="On a coding", content="Note",
    ))
    assert memo["document_id"] is None

    impact = await documents.documents_delete_impact(documents.BulkDeleteRequest(ids=[doc["id"]]))
    assert impact["memo_count"] == 1
    await documents.delete_documents_bulk(documents.BulkDeleteRequest(ids=[doc["id"]]))
    kept = (await memos.list_memos(project_id=project["id"]))[0]
    assert kept["coding_id"] is None
    assert kept["content"].startswith(
        "[This memo was linked to a passage in the document “interview.txt”, deleted on "
    )
    assert "“interview”]\n\nNote" in kept["content"]


# Deleting more documents than one SQL statement takes values for (a large imported table).
@pytest.mark.asyncio
async def test_many_documents_are_deleted_in_pieces(tmp_path, use_data_dir, monkeypatch):
    import sqlite3

    use_data_dir(tmp_path / "many")
    await db_module.init_db()
    monkeypatch.setattr(db_module, "ID_CHUNK", 3)
    # SQLite is told to take only four values per statement, so a statement that is handed
    # a whole list of IDs fails here as it would with a very large project.
    open_database = db_module.get_db

    async def limited_database():
        db = await open_database()
        await db._execute(db._conn.setlimit, sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 4)
        return db

    monkeypatch.setattr(documents, "get_db", limited_database)
    project = await projects.create_project(projects.ProjectCreate(name="Many"))
    result = await documents.upload_documents_bulk(
        project_id=project["id"],
        files=[upload(f"Text {n}".encode(), f"doc-{n:02d}.txt") for n in range(10)],
    )
    assert [d["name"] for d in result["documents"]] == [f"doc-{n:02d}.txt" for n in range(10)]
    ids = [d["id"] for d in result["documents"]]
    # Every stored document counted as a change of its own.
    assert (await projects.get_project(project["id"]))["revision"] == 10

    impact = await documents.documents_delete_impact(documents.BulkDeleteRequest(ids=ids[:8]))
    assert impact == {
            "document_count": 8, "coding_count": 0, "trashed_coding_count": 0, "memo_count": 0,
        }
    await documents.delete_documents_bulk(documents.BulkDeleteRequest(ids=ids[:8]))
    left = await documents.list_documents(project_id=project["id"])
    assert [d["id"] for d in left] == ids[8:]


# Files that are not text are refused whatever they are called, instead of becoming pages
# of garbage; an AQDA project file gets a pointer to where it belongs.
@pytest.mark.asyncio
async def test_files_that_are_not_text_are_refused(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "binary")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Binary"))
    snapshot = (tmp_path / "binary" / "aqda.db").read_bytes()
    zipped = make_docx(["inside"])
    result = await documents.upload_documents_bulk(
        project_id=project["id"],
        files=[
            upload(zipped, "responses.ods"),
            upload(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 40, "clip.mp4"),
            upload(snapshot, "study.aqda"),
            upload("Plain notes, déjà vu.".encode(), "notes.md"),
            # A file that claims UTF-16 and breaks off inside a character still opens.
            upload(b"\xff\xfe" + "Broken".encode("utf-16-le") + b"\x00", "broken.txt"),
        ],
    )
    assert sorted(d["name"] for d in result["documents"]) == ["broken.txt", "notes.md"]
    assert {s["name"]: s["reason"] for s in result["skipped"]} == {
        "responses.ods": documents.UNSUPPORTED_MESSAGE,
        "clip.mp4": documents.UNSUPPORTED_MESSAGE,
        "study.aqda": documents.PROJECT_FILE_MESSAGE,
    }


# A file over the size limit is refused before it is loaded, and requests about things
# that do not exist get a plain "not found" instead of a server error.
@pytest.mark.asyncio
async def test_oversized_uploads_and_missing_targets_are_refused(
    tmp_path, use_data_dir, monkeypatch
):
    use_data_dir(tmp_path / "limits")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Limits"))
    monkeypatch.setattr(documents, "MAX_UPLOAD_BYTES", 10)

    class Unread(io.BytesIO):
        def read(self, *args):
            raise AssertionError("a file known to be too large must not be read")

    big = UploadFile(filename="big.txt", file=Unread(), size=11)
    with pytest.raises(HTTPException) as refused:
        await documents.upload_document(project_id=project["id"], file=big)
    assert refused.value.status_code == 413
    # Without a stated size, the limit still applies after reading.
    with pytest.raises(HTTPException) as refused:
        await documents.upload_document(project_id=project["id"], file=upload(b"x" * 11, "b.txt"))
    assert refused.value.status_code == 413

    for call in (
        lambda: documents.upload_document(project_id=9999, file=upload(b"Text", "a.txt")),
        lambda: documents.set_variables(9999, [documents.VariableUpdate(key="k", value="v")]),
        lambda: projects.restore_project(9999),
    ):
        with pytest.raises(HTTPException) as missing:
            await call()
        assert missing.value.status_code == 404

    doc = await documents.upload_document(project_id=project["id"], file=upload(b"Text", "a.txt"))
    with pytest.raises(HTTPException) as unnamed:
        await documents.update_document(doc["id"], documents.DocumentUpdate(name=None))
    assert unnamed.value.status_code == 422


# The backup before a transcript is replaced is taken before the write step, so that other
# saves do not wait for a copy of the whole database. If the project is edited in the
# moment between, the backup is taken again inside the step, so that it misses nothing.
@pytest.mark.asyncio
@pytest.mark.parametrize("edited_meanwhile", [False, True])
async def test_the_transcript_backup_is_taken_before_the_write_step(
    tmp_path, use_data_dir, monkeypatch, edited_meanwhile
):
    from aqda.routers import codes, codings

    use_data_dir(tmp_path / "backup")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    doc_id = await make_recording(project, "Old transcript text.")
    code = (await codes.create_code(codes.CodeCreate(project_id=project, name="Trust")))["id"]
    await codings.create_coding(codings.CodingCreate(
        document_id=doc_id, code_id=code, start_pos=0, end_pos=3, selected_text="Old",
    ))

    backup = db_module.create_transcript_backup
    taken_in_write_step = []

    def watched_backup():
        # A write step in progress keeps every other connection from writing.
        import sqlite3

        other = sqlite3.connect(tmp_path / "backup" / "aqda.db", timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")
            if edited_meanwhile and not taken_in_write_step:
                other.execute("UPDATE project SET revision=revision+1 WHERE id=?", (project,))
            other.execute("COMMIT")
            taken_in_write_step.append(False)
        except sqlite3.OperationalError:
            taken_in_write_step.append(True)
        finally:
            other.close()
        return backup()

    monkeypatch.setattr(db_module, "create_transcript_backup", watched_backup)
    stored = await documents._store_transcript(doc_id, "A new transcript.", {}, replace=True)
    assert stored["transcript"] == "A new transcript."
    assert (tmp_path / "backup" / "backups" / stored["replaced"]["backup"]).exists()
    assert taken_in_write_step == ([False, True] if edited_meanwhile else [False])


# A text may begin with letters that also open a sound or picture file ("ID3" is a common
# participant number); it is still a text. Files of other kinds are told by bytes that no
# text contains, also when their kind is not on any list.
@pytest.mark.asyncio
async def test_texts_that_look_like_other_files_at_first_sight(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "lookalike")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Lookalike"))
    program = b"\x7fELF\x02\x01\x01" + b"\x00" * 9 + bytes(range(1, 200)) + b"\x00" * 40
    result = await documents.upload_documents_bulk(
        project_id=project["id"],
        files=[
            upload(b"ID3: The participant talks about her first job.", "id3.txt"),
            upload(b"RIFF raff is what he called them.", "riff.txt"),
            upload(b"GIF89 was the room number.", "gif.txt"),
            upload(b"The ftype column holds the file type.", "ftype.txt"),
            upload("Text in two bytes per character\nwith a second line.".encode("utf-16-le"), "wide.txt"),
            # Bytes that no text contains, but no zero bytes: told by its beginning alone.
            upload(b"ID3\x04\x01\x02\x01\x7f\x0f\x76TIT2 some title text", "song.txt"),
            # Japanese text in two bytes per character has zero bytes on both sides.
            upload(("\u3000".join(["\u65e5\u672c\u8a9e\u4e00"] * 40) + "\n" * 8).encode("utf-16-le"), "wide-cjk.txt"),
            upload(b"RIFF\x24\x08\x00\x00WAVEfmt \x10\x00\x00\x00", "sound.txt"),
            upload(program, "tool.txt"),
        ],
    )
    assert sorted(d["name"] for d in result["documents"]) == [
        "ftype.txt", "gif.txt", "id3.txt", "riff.txt", "wide-cjk.txt", "wide.txt",
    ]
    assert {s["name"] for s in result["skipped"]} == {"song.txt", "sound.txt", "tool.txt"}
    assert all(s["reason"] == documents.UNSUPPORTED_MESSAGE for s in result["skipped"])


# In an import of several files each file stands for itself: one that cannot be stored is
# reported, and the files before and after it are imported.
@pytest.mark.asyncio
async def test_a_file_that_cannot_be_stored_does_not_end_the_import(
    tmp_path, use_data_dir, monkeypatch
):
    use_data_dir(tmp_path / "partial")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Partial"))
    touch = documents.touch_project
    calls = []

    async def touch_failing_once(db, project_id):
        calls.append(project_id)
        if len(calls) == 2:
            raise RuntimeError("disk full")
        await touch(db, project_id)

    monkeypatch.setattr(documents, "touch_project", touch_failing_once)
    result = await documents.upload_documents_bulk(
        project_id=project["id"],
        files=[upload(f"Text {n}".encode(), f"doc-{n}.txt") for n in range(3)],
    )
    assert [d["name"] for d in result["documents"]] == ["doc-0.txt", "doc-2.txt"]
    assert result["skipped"] == [{"name": "doc-1.txt", "reason": "could not be saved"}]
    stored = await documents.list_documents(project_id=project["id"])
    assert sorted(d["name"] for d in stored) == ["doc-0.txt", "doc-2.txt"]
    assert (await projects.get_project(project["id"]))["revision"] == 2


# Values of a variable corrected by hand are kept when the file names are read again; they are
# replaced only when the researcher says so.
@pytest.mark.asyncio
async def test_reading_file_names_keeps_corrected_values_unless_told_otherwise(
    tmp_path, use_data_dir
):
    use_data_dir(tmp_path / "file-names")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Names"))
    first = await documents.upload_document(project["id"], upload(b"one", "Interview_1_F35.txt"))
    await documents.upload_document(project["id"], upload(b"two", "Interview_2_M41.txt"))
    with pytest.raises(HTTPException) as missing:
        await documents.parse_variables_bulk(project["id"])
    assert missing.value.status_code == 400

    db = await db_module.get_db()
    try:
        await db.execute(
            "UPDATE setting SET value=? WHERE key='filename_pattern'",
            (r"_(?P<gender>[FM])(?P<age>\d+)$",),
        )
        await db.commit()
    finally:
        await db.close()
    await documents.set_variables(
        first["id"], [documents.VariableUpdate(key="age", value="53 (corrected)")]
    )

    read = await documents.parse_variables_bulk(project["id"])
    assert (read["updated"], read["total"]) == (2, 2)
    assert read["differing"] == [{
        "document_id": first["id"], "document": "Interview_1_F35.txt", "key": "age",
        "value": "53 (corrected)", "in_name": "35",
    }]
    listed = {d["name"]: d["variables"] for d in await documents.list_documents(project["id"])}
    assert listed["Interview_1_F35.txt"] == {"age": "53 (corrected)", "gender": "F"}
    assert listed["Interview_2_M41.txt"] == {"age": "41", "gender": "M"}

    # Corrected once more, in another window, while the question was open: only what the
    # researcher saw is replaced.
    agreed = [documents.ReplacedValue(**item) for item in read["differing"]]
    await documents.set_variables(first["id"], [documents.VariableUpdate(key="age", value="54")])
    kept = await documents.parse_variables_bulk(project["id"], agreed)
    assert kept["updated"] == 0 and [item["value"] for item in kept["differing"]] == ["54"]

    # Nor is it replaced by something the question did not show.
    other = [documents.ReplacedValue(**{**item, "in_name": "99"}) for item in kept["differing"]]
    assert (await documents.parse_variables_bulk(project["id"], other))["updated"] == 0

    agreed = [documents.ReplacedValue(**item) for item in kept["differing"]]
    replaced = await documents.parse_variables_bulk(project["id"], agreed)
    assert replaced == {"updated": 1, "total": 2, "differing": []}
    listed = {d["name"]: d["variables"] for d in await documents.list_documents(project["id"])}
    assert listed["Interview_1_F35.txt"]["age"] == "35"


# A variable is removed by an empty value, whatever its name looks like in an address.
@pytest.mark.asyncio
async def test_a_variable_with_a_slash_in_its_name_can_be_removed(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "slash")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Slash"))
    doc = await documents.upload_document(project["id"], upload(b"text", "a.txt"))
    names = ["Gender (m/f/d)", "..", "50 %", "a?b#c"]
    saved = await documents.set_variables(
        doc["id"], [documents.VariableUpdate(key=name, value="x") for name in names]
    )
    assert sorted(saved) == sorted(names)
    left = await documents.set_variables(
        doc["id"], [documents.VariableUpdate(key=name, value="") for name in names]
    )
    assert left == {}
    # A name that comes twice has its last value.
    twice = [documents.VariableUpdate(key="age", value=value) for value in ("35", "", "36")]
    assert await documents.set_variables(doc["id"], twice) == {"age": "36"}
    assert await documents.set_variables(doc["id"], twice[:2]) == {}
