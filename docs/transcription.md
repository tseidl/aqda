# Transcribing recordings

AQDA can turn an interview recording into text that you code like any other document. The
transcription runs on your own computer with [Whisper](https://github.com/openai/whisper)
speech models; no recording is uploaded anywhere. If you say how many people speak, the
transcript gets one paragraph per speaker turn. Every paragraph shows when it starts in the
recording, and a click plays it from there.

Automatic transcripts contain mistakes: names, technical terms, and unclear passages are
often wrong. Listen to the passages you rely on.

## Setting up

Transcription is an optional extension. Install it once in a terminal, then start AQDA again:

```bash
pipx inject aqda "aqda[audio]"
```

Two kinds of models are downloaded the first time they are used, which needs an internet
connection; after that everything works offline:

- the Whisper model you choose (75 MB to 3 GB, see below),
- two small models for speaker turns (about 50 MB together), only if you ask for speakers.

## Transcribing a recording

Import the recording like any document (MP3, WAV or M4A, up to 50 MB) and open it. Above the
**Transcribe with Whisper** button you choose two things:

![A recording before transcription: the model and the number of people speaking](images/transcribe-choice.png)

**Model.** Larger models make fewer mistakes, especially in languages other than English,
and take longer. The language is recognised automatically.

| Model | Download | When to use it |
|-------|----------|----------------|
| `tiny` | 75 MB | A quick first look; many mistakes |
| `base` | 150 MB | The default; fast, good enough for clear English |
| `small` | 500 MB | Noticeably better, also for other languages |
| `medium` | 1.5 GB | Better again, slow |
| `large-v3-turbo` | 1.6 GB | Close to the best accuracy at a reasonable speed; a good choice for interviews you will quote from |
| `large-v3` | 3 GB | The most accurate and the slowest |

As an orientation: on a fast laptop (Apple M4 Max), one hour of a German interview took about
3 minutes with `base`, 8 minutes with `small` and 15 minutes with `large-v3-turbo`. Older
computers need several times as long.

Models that are already downloaded are marked *on this computer* in the list; those work
without an internet connection. The model can also be set under **Settings → Audio
Transcription**.

**People speaking.** With 2 or more, AQDA also works out who speaks when and starts a new
paragraph at every change of speaker. Give the exact number of people who speak in the
recording: AQDA cannot find it out reliably by itself, and a wrong number gives wrong turns.
Leave it at 1 for a single speaker, or if you do not want speakers marked.

**While it runs.** The recording shows what AQDA is doing and how far it is. You can go on
working, open other documents, or reload the page; the transcript appears when it is ready.
**Stop** ends the transcription without changing anything. Recordings are transcribed one at
a time; if you start a second one, it waits its turn.

## The transcript

![A transcript with speakers and times beside the text, and coded passages](images/transcript-speakers.png)

- **Times.** The column beside the text shows when each paragraph starts. Click a time to
  play the recording from there; the player stays in view while you scroll. A long answer is
  continued in a new paragraph about once a minute, so that it has more than one time.
- **Speakers.** The speakers are called *Speaker 1*, *Speaker 2*, … in the order they are first
  heard. Give them names or roles in the **Speakers** fields under the player. The names sit
  beside the text, not in it, so renaming never moves a coded passage, and a coded passage
  contains only what was said.
- **Coding** works as in any document: select a passage and pick a code.
- **Exports.** In the CSV exports (coded segments and statements), a coded passage of a
  transcript carries two more columns: `speaker`, and `time`, the moment its paragraph begins
  in the recording (`0:12:34`). A passage across a change of speaker names both speakers.

Check the speaker turns where it matters. They are usually right, but short interjections
("mhm", "yes") and moments where two people talk at once can be given to the wrong speaker
or left out.

## Transcribing again

**Transcribe again…** under the player makes a new transcript, for example with a larger
model or with speakers. The new transcript replaces the current one. Passages coded on the
current transcript refer to positions in its text and cannot be carried over, so they are
removed; AQDA says how many, asks first, and makes a backup. Memos on passages are kept with
the recording, with a note quoting the passage they were about.

![Transcribe again: the confirmation says what will be removed](images/transcribe-again.png)

So choose the model before you start coding a transcript.

## If something goes wrong

**"Transcription failed because the installed audio library (PyAV) is too new."** Extensions
installed between the end of September 2026 and AQDA 0.9 contain a version of an audio library that
the transcription cannot work with; every transcription then fails (before AQDA 0.9 without
a clear message). Repair it once in a terminal and start AQDA again:

```bash
pipx runpip aqda install "av<19"
```

**"People speaking" cannot be changed.** Extensions installed before AQDA 0.9 lack the part
that finds speaker turns. Add it and start AQDA again:

```bash
pipx runpip aqda install sherpa-onnx
```

**Some models are greyed out.** The installed extension is older than the model. Update it
and start AQDA again:

```bash
pipx runpip aqda install --upgrade faster-whisper "av<19"
```

**A model cannot be downloaded.** The first use of a model needs an internet connection.
Try again when you are online; models that are already downloaded keep working offline.

**The recording is larger than 50 MB.** Convert it to a mono MP3 or M4A file first; speech
does not need more, and an hour then takes about 30 MB.

**"Transcription is an optional extension and is not installed."** Run the command under
*Setting up*.
