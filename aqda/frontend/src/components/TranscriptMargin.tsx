import { useEffect, useRef, useState } from 'react';
import { Play } from 'lucide-react';

/** A paragraph's entry beside the transcript: where it sits, when it starts, who speaks. */
export interface MarginMark {
  /** Distance from the top of the transcript, in pixels. */
  top: number;
  /** Start of the paragraph in the recording, in seconds. */
  t0: number;
  /** The speaker's name, or null when the same speaker continues or no speakers are marked. */
  speaker: string | null;
}

/** 75 -> "1:15", 3725 -> "1:02:05". */
function clockTime(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  const h = Math.floor(whole / 3600);
  const m = Math.floor((whole % 3600) / 60);
  const s = String(whole % 60).padStart(2, '0');
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`;
}

/** The column beside a transcript: each paragraph's start time (click to play from there)
 *  and, where the speaker changes, the speaker's name. It sits outside the transcript text,
 *  so it is never part of a coded passage. Without `onPlay` (the recording was removed from
 *  the project) the times are shown but cannot be clicked. */
export function TranscriptMargin({ marks, onPlay }: { marks: MarginMark[]; onPlay?: (seconds: number) => void }) {
  return (
    <div className="absolute left-0 top-0 w-40 select-none" aria-label="Times and speakers" data-transcript-margin>
      {marks.map((mark) => (
        <div
          key={mark.t0 + ':' + mark.top}
          className="absolute right-0 flex items-baseline justify-end gap-2 max-w-full pl-2"
          style={{ top: mark.top }}
        >
          {mark.speaker && (
            <span className="truncate text-xs font-medium text-gray-600" title={mark.speaker}>{mark.speaker}</span>
          )}
          {onPlay ? (
            <button
              onClick={() => onPlay(mark.t0)}
              className="group shrink-0 flex items-center gap-0.5 text-[11px] tabular-nums text-gray-400 hover:text-indigo-600"
              title={`Play from ${clockTime(mark.t0)}`}
            >
              <Play size={9} className="opacity-0 group-hover:opacity-100" />
              {clockTime(mark.t0)}
            </button>
          ) : (
            <span className="shrink-0 text-[11px] tabular-nums text-gray-400">{clockTime(mark.t0)}</span>
          )}
        </div>
      ))}
    </div>
  );
}

/** The speakers of a transcript as editable names ("Speaker 1" -> "Interviewer"). A name is
 *  saved when its field is left or Enter is pressed. */
export function SpeakerNames({ names, onRename }: { names: string[]; onRename: (names: string[]) => Promise<unknown> }) {
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [error, setError] = useState<string | null>(null);
  // Renaming sends all names. Saves go one after the other, and each builds its list at
  // the moment it runs, from the names the server has confirmed: so two fields changed in
  // quick succession (Tab from one to the next) do not undo each other, and a save that
  // failed does not slip into the next one.
  const confirmed = useRef(names);
  const pending = useRef(0);
  const queue = useRef<Promise<unknown>>(Promise.resolve());
  useEffect(() => {
    if (pending.current === 0) confirmed.current = names;
  }, [names]);

  const dropDraft = (index: number) =>
    setDrafts((current) => { const next = { ...current }; delete next[index]; return next; });

  const save = (index: number) => {
    const draft = drafts[index];
    if (draft === undefined) return;
    const name = draft.trim();
    if (!name) { dropDraft(index); return; }
    // Leave the field as typed unless it still shows exactly what was saved.
    const settle = () => setDrafts((current) => {
      if (current[index] !== draft) return current;
      const rest = { ...current };
      delete rest[index];
      return rest;
    });
    pending.current += 1;
    queue.current = queue.current
      .then(async () => {
        if (confirmed.current[index] === name) return;
        const next = confirmed.current.map((old, i) => (i === index ? name : old));
        await onRename(next);
        confirmed.current = next;
      })
      .then(
        () => { settle(); setError(null); },
        // The typed name stays in its field, so it can be saved again.
        () => setError('Could not save the name.'),
      )
      .finally(() => { pending.current -= 1; });
  };

  return (
    <div className="flex flex-wrap items-center gap-2 text-xs text-gray-500" data-speaker-names>
      <span className="font-medium text-gray-600">Speakers</span>
      {names.map((name, index) => (
        <input
          key={index}
          value={drafts[index] ?? name}
          onChange={(e) => setDrafts((current) => ({ ...current, [index]: e.target.value }))}
          onBlur={() => save(index)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') e.currentTarget.blur();
            if (e.key === 'Escape') dropDraft(index);
          }}
          maxLength={60}
          aria-label={`Name of speaker ${index + 1}`}
          title="Click to rename; the transcript text does not change"
          className="w-32 px-2 py-0.5 border border-gray-200 rounded bg-white text-gray-700 focus:outline-none focus:ring-1 focus:ring-indigo-500"
        />
      ))}
      {error && <span className="text-red-600">{error}</span>}
    </div>
  );
}
