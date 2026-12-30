# Your first project

This page walks through a first project: adding documents, coding them, organizing the codes,
and exporting the result. It assumes AQDA is installed and running; see the
[README](../README.md) for installation.

AQDA saves every change as you work. There is no save button.

![The workspace: documents on the left, the open document with its coded passages on the right](images/workspace.png)

## 1. Create a project and add documents

On the start page, click **New Project**. In the **Docs** tab, click **+** (or **Import** at the
top) to add files:

- text (`.txt`) and PDF documents
- Word (`.docx`), as plain text. Tracked changes are read as accepted, as in Word's *Simple
  Markup* view. Formatting, footnotes and comments are left out; if a file has any tracked
  changes, footnotes or comments, AQDA says so after the import.
- images (JPG, PNG, GIF, WebP), which can be viewed but not coded
- audio (MP3, WAV, M4A). AQDA can transcribe recordings on your computer, with speaker turns
  and times; see [Transcribing recordings](transcription.md). A recording is stored inside
  the project and makes it larger; once transcribed it can be made smaller or removed.
- a spreadsheet (`.csv`, `.tsv`, or `.xlsx`), which becomes one document per row. Choose the
  column with the text to code; the other columns become document variables.

**Document variables and tags.** Open **Variables** in a document's header to add metadata
such as author, date, or source. A short tag (for example `INT`) is shown next to the document
in the sidebar.

**Variables from filenames.** If your files follow a naming convention, AQDA can read
variables from the filename on import. In **Settings → Filename Variable Parsing**, set a
pattern with named groups. For files like `2025-03-10_guardian_from-border-crackdown.txt`:

```
(?P<date>\d{4}-\d{2}-\d{2})_(?P<source>[^_]+)_(?P<title>.+)
```

This extracts `date`, `source`, and `title` as document variables when you import. For
documents imported earlier, use **Parse variables from filenames** in the filter panel of the
**Docs** tab. Where a variable already has another value than the filename says, AQDA asks
before it replaces it.

**The order of the list.** Documents are listed by name, "Interview 2" before "Interview 10".
Under the funnel icon in the **Docs** tab you can sort them by the last change, by type, or by
any variable, for example by date or by organization, with a heading for each value. AQDA
remembers the order for each project.

**Going through documents.** The arrows before a document's name, or the keys ← and →, open
the previous and the next document in the list as you have searched, filtered and sorted it.
The pin at the top of a panel moves the panel to the right of the text, where it stays open:
for example your codes, while you go through the documents on the left.

## 2. Code

Select a passage with the mouse. A small window opens with your codes, in the same order as
in the Codes tab. Pick a code, or type a few letters to narrow the list and press Enter to
apply the first match. If no code has that name yet, the typed text becomes the name of a new
code. **Add memo** attaches a note to the passage instead.

![Selecting a passage opens the list of codes](images/coding-popup.png)

A coded passage has the color of its code behind it, and every code has a line of its own, in
its color, under the words it is applied to. Where passages overlap, their lines run below each
other, so you can see where each one begins and ends; the color behind the text is then that of
the shorter passage. Three lines fit; further codes share a grey one. Point at a passage to see
the names of all its codes. For a quieter page, choose a grey background in
**Settings → Coded Passages**.

![Three overlapping codes, each with a line of its own; after a click on a passage, a small window lists its codes](images/overlapping-codes.png)

Click a coded passage to see which codes it carries or to remove one. **Undo**, in the
message that follows, brings the coding back as it was.

**Your name as coder.** Set your name in **Settings → Coder Identity** before you start. Each
coding records who made it, so that colleagues show up as distinct coders in the Segments
browser and in exports. Several coders can apply the same code to the same passage.
**Coders** in the document toolbar shows or hides each coder's codings, for example to code a
document before looking at a colleague's version.

**Coding fields (optional): details that differ from passage to passage.** A code says what
a passage is about. Sometimes you also want to note something about each single passage that
the code does not say: who makes the claim, whom it blames, whether the speaker agrees or
objects. With codes alone you would need one code for every combination ("Job insecurity /
management blamed", "Job insecurity / politicians blamed", …), and the list of codes grows
out of hand. A coding field keeps the code as it is and adds the detail beside it.

Define fields under **Codes → Fields**: give each a name and say whether the answer is
yes / no, a whole number, or text. From then on, the window for coding a passage shows the
fields after you pick a code. Text fields suggest your earlier answers, so that the same
actor is spelled the same way every time. A field can be left unanswered.

![After picking a code, the window shows the project's two fields: who is held responsible, and whether the speaker talks from own experience](images/coding-fields.png)

One passage can carry the same code several times with different answers, for example when
two people in a newspaper article take opposite sides on the same claim. The Statements
export (see below) has one row per coded passage and one column per field.

An example is discourse network analysis. A statement there is an actor, a claim, and
whether the actor agrees. Code the claim, and add a text field for the actor and a yes / no
field for agreement. The Statements export then holds the table from which a discourse
network is built, for example in R. AQDA does not compute the network itself.

## 3. Organize your codes

The **Codes** tab shows the code tree.

![The code tree with a definition](images/codes.png)

- **Hierarchy.** Drag codes onto each other to build parent and child codes, or drag them to
  reorder.
- **Finding a code.** Type into **Find a code** above the list to see only the codes that
  contain the text, together with their parent codes. The **A–Z** button sorts the codes by
  name; click it again to return to your own order, which is kept.
- **Definitions.** Click a code and write its definition below the tree.
- **Its passages.** Next to the name of the code you clicked stands how many segments it has;
  click that number to read them in the **Segments** tab.
- **Merge.** Fold one code into another when they mean the same. Its coded segments, memos,
  and child codes move over; exact duplicates are dropped; a differing definition is kept as a
  memo. A merge cannot be undone inside AQDA, so AQDA makes a backup first.
- **Delete.** A deleted code goes to *Deleted codes* at the bottom of the list. It can be
  restored together with its child codes and coded segments.

## 4. Write memos

The **Memos** tab holds your analytical notes for the project or a document. A memo attached
to a passage (with **Add memo** while coding) lets you jump back to that passage.
In the document, a passage with a memo has a dotted underline; click it to open the memo.
Type `@` in a memo to refer to a code or another memo (choose from the list with the arrow keys
and Enter, or with the mouse); click the reference to jump to it. That is also the way to
keep notes about a code: its definition says when to apply it, a memo with an `@` reference
can record how it changed and why.

![A memo attached to a passage: the link back to the passage, which is highlighted in the document and has a dotted underline, and an @ reference to a code](images/memo-passage.png)

## 5. Read across documents

The **Segments** tab lists every coded passage, filtered by code or coder. Click one to jump
to it in its document, or remove it directly from the list.

![Coded segments across documents](images/segments.png)

## 6. Export

**Export** (top right) offers:

- **Codings (.csv)** and **Statements (.csv)** for analysis in R, Excel, or elsewhere. The
  Statements table has one row per coded segment with its document variables, coding fields,
  and coder. For passages of transcribed recordings both tables also say who speaks and when.
- **REFI-QDA (.qdpx)** to continue in MAXQDA, ATLAS.ti, or NVivo, and **Codebook (.qdc)** for
  the code tree alone.
- **Analysis Data (.json)** for R, Python, or custom processing.
- **Save a copy to send (.aqda)** to archive the project or move it to another computer, where
  **Import Project** on the start page opens it.

## Next steps

- [AI tools](ai-tools.md): let a local model search your documents and question your coding.
- [Working together](collaboration.md): share the project with colleagues through a shared
  folder.
