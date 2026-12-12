import { useState } from 'react';
import { Loader2 } from 'lucide-react';
import { documents as docsApi, type Document } from '../api';
import { readableError } from './codingFields';

// 61234567 -> "58 MB": the size of a recording as the file manager would show it.
function megabytes(bytes: number): string {
  const mb = bytes / (1024 * 1024);
  return mb >= 10 ? `${Math.round(mb)} MB` : `${mb.toFixed(1)} MB`;
}

/** Said when a recording got smaller or went, but its space is not back on the disk. */
export const SPACE_STILL_HELD =
  'The space is not back on your disk yet: AQDA could not shrink its database file just now, because it was busy '
  + 'with other work or the disk is nearly full. Nothing is lost. AQDA uses the space for whatever you add next, '
  + 'and tries again the next time something large is removed or AQDA is started.';

// "Make smaller" re-encodes at 48 kbit/s, that is 6,000 bytes for every second of sound.
const SMALLER_BYTES_PER_SECOND = 6000;
// Below this share of its size a recording counts as worth making smaller (as on the server).
const WORTHWHILE_SHARE = 0.8;

/** What happens to a transcribed recording's audio: keep it, make it smaller, or remove it.
 *
 *  A recording is stored inside the project and can be large. This box says what that
 *  means and what each choice costs. It opens by itself after a transcription made in this
 *  window (`opened`), and otherwise from the line that shows the recording's size. */
export function RecordingStorage({ doc, seconds, canCompress, opened, onOpenedChange, onChanged, onBusyChange, onRemoved }: {
  doc: Document;
  /** Length of the recording, as far as the transcript tells (0: unknown). */
  seconds: number;
  /** Whether this installation can re-encode recordings (the transcription extension). */
  canCompress: boolean;
  opened: boolean;
  onOpenedChange: (opened: boolean) => void;
  /** Called after the recording was made smaller or removed. */
  onChanged: () => void;
  /** Told while the recording is being made smaller or removed, and when that is over. */
  onBusyChange: (busy: boolean) => void;
  /** Called after a removal; `spaceStillHeld` if the space is not back on the disk. */
  onRemoved: (spaceStillHeld: boolean) => void;
}) {
  const [busy, setBusy] = useState<'compress' | 'remove' | null>(null);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const bytes = doc.recording_bytes ?? 0;
  const estimate = seconds > 0 ? Math.round(seconds * SMALLER_BYTES_PER_SECOND) : 0;
  const worthwhile = estimate > 0 && estimate < bytes * WORTHWHILE_SHARE;

  const compress = async () => {
    setBusy('compress');
    onBusyChange(true);
    setError(null);
    setNote(null);
    try {
      const result = await docsApi.compressRecording(doc.id);
      if (result.changed) {
        setNote(
          `The recording is now ${megabytes(result.recording_bytes)} (before: ${megabytes(result.before_bytes)}).`
          + (result.space_still_held ? ` ${SPACE_STILL_HELD}` : ''),
        );
        onChanged();
      } else {
        setNote('This recording is already small; making it smaller would save little. It was left as it is.');
      }
    } catch (err) {
      setError(readableError(err));
    } finally {
      setBusy(null);
      onBusyChange(false);
    }
  };

  const remove = async () => {
    setBusy('remove');
    onBusyChange(true);
    setError(null);
    try {
      const removed = await docsApi.removeRecording(doc.id);
      onRemoved(removed.space_still_held === true);
      onChanged();
    } catch (err) {
      setError(readableError(err));
    } finally {
      // Also after a success: if the document cannot be loaded again, the box stays.
      setBusy(null);
      onBusyChange(false);
    }
  };

  if (!opened) {
    return (
      <p className="mt-2 text-xs text-gray-500" data-recording-storage="closed">
        The recording is kept in this project ({megabytes(bytes)}).{' '}
        <button onClick={() => onOpenedChange(true)} className="text-indigo-600 hover:text-indigo-800 hover:underline">
          Keep, make smaller or remove…
        </button>
      </p>
    );
  }

  return (
    <div className="mt-3 p-3 border border-gray-200 bg-gray-50 rounded-md text-xs text-gray-700" data-recording-storage="open">
      <p className="text-sm font-medium text-gray-800 mb-1">The recording is kept in this project ({megabytes(bytes)})</p>
      <p>
        It is stored inside the project, so the project, its backups and, if the project is shared, every version
        that goes to your colleagues are larger by that much. Now that there is a transcript, you can decide:
      </p>
      <ul className="mt-2 space-y-1.5">
        <li>
          <strong>Keep</strong> the recording as it is. You can play any passage from its time in the margin and
          transcribe again later.
        </li>
        <li>
          <strong>Make smaller</strong>: the recording is saved again in speech quality (one channel, MP3)
          {worthwhile ? <>, about {megabytes(estimate)}</> : null}. Playing and transcribing again still work; the
          sound is somewhat less clear.
        </li>
        <li>
          <strong>Remove</strong> the recording from the project. The transcript with its times and speakers, your
          coded passages and memos stay. Playing passages and transcribing again are then no longer possible; for
          either you would import the file again as a new document.
        </li>
      </ul>
      <p className="mt-2 text-gray-600">
        AQDA does not keep the original. Before making it smaller or removing it, make sure you have the file
        somewhere else. In a shared project the change reaches your colleagues' copies too.
      </p>
      {!confirmRemove ? (
        <div className="mt-2.5 flex flex-wrap items-center gap-2">
          <button
            onClick={() => onOpenedChange(false)}
            disabled={busy !== null}
            className="px-3 py-1.5 bg-indigo-600 text-white font-medium rounded hover:bg-indigo-700 disabled:opacity-50"
          >
            Keep
          </button>
          <button
            onClick={compress}
            disabled={busy !== null || !canCompress}
            title={canCompress ? undefined : 'Needs the transcription extension'}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-white border border-gray-300 font-medium rounded hover:bg-gray-100 disabled:opacity-50"
          >
            {busy === 'compress' && <Loader2 size={12} className="animate-spin" />}
            {busy === 'compress' ? 'Making it smaller…' : 'Make smaller'}
          </button>
          <button
            onClick={() => { setNote(null); setError(null); setConfirmRemove(true); }}
            disabled={busy !== null}
            className="px-3 py-1.5 bg-white border border-gray-300 font-medium rounded hover:bg-gray-100 disabled:opacity-50"
          >
            Remove…
          </button>
        </div>
      ) : (
        <div className="mt-2.5 p-2 border border-amber-200 bg-amber-50 rounded">
          <p>
            <strong>Remove the recording from this project?</strong> The transcript stays; the sound cannot be brought
            back inside AQDA.
          </p>
          <div className="mt-2 flex items-center gap-2">
            <button
              onClick={remove}
              disabled={busy !== null}
              className="flex items-center gap-1.5 px-3 py-1.5 bg-red-600 text-white font-medium rounded hover:bg-red-700 disabled:opacity-50"
            >
              {busy === 'remove' && <Loader2 size={12} className="animate-spin" />}
              Remove the recording
            </button>
            <button
              onClick={() => { setError(null); setConfirmRemove(false); }}
              disabled={busy !== null}
              className="px-3 py-1.5 text-gray-600 rounded hover:bg-gray-100 disabled:opacity-50"
            >
              Cancel
            </button>
          </div>
        </div>
      )}
      {note && <p className="mt-2 text-gray-700" data-recording-note>{note}</p>}
      {error && <p className="mt-2 text-red-600">{error}</p>}
    </div>
  );
}

/** Under the Transcribe button: where the recording is kept, before there is a transcript. */
export function RecordingKeptNote({ bytes }: { bytes: number }) {
  return (
    <p className="text-xs text-gray-400 text-center mt-1" data-recording-kept>
      The recording is kept in this project ({megabytes(bytes)}). Once it is transcribed, you can make it smaller
      or remove it.
    </p>
  );
}

/** Where the player was, once a recording has been removed from the project. */
export function RecordingRemovedNote({ removedOn, bytes, hasTranscript, spaceStillHeld }: {
  removedOn?: string;
  bytes?: number;
  hasTranscript: boolean;
  /** The removal just made could not give its space back to the disk. */
  spaceStillHeld: boolean;
}) {
  return (
    <div className="text-xs text-gray-500 bg-gray-50 border border-gray-200 rounded-md px-3 py-2" data-recording-removed>
      {hasTranscript ? (
        <p>
          The recording was removed from this project{removedOn ? ` on ${removedOn}` : ''}
          {bytes ? ` (${megabytes(bytes)})` : ''}. The transcript, its times and speakers remain. To listen again or
          to make a new transcript, import the file again as a new document.
        </p>
      ) : (
        <p>This document holds no recording that AQDA can play or transcribe. Import the file again.</p>
      )}
      {spaceStillHeld && <p className="mt-1 text-amber-700" data-space-still-held>{SPACE_STILL_HELD}</p>}
    </div>
  );
}
