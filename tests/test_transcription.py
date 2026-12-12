"""Transcripts with times and speaker turns: the parts that need no speech model."""

import json

import pytest
from fastapi import HTTPException

import aqda.db as db_module
from aqda.routers import documents, export, projects
from aqda.services import transcription as t


def words(*timed: tuple[float, str]) -> list[t.Word]:
    """Words lasting one second each, with Whisper's leading space."""
    return [t.Word(start, start + 1, " " + text) for start, text in timed]


# Sentences end at sentence marks; the end of a Whisper segment ends one too.
def test_words_become_sentences():
    units = t.sentence_units([
        words((0, "How"), (1, "did"), (2, "you"), (3, "hear?"), (4, "From"), (5, "a")),
        words((6, "colleague."), (7, "Really?”")),
    ])
    assert [(u.start, u.end, u.text) for u in units] == [
        (0, 4, "How did you hear?"), (4, 6, "From a"), (6, 7, "colleague."), (7, 8, "Really?”"),
    ]


# A sentence goes to whoever speaks for most of it, so a change of speaker a word too early
# or too late does not cut the sentence; a sentence outside every turn takes the nearest one.
def test_each_sentence_gets_one_speaker():
    units = [t.Unit(0, 4, "How did you hear?"), t.Unit(4, 9, "From a colleague."), t.Unit(20, 21, "Yes.")]
    t.assign_speakers(units, [(0.0, 4.6, 7), (4.6, 9.0, 3), (12.0, 13.0, 7)])
    assert [u.speaker for u in units] == [7, 3, 7]
    # Speakers are numbered in the order they are first heard.
    assert t.number_by_appearance(units) == 2
    assert [u.speaker for u in units] == [0, 1, 0]


# One paragraph per speaker turn; a long turn is continued in a new paragraph at a sentence
# end. Each paragraph knows its place in the text (code points) and its time span.
def test_paragraphs_follow_speakers_and_time():
    units = [
        t.Unit(0, 4, "Wie haben Sie es erfahren? 😀", 0),
        t.Unit(5, 40, "Von einem Kollegen.", 1),
        t.Unit(40, 70, "Nicht von der Leitung.", 1),
        t.Unit(70, 80, "Das war im März.", 1),
        t.Unit(81, 82, "Aha.", 0),
    ]
    text, paragraphs = t.build_transcript(units)
    assert text.split("\n") == [
        "Wie haben Sie es erfahren? 😀",
        "Von einem Kollegen. Nicht von der Leitung.",
        "Das war im März.",
        "Aha.",
    ]
    assert [text[p["start"]:p["end"]] for p in paragraphs] == text.split("\n")
    assert [(p["t0"], p["t1"], p["speaker"]) for p in paragraphs] == [
        (0, 4, 0), (5, 70, 1), (70, 80, 1), (81, 82, 0),
    ]
    # Without speakers, only time breaks the text.
    plain = [t.Unit(i * 25.0, i * 25.0 + 25, f"Sentence {i}.") for i in range(5)]
    text, paragraphs = t.build_transcript(plain)
    assert text == "Sentence 0. Sentence 1. Sentence 2.\nSentence 3. Sentence 4."
    assert [p["speaker"] for p in paragraphs] == [None, None]


# A downloaded model that is not the expected file is refused and not kept.
def test_a_wrong_model_download_is_refused(tmp_path, monkeypatch):
    class Response:
        content = b"not the model"

        def raise_for_status(self):
            pass

    monkeypatch.setattr(t.httpx, "get", lambda *args, **kwargs: Response())
    monkeypatch.setattr(t, "SPEAKER_MODELS", {"speaker.onnx": {
        "url": "https://example.invalid/model", "member": None, "sha256": "0" * 64,
    }})
    with pytest.raises(t.TranscriptionError):
        t.ensure_speaker_models(tmp_path / "models")
    assert not (tmp_path / "models" / "speaker.onnx").exists()

    # The expected file is kept and not fetched again.
    good = t._sha256(b"not the model")
    monkeypatch.setattr(t, "SPEAKER_MODELS", {"speaker.onnx": {
        "url": "https://example.invalid/model", "member": None, "sha256": good,
    }})
    assert t.ensure_speaker_models(tmp_path / "models")["speaker.onnx"].read_bytes() == b"not the model"
    monkeypatch.setattr(t.httpx, "get", lambda *args, **kwargs: 1 / 0)
    assert t.ensure_speaker_models(tmp_path / "models")["speaker.onnx"].exists()


async def make_transcribed_recording(project_id: int) -> int:
    info = t.transcript_info("small", 2, [
        {"start": 0, "end": 26, "t0": 0.0, "t1": 4.0, "speaker": 0},
        {"start": 27, "end": 46, "t0": 5.0, "t1": 9.0, "speaker": 1},
    ])
    db = await db_module.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO document (project_id, name, content, source_type, transcript, "
            "transcript_info) VALUES (?, 'Recording', 'data:audio/wav;base64,AAAA', 'audio', ?, ?)",
            (project_id, "Wie haben Sie es erfahren?\nVon einem Kollegen.", json.dumps(info)),
        )
        await db.commit()
        return cursor.lastrowid
    finally:
        await db.close()


# Speakers are named beside the text: the transcript itself does not change.
@pytest.mark.asyncio
async def test_speakers_can_be_named(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "names")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    doc_id = await make_transcribed_recording(project)
    before = await documents.get_document(doc_id)
    assert before["transcript_info"]["speakers"] == ["Speaker 1", "Speaker 2"]

    after = await documents.rename_transcript_speakers(
        doc_id, documents.SpeakerNames(names=[" Interviewer ", "Respondent"])
    )
    assert after["transcript_info"]["speakers"] == ["Interviewer", "Respondent"]
    assert after["transcript"] == before["transcript"]
    assert after["transcript_info"]["paragraphs"] == before["transcript_info"]["paragraphs"]
    for names in (["Only one"], ["Interviewer", " "]):
        with pytest.raises(HTTPException):
            await documents.rename_transcript_speakers(doc_id, documents.SpeakerNames(names=names))


# Times and speakers travel with the project: an exported .aqda file brings them along.
@pytest.mark.asyncio
async def test_transcript_times_survive_export_and_import(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "travel")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    doc_id = await make_transcribed_recording(project)
    await documents.rename_transcript_speakers(
        doc_id, documents.SpeakerNames(names=["Interviewer", "Respondent"])
    )
    original = (await documents.get_document(doc_id))["transcript_info"]

    package, _, _ = await export.build_aqda_snapshot(project)
    use_data_dir(tmp_path / "colleague")
    await db_module.init_db()
    imported = (await projects.import_package_bytes(package))["imported"][0]["id"]
    copies = await documents.list_documents(imported)
    assert len(copies) == 1
    assert (await documents.get_document(copies[0]["id"]))["transcript_info"] == original


# A sentence without duration ("Mhm.") inside a long turn belongs to that turn, not to a
# short turn of someone else that happens to start close by.
def test_a_sentence_without_duration_stays_with_the_turn_it_lies_in():
    units = [t.Unit(5.0, 5.0, "Yes."), t.Unit(30.0, 30.0, "Later.")]
    t.assign_speakers(units, [(0.0, 20.0, 0), (5.2, 5.8, 1), (22.0, 25.0, 1)])
    assert [u.speaker for u in units] == [0, 1]


# Something that is not the expected archive (a cut-off download, a network's login page)
# is refused with the message for speaker models, and nothing is kept.
def test_a_broken_archive_is_refused(tmp_path, monkeypatch):
    class Response:
        content = b"<html>Please log in</html>"

        def raise_for_status(self):
            pass

    monkeypatch.setattr(t.httpx, "get", lambda *args, **kwargs: Response())
    monkeypatch.setattr(t, "SPEAKER_MODELS", {"segmentation.onnx": {
        "url": "https://example.invalid/models.tar.bz2", "member": "folder/model.onnx",
        "sha256": "0" * 64,
    }})
    with pytest.raises(t.TranscriptionError):
        t.ensure_speaker_models(tmp_path / "models")
    assert list((tmp_path / "models").iterdir()) == []


# The speaker models are fetched before Whisper starts: without them (no internet on first
# use) a long transcription would be thrown away at the end.
def test_speaker_models_are_fetched_before_whisper_runs(tmp_path, monkeypatch):
    import sys
    import types

    started = []

    class WhisperModel:
        def __init__(self, name, **kwargs):
            started.append(name)

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = WhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setattr(t, "speaker_labels_installed", lambda: True)

    def no_internet(folder):
        raise t.TranscriptionError("The models for speaker turns could not be downloaded")

    monkeypatch.setattr(t, "ensure_speaker_models", no_internet)
    with pytest.raises(t.TranscriptionError):
        t.transcribe_recording("recording.wav", "base", 2, tmp_path / "models")
    assert started == []


# While a recording is transcribed, its project is not replaced by a collaborator's version:
# that would re-create the recording under a new ID and the transcript would have no place.
@pytest.mark.asyncio
async def test_a_project_is_not_replaced_while_a_recording_is_transcribed(tmp_path, use_data_dir):
    from aqda.services import shared_projects

    use_data_dir(tmp_path / "busy")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    db = await db_module.get_db()
    try:
        await db.execute(
            "UPDATE project SET shared_folder=? WHERE id=?", (str(tmp_path / "shared"), project)
        )
        await db.commit()
    finally:
        await db.close()

    assert not t.transcription_in_progress(project)
    with t.transcription_running(project):
        with t.transcription_running(project):
            pass
        assert t.transcription_in_progress(project)  # the outer one is still going
        with pytest.raises(HTTPException) as refused:
            t.refuse_while_transcribing([project], "replace the contents of “Audio”")
        assert refused.value.status_code == 409
        # The background exchange with the shared folder skips the project for now.
        result = await shared_projects._sync_project(project)
        assert result["paused_for_transcription"] is True
    assert not t.transcription_in_progress(project)
    t.refuse_while_transcribing([project], "replace the contents of “Audio”")


# Coded passages of a transcript are exported with who speaks and when the paragraph begins.
def test_a_passage_knows_its_speaker_and_time():
    info = t.transcript_info("small", 2, [
        {"start": 0, "end": 26, "t0": 0.0, "t1": 4.0, "speaker": 0},
        {"start": 27, "end": 46, "t0": 75.4, "t1": 80.0, "speaker": 1},
        {"start": 47, "end": 60, "t0": 3725.0, "t1": 3730.0, "speaker": 1},
    ])
    info["speakers"] = ["Interviewer", "Respondent"]
    assert t.passage_speaker_and_time(info, 30, 40) == ("Respondent", "0:01:15")
    assert t.passage_speaker_and_time(info, 50, 55) == ("Respondent", "1:02:05")
    # Across a change of speaker: both, in the order they speak; the time of the first.
    assert t.passage_speaker_and_time(info, 10, 40) == ("Interviewer; Respondent", "0:00:00")
    # A document without a transcript record, and a transcript without speakers.
    assert t.passage_speaker_and_time(None, 0, 5) == ("", "")
    plain = t.transcript_info("base", 0, [{"start": 0, "end": 9, "t0": 12.0, "t1": 15.0, "speaker": None}])
    assert t.passage_speaker_and_time(plain, 0, 5) == ("", "0:00:12")
    assert t.read_transcript_info("not json") is None and t.read_transcript_info(None) is None


# A transcript record from a project file made or edited elsewhere may not have the shape
# AQDA writes. What cannot be read in it is not known; nothing fails.
def test_an_odd_transcript_record_gives_no_speaker_or_time_instead_of_failing():
    assert t.passage_speaker_and_time({"paragraphs": None}, 0, 5) == ("", "")
    assert t.passage_speaker_and_time({"paragraphs": "none"}, 0, 5) == ("", "")
    assert t.passage_speaker_and_time(["a list"], 0, 5) == ("", "")
    odd = {
        "speakers": ["Interviewer", 7],
        "paragraphs": [
            "no paragraph",
            {"end": 9, "t0": 1.0},                                  # no start
            {"start": "0", "end": 9, "t0": 1.0, "speaker": 0},      # a start that is text
            {"start": 0, "end": 9, "speaker": "0"},                 # no time, speaker as text
            {"start": 10, "end": 19, "t0": "soon", "speaker": 5},   # a speaker not in the list
            {"start": 20, "end": 29, "t0": float("nan"), "speaker": True},
            {"start": 30, "end": 39, "t0": 65, "speaker": 1},       # a name that is a number
            {"start": 40, "end": 10**400, "t0": 1},                 # an end beyond all measure
            {"start": 50, "end": 59, "t0": 10**400, "speaker": 2},  # a name no file can hold
            {"start": 60, "end": 69, "t0": 5, "speaker": 3},        # no name
        ],
    }
    odd["speakers"] += ["Ann\ud800", None]
    assert t.passage_speaker_and_time(odd, 0, 5) == ("", "")
    assert t.passage_speaker_and_time(odd, 12, 15) == ("", "")
    assert t.passage_speaker_and_time(odd, 22, 25) == ("", "")
    assert t.passage_speaker_and_time(odd, 32, 35) == ("", "0:01:05")
    assert t.passage_speaker_and_time(odd, 42, 45) == ("", "")
    name, begins = t.passage_speaker_and_time(odd, 52, 55)
    assert name.startswith("Ann") and name.encode("utf-8") and begins == ""
    assert t.passage_speaker_and_time(odd, 62, 65) == ("", "0:00:05")
    assert t.passage_speaker_and_time({"paragraphs": [{"start": 0, "end": 9, "t0": 3}],
                                       "speakers": None}, 0, 5) == ("", "0:00:03")


# Transcriptions that wait for their turn get it in the order they were asked for, however
# long they wait, and one that is stopped while waiting leaves the line to the others.
@pytest.mark.asyncio
async def test_waiting_transcriptions_keep_their_order():
    import asyncio

    from aqda.routers import documents

    queue = asyncio.Lock()
    await queue.acquire()   # a transcription is running
    order: list[str] = []
    states = {name: {"cancel": False} for name in "ABCD"}

    async def transcription(name: str):
        try:
            await documents._wait_for_turn(queue, states[name])
        except t.TranscriptionCancelled:
            order.append(f"{name} stopped")
            return
        order.append(name)
        await asyncio.sleep(0.01)
        queue.release()

    waiting = []
    for name in "ABCD":
        waiting.append(asyncio.create_task(transcription(name)))
        # Out of step with one another, and longer than one look for a Stop.
        await asyncio.sleep(0.2)
    await asyncio.sleep(0.5)
    states["B"]["cancel"] = True
    await asyncio.sleep(0.6)
    assert order == ["B stopped"]
    queue.release()
    # Bounded: a turn that was never handed on would otherwise hang the test.
    await asyncio.wait_for(asyncio.gather(*waiting), timeout=5)
    assert order == ["B stopped", "A", "C", "D"]
    assert not queue.locked()

    # Stopped in the moment its turn comes: the turn goes to the next in line.
    await queue.acquire()
    first, second = {"cancel": False}, {"cancel": False}
    one = asyncio.create_task(documents._wait_for_turn(queue, first))
    await asyncio.sleep(0.05)
    two = asyncio.create_task(documents._wait_for_turn(queue, second))
    await asyncio.sleep(0.05)
    queue.release()
    one.cancel()
    with pytest.raises(asyncio.CancelledError):
        await one
    assert await asyncio.wait_for(two, timeout=5) is True
    queue.release()
    assert not queue.locked()


# Both CSV exports carry the two columns, filled for transcripts and empty elsewhere.
@pytest.mark.asyncio
async def test_exports_carry_speaker_and_time(tmp_path, use_data_dir):
    import csv
    import io

    from aqda.routers import codes, codings

    use_data_dir(tmp_path / "exports")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    doc_id = await make_transcribed_recording(project)
    await documents.rename_transcript_speakers(
        doc_id, documents.SpeakerNames(names=["Interviewer", "Respondent"])
    )
    code = (await codes.create_code(codes.CodeCreate(project_id=project, name="Colleagues")))["id"]
    await codings.create_coding(codings.CodingCreate(
        document_id=doc_id, code_id=code, start_pos=27, end_pos=46,
        selected_text="Von einem Kollegen.",
    ))

    async def table(response):
        body = b"".join([chunk async for chunk in response.body_iterator])
        return list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))

    for rows in (
        await table(await export.export_csv(project)),
        await table(await export.export_statements(project)),
    ):
        row = dict(zip(rows[0], rows[1]))
        assert rows[0][-2:] == ["speaker", "time"]
        assert (row["speaker"], row["time"]) == ("Respondent", "0:00:05")


# Progress is reported while the work goes on, and a request to stop ends it at once.
def test_transcription_reports_progress_and_can_be_stopped(tmp_path, monkeypatch):
    import sys
    import types

    class Segment:
        def __init__(self, number):
            self.start, self.end, self.text, self.words = number * 10.0, number * 10.0 + 10, f"Sentence {number}.", None

    class Info:
        duration = 40.0

    class WhisperModel:
        def __init__(self, name, **kwargs):
            pass

        def transcribe(self, path, word_timestamps=False):
            return (Segment(number) for number in range(4)), Info()

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = WhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", module)

    seen = []
    text, info = t.transcribe_recording(
        "recording.wav", "base", 0, tmp_path, report=lambda stage, fraction=None: seen.append((stage, fraction))
    )
    assert text == "Sentence 0. Sentence 1. Sentence 2. Sentence 3."
    assert seen == [
        ("loading", None), ("transcribing", 0.0), ("transcribing", 0.25), ("transcribing", 0.5),
        ("transcribing", 0.75), ("transcribing", 1.0),
    ]

    # Stopped after the second sentence: nothing comes back.
    heard = []

    def report(stage, fraction=None):
        heard.append(fraction)

    with pytest.raises(t.TranscriptionCancelled):
        t.transcribe_recording(
            "recording.wav", "base", 0, tmp_path, report=report,
            cancelled=lambda: heard.count(0.5) > 0,
        )
    assert 0.75 not in heard


# A request to stop that arrives during the very last sentence still stops the work: nothing
# is handed back to be stored.
def test_stopping_during_the_last_sentence_still_stops(tmp_path, monkeypatch):
    import sys
    import types

    class Segment:
        def __init__(self, number):
            self.start, self.end, self.text, self.words = number * 10.0, number * 10.0 + 10, "Text.", None

    class Info:
        duration = 20.0

    class WhisperModel:
        def __init__(self, name, **kwargs):
            pass

        def transcribe(self, path, word_timestamps=False):
            return (Segment(number) for number in range(2)), Info()

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = WhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    heard = []
    with pytest.raises(t.TranscriptionCancelled):
        t.transcribe_recording(
            "recording.wav", "base", 0, tmp_path,
            report=lambda stage, fraction=None: heard.append(fraction),
            cancelled=lambda: 1.0 in heard,
        )
