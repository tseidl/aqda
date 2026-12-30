"""Turning a recording into a transcript with times and, optionally, speaker turns.

A speech model writes the words: Cohere Transcribe (run by transcribe-cpp) or Whisper (run by
faster-whisper). If the researcher says how many people speak, a second step finds out who
speaks when (sherpa-onnx, also on this computer) and the transcript gets one paragraph per
speaker turn. The text itself stays plain speech: times and speakers are kept beside it
(`document.transcript_info`), so a speaker can be renamed without moving any coded passage.

What does not call one of these libraries is plain Python and is tested without them.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import platform
import re
import shutil
import sys
import tarfile
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi import HTTPException

# The speech models offered, smaller ones first; the interface lists the same names
# (speechModels.ts), and a new installation starts with the first (db.py). The setting that
# holds the choice is still called "whisper_model".
# Cohere Transcribe 2.0 (Apache 2.0) knows 14 languages. AQDA downloads its files once into the
# data folder; the addresses name one exact version of each file, and the fingerprint is
# checked as well.
_COHERE_FILES = "https://huggingface.co/handy-computer"
COHERE_MODELS = {
    "cohere-transcribe-2.0-nano": {
        "url": f"{_COHERE_FILES}/cohere-transcribe-2.0-nano-gguf/resolve/"
        "e964315c3683c5c767418452ccce0819f455ac11/cohere-transcribe-2.0-nano-Q8_0.gguf",
        "bytes": 527_797_280,
        "sha256": "2afb16bce03e75f2c25aefc3dbc0eaba8734a98a6ddb3bba50147d6b6fcbcd89",
    },
    "cohere-transcribe-2.0": {
        "url": f"{_COHERE_FILES}/cohere-transcribe-2.0-gguf/resolve/"
        "c5ee570b152bafdede71a08da15a10526d889209/cohere-transcribe-2.0-Q8_0.gguf",
        "bytes": 2_352_361_856,
        "sha256": "5541edf296d1c2eac72aa299d653ad750dc1161c8986e1a3df560c3f1507d9ca",
    },
}
# Whisper knows about 100 languages; faster-whisper downloads a model the first time it is used.
WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3-turbo", "large-v3"]
SPEECH_MODELS = [*COHERE_MODELS, *WHISPER_MODELS]

# Adds the transcription extension, completes an older one and replaces what does not fit. The
# same command everywhere (also in the interface, speechModels.ts). With it pipx knows of the
# extension, so that `pipx upgrade aqda` updates both. Not `pipx inject`: some versions of pipx
# (1.7.1 and 1.8.0, for example) refuse it, as the extension has the name of AQDA itself.
INSTALL_EXTENSION = 'pipx install --force "aqda[audio]"'

# A paragraph that has run this long ends at the next sentence end, so that a long answer
# gets more than one time in the margin. The continuation keeps its speaker.
MAX_PARAGRAPH_SECONDS = 60.0

# The most speakers that can be asked for.
MAX_SPEAKERS = 8

# Bumped when the layout of `transcript_info` changes.
TRANSCRIPT_INFO_VERSION = 1

_SENTENCE_END = re.compile(r"[.!?…。！？][\"'”’»)\]」』）】》]*$")
# A sentence within a long stretch of text, with its closing quotation marks. A full stop ends
# one only before a space (not in "3.5"); the Chinese and Japanese marks always do.
_SENTENCE = re.compile(
    r".+?(?:[。！？]+[”’」』）】》]*|[.!?…]+[\"'”’»)\]]*(?=\s)|$)", re.DOTALL
)

# The two models for speaker turns, published by the sherpa-onnx project as plain downloads
# (no account). They are fetched once, checked against these fingerprints, and kept in the
# data folder. Segmentation: pyannote segmentation-3.0 (MIT) as ONNX; speaker model: NVIDIA
# TitaNet small.
_RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
SPEAKER_MODELS = {
    "segmentation.onnx": {
        "url": f"{_RELEASES}/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
        "member": "sherpa-onnx-pyannote-segmentation-3-0/model.onnx",
        "sha256": "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079",
    },
    "speaker.onnx": {
        "url": f"{_RELEASES}/speaker-recongition-models/nemo_en_titanet_small.onnx",
        "member": None,
        "sha256": "ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e",
    },
}


class TranscriptionError(Exception):
    """A failure the researcher can do something about; the message is shown as it is."""


class TranscriptionCancelled(Exception):
    """The researcher stopped the transcription; nothing is stored."""


# Projects with a transcription under way (project ID -> how many). A collaborator's version
# re-creates every document under a new ID, so a transcript finished after that would have
# nowhere to go: shared-folder sync and imports that replace the project wait or refuse.
_BUSY_PROJECTS: dict[int, int] = {}


@contextmanager
def transcription_running(project_id: int):
    """Mark a project as having a transcription under way for as long as the block runs."""
    _BUSY_PROJECTS[project_id] = _BUSY_PROJECTS.get(project_id, 0) + 1
    try:
        yield
    finally:
        left = _BUSY_PROJECTS.get(project_id, 1) - 1
        if left > 0:
            _BUSY_PROJECTS[project_id] = left
        else:
            _BUSY_PROJECTS.pop(project_id, None)


# Whether a recording of this project (or, without one, of any project) is being transcribed
# right now or waits for its turn.
def transcription_in_progress(project_id: int | None = None) -> bool:
    return bool(_BUSY_PROJECTS) if project_id is None else project_id in _BUSY_PROJECTS


class TranscriptionInProgressError(HTTPException):
    """A step that would replace a project while one of its recordings is transcribed.

    Background sync catches it and tries again on its next pass.
    """

    def __init__(self, action: str):
        super().__init__(
            409,
            f"AQDA cannot {action} while a recording in it is being transcribed. "
            "Try again when the transcript is there.",
        )


# Refuse ``action`` (e.g. "replace the contents of …") while a recording is being transcribed.
def refuse_while_transcribing(project_ids, action: str) -> None:
    if any(transcription_in_progress(project_id) for project_id in project_ids):
        raise TranscriptionInProgressError(action)


@dataclass
class Word:
    """One word as the speech model heard it; `text` includes the space before the word."""

    start: float
    end: float
    text: str


@dataclass
class Unit:
    """A sentence (or a stretch without sentence marks) with its time span."""

    start: float
    end: float
    text: str
    speaker: int | None = None


# Split the words of each segment into sentences. A segment end also ends a unit, which
# covers languages and models that write little punctuation.
def sentence_units(segments: list[list[Word]]) -> list[Unit]:
    units: list[Unit] = []
    for words in segments:
        current: list[Word] = []
        for word in words:
            current.append(word)
            if _SENTENCE_END.search(word.text.strip()):
                units.append(_unit(current))
                current = []
        if current:
            units.append(_unit(current))
    return [unit for unit in units if unit.text]


def _unit(words: list[Word]) -> Unit:
    return Unit(words[0].start, words[-1].end, "".join(word.text for word in words).strip())


# Give each unit the speaker who talks for most of it; a unit outside every turn takes the
# speaker of the nearest turn. Deciding per sentence keeps a change of speaker from cutting
# a sentence in two.
def assign_speakers(units: list[Unit], turns: list[tuple[float, float, int]]) -> None:
    if not turns:
        return
    for unit in units:
        share: dict[int, float] = {}
        for start, end, speaker in turns:
            overlap = min(end, unit.end) - max(start, unit.start)
            if overlap > 0:
                share[speaker] = share.get(speaker, 0.0) + overlap
        if share:
            unit.speaker = max(sorted(share), key=lambda speaker: share[speaker])
            continue
        # No overlap: a sentence without duration ("Mhm.") or one between two turns. The
        # turn it lies in wins (distance 0), else the turn that starts or ends nearest.
        middle = (unit.start + unit.end) / 2
        unit.speaker = min(turns, key=lambda turn: _distance(middle, turn))[2]


# How far a moment is from a turn: 0 inside it, else the gap to its nearer end.
def _distance(moment: float, turn: tuple[float, float, int]) -> float:
    start, end, _ = turn
    if start <= moment <= end:
        return 0.0
    return min(abs(moment - start), abs(moment - end))


# Number the speakers in the order they are first heard, so "Speaker 1" opens the recording.
def number_by_appearance(units: list[Unit]) -> int:
    order: dict[int, int] = {}
    for unit in units:
        if unit.speaker is not None:
            unit.speaker = order.setdefault(unit.speaker, len(order))
    return len(order)


# Join the units into the transcript text, one paragraph per line, and describe each
# paragraph: its place in the text (code points), its time span, and its speaker. A new
# paragraph starts when the speaker changes, or at a sentence end once the paragraph has run
# for MAX_PARAGRAPH_SECONDS.
def build_transcript(units: list[Unit]) -> tuple[str, list[dict]]:
    groups: list[list[Unit]] = []
    for unit in units:
        if groups:
            last = groups[-1]
            same_speaker = last[-1].speaker == unit.speaker
            too_long = last[-1].end - last[0].start >= MAX_PARAGRAPH_SECONDS
            if same_speaker and not too_long:
                last.append(unit)
                continue
        groups.append([unit])

    text = ""
    paragraphs: list[dict] = []
    for group in groups:
        if text:
            text += "\n"
        body = " ".join(unit.text for unit in group)
        paragraphs.append({
            "start": len(text),
            "end": len(text) + len(body),
            "t0": round(group[0].start, 2),
            "t1": round(group[-1].end, 2),
            "speaker": group[0].speaker,
        })
        text += body
    return text, paragraphs


# The record kept beside the transcript text.
def transcript_info(model: str, speaker_count: int, paragraphs: list[dict]) -> dict:
    return {
        "version": TRANSCRIPT_INFO_VERSION,
        "model": model,
        "speakers": [f"Speaker {number + 1}" for number in range(speaker_count)],
        "paragraphs": paragraphs,
    }


# Read `document.transcript_info`; None if a document has none or it cannot be read.
def read_transcript_info(stored: str | None) -> dict | None:
    if not stored:
        return None
    try:
        info = json.loads(stored)
    except ValueError:
        return None
    return info if isinstance(info, dict) else None


# 75 -> "0:01:15": a time in a recording, always with hours, so exports sort and parse.
def clock_time(seconds: float) -> str:
    whole = max(0, int(seconds))
    return f"{whole // 3600}:{whole % 3600 // 60:02}:{whole % 60:02}"


# Who says a passage of a transcript, and when the paragraph it starts in begins.
# A passage across a change of speaker names both, in the order they speak ("A; B").
# Empty strings for a document without a transcript record. The record may come from a
# project file made or edited elsewhere: what cannot be read in it (a paragraph without its
# place, a speaker that is no number of the list) counts as not known, and the export that
# asks goes on.
def passage_speaker_and_time(info: dict | None, start_pos: int, end_pos: int) -> tuple[str, str]:
    if not isinstance(info, dict):
        return "", ""
    paragraphs = info.get("paragraphs")
    touched = [
        paragraph for paragraph in (paragraphs if isinstance(paragraphs, list) else [])
        if isinstance(paragraph, dict)
        and _is_number(paragraph.get("start")) and _is_number(paragraph.get("end"))
        and paragraph["start"] < end_pos and paragraph["end"] > start_pos
    ]
    if not touched:
        return "", ""
    names = info.get("speakers")
    names = names if isinstance(names, list) else []
    speakers: list[str] = []
    for paragraph in touched:
        number = paragraph.get("speaker")
        if isinstance(number, int) and not isinstance(number, bool) and 0 <= number < len(names):
            name = names[number]
            # A name that is no text is no name; characters no file can hold are replaced.
            if isinstance(name, str):
                name = name.encode("utf-8", "replace").decode("utf-8")
                if name and name not in speakers:
                    speakers.append(name)
    begins = touched[0].get("t0")
    return "; ".join(speakers), clock_time(begins) if _is_number(begins) else ""


# A plain number of a size positions and times can have; not True/False, which Python
# counts as one, and not a value no time can be made of (not finite, or beyond all measure).
def _is_number(value) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value) and abs(value) < 1e12
    except OverflowError:
        return False


# Whether speaker turns can be found on this installation. A library that is installed but
# cannot be loaded (a broken or mismatched build) counts as missing.
def speaker_labels_installed() -> bool:
    try:
        import sherpa_onnx  # noqa: F401
    except Exception:
        return False
    return True


# Only one download of the speaker models at a time.
_MODEL_DOWNLOAD = threading.Lock()


# Make sure both speaker models are in `folder`, downloading what is missing. A file that
# does not match its fingerprint is refused and not kept.
def ensure_speaker_models(folder: Path) -> dict[str, Path]:
    with _MODEL_DOWNLOAD:
        return _ensure_speaker_models(folder)


def _ensure_speaker_models(folder: Path) -> dict[str, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, source in SPEAKER_MODELS.items():
        path = folder / name
        paths[name] = path
        if path.exists() and _sha256(path.read_bytes()) == source["sha256"]:
            continue
        try:
            response = httpx.get(source["url"], follow_redirects=True, timeout=300)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise TranscriptionError(
                "The models for speaker turns could not be downloaded (about 50 MB, needed "
                f"once; this needs an internet connection): {exc}"
            )
        data = response.content
        if source["member"]:
            # A cut-off download or a login page of a network is not an archive.
            try:
                with tarfile.open(fileobj=io.BytesIO(data), mode="r:bz2") as archive:
                    member = archive.extractfile(source["member"])
                    data = member.read() if member else b""
            except (tarfile.TarError, EOFError, KeyError, OSError):
                data = b""
        if _sha256(data) != source["sha256"]:
            raise TranscriptionError(
                "A downloaded model for speaker turns is not the file AQDA expects, so it "
                "was not used. Transcribe without speakers, or try again later."
            )
        # Written under a name of its own and then moved, so a file is never half there.
        with tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as partial:
            partial.write(data)
        Path(partial.name).replace(path)
    return paths


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# The size of a model as the interface gives it: "530 MB", "2.4 GB".
def _size(number: int) -> str:
    return f"{round(number / 1e7) * 10} MB" if number < 1e9 else f"{number / 1e9:.1f} GB"


# Where a Cohere model lies once it is downloaded.
def cohere_model_file(name: str, folder: Path) -> Path:
    return folder / f"{name}.gguf"


# Make sure a Cohere model is in `folder`, downloading it if it is not. What has arrived
# stays in a ".part" file, so that a download that was stopped or cut off goes on from there;
# only a file that is exactly the expected one is put in place.
def ensure_cohere_model(name: str, folder: Path, report, stop_if_cancelled) -> Path:
    source, path = COHERE_MODELS[name], cohere_model_file(name, folder)
    if path.exists():
        return path
    report("downloading", 0.0)
    folder.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    digest, have = hashlib.sha256(), 0
    if partial.exists():
        with partial.open("rb") as file:
            while block := file.read(1 << 20):
                digest.update(block)
                have += len(block)
    # Not down to the last byte: saving a coding needs room, too.
    if shutil.disk_usage(folder).free < source["bytes"] - have + 200_000_000:
        raise TranscriptionError(
            f"There is not enough free space on this computer for the speech model "
            f"({_size(source['bytes'])}). Free some space or choose a smaller model."
        )
    if have < source["bytes"]:
        try:
            with (
                httpx.stream("GET", source["url"], headers={"Range": f"bytes={have}-"},
                             follow_redirects=True, timeout=60) as response,
                partial.open("ab") as file,
            ):
                response.raise_for_status()
                if response.status_code != 206:  # the whole file, not the rest of it
                    file.truncate(0)
                    digest, have = hashlib.sha256(), 0
                for block in response.iter_bytes(1 << 20):
                    stop_if_cancelled()
                    file.write(block)
                    digest.update(block)
                    have += len(block)
                    report("downloading", min(1.0, have / source["bytes"]))
        except httpx.HTTPError as exc:
            raise TranscriptionError(
                f"The speech model could not be downloaded ({_size(source['bytes'])}, "
                "needed once; this needs an internet connection). What has arrived is kept: "
                f"the next attempt goes on from there. ({exc})"
            )
    if digest.hexdigest() != source["sha256"]:
        partial.unlink(missing_ok=True)
        raise TranscriptionError(
            "The downloaded speech model is not the file AQDA expects, so it was not used. "
            "Try again, or choose a Whisper model."
        )
    partial.replace(path)
    return path


# Who speaks when: [(start, end, speaker)] in seconds, for a known number of speakers.
# Without that number the result is useless (dozens of "speakers"), so it is required.
# ``on_progress(done, total)`` is called as the work advances. The library cannot be stopped
# midway (it ignores what its callback returns; tested with sherpa-onnx 2.0.3), so a request
# to stop takes effect when this step is done.
def speaker_turns(
    audio_path: str, speakers: int, models: dict[str, Path], on_progress=None
) -> list[tuple[float, float, int]]:
    import sherpa_onnx
    from faster_whisper.audio import decode_audio

    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=str(models["segmentation.onnx"])
            ),
            num_threads=4,
        ),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(models["speaker.onnx"]), num_threads=4
        ),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=speakers),
        min_duration_on=0.3,
        min_duration_off=0.5,
    )
    if not config.validate():
        raise TranscriptionError("The models for speaker turns could not be loaded.")
    diarization = sherpa_onnx.OfflineSpeakerDiarization(config)
    audio = decode_audio(audio_path, sampling_rate=diarization.sample_rate)
    if on_progress is None:
        result = diarization.process(audio)
    else:
        result = diarization.process(
            audio, callback=lambda done, total: on_progress(done, total) or 0
        )
    return [(turn.start, turn.end, turn.speaker) for turn in result.sort_by_start_time()]


# Cohere Transcribe takes about half a minute of sound at a time.
SAMPLE_RATE = 16000
FRAMES_PER_SECOND = 50
LONGEST_PIECE, SHORTEST_PIECE = 28 * FRAMES_PER_SECOND, 12 * FRAMES_PER_SECOND


# Where to cut a recording into pieces that are short enough, each time at the quietest 0.3
# seconds within reach, so that no word is cut in two. Nothing is left out. `loudness` has
# one number per frame (a fiftieth of a second); the cuts are frame numbers too.
def quiet_cuts(loudness: list[float]) -> list[int]:
    cuts, start = [], 0
    while len(loudness) - start > LONGEST_PIECE:
        # Not within the last second: a sliver at the end would be left as a piece of its own.
        latest = min(start + LONGEST_PIECE, len(loudness) - FRAMES_PER_SECOND)
        start = min(
            range(start + SHORTEST_PIECE, latest),
            key=lambda frame: sum(loudness[frame - 7 : frame + 8]),
        )
        cuts.append(start)
    return cuts


# How loud each frame of a recording is (the sound is a numpy array).
def _loudness(audio) -> list[float]:
    import numpy

    frame = SAMPLE_RATE // FRAMES_PER_SECOND
    whole = len(audio) // frame
    frames = audio[: whole * frame].reshape(whole, frame)
    # The sum of the squares of each row, without a second copy of a long recording.
    return numpy.einsum("ij,ij->i", frames, frames).tolist()


# Loading the library for Cohere Transcribe prints some fifty technical lines, which have no
# place in the terminal of AQDA.
@contextmanager
def _quiet_terminal():
    try:
        terminal = os.dup(2)
    except OSError:
        yield  # started without a terminal
        return
    try:
        with open(os.devnull, "wb") as nowhere:
            os.dup2(nowhere.fileno(), 2)
        yield
    finally:
        os.dup2(terminal, 2)
        os.close(terminal)


# Load the library that runs Cohere Transcribe. On a Mac with an Apple chip it works on the
# graphics chip, three times as fast as on the processor; on other computers graphics
# drivers are not touched at all, because they are too different to rely on.
def _load_transcribe_cpp():
    if sys.modules.get("transcribe_cpp"):
        return sys.modules["transcribe_cpp"]
    if not (sys.platform == "darwin" and platform.machine() == "arm64"):
        os.environ.setdefault("TRANSCRIBE_BACKENDS", "cpu")
    try:
        with _quiet_terminal():
            import transcribe_cpp
    except (ImportError, OSError):
        raise TranscriptionError(
            "This speech model needs a newer version of the transcription extension. To "
            f"update it, close AQDA, run {INSTALL_EXTENSION} in a terminal and start AQDA "
            "again. On Windows with an ARM processor, choose a Whisper model instead."
        )
    transcribe_cpp.set_log_callback(None)
    return transcribe_cpp


# What Cohere Transcribe hears in a recording, as sentences. It is not told the language: it
# recognizes its 14 languages by itself, also when they change, and stays silent where
# nobody speaks. (Told the language, it made up a sentence for a silent stretch.)
def _cohere_units(audio_path, model_name, models_folder, report, stop_if_cancelled) -> list[Unit]:
    library = _load_transcribe_cpp()
    from faster_whisper.audio import decode_audio

    model_file = ensure_cohere_model(model_name, models_folder, report, stop_if_cancelled)
    report("loading")
    audio = decode_audio(audio_path, sampling_rate=SAMPLE_RATE)
    stop_if_cancelled()
    if not len(audio):
        return []
    frame = SAMPLE_RATE // FRAMES_PER_SECOND
    cuts = [0, *(cut * frame for cut in quiet_cuts(_loudness(audio))), len(audio)]
    segments = []
    with library.Model(model_file) as model, model.session(n_threads=4) as session:
        report("transcribing", 0.0)
        for begin, end in zip(cuts, cuts[1:]):
            stop_if_cancelled()
            try:
                heard = session.run(audio[begin:end], timestamps="word")
            except library.OutputTruncated as exc:
                heard = exc.partial_result  # stuck in a repetition: what was heard so far
            words = [(word.t0_ms / 1000, word.t1_ms / 1000, word.text) for word in heard.words]
            segments.append(
                words_in_text(heard.text, words, begin / SAMPLE_RATE, end / SAMPLE_RATE)
            )
            report("transcribing", end / len(audio))
    return sentence_units(segments)


# The words of one piece of a recording (from `begin` to `end`, in seconds), each with the
# space the text has before it. `timed` holds (start, end, word), counted from `begin`.
# A piece whose words have no times, or not those of the text, is one long word. A long word is
# cut at its sentence ends, with times in proportion (also where Chinese and Japanese, which
# have no spaces, come as one). The text itself is never changed.
def words_in_text(
    text: str, timed: list[tuple[float, float, str]], begin: float, end: float
) -> list[Word]:
    if not timed and text.strip():
        timed = [(0.0, end - begin, text.strip())]
    words, position = [], 0
    for start, stop, word in timed:
        place = text.find(word, position)
        space = " " if place < 0 else text[position:place]
        position = max(position, place + len(word)) if place >= 0 else position
        done, pace = 0, (stop - start) / max(1, len(word))
        for sentence in _SENTENCE.findall(word):
            words.append(Word(
                begin + start + pace * done, begin + start + pace * (done + len(sentence)),
                (space if not done else "") + sentence,
            ))
            done += len(sentence)
    if timed and "".join(word.text for word in words).strip() != text.strip():
        return words_in_text(text, [], begin, end)
    return words


# What Whisper hears in a recording, as sentences or, if no speakers are asked for, as
# Whisper's own segments: only sentences need the times of single words, which take longer.
def _whisper_units(audio_path, model_name, by_sentence, report, stop_if_cancelled) -> list[Unit]:
    from faster_whisper import WhisperModel

    report("loading")
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    stop_if_cancelled()
    # Whisper takes the language from the first half minute. Where it is not sure, because a
    # recording begins with music or silence, up to five half minutes decide: a German
    # interview after a silent start came out in English.
    lazy_segments, info = model.transcribe(
        audio_path, word_timestamps=by_sentence,
        language_detection_segments=5, language_detection_threshold=0.8,
    )
    # Whisper works while the segments are read; each one says how far into the recording
    # it is.
    duration = getattr(info, "duration", 0) or 0
    report("transcribing", 0.0 if duration else None)
    segments = []
    for segment in lazy_segments:
        stop_if_cancelled()
        segments.append(segment)
        if duration:
            report("transcribing", min(1.0, segment.end / duration))
    if by_sentence:
        return sentence_units([
            [Word(word.start, word.end, word.word) for word in segment.words or []]
            for segment in segments
        ])
    return [
        Unit(segment.start, segment.end, segment.text.strip())
        for segment in segments
        if segment.text.strip()
    ]


# Transcribe one audio file. Returns the transcript text and its `transcript_info`.
# `speakers` of 2 or more asks for speaker turns; `models_folder` is where the models live
# that AQDA downloads itself. `report(stage, fraction)` is told how far the work is ("models",
# "downloading", "loading", "transcribing", "speakers"; fraction 0 to 1 or None); when
# `cancelled()` turns true the work stops with TranscriptionCancelled at the next step.
def transcribe_recording(
    audio_path: str, model_name: str, speakers: int, models_folder: Path,
    report=None, cancelled=None,
) -> tuple[str, dict]:
    report = report or (lambda stage, fraction=None: None)
    cancelled = cancelled or (lambda: False)

    def stop_if_cancelled():
        if cancelled():
            raise TranscriptionCancelled()

    stop_if_cancelled()
    with_speakers = speakers >= 2
    if with_speakers and not speaker_labels_installed():
        raise TranscriptionError(
            "Speaker turns need an addition to the transcription extension. To install it, "
            f"close AQDA, run {INSTALL_EXTENSION} in a terminal and start AQDA again."
        )
    # Fetch the speaker models first: without them (no internet on first use) the whole
    # transcription would be thrown away at the end.
    if with_speakers:
        report("models")
    speaker_models = ensure_speaker_models(models_folder) if with_speakers else {}
    stop_if_cancelled()
    if model_name in COHERE_MODELS:
        units = _cohere_units(audio_path, model_name, models_folder, report, stop_if_cancelled)
    else:
        units = _whisper_units(audio_path, model_name, with_speakers, report, stop_if_cancelled)
    # Also after the last sentence: a model can work on trailing silence for a while.
    stop_if_cancelled()

    speaker_count = 0
    if with_speakers and units:
        report("speakers", 0.0)

        def speakers_progress(done: int, total: int) -> None:
            report("speakers", done / total if total else None)

        turns = speaker_turns(audio_path, speakers, speaker_models, speakers_progress)
        stop_if_cancelled()
        assign_speakers(units, turns)
        speaker_count = number_by_appearance(units)
    text, paragraphs = build_transcript(units)
    return text, transcript_info(model_name, speaker_count, paragraphs)
