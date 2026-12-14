# Working together

Several researchers can work on the same AQDA project, each on their own computer. You put
the project into a folder that all of you share through Dropbox, Google Drive, OneDrive or
your university cloud. From then on you simply work. AQDA carries everyone's codings, codes
and memos to the others and puts them together.

![Two computers and a shared folder between them: each AQDA saves its researcher's work to the folder and reads the other's](images/collab-how-it-works.png)

You do not save, send or merge anything yourselves. If two of you work at the same moment,
or someone works on a train without internet, nothing is lost: when the computers reach the
folder again, the work of both is in the project.

## What each of you needs

- **AQDA, in the same version.** Update together. A computer with an older AQDA cannot take
  part until it is updated; AQDA tells you when that is the case.
- **The shared folder on your own computer.** The Dropbox, Google Drive or OneDrive *app*
  must be installed, so that the folder shows up among your files like any other folder.
  Opening the cloud service in the web browser is not enough. If someone cannot install the
  app, see [Without a synced folder](#without-a-synced-folder).
- **A name.** Under **Settings → Coder Identity**, everyone enters their name. Each coding
  records who made it; you can show or hide a colleague's codings with **Coders** in the
  document toolbar and filter by coder in the Segments tab. The colours in the text stay the
  colours of the codes.

## Setting up, once

**The person who has the project:**

1. Make a folder for the project or the team inside your cloud folder and share it with your
   colleagues there, as you would share any folder.
2. Open the project in AQDA and click **Collaborate**.
3. Pick the folder from step 1 (**Choose another shared folder…** the first time).

   ![The Collaborate dialog with one saved location and the button for choosing another folder](images/collab-dialog.png)

   The top of the project now says **Shared · saved**.

   ![The top of a shared project with the status Shared · saved and Stop sharing](images/collab-shared.png)

**Everyone else:**

4. Wait until the folder has arrived on your computer. Then add it in AQDA under
   **Settings → Collaboration**.

   ![Settings, Collaboration on the second computer: the folder is saved and AQDA found one shared project in it](images/collab-settings.png)

5. The project now waits on AQDA's start page under **Shared projects available**. Click
   **Open project**.

   ![The start page of the second computer with the project under Shared projects available and the button Open project](images/collab-available.png)

That is all. From now on, each of you opens the project from AQDA's project list like any
other project.

## Day to day

Work as you always do. A few seconds after you stop typing or coding, AQDA saves your work
to the shared folder; the top of the project switches from **Shared · saving** to
**Shared · saved**. When a colleague's work arrives, AQDA adds it to your project and tells
you in a line at the top:

![A shared project with the line "New from Ben: 1 coding added" below its title and, opened below it, the list that names the new coding, its code, passage and document](images/collab-arrived.png)

**Show what** opens the list behind the line: every new coding with its code, passage and
document, every new code or memo, and what was changed. Click **OK** when you have read it.
If you take turns, this line is all you will ever see of the collaboration.

**Before you close the laptop,** click **Close AQDA** and give your cloud app a moment to
upload. AQDA saves a last time and tells you if a project did not reach the folder (it
follows the next time AQDA runs). Closing only the browser tab leaves AQDA running, which
does no harm; open `http://127.0.0.1:8765` to return.

**Without internet** you can keep working. Your work reaches the others when your computer
is online again, and theirs reaches you.

## When two of you worked at the same time

AQDA puts both sets of work into the project. What that means depends on what you did:

| What happened | What you find afterwards |
|---|---|
| You coded different passages, wrote different memos, added different codes or documents | Everything from both of you is there. |
| You both coded the same passage | Both codings are there, each with its coder's name. |
| You both rewrote the same thing, such as a code's definition or a memo | Both texts are kept. One is shown for now, and AQDA asks which one should stay. |
| You both made a new transcript of the same recording | The later one is shown. Codings made on the other are set aside and listed, so that you can place them in the new text or remove them. |
| One of you deleted a code or a memo while the other was still working with it | It stays, and AQDA says so. |
| One of you deleted a code that nobody else touched | It is deleted for everyone and can be restored from **Deleted codes** below the code list, as always. |
| One of you deleted a document | It is gone from the project for everyone. Each of the others keeps it on their computer and can bring it back. |

Whenever something needs your attention, the line at the top says so and offers two buttons.

![The line at the top after Ben's work arrived: one thing was changed by two people, and Ben removed a document; on the right the buttons To look at and Removed by collaborators](images/collab-note.png)

**To look at** lists what two people changed at the same time. For each entry you see both
versions and who wrote them, and you click **Keep this one**; AQDA asks once more, because
the other version is then dropped for everyone. If you want parts of both, copy what you
need from the other text first, keep one, and edit it afterwards as usual. Until someone
has chosen, both versions stay, also if you go on editing the one that is shown.

**Removed by collaborators** lists documents, codes and memos that a colleague's work
removed from your project. **Bring back** returns one to the project, with its codings, for
everyone. **Delete for good** removes it from your computer too.

![The list that opens: two versions of a code definition with the button Keep this one, and a removed document with the button Bring back](images/collab-to-look-at.png)

There is no hurry with either list. The project is complete and usable in the meantime, and
your colleagues see the same lists. A choice one of you makes reaches the others; the entry
then disappears from their list as well.

A good habit all the same: agree who reorganises the code system or deletes documents, and
when. AQDA keeps everything safe if you forget, but ten minutes of talking saves a list of
decisions.

## Without a synced folder

If a colleague cannot use a synced folder, you can pass the project back and forth as a
file, by email or any other way.

1. In the project, click **Export → Save a copy to send (.aqda)** and send the file.
2. Your colleague clicks **Import Project** on AQDA's start page and picks the file. The
   first time, this creates the project on their computer.
3. They work, save a copy in the same way and send it back.
4. You click **Import Project** and pick their file. AQDA adds their work to your project.
   Work you did in the meantime stays, exactly as with a shared folder.

It does not matter who sends a file when, or whether a file is opened twice.

## Good to know

- **Backups.** Before a colleague's work is added to your project, AQDA makes a full backup
  (the ten newest are kept; see Settings).
- **Stopping.** **Stop sharing** at the top of the project ends the collaboration on your
  computer. The project and all work in it stay with you, and your colleagues keep what you
  had contributed.
- **Several teams.** AQDA remembers several shared folders. One project can live in a
  Dropbox folder and another in your university cloud; you choose when you click
  **Collaborate**. A project is shared through one folder at a time.
- **Deleting an interview everywhere.** When you delete a document, it disappears from your
  colleagues' projects, but each of them can bring it back from **Removed by collaborators**
  until they choose **Delete for good**. AQDA also cannot reach backups, exported files, or
  earlier versions that your cloud service keeps. If an interview has to be erased, for
  example because a participant withdrew, agree on it with your colleagues and each remove
  it for good.
- **Recordings take room.** Each computer's file in the shared folder is the whole project,
  recordings included, so long recordings mean hundreds of megabytes to upload with every
  change. Once a recording is transcribed, you can make it smaller or remove it; see
  [Transcribing recordings](transcription.md#where-the-recording-is-kept-and-what-to-do-with-it-afterwards).
- **The database itself stays out of the cloud.** AQDA keeps its working database in
  `~/.aqda/` on your computer. Do not move that folder into Dropbox or a similar service;
  cloud services damage a database that is in use. The shared folder described here is the
  safe way.

## What is in the shared folder

AQDA makes one folder per shared project, ending in `.aqda-project`, and keeps one file per
computer in it. Each file is that computer's complete project. Leave these files to AQDA: do
not rename, edit or delete them. If your cloud service ever creates a "conflicted copy" of
one, you can leave it alone too; AQDA reads it like any other file.

![Schematic of a shared folder: one .aqda-project folder with a snapshots folder that holds one file per computer](images/collab-shared-folder.png)

*The shared folder after two researchers, Anna and Ben, have opened the project.*

## Working alone

None of this is needed for work on your own: create a project, work, and close AQDA.
Everything is saved automatically.
