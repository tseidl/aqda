"""The audio of a recording, as stored in a project: its size, and making it smaller.

A recording is kept inside the project file as a data address (``data:audio/…;base64,…``)
in ``document.content``, beside its transcript. It can be large, so a transcribed recording
can be re-encoded in speech quality or removed altogether (see ``routers/documents.py``).
Re-encoding uses PyAV, which the optional ``audio`` extra installs for transcription; no
further library is needed.
"""

import base64
import binascii
import io
import re
import sqlite3

# What "make smaller" produces: one channel, 24 kHz, 48 kbit/s MP3. About 22 MB per hour;
# clear for speech, and every browser plays it.
SPEECH_RATE = 24000
SPEECH_BIT_RATE = 48000
SPEECH_MIME = "audio/mpeg"
# A recording that would not get at least this much smaller is left as it is.
WORTHWHILE_SHARE = 0.8


class RecordingError(Exception):
    """A recording could not be read or re-encoded; the message is for the researcher."""


# Whether this installation can re-encode recordings (the `audio` extra is installed).
def compression_available() -> bool:
    try:
        import av  # noqa: F401
    except Exception:
        return False
    return True


# A recording's stored content begins "data:audio/<kind>;base64," and then holds the sound
# as base64 text. This reads the kind ("audio/mpeg") and where the sound begins, or None for
# anything else: a removed recording (empty), or content that is not AQDA's.
_HEADER = re.compile(rb"data:(audio/[A-Za-z0-9.+-]+);base64,")


def _stored_header(start: bytes) -> tuple[str, int] | None:
    found = _HEADER.match(start)
    return (found.group(1).decode("ascii"), found.end()) if found else None


# How many bytes of sound `encoded` characters of base64 hold, given the text's last four
# characters (which may be padded); 0 for text that is not base64.
def _decoded_size(encoded: int, last_four: bytes) -> int:
    if encoded <= 0 or encoded % 4:
        return 0
    try:
        return (encoded // 4 - 1) * 3 + len(base64.b64decode(last_four, validate=True))
    except (binascii.Error, ValueError):
        return 0


# The size in bytes of the audio in a recording's stored content; 0 when there is none.
def recording_bytes(content: str | None) -> int:
    if not content:
        return 0
    header = _stored_header(content[:100].encode("utf-8", "replace"))
    if header is None:
        return 0
    return _decoded_size(len(content) - header[1], content[-4:].encode("utf-8", "replace"))


# The audio bytes of a recording's stored content.
def decode_recording(content: str | None) -> bytes:
    header = _stored_header((content or "")[:100].encode("utf-8", "replace"))
    if header is None:
        raise RecordingError("This document holds no recording.")
    try:
        data = base64.b64decode(content[header[1]:], validate=True)
    except (binascii.Error, ValueError):
        raise RecordingError("The stored recording is damaged and cannot be read.")
    if not data:
        raise RecordingError("This document holds no recording.")
    return data


# Audio bytes as stored content.
def encode_recording(data: bytes, mime: str = SPEECH_MIME) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def compress_recording(data: bytes) -> bytes:
    """Re-encode a recording as mono MP3 in speech quality; its length stays the same."""
    try:
        import av
    except Exception:
        raise RecordingError(
            "Making a recording smaller needs the transcription extension. Install it with: "
            'pipx inject aqda "aqda[audio]"'
        )
    result = io.BytesIO()
    try:
        with av.open(io.BytesIO(data)) as source, av.open(result, "w", format="mp3") as target:
            stream = target.add_stream("libmp3lame", rate=SPEECH_RATE)
            stream.bit_rate = SPEECH_BIT_RATE
            stream.layout = "mono"
            resampler = av.AudioResampler(format=stream.format, layout="mono", rate=SPEECH_RATE)
            # The encoder takes sound in pieces of a fixed length; the buffer cuts them.
            # (PyAV cuts them again to the encoder's own length where that differs.)
            buffer = av.AudioFifo()
            piece = stream.codec_context.frame_size or 1152
            heard = 0

            def encode(frames, last: bool = False) -> None:
                for frame in frames:
                    buffer.write(frame)
                while buffer.samples >= piece or (last and buffer.samples > 0):
                    target.mux(stream.encode(buffer.read(min(piece, buffer.samples))))

            for frame in source.decode(audio=0):
                frame.pts = None
                heard += frame.samples
                encode(resampler.resample(frame))
            encode(resampler.resample(None), last=True)
            target.mux(stream.encode(None))
    except Exception as exc:
        raise RecordingError(f"The recording could not be made smaller: {exc}") from exc
    smaller = result.getvalue()
    if not heard or not smaller:
        # Nothing to hear in it, as far as this encoder can tell: never a reason to replace
        # the recording by an empty one.
        raise RecordingError("No sound could be read from this recording, so it was left as it is.")
    return smaller


# --- Reading a stored recording piece by piece ------------------------------------------
#
# A recording can be hundreds of megabytes. The player in the browser asks for the parts it
# needs (the beginning, then wherever the researcher jumps to), so the stored content is
# never loaded as a whole: SQLite hands out any stretch of it, and base64 text can be
# decoded from any position that is a multiple of four characters.

# Bytes of sound handed to the browser in one piece.
PIECE_BYTES = 3 * 1024 * 1024
# From Python 3.11, SQLite reads any stretch of a stored value directly. Older versions
# take the stretch with a query, which loads the value first: slower, same result.
DIRECT_READS = hasattr(sqlite3.Connection, "blobopen")


class StoredRecording:
    """The audio of one recording in the database, readable by byte range.

    Use as a context manager; ``found`` is false when the document holds no audio (it was
    removed, the document is gone, or its content is not a recording AQDA stored). All
    reads of one object see one state of the database.
    """

    def __init__(self, db_path, document_id: int):
        self._connection = sqlite3.connect(str(db_path), timeout=15, isolation_level=None)
        self._document_id = document_id
        self._blob = None
        self.found = False
        self.mime = ""
        self.size = 0
        self._payload_at = 0
        try:
            # One view of the database for everything read through this object: a
            # recording changed or deleted meanwhile cannot be seen half old, half new.
            self._connection.execute("BEGIN")
            self._open()
        except sqlite3.Error:
            # Gone or locked just now: as good as not there for this request.
            self.found, self.size = False, 0
        except Exception:
            self.close()
            raise

    def _open(self) -> None:
        row = self._connection.execute(
            "SELECT source_type FROM document WHERE id=?", (self._document_id,)
        ).fetchone()
        if not row or row[0] != "audio":
            return
        if DIRECT_READS:
            self._blob = self._connection.blobopen(
                "document", "content", self._document_id, readonly=True
            )
            stored = len(self._blob)
        else:
            stored = self._connection.execute(
                "SELECT length(CAST(content AS BLOB)) FROM document WHERE id=?",
                (self._document_id,),
            ).fetchone()[0] or 0
        header = _stored_header(self._characters(0, min(stored, 100)))
        if header is None:
            return
        self.mime, self._payload_at = header
        self.size = _decoded_size(
            stored - self._payload_at, self._characters(max(stored - 4, 0), 4)
        )
        self.found = self.size > 0

    # `count` characters of the stored content, starting at `offset`.
    def _characters(self, offset: int, count: int) -> bytes:
        if count <= 0:
            return b""
        if self._blob is not None:
            self._blob.seek(offset)
            return self._blob.read(count)
        row = self._connection.execute(
            "SELECT substr(CAST(content AS BLOB), ?, ?) FROM document WHERE id=?",
            (offset + 1, count, self._document_id),
        ).fetchone()
        return bytes(row[0]) if row and row[0] is not None else b""

    def read(self, start: int, count: int) -> bytes:
        """``count`` bytes of sound from byte ``start`` (fewer at the end, none if damaged)."""
        end = min(start + count, self.size)
        if not self.found or start < 0 or start >= end:
            return b""
        first_group = start // 3
        groups = (end - 1) // 3 - first_group + 1
        try:
            encoded = self._characters(self._payload_at + first_group * 4, groups * 4)
            decoded = base64.b64decode(encoded, validate=True)
        except (sqlite3.Error, binascii.Error, ValueError):
            return b""
        skip = start - first_group * 3
        return decoded[skip:skip + (end - start)]

    def close(self) -> None:
        try:
            if self._blob is not None:
                self._blob.close()
                self._blob = None
        finally:
            self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# The size in bytes of the audio a recording holds in the database, without loading it.
def stored_recording_bytes(db_path, document_id: int) -> int:
    with StoredRecording(db_path, document_id) as stored:
        return stored.size if stored.found else 0


def recording_pieces(db_path, document_id: int, start: int, end: int, size: int):
    """Yield a recording's bytes from ``start`` up to and including ``end``.

    The database is opened anew for every piece and closed before the piece is handed on.
    A browser may leave a download waiting for as long as the player is on the page, and a
    connection kept open that long would keep SQLite from tidying its write-ahead file.
    The download ends early if the recording changes meanwhile (``size`` no longer fits);
    the browser then sees a broken-off transfer and asks again.
    """
    position = start
    while position <= end:
        with StoredRecording(db_path, document_id) as stored:
            if not stored.found or stored.size != size:
                return
            piece = stored.read(position, min(PIECE_BYTES, end - position + 1))
        if not piece:
            return
        position += len(piece)
        yield piece
