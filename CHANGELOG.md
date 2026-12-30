# Changelog

## 0.11.0

### Reading and coding
- **All codes on a passage are visible** — where coded passages overlapped, only one code's
  color was drawn and the others could not be seen. Now every code has a line of its own,
  in its color, under the words it is applied to. **Settings → Coded Passages** offers a grey
  background instead of the code's color.
- **Undo** — a coding you remove can be brought back with one click in the message that
  follows, with its answers and memos. The message goes away by itself.
- **Previous and next document** — arrows before the document's name, or the keys ← and →,
  go through the list of documents as you have searched, filtered and sorted it.
- **A panel beside the text** — the pin at the top of a panel moves it to the right of the
  text, where it stays open: for example your codes while you go through documents.
- **Documents are listed 1, 2, 3** — "Interview 2" now comes before "Interview 10". The same
  goes for the values of document variables.
- **Documents can be sorted by a variable**, such as a date or an organization, with a heading
  for each value. AQDA remembers the order for each project.
- **From a code to its passages** — click a code in the Codes tab: "7 segments", beside its name
  below the list, opens them in the Segments tab.
- **Segments with the full name of their code**, and with the number of segments at the top.
- **Settings show what is not saved yet** — a bar with **Save Settings** appears as soon as
  something is changed, and AQDA asks before you leave without saving.
- **Long code names are shown in full** in the window on a coded passage.
- **The code tree scrolls while you drag a code** to its upper or lower edge.
- **Code Suggest looks at more of your coded passages** — it used the first five; now up to
  15, spread over all of them, so that what you coded later counts as well.
- **Another embedding model is recommended**: `embeddinggemma-2:270m`. In our comparison it was a
  little better than `nomic-embed-text` for English texts and much better for German ones. For
  texts that are not in English and computers with 32 GB of memory or more, the guide also names
  a larger model that finds still more. The model you have chosen in Settings stays.
- **Searches use the wording the model was made for** — the recommended embedding models find
  more when a topic and a passage are announced to them in a certain way. AQDA now does so. If
  you use one of them already, your documents are gone through once more at the next search.
- **The Consistency Check finds more in small codes** — it compares each segment with the other
  segments of its code, no longer with an average that contains the segment itself. The
  percentages are therefore lower than before. The bars are no longer green, yellow or red: how
  high the percentages are depends more on the embedding model than on your coding.
- **Esc closes the window on a coded passage.**

### Transcription
- **New speech models: Cohere Transcribe** — in 14 languages, among them English, German,
  French, Italian and Spanish. In our comparison the small one made less than half as many mistakes
  as Whisper `base` in German interviews, and it was faster. New installations start with it; the
  model you have chosen in Settings stays. The Whisper models are all still there, for these and
  about 85 other languages.
- **Setting up transcription works with every pipx** — some versions of pipx refused the
  command in the guides. It is now `pipx install --force "aqda[audio]"`. **If you use
  transcription, run it once**: it adds what the new models need, and from then on `pipx
  upgrade aqda` updates AQDA and transcription together.
- **Recordings that begin with music or silence** — Whisper could take the wrong language for
  the whole recording, or write nonsense. It now listens further when it is not sure.
- **Closing AQDA during a transcription** — the page said that AQDA was closed, but it went on
  working until the transcript was finished. AQDA now asks whether to stop the transcription.
- **A transcription that failed says why** also if you have opened another document or
  reloaded the page in the meantime.

### Nothing is lost or changed unseen
- **A change that could not be saved is reported** — if AQDA had been closed but its page was
  still open in the browser, a change there, such as another color for a code, was lost without
  a word. A message now says so.
- **Variables from filenames ask first** — **Parse variables from filenames** replaced
  values you had corrected by hand. It now fills in what is missing, shows what differs and
  asks before replacing it.
- **Settings in two windows** — saving in one window no longer puts back what was changed in
  another one.
- **A memo changed in two places** — if your text could not be saved because the memo was
  changed in another window or by a collaborator, what you typed in that moment could be
  lost, or the outdated text was shown. Your text is now kept in full above the other
  version until you restore or discard it. A new title from elsewhere is no longer undone by
  what you type in the text, nor the other way round.
- **A code definition that could not be saved** — if the code had been changed elsewhere and you
  had gone on to another code by then, your text was lost without a word. A message now shows it,
  so that you can copy it.
- **Word files with tracked changes** — a passage moved with tracked changes came in twice,
  and deleted table rows stayed. Tracked changes are now read as accepted, as in Word's
  Simple Markup view, and AQDA says after the import if a file had any, or if footnotes or
  comments were left out. Paragraphs with tab stops no longer begin with stray tabs.
- **Starting AQDA twice** opens the AQDA that is running already, instead of an error.
- **After an update** the browser shows the new version at once, without a reload. (If you open
  AQDA from a bookmark, or in a window that was still open, reload the page once this time.)

### Smaller fixes
- A space before or after a coder's name no longer makes a second coder: "Anna " and "Anna"
  are one. Names recorded so far are cleaned up at the first start, after a backup. If you
  share a project, ask everyone to update.
- Variables with a slash in their name, such as "Gender (m/f/d)", can be removed.
- In a narrow window the buttons above the text no longer cover the document's name, and the
  list of coders is no longer cut off.
- A full disk no longer keeps AQDA from starting, so you can remove what is no longer needed.
- With Python 3.11, removing a recording or making it smaller now gives the space back to the disk.
- If Ollama cannot use a model, AQDA shows Ollama's own explanation.
- Closing AQDA with `Ctrl+C` no longer fills the terminal with technical lines.
- The link to the guide in the list of model runs works again.

### Large projects
- **Faster lists, merges and deletions** in projects with thousands of documents or codings.
- **AQDA keeps answering while it shares a large project** — preparing the shared version
  stopped everything else for a second or two; now only another save waits its turn.

## 0.10.1

Fixes for starting to share again after the update to 0.10.

### Bug fixes
- **Sharing again uses the project's folder** — clicking **Collaborate** on a project that
  was shared before made a second folder ("Study (2)") beside the old one when the shared
  location had a new path on this computer (a cloud folder that moved) or the project had
  been shared somewhere else in between. AQDA now finds the project's folder in the chosen
  location. If you already have such a second folder: it works; move the old folder out of
  the shared location to tidy up.
- **Old folders are no longer offered** — a folder that holds only files of an older AQDA
  stayed under **Shared projects available** for good, with an **Open project** button that
  could only fail. It is passed over once the project can be opened from another folder.
  While it cannot, the entry says what to do: with the project on your computer, **Open my
  project** leads to it, where one of you clicks **Collaborate**.
- **A location that cannot be reached can be removed where you choose one** — the window
  "Where should this project collaborate?" showed such a folder greyed out with no way to
  get rid of it; it now has **Remove from list** (no files are deleted).

## 0.10.0

The main change is in working together: AQDA now combines everyone's work in a shared
project instead of asking you to choose between two versions. **If you share a project,
read "After updating" below: sharing has to be started once more.**

### Working together, rebuilt
- **Everyone's work is put together** — also when two people worked at the same time or one
  was offline. Different codings, codes, memos and documents are simply all there. Nobody
  saves, sends or chooses a version; the "Collaborator reference" projects are gone.
- **A line at the top says what arrived** — "New from Ben: 1 code and 2 codings added", and
  **Show what** lists it item by item: each new coding with its code, passage and document,
  each new code or memo, and what was changed.
- **Two versions of the same thing are both kept** — if two people rewrote a code's
  definition or a memo at the same time, one is shown and the list **To look at** asks
  which should stay. Until someone chooses, neither is lost.
- **What a colleague removes can be brought back** — a document, code or memo that a
  colleague's work removes from your project is kept on your computer under **Removed by
  collaborators** and returns with its codings at one click. A code deleted while someone
  else was still working with it stays.
- **Files passed by hand are combined in the same way** — **Export → Save a copy to send**
  and **Import Project** add a colleague's work to yours, for teams without a synced folder.
- **A code's definition is not overwritten unseen** — if a definition you are typing was
  changed elsewhere in the meantime (another window, a colleague's work arriving), your
  text is not saved over it; AQDA shows both and lets you choose.
- **A rewritten guide** — [Working together](https://github.com/tseidl/aqda/blob/main/docs/collaboration.md)
  explains the setup and what happens when work overlaps, with pictures.
- **After updating** — everyone who shares the project updates AQDA. A project that was
  shared is then an ordinary project with a note. One person clicks **Collaborate** on it
  and picks the same folder as before; the others open the project from **Shared projects
  available**. Their own earlier copy stays in the project list under its name with "(my
  earlier copy)", so work that had not reached the others is not lost; copy it over by hand
  if needed. Project files from 0.9 and older still open, as separate projects.

### Recordings and transcription
- **Recordings up to 200 MB, and a say in what happens to them** — the limit for recordings
  rises from 50 to 200 MB (an hour of interview as MP3 did not fit). A recording is stored
  inside the project and makes it larger, so AQDA now shows its size and, once it is
  transcribed, offers to **keep** it, **make it smaller** (speech quality, about 22 MB per
  hour) or **remove** it. Removing leaves the transcript with its times and speakers, your
  coded passages and memos untouched; playing and transcribing again are then no longer
  possible. The space is given back to the disk right away (also after deleting documents
  or a whole project), in small steps that do not hold up other work; on a nearly full
  disk, where that is not possible, AQDA says so. The first start after the update prepares
  the database for this once, which takes a few seconds for every gigabyte it holds.
  Making smaller needs the transcription extension and nothing else. See the transcription
  guide.
- **Transcription shows its progress and can be stopped** — while a recording is transcribed,
  AQDA shows what it is doing and how far it is (also after reloading the page, or when the
  transcription was started in another window), and **Stop** ends it without changing
  anything. The step that works out who speaks cannot be interrupted; Stop then takes effect
  when that step is done.
- **Long recordings open at once and play in Safari** — the player now fetches a recording
  piece by piece instead of receiving it whole with the document. A document with a
  recording opens immediately whatever its size, and jumping to a later minute works in
  every browser. Coding and writing memos on a transcript no longer read the recording.
- **Speaker and time in the exports** — in the CSV exports of coded segments and of
  statements, a coded passage of a transcript carries two more columns at the end: `speaker`,
  and `time`, the moment its paragraph begins in the recording. Scripts that read the files
  by column position are not affected; the columns are empty for other documents.
- **Downloaded Whisper models are marked** — the list of models says which ones are already
  on this computer and so work without an internet connection.

### Changed
- **AQDA now needs Python 3.11 or newer** (before: 3.10). With an older Python, `pipx upgrade
  aqda` keeps the version you have; install a current Python first, then
  `pipx reinstall aqda --python python3.13` (or whichever version you installed).

### Improvements
- **Closing AQDA** syncs shared projects before it says so, and names the projects whose
  latest changes could not be put in the shared folder.
- **Backups no longer make other saves wait** — the backup before a colleague's version is
  applied, or before a transcript is replaced, is a copy of the whole database and was made
  while everything else had to wait, which could take long with many recordings.
- **Importing many files at once** stores each document as soon as it is read, so a long PDF
  no longer holds up other saves; a file over the size limit is refused before it is loaded.
- **Moving a code is saved as one change** — dragging a code used to save every affected
  code separately, which could leave the order half saved after a failure.
- **Text files with Windows line endings** are stored with single line ends, so positions of
  coded passages count the same way as in other programs that read an exported project.
- **The analysis export (.json) explains its positions** and how a transcript's paragraphs
  (time and speaker) relate to the coded passages.

### Bug fixes
These came out of a second, general review of the whole application and its follow-up.

- **"Delete" in the document list could delete documents you no longer saw** — documents
  selected before a search or filter stayed selected and were deleted along with the visible
  ones. Deleting now acts only on the selected documents that are shown, and says how many
  more are selected but hidden.
- **The list of a passage's codes stayed open over another document**, where its Remove
  button acted on the document you had left.
- **"Delete permanently" could delete a project that was no longer in the Trash** — a Trash
  list left open in a second window still offered the button after the project had been
  restored and worked on elsewhere. Only a project that is in the Trash is deleted now.
- **Two windows moving codes under each other at the same moment** could leave both codes
  hanging on each other and gone from the code list. The second move is now refused.
- **A backup that was cut short** (the computer switched off while it was written) was
  counted as that day's backup. Backups now get their name only when complete and checked.
- **Tab-separated files could lose rows on import** — a cell beginning with a quotation mark
  swallowed the following rows into one document.
- **Memos**: an editor opened again right after saving could save the older text over the
  newer one; the text of a passage memo that could not be saved was lost (it is now kept in
  the Memos tab for copying); a memo title cut in the middle of an emoji could not be saved.
- **Collaboration**: exports made while a colleague's version arrived could lose all
  document variables. "Collaboration folder is unavailable" stayed after the folder was back.
- **Collaboration, rare cases**: a shared file that the cloud program replaced while AQDA
  read it is left for the next pass, and one colleague's unreadable file no longer keeps the
  others' work from arriving.
- **Deleting a document**: a memo linked only to a coded passage lost its link without the
  note that says which document and passage it was about. Deleting a very large number of
  documents at once (an imported table) could fail.
- **Importing a file with several projects**: choosing "Use incoming version" for one
  project dropped the question for the others.
- **Pressing Enter twice** in quick succession created a project, a code or a memo twice.
- **Switching between projects or documents**: going straight from one project to another
  (after choosing between two versions) kept the first project's filters and AI results; a
  half-filled variable or tag stayed open over the next document; the window of a passage's
  codes kept showing a coding that had been removed elsewhere. An open document is now
  loaded again when it was changed in another window (renamed, or given a new transcript).
- **A filter by a document variable** that no longer existed hid every document without
  showing why.
- **Memos, rare cases**: an unsaved edit that AQDA had kept was no longer offered after a
  colleague changed the same memo; deleting a memo a moment after typing in it left a kept
  edit behind. Kept edits of a project that is deleted for good are removed from the
  browser.
- **Small things**: a reference typed with @ in a memo could be inserted at the wrong place
  after moving the cursor; Enter in a coding field could clear the typed answer when the
  suggestions changed at that moment; Merge could be pressed while its preview was still
  loading; a document's character count counted an emoji twice.
- **Files that are not text** (for example `.ods`, `.mp4`, or an AQDA project file dropped
  among the documents) were imported as pages of unreadable characters; they are refused
  with a hint. In an import of several files, one that cannot be saved no longer ends the
  import; it is listed with the reason.
- **REFI-QDA export** failed for a project that came from a file with missing values, and
  gave older browsers a file name of only ".qdpx" for a project name without Latin letters.
- **The analysis export (.json) contained full transcripts** although it says that documents
  come without their text.
- **Model runs**: the example program sent image documents to the model service as encoded
  image data; images and untranscribed recordings are now left out. A run that ended by an
  error was marked finished; a quote could be placed wrongly when its context ended inside
  an accented letter; merging a run's "Proposed by …" code into one of your codes hid that
  code from later runs; counts of coded segments in the list of runs were off.
- **AI tools**: an Ollama address with a slash at the end broke every AI tool while the
  status looked fine. A document excluded from AI, or deleted, while a search was running
  could still appear among the suggestions; a document deleted during a search could make
  the passages of other documents vanish from the results; in texts without sentence marks a
  suggested passage could grow to the whole document; a cancelled search could switch off
  the progress display of the next one; an empty result now says so instead of showing
  nothing; and a timeout of the embedding model has a readable message. Cancel in the AI
  tab no longer stops a Summarize Theme that is running in the Codes tab, and the two no
  longer show each other's progress.
- **Coding fields**: an answer on a removed coding could block changing a field's kind for
  good.
- **Spreadsheets**: chart sheets no longer break the import; empty rows above the header
  are skipped; the import dialog could lock itself.
- **Empty files** (typically cloud placeholders that are not downloaded) are refused with a
  hint instead of being imported as broken recordings or pictures.
- **Transcription** (follow-ups to 0.9.1): the question "Transcribe again" could appear on
  a recording opened in the meantime; typing on in a speaker's name while it was being saved
  could be wiped.

A third review, of the whole application with two windows or two computers in mind, found
these:

- **Two windows on the same memo could overwrite each other** — a window still showing an
  older text saved it back together with its own change. The editor now sends only what
  was changed in it. If the same part was changed in both, the later edit is not saved over
  the earlier one: the memo is shown as it is, with your edit above it to restore or discard.
- **Close AQDA could lose what you were just typing** — a memo typed in the popup on a
  passage, or a memo or code definition whose save was still waiting for a pause, was not
  sent before AQDA stopped, while the closing page said everything was saved. Closing now
  saves these first and tells you if something could not be saved.
- **Deleting a document could lose a memo saved in the same moment** from another window,
  or write an older text over an edit to one.
- **A memo on a passage could land on other words** when the recording had been transcribed
  again in another window. It is now refused, and its text is kept in the Memos tab.
- **A document excluded from AI features during a model run could still be sent** by the
  example program, which went by the list it had read at the start. It now looks before
  every document, and AQDA's own search stops sending a document excluded while it runs.
- **Two windows choosing "Exclude documents" could undo each other's choice.**
- **Shared projects**: a file in the shared folder that holds several projects is no longer
  taken in.
- **A window could stay on old contents** after a colleague's version with the same
  revision number replaced the project in another window.
- **Importing a damaged project file could turn model codings into hand codings** — a file
  in which a coding refers to a run that is missing is now refused as damaged.
- **Importing a copy of the database** (a backup) that holds work done after the project's
  last saved version was reported as "already imported" or "local project is newer".
- **Deleting a code could also delete a code you had restored** from under one of its
  trashed child codes; deletion now follows the tree as it is shown.
- **Merging codes could drop the note that a coding was accepted from a model run.** The
  backup made before a merge is taken again if something was saved in between.
- **Confirmations before deleting a document or a coding field** did not count codings in
  the code trash or of a removed model run, which are deleted for good as well.
- **Renaming a coding field in one window could erase its answer** in a coding being edited
  in another.
- **REFI-QDA export** gave codings without a recorded coder to whoever exported. They now
  belong to a user named "Unknown coder".
- **Positions of very old codings** (made before 0.3) after an emoji could be converted to
  the wrong one of two equal words and marked as verified; such codings are now flagged for
  a look.
- **Spreadsheets** with a stray entry far to the right or far below the data could use up
  the computer's memory; a table of more than 20 million cells is refused with a hint.
- **Searching while another save was under way** could make AQDA stand still for seconds.
- **A full disk** could leave a part of an imported project or of a recording behind in the
  temporary folder.

### Security
- **Project files from outside are checked more strictly** — a file with database views or
  triggers is refused, codes whose parents form a loop are imported at the top level, and a
  picture or recording is only loaded from inside the project file.
- **The development server's address is no longer trusted in an installed AQDA.**
- **Links and special files in a shared folder are not opened** as project files, and AQDA
  no longer writes its test file for a new collaboration location under a fixed name.

## 0.9.1

Fixes for the transcription and code-finding features of 0.9.0, found in a review on the day
of its release. If you installed 0.9.0, please update.

### Bug fixes
- **A second transcription could remove coded passages** — if a recording was transcribed
  twice at the same time (for example after reloading the page during a long transcription),
  the one that finished later replaced the transcript and removed what had been coded on it
  in the meantime. A recording that is being transcribed can no longer be started again, and
  a finished transcript never replaces an existing one unless you asked for that.
- **"Transcribe again" removed codings in the code trash without saying so** — passages whose
  code was in the trash (or whose model run was removed) could still be restored, but a new
  transcript deleted them for good, without a backup, while the confirmation said "Nothing is
  coded". They are now counted in the confirmation, and a backup is made.
- **Short interjections went to the wrong speaker** — a very short sentence ("Mhm.") inside a
  long turn could be given to another speaker.
- **Times beside a transcript sat half a line too high in Safari.**
- **Renaming two speakers in quick succession** (Tab from one field to the next) could undo
  the first name.
- **The Whisper model shown was not always the one used** — the model picked above the
  Transcribe button now goes along with the transcription itself.
- **New codes made while coding a passage were always violet** — they now get the next colour
  of your colour scheme, like codes made in the Codes tab. Pressing Enter twice no longer
  makes two codes, and a name typed for one passage is no longer offered for the next.
- **"Transcribe again" failed on a transcript with speakers** when the installation lacks the
  part that finds speaker turns; it now transcribes without them.
- **Moving a code next to one whose parent is in the trash failed.**
- **The box for finding codes could disappear** while still filtering the list.
- **Choices and messages carried over** from one recording to the next one opened.
- **The analysis export (.json) held a transcript's times and speakers as text** instead of
  as data.

### Improvements
- **The models for speaker turns are downloaded before Whisper starts**, so a missing internet
  connection is noticed at once and not after a long transcription.
- **Recordings are transcribed one at a time**; a second one waits its turn.
- **A shared project is not updated from a collaborator while one of its recordings is being
  transcribed**; the exchange continues on its own afterwards.
- **Finding codes ignores accents** — typing "arger" finds "Ärger".

## 0.9.0

### New features
- **Transcripts with speakers and times** — say how many people speak in a recording and the
  transcript gets one paragraph per speaker turn. Every paragraph shows when it starts; a
  click plays the recording from there, and the player stays in view while you scroll. Name
  the speakers ("Interviewer", "Respondent") under the player: the names sit beside the text,
  so renaming never moves a coded passage. Finding the speakers also runs on your own
  computer, without an account or key. See the new guide
  [Transcribing recordings](https://github.com/tseidl/aqda/blob/main/docs/transcription.md).
- **Choice of Whisper model** — above the Transcribe button and in Settings: `tiny`, `base`
  (still the default), `small`, `medium`, `large-v3-turbo` and `large-v3`. Until now every
  recording was transcribed with `base`, which makes many mistakes outside English.
- **Transcribe again** — a recording can get a new transcript, for example with a larger model.
  AQDA says how many coded passages on the old transcript will be removed, asks first, makes
  a backup, and keeps memos on passages with a note quoting the passage.
- **Finding codes** — the Codes tab has a "Find a code…" box and an A–Z button (a view; your
  own order is kept). In the window for coding a passage, the box for narrowing the list is
  always there; Enter applies the first match, and if nothing matches, the typed text becomes
  the name of a new code.

### Improvements
- **One order for codes everywhere** — the window for coding a passage and the code dropdowns
  list codes as the Codes tab does, child codes indented under their parent. Names are sorted
  without regard to capital letters or accents ("Ärger" next to "anger", not after "Zorn").
- **A new code goes to the end of a hand-made order** — instead of somewhere near the top.
- **Clear messages when transcription fails** — including what to do about it.

### Bug fixes
- **Transcription failed on fresh installations** — since the end of September 2026, installing
  the audio extension brought an audio library (PyAV 19) that the transcription cannot work
  with, so every transcription failed without a clear message. The extension now installs a
  version that works. To repair an existing installation, run
  `pipx runpip aqda install "av<19"` and start AQDA again.
- **Pressing Enter in the empty filter of the coding window no longer applies the first code
  in the list.**

### Updating
- To get speaker turns in an installation that already has the audio extension, run
  `pipx runpip aqda install sherpa-onnx` once and start AQDA again.
- Collaborators on 0.8.0 or older can open projects from 0.9.0, but their AQDA drops the times
  and speakers of transcripts when it passes a project on; the text and codings are kept.

## 0.8.0

### New features
- **Model runs (advanced)** — for developing codes inductively with the help of language
  models: a program on your computer can let one or several models suggest codes and passages
  through AQDA's local interface. This works without any codes to start from, and each model's
  proposals are kept apart. The suggestions sit in the text for you to work through.
  The program sends verbatim quotes with a code; AQDA finds each quote in the document itself
  and refuses, with a reason, any quote it cannot place exactly once. All codings of one pass
  form a run that records the model, the instructions, the codebook, the documents read, and
  the refused quotes. Model codings are shown with a dashed underline and the name of their
  run. **Accept** makes a model coding your own; it then stays when the run is removed and
  remembers which run suggested it. A run can be removed and restored as a whole under
  **AI → Model runs**, which appears once a project has a run. An example program ships with
  AQDA (`python -m aqda.examples.model_coding`); see
  [docs/model-runs.md](https://github.com/tseidl/aqda/blob/main/docs/model-runs.md).
- **Show or hide coders** — **Coders** in the document toolbar shows or hides the codings of
  each coder and each model run, for example to code a document yourself before looking at
  what a model did. The button says so while anything is hidden.
- **Color-blind-safe code colors** — an additional color scheme for new codes, **Color-blind
  safe**, whose eight colors stay distinguishable with the common forms of color blindness.
  Choose it under **Settings**; the default scheme is unchanged.
- **Merge codes** — fold one code into another from the code tree. Coded segments, memos, and
  child codes move over; exact duplicates are dropped; a differing definition is kept as a
  memo. AQDA makes a backup first, because a merge cannot be undone inside AQDA.
- **Coding fields** — optional questions answered each time a code is applied (yes / no, whole
  number, or text with suggestions from earlier answers), defined per project under
  **Codes → Fields**. One passage can carry the same code several times with different
  answers, for example for two speakers.
- **Statements export** — a CSV with one row per coded segment: document, code and its path,
  coder, model run, the run an accepted coding came from, passage, and one column per
  document variable and coding field.

### Improvements
- **The same code can be applied to a passage by different coders** — before, AQDA refused a
  code that anyone had already applied to exactly that passage.
- **Projects from a newer AQDA are refused instead of imported incompletely** — and a project
  that uses model runs or coding fields is not replaced by a version from a collaborator whose
  AQDA is too old to keep them; AQDA says that the collaborator needs to update. Collaborators
  still on 0.7.0 or older cannot be warned by their own AQDA, so update together before using
  model runs or coding fields in a shared project.
- **Shared projects wait for a model run** — while a run is in progress, AQDA neither sends nor
  applies collaborators' changes for that project, and says so.
- **Code Suggest and the definition generator use hand codings only** — codings from model
  runs do not serve as examples there.
- **Summaries and definitions are plain text** — a theme summary no longer shows asterisks
  and other formatting marks, and it no longer refers to "Passage 3": the model now sees each
  passage with the name of its document and is asked to quote a few words or name the document
  instead. Generated definitions and the descriptions in Hierarchy Suggest are cleaned in the
  same way. A summary also gets more room in the Codes tab and can be closed.
- **Passages with a memo are marked in the text** — a dotted underline shows that a passage
  has a memo. Click the passage and then the memo's title to open it.
- **The `@` list in memos works with the keyboard** — the arrow keys move through the list,
  Enter or Tab inserts the highlighted entry, and Escape closes the list.
- **Collaborator references are named as such** — a new reference project is called
  "… (collaborator reference from Ben, 2026-11-13)" instead of "conflicting copy", like its
  badge and the documentation. Existing projects keep their names.
- **Settings say what the backups are** — the count under Collaboration is now labelled
  **Backups** and lists daily backups and backups made before collaborator updates
  separately. Before, a new installation showed "Safety backups: 1" for its first daily backup.
- **The language model setting names its uses** — definitions, summaries, and grouping
  suggestions (it mentioned a chat that does not exist).

### Bug fixes
- **Topic Search passages could start in the middle of a word** — passages now begin and end
  with whole sentences where possible, otherwise with whole words. Documents are embedded
  again on the next AI run, so the first search after updating takes longer.

## 0.7.0

### Improvements
- **Model answers show what is happening** — summaries, definitions, and hierarchy suggestions
  now show a moving bar with the current stage (waiting for the model, reasoning, writing),
  the time so far, and the words written. Answers are read as they are written, so a long
  answer is no longer cut off after two minutes; AQDA only gives up after ten minutes of
  silence and then says so. Cancel now stops the model itself, at once. When Ollama refuses
  a request (unknown model, no reasoning support), its own explanation is shown.
- **Where the time went** — each answer ends with a line such as "Took 0:40: loading the
  model 0:02, reading the passages 0:06, writing 0:33", so a slow start can be told from
  long reading or long writing.
- **Summaries are at most 300 words** — Summarize Theme used to write 600 to 1,400 words,
  and writing is what takes the time; a summary now arrives in less than half the time.
- **Models stay loaded for 30 minutes** — Ollama unloads a model five minutes after its last
  use; AQDA now asks it to keep the model, so coding between two AI tasks no longer means
  waiting for the model to load again.
- **Warning when a model is too large for the computer** — if Ollama has to split a model
  between graphics memory and the processor, the AI panel says so and suggests a smaller
  model, because such a model answers many times more slowly.
- **Thinking mode says when it produced no answer** — a model can use its whole answer length
  for reasoning; AQDA now reports that instead of showing an empty answer.
- **AI results stay when you visit another tab** — suggestions, a generated definition, or a
  hierarchy suggestion are still there when you return from the Codes or Docs tab, and a
  running task keeps running. While a task runs the other tools are greyed out and the panel
  says to cancel it first.
- **Searching after a collaborator's update is fast again** — embeddings of documents whose
  text did not change are kept when a collaborator's version arrives (before: the whole
  project was embedded again).
- **Faster first search over many short documents** — passages from several documents share
  one request to the embedding model, which matters for imported spreadsheet rows.
- **Faster document list in projects with audio** — the list no longer reads every recording.
- **Font size and the Variables panel are remembered** across documents and reloads.
- **Stop sharing when the shared folder is gone** — if the collaboration folder no longer
  exists, AQDA asks whether to stop sharing (or delete the project) anyway instead of refusing.

### Bug fixes
- **A variable could be saved to the wrong document** — after editing a variable, the field
  kept the typed value when another document was opened, and clicking into it saved that
  value to the other document. Check variables you edited while switching between documents.
- **Hierarchy Suggest could end in "Something went wrong"** — a model answer in a slightly
  different format replaced the whole app with the error screen; such answers are now read
  where possible and reported as unreadable otherwise.
- **Importing a file that is not an AQDA project** now explains what is expected instead of
  failing with a server error.
- **Spreadsheets with very long cells** (a whole interview or report in one cell, above
  131,072 characters) can be imported.
- **The analysis export (.json) no longer contains folder paths** of the collaboration
  folder on your computer.

## 0.6.0

### New features
- **Import spreadsheets** — importing a single `.csv`, `.tsv`, or `.xlsx` file opens a table
  import: each row becomes a document, you choose the column with the text to code and
  (optionally) the column that names the documents, and the other columns become document
  variables. Semicolon-separated CSV files (common in German Excel) are recognized; for Excel
  files you can choose the sheet. Rows directly below the column names can be skipped; for a
  Qualtrics export, AQDA recognizes its two extra header rows (question wording and import
  IDs) and skips them by default. Rows without text are skipped and counted. Spreadsheets in
  a multi-file import are skipped with a note to import them on their own.

### Improvements
- **Skipped files are listed in full** — when a multi-file import skips files, the Docs
  panel now lists every skipped file with its reason until dismissed (before: the first three).
  Files that arrive empty come with a hint that online-only cloud files (Dropbox, Google
  Drive) must be made available offline first.
- **Passage memos** — the cursor starts in the note instead of the optional title, and a memo
  you have typed is saved when you click elsewhere, select another passage, or switch
  documents. Only Cancel or the close button discard it.

### Bug fixes
- **The text no longer jumps when the coding popup opens** — in projects with more than eight
  codes, the popup's filter box scrolled the document whenever the popup opened partly out of
  view (typically for a passage a few lines below the top of the window). The popup now opens
  on the side of the passage where it fits, and its fields take focus without scrolling.
- **The passage being coded stays marked** — the selection highlight disappeared once the
  popup's filter or memo field took focus; the passage now stays marked until the popup closes.
- **Passage highlights stay on their document** — after opening a passage from an AI result,
  a memo, or the Segments tab, its grey highlight was also drawn on the next document opened,
  at the same positions, and its 4-second fade restarted whenever the screen updated.
- **Switching documents closes the coding popup** — it stayed open on the new document, and
  choosing a code there would have coded the new document at the old document's positions.

## 0.5.0

### New features
- **Restore deleted codes** — *Deleted codes* at the bottom of the code list shows each
  deletion with its child codes and coded segments; **Restore** brings back exactly what that
  deletion removed. The server side already existed but had no place in the interface.
- **Exclude documents from AI features** — *Exclude documents…* in the AI panel replaces the
  per-document "Reference" flag. Excluded documents, such as interview guides, instructions,
  or files collecting example quotes, are ignored by every AI feature: they are not searched,
  and their coded segments no longer feed Code Suggest examples, summaries, definitions,
  Hierarchy Suggest, or the Consistency Check. Existing "Reference" marks carry over.

### Bug fixes
- **Audio transcripts can be coded by hand** — selecting transcript text never opened the
  coding popup, and clicking a coded transcript passage showed nothing.
- **Collaborator updates no longer strand the open document** — when a collaborator's
  version arrived, the open document kept showing but lost its highlights, and new codings on
  it failed. The open document, code, and memo now follow the update or close if removed.
- **Summaries and definitions report the passages they send** — AQDA now sets the model's
  context window and answer length explicitly, and sends only as many passages as fit by a
  deliberately generous length estimate. When a code has more, a selection spread over all its
  passages is sent and the result says, for example, "Based on 34 of 120 coded segments".
  Previously Ollama could silently drop passages, and definitions used an arbitrary 50.
  Hierarchy Suggest says when it left out example passages or codes of a long codebook. An
  answer that stops at the length limit is marked as possibly incomplete.
- **Deleting a document keeps its memos** — memos linked to the document are no longer
  deleted with it. Each kept memo starts with a note naming the deleted document and the date,
  and quoting the passage for memos about a passage; a memo also linked to a code stays linked
  to that code. The confirmation states how many coded segments will be lost and that
  documents cannot be restored.
- **Selecting whole lines works** — triple-click and selections that start or end outside
  the text now open the coding popup; surrounding spaces and line breaks are left out of the
  coded passage.
- **Find in document** highlights the right text in documents containing a capital "İ".
- **AI errors show the actual reason** — any message containing "400" used to appear as
  "No model configured".
- **Memo edits are not lost silently** — memo saves and deletions happen strictly in order,
  an edit still waiting is sent when you leave the memo, and an edit the server rejects (for
  example, after a collaborator's version replaced the memo) is kept in this browser, also
  across a reload: the memo offers to restore it (showing what would be restored), and the
  memo list offers it for copying until it is saved or discarded.
- Creating a code from the selection popup reports failures instead of doing nothing.

### Improvements
- Topic Search and Code Suggest compute similarities off the server's main loop, so the rest
  of AQDA stays responsive during searches on large projects.
- Settings explains that an Ollama address on another machine sends passages to it.
- Removed the unused `/api/codings/audit` endpoint; the Segments panel already flags
  segments whose position was repaired.

## 0.4.1

### Bug fixes

- Word import reads one text-bearing alternative per `AlternateContent` block, avoiding
  duplicated text, and retains fallback text when the preferred choice contains only graphics.
- AI searches and consistency checks report failed or incomplete embedding batches instead
  of silently returning partial results. Successful checks use all requested segments.

## 0.4.0

### New features
- **Word documents** — `.docx` files import as plain text (paragraphs preserved, formatting
  dropped). Other office formats (`.doc`, `.rtf`, `.odt`, spreadsheets, presentations) are
  refused with a clear message instead of being imported as garbage.
- **Richer REFI-QDA export** — `.qdpx` now carries document variables (as REFI variables on
  each source) and memos linked to their code, coded passage, passage (as a selection of its
  own), or document; project memos are linked to the project. Empty projects export without
  schema-invalid empty containers. Validated against the official REFI-QDA XSD.
- **Filter box in the apply-code popup** — with more than eight codes, typing narrows the
  list and Enter applies the first match.
- **Paragraph-aware chunking (optional)** — Settings › Text Chunking can keep AI search
  chunks within one line (one paragraph or speaker turn), with a warning about formats that
  break every line.

### Bug fixes
- **`aqda --port` works again** — the same-origin check followed a fixed port list, so on
  any other port the browser's own requests were rejected as cross-site and nothing could
  be saved. The check now follows the port AQDA runs on.
- **Consistency Check now finds outliers** — its fixed similarity threshold never fired with
  real embedding models (even unrelated text scores above it). Outliers are now flagged
  relative to each code: more than 1.5 standard deviations below the code's mean, with a
  minimum gap, for codes with at least four segments; codes with fewer say so instead of
  reporting "consistent".
- **Code Suggest never proposes an already-coded passage** — suggestions are now checked
  against existing codings and de-duplicated *after* snapping to sentence boundaries, applying
  one removes overlapping suggestions from the list, and results stay bound to the code they
  were produced for even if the selector changes afterwards.
- **Restored codes no longer vanish from exports** — a code restored while its former parent
  is still in the trash (or a code caught in a parent cycle in imported data) is exported as
  a top-level code instead of being dropped together with its codings.
- **Typing a code definition no longer loses keystrokes** when an autosave completes
  mid-sentence; edits arriving from elsewhere are still picked up while the draft is untouched.
- **Topic Search no longer silently narrows to a code** selected earlier in another AI mode.
- **Project dates** are read as UTC (Safari showed "Invalid Date", Chrome shifted them by the
  local timezone); a missing date no longer breaks the project list.
- **Cross-site image or iframe loads** can no longer trigger snapshot exports; browsers'
  `Sec-Fetch-Site` header is honoured for every request method.
- A malformed `Host` port now returns a clear 400 instead of a server error.

### Improvements
- **Collaboration backups are pruned** — the full-database backup taken before a
  collaborator's version replaces local data used to accumulate without limit; the ten newest
  are kept by default (Settings › Collaboration).
- **Cancel in the AI panel stops the server too** — embedding halts after the current batch
  and already-embedded chunks stay cached.
- **The same code cannot be applied twice to exactly the same passage**; different codes on
  one passage remain possible as before.
- Large documents stay responsive: coding offsets, find matches, and selections no longer
  re-scan the whole text per conversion.
- Building a collaboration snapshot runs off the event loop, so background publishing of
  large (audio) projects no longer freezes the UI.
- Error messages show the server's explanation instead of a raw JSON body.
- The fresh-database schema version is derived from the migration table.

### Removed
- **AI Analyze** (free-form LLM interpretation of a selected passage) — the one feature where
  the model produced the analysis itself rather than reflecting on the researcher's coding.
- The `--host` flag: AQDA is localhost-only by design, and the flag could not work anyway.
- Unused API endpoints (`negative-cases`, `embedding-status`, `analyze`).

## 0.3.2

### New features
- **Filter documents by variables** — the Docs panel's filter controls now offer one
  dropdown per document variable (with per-value counts); active filters combine, the
  funnel icon turns indigo while any filter is active, and a one-click reset clears them.
  Variables with more than 25 distinct values (IDs, dates) are not offered as filters.

## 0.3.1

- **First release on PyPI** — `pipx install aqda` works from here on. Adds the command-line
  options `--help`, `--version`, `--host`, `--port`, and `--no-browser`, the MIT license file,
  and a packaging fix.

## 0.3.0

### New features
- **Safer turn-based collaboration** — `.aqda` files now carry stable project lineage and
  snapshot ancestry. A clean local project fast-forwards from a collaborator's newer
  snapshot after an automatic database backup; divergent edits are never overwritten and
  can be kept as a clearly named conflicting copy.
- **Automatic shared-folder collaboration** — save multiple Google Drive, Dropbox, OneDrive,
  university-cloud, or ordinary folders and choose the appropriate team location for each
  project. AQDA works from a hidden local cache, publishes immutable snapshots in the
  background, pulls collaborators' changes, and automatically keeps both versions when work
  diverges.
- **Safe Close AQDA button** — performs a final shared-project sync and graceful shutdown;
  pressing Ctrl+C once remains the terminal equivalent.

### Improvements
- Project activity now advances a revision and updates the project modification time.
- `.aqda` round-trips preserve memo-to-coding links.
- Canonical Unicode code-point offsets, server-side span validation, and automatic repair
  of legacy codings prevent find-bar and emoji-related annotation drift.
- Parent-code deletion now warns about impact, moves the complete subtree to trash, and
  restores only the codes/codings deleted by that exact operation.
- Verified pre-migration and rolling daily backups are stored in `~/.aqda/backups/`.
- JSON analysis exports include document variables; XML exports avoid double escaping;
  Unicode project filenames use standards-compliant download headers.
- Embedding cache keys include chunk content and stale rows are invalidated automatically.
- Unknown `/api` routes now return a JSON 404 instead of the frontend HTML.
- Concurrent collaboration branches now stay in one local reference project that follows
  later remote snapshots instead of multiplying projects and shared folders.
- Collaborator-reference projects now offer an explicit resolution choice: keep the current
  shared branch, or switch after creating both a full backup and a named local archive.
- Background sync recovers from transient database errors and reports its health in the UI;
  state-changing localhost API requests reject cross-site browser origins.
- Stopping collaboration removes this computer's writer snapshot, and unchanged manual
  `.aqda` exports reuse their existing snapshot node instead of growing history indefinitely.
- Existing local copies can be connected to a shared project without duplication. If the
  local copy has additional work, AQDA explicitly asks whether to publish it or use the shared
  version after a safety backup.
- Collaboration Settings now confirms when a folder is active and explains that standalone
  `.aqda` files are import/archive files until a project is placed into collaboration.
- Pausing and resuming collaboration reuses the project's existing managed folder instead of
  creating numbered `(2)`, `(3)`, and later duplicates.
- Re-importing a project no longer adds a numeric suffix merely because an older project with
  that name remains in Trash.
- Projects can now be renamed directly from the project header. Shared projects keep their
  stable managed folder while publishing the new display name in subsequent snapshots.
- Collaboration Settings remembers multiple locations, and the **Collaborate** button offers
  a clear per-project choice between saved team folders or a new shared folder.
- Connecting an existing project now asks before acting for both newer and genuinely divergent
  local work. Users can adopt the shared version after a verified backup or explicitly keep
  both branches for comparison; AQDA never silently publishes the divergent branch.
- Localhost Host validation also protects read requests from DNS rebinding, contradictory
  attempts to move an already linked project return an error, and shared `project.json`
  metadata is replaced atomically.

## 0.2.0

### New features
- **Find in document** — Press Cmd/Ctrl+F while viewing a document to search its text, step through matches (Enter / Shift+Enter), and jump to each hit.
- **Filter coded segments by coder** — The Segments browser gains a coder filter (shown once codings carry coder attribution), and each segment now displays its coder.
- **Coder column in CSV export** — Coded-segment CSV exports now include a `coder` column (the JSON export already carried it).

### Bug fixes
- **Exports no longer include trashed codes/codings** — REFI-QDA (.qdpx), codebook (.qdc), CSV, and JSON exports now exclude soft-deleted items. The standalone .aqda backup still preserves them for exact round-tripping.
- **Fixed a hang in AI search** — The text chunker could loop forever with certain chunk-size/overlap settings; it now always makes forward progress.
- **Hardened the local file server** — The SPA route no longer serves files outside the app directory via crafted `..` paths.
- **Transcription and PDF import no longer freeze the app** — Whisper transcription and PDF text extraction run off the event loop, so the rest of the UI stays responsive.
- **Removing a coding is now recoverable** — Deleting a single coding soft-deletes it (consistent with code deletion) instead of removing it permanently.
- **Bulk import is more robust** — An unreadable or empty file is now reported as skipped instead of silently vanishing or aborting the whole batch.
- **Correct character count for audio/images** — Audio documents show the transcript length; images no longer show a meaningless base64 length.
- **Safer migrations** — A genuinely failing schema migration now surfaces instead of being silently swallowed.

## 0.1.2

- **Reference documents** — Mark documents as reference material to exclude them from AI search and code suggestions.
- **Code drag-and-drop** — Reorganize the code hierarchy by dragging codes within the tree.
- **Coder attribution** — Record a coder identity (Settings) that is stamped on codings and exported to REFI-QDA.
- **@-mentions** — Reference codes and memos with `@` in definitions and memos, with clickable jump-to links.
- **Audio search** — Transcribed audio is included in AI similarity search.

## 0.1.1

- **Improved bulk document import** — Importing large numbers of files (100+) no longer times out or silently fails. Uploads are now batched with a progress indicator.
- **Bulk delete documents** — Select multiple documents and delete them at once via the checkbox icon in the document list controls.
- **Parse variables from filenames** — Re-parse filename variables for already-imported documents (filter panel → "Parse variables from filenames").
- **Fixed sidebar resize handle** — The drag handle no longer overlaps the scroll area.

## 0.1.0

- Initial release
