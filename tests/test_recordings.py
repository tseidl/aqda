"""Recordings in a project: their size limit, playing them in parts, making them smaller,
removing them once transcribed, and giving the freed space back to the disk."""

import io
import json
import os

import httpx
import pytest
from fastapi import HTTPException
from starlette.datastructures import UploadFile

import aqda.db as db_module
from aqda.app import app
from aqda.routers import codes, codings, documents, export, projects
from aqda.services import recordings

INFO = {
    "version": 1, "model": "base", "speakers": ["Speaker 1"],
    "paragraphs": [{"start": 0, "end": 17, "t0": 0, "t1": 60, "speaker": 0}],
}


def upload(data: bytes, name: str, size: int | None = None) -> UploadFile:
    return UploadFile(filename=name, file=io.BytesIO(data), size=size)


# A project with one recording of `sound` bytes; with a transcript unless told otherwise.
async def recording_project(tmp_path, use_data_dir, sound: bytes, transcript: bool = True):
    use_data_dir(tmp_path / "data")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Audio")))["id"]
    doc = await documents.upload_document(project_id=project, file=upload(sound, "talk.wav"))
    if transcript:
        db = await db_module.get_db()
        try:
            await db.execute(
                "UPDATE document SET transcript='A first paragraph.', transcript_info=? "
                "WHERE id=?",
                (json.dumps(INFO), doc["id"]),
            )
            await db.commit()
        finally:
            await db.close()
    return project, doc["id"]


# Recordings may be larger than other files, and the refusal says what to do about it.
@pytest.mark.asyncio
async def test_recordings_have_their_own_size_limit(tmp_path, use_data_dir, monkeypatch):
    use_data_dir(tmp_path / "data")
    await db_module.init_db()
    project = (await projects.create_project(projects.ProjectCreate(name="Limits")))["id"]
    monkeypatch.setattr(documents, "MAX_UPLOAD_BYTES", 10)
    monkeypatch.setattr(documents, "MAX_RECORDING_BYTES", 40)

    kept = await documents.upload_document(project_id=project, file=upload(b"s" * 30, "a.mp3"))
    assert kept["source_type"] == "audio"
    with pytest.raises(HTTPException) as text_refused:
        await documents.upload_document(project_id=project, file=upload(b"t" * 30, "a.txt"))
    assert text_refused.value.status_code == 413
    assert "recording" not in text_refused.value.detail
    with pytest.raises(HTTPException) as sound_refused:
        await documents.upload_document(project_id=project, file=upload(b"s" * 50, "b.mp3"))
    assert sound_refused.value.status_code == 413
    assert "recording is too large" in sound_refused.value.detail

    result = await documents.upload_documents_bulk(
        project_id=project, files=[upload(b"s" * 30, "c.wav"), upload(b"s" * 50, "d.wav")]
    )
    assert [d["name"] for d in result["documents"]] == ["c.wav"]
    assert result["skipped"][0]["name"] == "d.wav"


# A recording's audio does not travel with the document: the document says how large it
# is, and the audio is read from the database in whatever parts are asked for.
@pytest.mark.asyncio
async def test_a_recording_is_read_in_parts(tmp_path, use_data_dir, monkeypatch):
    monkeypatch.setattr(recordings, "PIECE_BYTES", 1000)
    sound = os.urandom(10_001)  # a length that leaves base64 padding
    _, doc_id = await recording_project(tmp_path, use_data_dir, sound, transcript=False)

    doc = await documents.get_document(doc_id)
    assert doc["content"] == "" and doc["recording_bytes"] == len(sound)
    path = db_module._db_path()
    with recordings.StoredRecording(path, doc_id) as stored:
        assert (stored.found, stored.mime, stored.size) == (True, "audio/wav", len(sound))
        assert stored._blob is not None
        for start, count in [(0, 1), (0, 3), (1, 5), (2, 4000), (9_998, 3), (10_000, 50), (0, 20_000)]:
            assert stored.read(start, count) == sound[start:start + count]
        assert stored.read(10_001, 5) == b""
    assert b"".join(recordings.recording_pieces(path, doc_id, 7, 5_432, len(sound))) == sound[7:5_433]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
    ) as client:
        whole = await client.get(f"/api/documents/{doc_id}/recording")
        assert whole.status_code == 200 and whole.content == sound
        assert whole.headers["content-type"].startswith("audio/wav")
        assert whole.headers["accept-ranges"] == "bytes"
        part = await client.get(
            f"/api/documents/{doc_id}/recording", headers={"Range": "bytes=100-2099"}
        )
        assert part.status_code == 206 and part.content == sound[100:2100]
        assert part.headers["content-range"] == f"bytes 100-2099/{len(sound)}"
        tail = await client.get(
            f"/api/documents/{doc_id}/recording", headers={"Range": "bytes=9000-"}
        )
        assert tail.status_code == 206 and tail.content == sound[9000:]
        last = await client.get(
            f"/api/documents/{doc_id}/recording", headers={"Range": "bytes=-10"}
        )
        assert last.status_code == 206 and last.content == sound[-10:]
        beyond = await client.get(
            f"/api/documents/{doc_id}/recording", headers={"Range": "bytes=20000-"}
        )
        assert beyond.status_code == 416
        assert beyond.headers["content-range"] == f"bytes */{len(sound)}"
        # A request for several parts, or one that makes no sense, gets the whole file.
        for ignored in ("bytes=0-1, 5-6", "bytes=abc", "bytes=100", "pages=1-2"):
            answer = await client.get(
                f"/api/documents/{doc_id}/recording", headers={"Range": ignored}
            )
            assert answer.status_code == 200 and answer.content == sound
        assert (await client.get("/api/documents/9999/recording")).status_code == 404


def test_byte_ranges_are_read_as_browsers_send_them():
    assert documents._byte_range("bytes=0-1", 100) == (0, 1)
    assert documents._byte_range("bytes=10-", 100) == (10, 99)
    assert documents._byte_range("bytes=10-500", 100) == (10, 99)
    assert documents._byte_range("bytes=-30", 100) == (70, 99)
    assert documents._byte_range("bytes=-300", 100) == (0, 99)
    # Beyond the end: cannot be satisfied.
    for beyond in ("bytes=100-", "bytes=250-300", "bytes=-0"):
        assert documents._byte_range(beyond, 100) == documents.UNSATISFIABLE
    # Not a single range of bytes: the header is ignored.
    for ignored in (None, "", "bytes=5-2", "bytes=100", "bytes=-", "bytes=a-b", "bytes=0-1,5-6", "items=0-1"):
        assert documents._byte_range(ignored, 100) is None


# Content that is not a recording as AQDA stores it (a damaged or crafted project file) is
# "no recording" everywhere, never an error and never a size that is not there.
@pytest.mark.asyncio
async def test_content_that_is_no_recording(tmp_path, use_data_dir, monkeypatch):
    _, doc_id = await recording_project(tmp_path, use_data_dir, b"sound", transcript=False)
    path = db_module._db_path()
    for content in (
        "", "data:audio/mpeg;base64,", "data:audio/mpeg;base64,====", "data:audio/mpeg;base64,A===",
        "data:audio/mpeg;base64,AAA", "data:audio/x\r\ny;base64,AAAA", "data:text/html;base64,AAAA",
        "http://example.org/sound.mp3", "data:audio/mpeg;base64,=",
    ):
        db = await db_module.get_db()
        try:
            await db.execute("UPDATE document SET content=? WHERE id=?", (content, doc_id))
            await db.commit()
        finally:
            await db.close()
        assert recordings.recording_bytes(content) == 0, content
        with recordings.StoredRecording(path, doc_id) as stored:
            assert (stored.found, stored.size, stored.read(0, 10)) == (False, 0, b""), content
        assert (await documents.get_document(doc_id))["recording_bytes"] == 0
        with pytest.raises(recordings.RecordingError):
            recordings.decode_recording(content)
    # A document that does not exist, or is not a recording, is no recording either.
    with recordings.StoredRecording(path, 9999) as stored:
        assert stored.found is False
    assert recordings.recording_bytes("data:audio/mpeg;base64,QUJD") == 3
    assert recordings.recording_bytes("data:audio/mpeg;base64,QUI=") == 2


# Removing a transcribed recording takes the audio out of the project and nothing else:
# transcript, times, speakers and codings stay, with a note of what went and when.
@pytest.mark.asyncio
async def test_removing_a_recording_keeps_the_transcript_and_its_codings(
    tmp_path, use_data_dir, monkeypatch
):
    project, doc_id = await recording_project(tmp_path, use_data_dir, os.urandom(3000))
    code = (await codes.create_code(codes.CodeCreate(project_id=project, name="Trust")))["id"]
    await codings.create_coding(codings.CodingCreate(
        document_id=doc_id, code_id=code, start_pos=2, end_pos=7, selected_text="first",
    ))
    revision = (await projects.get_project(project))["revision"]

    removed = await documents.remove_document_recording(doc_id)
    assert removed["content"] == "" and removed["recording_bytes"] == 0
    assert removed["transcript"] == "A first paragraph."
    note = removed["transcript_info"]["recording"]
    assert note["bytes"] == 3000 and len(note["removed_on"]) == 10
    assert removed["transcript_info"]["paragraphs"] == INFO["paragraphs"]
    assert len(await codings.list_codings(document_id=doc_id)) == 1
    assert (await projects.get_project(project))["revision"] == revision + 1

    # Nothing is left to play or to transcribe again, and it cannot be removed twice.
    with recordings.StoredRecording(db_module._db_path(), doc_id) as stored:
        assert stored.found is False
    with pytest.raises(HTTPException) as again:
        await documents.remove_document_recording(doc_id)
    assert again.value.status_code == 409
    import sys
    import types

    monkeypatch.setitem(sys.modules, "faster_whisper", types.ModuleType("faster_whisper"))
    with pytest.raises(HTTPException) as transcribe:
        await documents.transcribe_audio(doc_id, replace=True)
    assert transcribe.value.status_code == 409
    assert "import the file again" in transcribe.value.detail

    # The note survives a later change to the transcript's details, and an export and import.
    renamed = await documents.rename_transcript_speakers(
        doc_id, documents.SpeakerNames(names=["Interviewer"])
    )
    assert renamed["transcript_info"]["recording"] == note
    snapshot, _, _ = await export.build_aqda_snapshot(project)
    copy = (await projects.import_package_bytes(snapshot, mode="copy", target_lineage_id=(
        await projects.get_project(project))["lineage_id"]))["imported"][0]["id"]
    copied = (await documents.list_documents(project_id=copy))[0]
    assert (await documents.get_document(copied["id"]))["transcript_info"]["recording"] == note


# A recording without a transcript, or one that is being transcribed, is not removed.
@pytest.mark.asyncio
async def test_a_recording_is_removed_only_when_that_is_safe(tmp_path, use_data_dir):
    _, doc_id = await recording_project(tmp_path, use_data_dir, os.urandom(300), transcript=False)
    with pytest.raises(HTTPException) as untranscribed:
        await documents.remove_document_recording(doc_id)
    assert untranscribed.value.status_code == 409
    assert "Transcribe the recording first" in untranscribed.value.detail

    documents._TRANSCRIBING.add(doc_id)
    try:
        for call in (documents.remove_document_recording, documents.compress_document_recording):
            with pytest.raises(HTTPException) as busy:
                await call(doc_id)
            assert busy.value.status_code == 409 and "being transcribed" in busy.value.detail
    finally:
        documents._TRANSCRIBING.discard(doc_id)
    assert (await documents.get_document(doc_id))["recording_bytes"] == 300


# "Make smaller" replaces the audio by its speech-quality version when that saves enough,
# and leaves it alone otherwise. (The encoder is a stand-in; the real one needs PyAV.)
@pytest.mark.asyncio
async def test_making_a_recording_smaller(tmp_path, use_data_dir, monkeypatch):
    # A minute of sound according to the transcript: 360,000 bytes in speech quality.
    sound = os.urandom(600_000)
    project, doc_id = await recording_project(tmp_path, use_data_dir, sound)
    revision = (await projects.get_project(project))["revision"]
    encoded = []

    def encoder(data):
        encoded.append(len(data))
        return b"small" * 100

    monkeypatch.setattr(documents, "compress_recording", encoder)
    result = await documents.compress_document_recording(doc_id)
    assert result == {
        "changed": True, "before_bytes": 600_000, "recording_bytes": 500,
        "space_still_held": False,
    }
    assert encoded == [600_000]
    with recordings.StoredRecording(db_module._db_path(), doc_id) as stored:
        assert stored.mime == "audio/mpeg" and stored.read(0, 500) == b"small" * 100
    doc = await documents.get_document(doc_id)
    assert doc["recording_bytes"] == 500 and doc["transcript"] == "A first paragraph."
    assert (await projects.get_project(project))["revision"] == revision + 1

    # When the length tells that nothing would be saved, the recording is not even read.
    assert (await documents.compress_document_recording(doc_id))["changed"] is False
    assert encoded == [600_000]
    assert (await projects.get_project(project))["revision"] == revision + 1


# Encoding that saves too little, finds nothing to hear, or fails changes nothing.
@pytest.mark.asyncio
async def test_a_recording_is_only_replaced_by_a_smaller_one(tmp_path, use_data_dir, monkeypatch):
    sound = os.urandom(600_000)
    project, doc_id = await recording_project(tmp_path, use_data_dir, sound)
    revision = (await projects.get_project(project))["revision"]

    monkeypatch.setattr(documents, "compress_recording", lambda data: b"x" * 590_000)
    unchanged = await documents.compress_document_recording(doc_id)
    assert unchanged == {"changed": False, "before_bytes": 600_000, "recording_bytes": 600_000}

    def nothing_heard(data):
        raise recordings.RecordingError("No sound could be read from this recording")

    monkeypatch.setattr(documents, "compress_recording", nothing_heard)
    with pytest.raises(HTTPException) as refused:
        await documents.compress_document_recording(doc_id)
    assert refused.value.status_code == 400 and "No sound" in refused.value.detail

    with recordings.StoredRecording(db_module._db_path(), doc_id) as stored:
        assert stored.size == 600_000 and stored.read(0, 100) == sound[:100]
    assert (await projects.get_project(project))["revision"] == revision
    assert doc_id not in documents._COMPRESSING

    # One at a time for each recording, and no removal while it is being made smaller.
    documents._COMPRESSING.add(doc_id)
    try:
        for call in (documents.compress_document_recording, documents.remove_document_recording):
            with pytest.raises(HTTPException) as busy:
                await call(doc_id)
            assert busy.value.status_code == 409 and "made smaller" in busy.value.detail
    finally:
        documents._COMPRESSING.discard(doc_id)


# A recording changed while its smaller version was being made keeps the change.
@pytest.mark.asyncio
async def test_a_recording_changed_meanwhile_is_not_overwritten(tmp_path, use_data_dir, monkeypatch):
    _, doc_id = await recording_project(tmp_path, use_data_dir, os.urandom(600_000))

    def encoder_during_which_it_changes(data):
        import sqlite3

        other = sqlite3.connect(db_module._db_path())
        try:
            other.execute(
                "UPDATE document SET content=?, modified_at='2031-01-01 00:00:00' WHERE id=?",
                (recordings.encode_recording(b"other sound", "audio/wav"), doc_id),
            )
            other.commit()
        finally:
            other.close()
        return b"small" * 100

    monkeypatch.setattr(documents, "compress_recording", encoder_during_which_it_changes)
    with pytest.raises(HTTPException) as changed:
        await documents.compress_document_recording(doc_id)
    assert changed.value.status_code == 409
    with recordings.StoredRecording(db_module._db_path(), doc_id) as stored:
        assert stored.read(0, 50) == b"other sound"


# Renaming the document or naming its speakers while the recording is made smaller changes
# the document, not the recording: the result of the encoding is kept.
@pytest.mark.asyncio
async def test_a_document_renamed_meanwhile_still_gets_its_smaller_recording(
    tmp_path, use_data_dir, monkeypatch
):
    _, doc_id = await recording_project(tmp_path, use_data_dir, os.urandom(600_000))

    def encoder_during_which_it_is_renamed(data):
        import sqlite3

        other = sqlite3.connect(db_module._db_path())
        try:
            other.execute(
                "UPDATE document SET name='Interview 1', modified_at='2031-01-01 00:00:00' "
                "WHERE id=?",
                (doc_id,),
            )
            other.commit()
        finally:
            other.close()
        return b"small" * 100

    monkeypatch.setattr(documents, "compress_recording", encoder_during_which_it_is_renamed)
    result = await documents.compress_document_recording(doc_id)
    assert result["changed"] is True and result["recording_bytes"] == 500
    document = await documents.get_document(doc_id)
    assert document["name"] == "Interview 1" and document["recording_bytes"] == 500


# The real encoder, where PyAV is installed: a recording comes out shorter in bytes and
# equally long in time.
def test_the_encoder_keeps_the_length_of_a_recording():
    av = pytest.importorskip("av")
    import math
    import struct
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as sound:
        sound.setnchannels(2)
        sound.setsampwidth(2)
        sound.setframerate(44100)
        sound.writeframes(b"".join(
            struct.pack("<hh", *(2 * [int(8000 * math.sin(n / 20))])) for n in range(44100 * 3)
        ))
    original = buffer.getvalue()
    smaller = recordings.compress_recording(original)
    assert len(smaller) < len(original) / 10
    with av.open(io.BytesIO(smaller)) as result:
        assert abs(float(result.duration / av.time_base) - 3.0) < 0.2
        assert result.streams.audio[0].layout.name == "mono"
    # A file with nothing to hear is refused, not turned into an empty recording.
    empty = io.BytesIO()
    with wave.open(empty, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(16000)
    with pytest.raises(recordings.RecordingError):
        recordings.compress_recording(empty.getvalue())


# After a recording is gone, the database file gets smaller, not just emptier.
@pytest.mark.asyncio
async def test_removed_recordings_give_their_space_back(tmp_path, use_data_dir, monkeypatch):
    monkeypatch.setattr(db_module, "COMPACT_WORTH_BYTES", 100_000)
    _, doc_id = await recording_project(tmp_path, use_data_dir, os.urandom(1_500_000))
    path = db_module._db_path()

    def size() -> int:
        return path.stat().st_size + sum(
            other.stat().st_size for other in path.parent.glob("aqda.db-wal")
        )

    before = size()
    await documents.remove_document_recording(doc_id)
    assert size() < before - 1_500_000


# Room freed by a small change is not worth rewriting the file for.
@pytest.mark.asyncio
async def test_little_free_room_is_left_alone(tmp_path, use_data_dir, monkeypatch):
    import sqlite3

    _, doc_id = await recording_project(tmp_path, use_data_dir, os.urandom(300_000))
    await documents.remove_document_recording(doc_id)
    connection = sqlite3.connect(db_module._db_path())
    try:
        free_pages = connection.execute("PRAGMA freelist_count").fetchone()[0]
    finally:
        connection.close()
    assert free_pages > 50
    assert db_module.compact_database() == db_module.NOTHING_TO_COMPACT
    monkeypatch.setattr(db_module, "COMPACT_WORTH_BYTES", 100_000)
    assert db_module.compact_database() == db_module.COMPACTED


# On a disk too full for the rewrite, the file is left alone and the researcher is told
# that the space is still held inside AQDA; the recording is removed all the same.
@pytest.mark.asyncio
async def test_a_full_disk_is_said_not_hidden(tmp_path, use_data_dir, monkeypatch):
    from collections import namedtuple

    monkeypatch.setattr(db_module, "COMPACT_WORTH_BYTES", 100_000)
    _, doc_id = await recording_project(tmp_path, use_data_dir, os.urandom(1_500_000))
    usage = namedtuple("usage", "total used free")
    real_disk_usage = db_module.shutil.disk_usage
    monkeypatch.setattr(db_module.shutil, "disk_usage", lambda path: usage(10**9, 10**9, 1000))
    size_before = db_module._db_path().stat().st_size

    removed = await documents.remove_document_recording(doc_id)
    assert removed["recording_bytes"] == 0 and removed["space_still_held"] is True
    assert db_module.compact_database() == db_module.COMPACT_NO_DISK_SPACE
    assert db_module._db_path().stat().st_size >= size_before

    # With room on the disk again, the next attempt gives the space back.
    monkeypatch.setattr(db_module.shutil, "disk_usage", real_disk_usage)
    assert db_module.compact_database() == db_module.COMPACTED
    assert db_module._db_path().stat().st_size < size_before - 1_000_000


# A database made by an earlier AQDA is prepared once, at start, for giving room back in
# steps; nothing in it changes. Until that has happened, compaction says so and waits.
@pytest.mark.asyncio
async def test_an_older_database_is_prepared_at_start(tmp_path, use_data_dir, monkeypatch):
    import sqlite3
    from collections import namedtuple

    monkeypatch.setattr(db_module, "COMPACT_WORTH_BYTES", 100_000)
    _, doc_id = await recording_project(tmp_path, use_data_dir, os.urandom(1_500_000))

    def mode() -> int:
        connection = sqlite3.connect(db_module._db_path())
        try:
            return connection.execute("PRAGMA auto_vacuum").fetchone()[0]
        finally:
            connection.close()

    assert mode() == 2
    # As an earlier AQDA left its file.
    connection = sqlite3.connect(db_module._db_path(), isolation_level=None)
    connection.execute("PRAGMA auto_vacuum=NONE")
    connection.execute("VACUUM")
    connection.close()
    assert mode() == 0

    # No room on the disk for the one rewrite: left for the next start, and said.
    usage = namedtuple("usage", "total used free")
    real_disk_usage = db_module.shutil.disk_usage
    monkeypatch.setattr(db_module.shutil, "disk_usage", lambda path: usage(10**9, 10**9, 1000))
    await db_module.init_db()
    assert mode() == 0
    monkeypatch.setattr(db_module.shutil, "disk_usage", real_disk_usage)
    removed = await documents.remove_document_recording(doc_id)
    assert removed["space_still_held"] is True
    assert db_module.compact_database() == db_module.COMPACT_AT_NEXT_START

    # The rewrite that prepares the file also gives back the room that was waiting.
    size_before = db_module._db_path().stat().st_size
    await db_module.init_db()
    assert mode() == 2
    assert db_module._db_path().stat().st_size < size_before - 1_000_000
    assert db_module.compact_database() == db_module.NOTHING_TO_COMPACT
    document = await documents.get_document(doc_id)
    assert document["transcript"] == "A first paragraph." and document["recording_bytes"] == 0


# Room is given back in many short steps, and between any two of them another connection
# can save at once: nothing holds the write slot for the whole of the work.
@pytest.mark.asyncio
async def test_other_saves_go_on_while_room_is_given_back(tmp_path, use_data_dir, monkeypatch):
    import sqlite3

    monkeypatch.setattr(db_module, "COMPACT_WORTH_BYTES", 100_000)
    monkeypatch.setattr(db_module, "COMPACT_STEP_BYTES", 16 * 1024)
    _, doc_id = await recording_project(tmp_path, use_data_dir, os.urandom(3_000_000))
    path = db_module._db_path()
    # Remove the audio without the compaction that the request would run itself.
    connection = sqlite3.connect(path, isolation_level=None)
    connection.execute("UPDATE document SET content='' WHERE id=?", (doc_id,))
    free = connection.execute("PRAGMA freelist_count").fetchone()[0] * (
        connection.execute("PRAGMA page_size").fetchone()[0]
    )
    connection.close()
    assert free > 2_000_000

    # Another window's connection; it gives up after a tenth of a second instead of 15 s.
    other = sqlite3.connect(path, timeout=0.1, isolation_level=None)
    steps: list[int] = []
    saved_after: list[int] = []
    failed: list[str] = []
    real_connect = sqlite3.connect

    # SQLite drops what goes wrong inside this function, so every save says how it went.
    def save_between_steps(statement: str) -> None:
        if statement.strip().startswith("PRAGMA incremental_vacuum"):
            steps.append(1)
        elif statement.startswith("PRAGMA wal_checkpoint(PASSIVE)"):
            try:
                other.execute(
                    "INSERT OR REPLACE INTO setting (key, value) VALUES ('trial', ?)",
                    (str(len(steps)),),
                )
                saved_after.append(len(steps))
            except Exception as exc:
                failed.append(str(exc))

    def watched_connect(*args, **kwargs):
        watched = real_connect(*args, **kwargs)
        watched.set_trace_callback(save_between_steps)
        return watched

    monkeypatch.setattr(db_module.sqlite3, "connect", watched_connect)
    try:
        assert db_module.compact_database() == db_module.COMPACTED
    finally:
        monkeypatch.setattr(db_module.sqlite3, "connect", real_connect)
    assert len(steps) > 100
    # After every single step the other connection saved, and none of its saves failed.
    assert not failed and saved_after == list(range(1, len(steps) + 1))

    try:
        saved = other.execute("SELECT value FROM setting WHERE key='trial'").fetchone()[0]
        assert int(saved) == len(steps)
        assert other.execute("PRAGMA freelist_count").fetchone()[0] == 0
        assert other.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        other.close()


# While another request reads for long (an export, a backup), the file cannot shrink. The
# compaction then does not wait for it at length, does not let the moved pages pile up, and
# does not say the space is back.
@pytest.mark.asyncio
async def test_a_long_read_makes_compaction_say_the_space_is_still_held(
    tmp_path, use_data_dir, monkeypatch
):
    import sqlite3
    import time

    monkeypatch.setattr(db_module, "COMPACT_WORTH_BYTES", 100_000)
    monkeypatch.setattr(db_module, "COMPACT_STEP_BYTES", 64 * 1024)
    monkeypatch.setattr(db_module, "COMPACT_WAL_BYTES", 300_000)
    _, doc_id = await recording_project(tmp_path, use_data_dir, os.urandom(3_000_000))
    path = db_module._db_path()
    wal = path.with_name(path.name + "-wal")
    reader = sqlite3.connect(path, isolation_level=None)
    reader.execute("BEGIN")
    assert reader.execute("SELECT COUNT(*) FROM document").fetchone()[0] == 1

    began = time.monotonic()
    removed = await documents.remove_document_recording(doc_id)
    assert removed["recording_bytes"] == 0 and removed["space_still_held"] is True
    # It gave up within seconds, and the write-ahead file did not take up the whole of
    # what was to be moved (about 4 MB as stored).
    assert time.monotonic() - began < 15
    assert wal.stat().st_size < 3_000_000
    size_held = path.stat().st_size

    # The reader is done: the next attempt gives the space back.
    reader.execute("COMMIT")
    reader.close()
    assert db_module.compact_database() == db_module.COMPACTED
    assert path.stat().st_size < size_held - 2_000_000
    check = sqlite3.connect(path)
    try:
        assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        check.close()


# A compaction that cannot even open the database must not block all later ones.
@pytest.mark.asyncio
async def test_a_failed_compaction_does_not_block_the_next(tmp_path, use_data_dir, monkeypatch):
    monkeypatch.setattr(db_module, "COMPACT_WORTH_BYTES", 100_000)
    _, doc_id = await recording_project(tmp_path, use_data_dir, os.urandom(1_500_000))
    real_connect = db_module.sqlite3.connect

    def refuse(*args, **kwargs):
        raise db_module.sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(db_module.sqlite3, "connect", refuse)
    assert db_module.compact_database() == db_module.COMPACT_FAILED
    monkeypatch.setattr(db_module.sqlite3, "connect", real_connect)

    # The recording goes and its room comes back, as if nothing had happened before.
    removed = await documents.remove_document_recording(doc_id)
    assert removed["space_still_held"] is False


# Exports that are read by people or other programs never carry a recording's audio; the
# project file does, so that a copy or a colleague's version can still be played.
@pytest.mark.asyncio
async def test_only_the_project_file_carries_the_audio(tmp_path, use_data_dir):
    sound = os.urandom(2000)
    project, doc_id = await recording_project(tmp_path, use_data_dir, sound)
    _, loaded, _, _, _ = await export._load_project_data(project)
    assert [d["content"] for d in loaded] == [""]

    snapshot, _, _ = await export.build_aqda_snapshot(project)
    lineage = (await projects.get_project(project))["lineage_id"]
    copy = (await projects.import_package_bytes(
        snapshot, mode="copy", target_lineage_id=lineage
    ))["imported"][0]["id"]
    copied = (await documents.list_documents(project_id=copy))[0]["id"]
    with recordings.StoredRecording(db_module._db_path(), copied) as stored:
        assert stored.read(0, 2000) == sound
