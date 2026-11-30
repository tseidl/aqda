"""Turning a recording into a transcript with times and, optionally, speaker turns.

Whisper (faster-whisper) writes the words. If the researcher says how many people speak, a
second step finds out who speaks when (sherpa-onnx, also on this computer) and the transcript
gets one paragraph per speaker turn. The text itself stays plain speech: times and speakers
are kept beside it (`document.transcript_info`), so a speaker can be renamed without moving
any coded passage.

Everything up to `transcribe_recording` is plain Python and is tested without either library.
"""

from __future__ import annotations

import hashlib
import io
import re
import tarfile
from dataclasses import dataclass
from pathlib import Path

import httpx

# A paragraph that has run this long ends at the next sentence end, so that a long answer
# gets more than one time in the margin. The continuation keeps its speaker.
MAX_PARAGRAPH_SECONDS = 60.0

# The most speakers that can be asked for.
MAX_SPEAKERS = 8

# Bumped when the layout of `transcript_info` changes.
TRANSCRIPT_INFO_VERSION = 1

_SENTENCE_END = re.compile(r"[.!?…][\"'”’»)\]]*$")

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


@dataclass
class Word:
    """One word as Whisper heard it; `text` keeps Whisper's leading space."""

    start: float
    end: float
    text: str


@dataclass
class Unit:
    """A sentence (or a Whisper segment without sentence marks) with its time span."""

    start: float
    end: float
    text: str
    speaker: int | None = None


# Split the words of each Whisper segment into sentences. A segment end also ends a unit,
# which covers languages and models that write little punctuation.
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
        middle = (unit.start + unit.end) / 2
        unit.speaker = min(
            turns, key=lambda turn: min(abs(middle - turn[0]), abs(middle - turn[1]))
        )[2]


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


# Whether speaker turns can be found on this installation.
def speaker_labels_installed() -> bool:
    try:
        import sherpa_onnx  # noqa: F401
    except ImportError:
        return False
    return True


# Make sure both speaker models are in `folder`, downloading what is missing. A file that
# does not match its fingerprint is refused and not kept.
def ensure_speaker_models(folder: Path) -> dict[str, Path]:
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
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:bz2") as archive:
                member = archive.extractfile(source["member"])
                data = member.read() if member else b""
        if _sha256(data) != source["sha256"]:
            raise TranscriptionError(
                "A downloaded model for speaker turns is not the file AQDA expects, so it "
                "was not used. Transcribe without speakers, or try again later."
            )
        partial = path.with_suffix(".part")
        partial.write_bytes(data)
        partial.replace(path)
    return paths


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Who speaks when: [(start, end, speaker)] in seconds, for a known number of speakers.
# Without that number the result is useless (dozens of "speakers"), so it is required.
def speaker_turns(audio_path: str, speakers: int, models: dict[str, Path]) -> list[tuple[float, float, int]]:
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
    result = diarization.process(audio).sort_by_start_time()
    return [(turn.start, turn.end, turn.speaker) for turn in result]


# Transcribe one audio file. Returns the transcript text and its `transcript_info`.
# `speakers` of 2 or more asks for speaker turns; `models_folder` is where their models live.
def transcribe_recording(
    audio_path: str, model_name: str, speakers: int, models_folder: Path
) -> tuple[str, dict]:
    from faster_whisper import WhisperModel

    with_speakers = speakers >= 2
    if with_speakers and not speaker_labels_installed():
        raise TranscriptionError(
            "Speaker turns need an addition to the transcription extension. To install it, "
            "run pipx runpip aqda install sherpa-onnx in a terminal and start AQDA again."
        )
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    # Word times are only needed to cut sentences for the speaker step; they cost time.
    segments, _info = model.transcribe(audio_path, word_timestamps=with_speakers)
    if with_speakers:
        units = sentence_units([
            [Word(word.start, word.end, word.word) for word in segment.words or []]
            for segment in segments
        ])
    else:
        units = [
            Unit(segment.start, segment.end, segment.text.strip())
            for segment in segments
            if segment.text.strip()
        ]
    del model

    speaker_count = 0
    if with_speakers and units:
        turns = speaker_turns(audio_path, speakers, ensure_speaker_models(models_folder))
        assign_speakers(units, turns)
        speaker_count = number_by_appearance(units)
    text, paragraphs = build_transcript(units)
    return text, transcript_info(model_name, speaker_count, paragraphs)
