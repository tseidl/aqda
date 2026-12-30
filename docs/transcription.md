# Transcribing recordings

AQDA can turn an interview recording into text that you code like any other document. The
transcription runs on your own computer with freely available speech models; no recording is
uploaded anywhere. If you say how many people speak, the transcript gets one paragraph per
speaker turn. Every paragraph shows when it starts in the recording, and a click plays it from
there.

Automatic transcripts contain mistakes: names, technical terms, and unclear passages are
often wrong. Listen to the passages you rely on.

## Setting up

Transcription is an optional extension. Close AQDA, add the extension once in a terminal, and
start AQDA again:

```bash
pipx install --force "aqda[audio]"
```

This installs AQDA again together with the extension; your projects and settings stay as they
are. From then on, `pipx upgrade aqda` updates both.

Two kinds of models are downloaded the first time they are used, which needs an internet
connection; after that everything works offline:

- the speech model you choose (75 MB to 3 GB, see below),
- two small models for speaker turns (about 50 MB together), only if you ask for speakers.

## Transcribing a recording

Import the recording like any document (MP3, WAV or M4A, up to 200 MB) and open it. Above the
**Transcribe** button you choose two things:

![A recording before transcription: the model and the number of people speaking](images/transcribe-choice.png)

**Model.** There are two families of models. Both recognize the language by themselves.

- [Cohere Transcribe](https://huggingface.co/CohereLabs/cohere-transcribe-2.0) makes few
  mistakes and is fast, but knows only 14 languages: English, French, German, Italian,
  Spanish, Portuguese, Greek, Dutch, Polish, Arabic, Chinese, Japanese, Korean and
  Vietnamese. A recording in another language comes out as nonsense.
- [Whisper](https://github.com/openai/whisper) knows about 100 languages.

| Model | Download | When to use it |
|-------|----------|----------------|
| Cohere Transcribe Nano | 530 MB | The default |
| Cohere Transcribe | 2.4 GB | Somewhat fewer mistakes, but takes two to four times as long |
| Whisper `tiny` | 75 MB | A quick first look; many mistakes |
| Whisper `base` | 150 MB | Fast; good enough for clear English, less so for other languages |
| Whisper `small` | 500 MB | Noticeably better, also for other languages |
| Whisper `medium` | 1.5 GB | Better again, slow |
| Whisper `large-v3-turbo` | 1.6 GB | The best choice for most languages that Cohere Transcribe does not know |
| Whisper `large-v3` | 3 GB | The slowest; can be better than `large-v3-turbo` in less common languages |

How many mistakes to expect depends on the recording more than on the model. We compared some
of them in December 2026 on two podcast interviews in German and a work meeting in English, all
spoken freely. The columns say how many of 100 words were wrong, missing or added, and how long
an hour of recording took on a MacBook with an M4 Max; most computers are slower.

| Model | German interviews | English meeting | Minutes for an hour |
|-------|-------------------|-----------------|---------------------|
| Cohere Transcribe Nano | 7 | 21 | 0.5 (2 without the graphics chip) |
| Cohere Transcribe | 7 | 20 | 1 (6 without the graphics chip) |
| Whisper `base` | 16 | 38 | 3 |
| Whisper `small` | 13 | 33 | 7 |
| Whisper `large-v3-turbo` | 6 | 31 | 14 |

This is little material: a difference of one or two words means nothing. Independent tests such
as the [Open ASR Leaderboard](https://huggingface.co/spaces/hf-audio/open_asr_leaderboard) also
put the Cohere models ahead of Whisper. For German conversations, Whisper `large-v3-turbo` is
about as good, but takes much longer. AQDA uses the graphics chip for the Cohere models on Macs
with an Apple chip, elsewhere the processor. Finding out who speaks when takes another two to
three minutes for an hour of recording.

Models that are already downloaded are marked *on this computer* in the list; those work
without an internet connection. The model can also be set under **Settings → Audio
Transcription**. On a Windows computer with an ARM processor (such as Snapdragon) only the
Whisper models work.

**People speaking.** With 2 or more, AQDA also works out who speaks when and starts a new
paragraph at every change of speaker. Give the exact number of people who speak in the
recording: AQDA cannot find it out reliably by itself, and a wrong number gives wrong turns.
Leave it at 1 for a single speaker, or if you do not want speakers marked.

**While it runs.** The recording shows what AQDA is doing and how far it is. You can go on
working, open other documents, or reload the page; the transcript appears when it is ready.
**Stop** ends the transcription without changing anything. So does closing AQDA, which asks
you first. Recordings are transcribed one at a time; if you start a second one, it waits its
turn.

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

## Where the recording is kept, and what to do with it afterwards

A recording you import is stored inside the project, like every other document. Nothing
points to the file on your disk any more; you can move or rename that file freely. The
price is size: the project grows by about a third more than the size of the file (a 60 MB
recording takes 80 MB), and so does

- AQDA's database on your computer and each of its backups,
- every project file you export (**Export → Save a copy to send**),
- in a shared project, every version that travels to your colleagues. A project with five
  recordings of 60 MB sends 400 MB through the shared folder whenever someone saves a change.

A few interviews as MP3 or M4A are no problem. Many long recordings, or uncompressed WAV
files (an hour is about 600 MB), are. Under the player, AQDA shows how large the recording is,
and once there is a transcript it offers three choices. The box opens by itself when a
transcription is finished and you still have the recording open; otherwise, and later, you
find it under **Keep, make smaller or remove…**.

- **Keep** the recording as it is. You can play any passage from its time in the margin, and
  transcribe again later with another model.
- **Make smaller.** AQDA saves the recording again in speech quality (one channel, MP3). An
  hour then takes about 22 MB, whatever it took before: a typical MP3 shrinks to a third or
  half, a WAV file to a small fraction. Playing and transcribing again still work; the sound is
  somewhat less clear, which matters little for listening to what was said. On a fast
  laptop this takes about ten seconds per hour of recording. A recording that would hardly
  get smaller is left as it is.
- **Remove** the recording from the project. The transcript with its times and speakers,
  your coded passages and your memos stay exactly as they are. What you give up: playing a
  passage to check what was really said, and transcribing again. For either you would import
  the file again as a new document, and codings do not move over to it. So remove a
  recording when you have checked the transcript against it, not before.

Three things to know before you choose:

- **AQDA does not keep the original.** Making a recording smaller or removing it cannot be
  undone inside AQDA. Keep the file you imported somewhere else; for interview data that is
  usually required anyway.
- **In a shared project the change reaches everyone.** Your colleagues' copies get the
  smaller recording, or lose it, with the next sync. Agree on it first, in particular if
  someone is still checking the transcript.
- **Disk space comes back right away** when 20 MB or more have become free: AQDA then
  shrinks its database file, in small steps, so you can go on working meanwhile. If that is
  not possible at the moment (a nearly full disk), AQDA leaves the file as it is and tells
  you so; the space is then reused for whatever you add next, and AQDA tries again the
  next time something large is removed. Backups made earlier still contain
  the recording until newer ones replace them (AQDA keeps daily backups for a week); that
  also means a recording you removed can be recovered from a backup for some days.

## If something goes wrong

**Some models are marked "needs an update", "People speaking" cannot be changed, or every
transcription fails.** The installed extension is older than AQDA, or a part of it does not fit.
Run the command under *Setting up* again.

**A model cannot be downloaded.** The first use of a model needs an internet connection.
Try again when you are online; models that are already downloaded keep working offline.

**The transcript is in the wrong language or makes no sense.** With a Cohere model, check that
it knows the language of the recording (see above); otherwise transcribe again with a Whisper
model.

**The recording is larger than 200 MB.** Convert it to a mono MP3 or M4A file first; speech
does not need more, and an hour then takes about 30 MB. Typical cases are uncompressed WAV
files and recordings of several hours.

**A recording does not play.** Its format may be one your browser cannot play; transcribing
works regardless. **Make smaller** saves a recording as MP3, which every browser plays, unless
the recording is small already and is left as it is.

**"Transcription is an optional extension and is not installed."** Run the command under
*Setting up*.
