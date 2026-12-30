import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Inbox, ListChecks, RotateCcw, X } from 'lucide-react';
import { shared, type ArrivalDetail, type ArrivalNote, type OpenPoint, type RemovedItem } from '../api';
import { readableError } from './codingFields';

const WORDS: Record<string, [string, string]> = {
  coding: ['coding', 'codings'],
  memo: ['memo', 'memos'],
  document: ['document', 'documents'],
  code: ['code', 'codes'],
  field: ['coding field', 'coding fields'],
  run: ['model run', 'model runs'],
};

function listed(parts: string[]): string {
  if (parts.length <= 1) return parts.join('');
  return `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`;
}

/** Several arrivals as one: what came in since the researcher last looked. */
function together(notes: ArrivalNote[]): ArrivalNote {
  const sum: ArrivalNote = {
    id: 0, created_at: '', from: [], added: {}, changed: 0, removed: [], removed_codings: 0, trashed: [], points: 0,
    details: [],
  };
  for (const note of notes) {
    for (const name of note.from) if (!sum.from.includes(name)) sum.from.push(name);
    for (const [table, count] of Object.entries(note.added)) sum.added[table] = (sum.added[table] ?? 0) + count;
    sum.changed += note.changed;
    sum.removed_codings += note.removed_codings;
    sum.details!.push(...(note.details ?? []));
    sum.removed.push(...note.removed);
    for (const name of note.trashed) if (!sum.trashed.includes(name)) sum.trashed.push(name);
  }
  return sum;
}

/** What arrived, in a sentence or two, in the researcher's words. */
function noteText(note: ArrivalNote, points: number, keptPoints = 0, waiting = 0): string[] {
  const who = note.from.length ? listed(note.from) : 'a collaborator';
  const lines: string[] = [];
  const added = Object.entries(note.added)
    .filter(([table]) => WORDS[table])
    .map(([table, count]) => `${count} ${WORDS[table][count === 1 ? 0 : 1]}`);
  const parts: string[] = [];
  if (added.length) parts.push(`${listed(added)} added`);
  if (note.changed) parts.push(`${note.changed} ${note.changed === 1 ? 'change' : 'changes'} to existing work`);
  lines.push(
    parts.length
      ? `New from ${who}: ${listed(parts)}.`
      : `Work from ${who} was combined with yours.`,
  );
  if (points) {
    lines.push(
      `${points === 1 ? 'One thing was' : `${points} things were`} changed by two people at the same time. `
      + 'Both versions are kept: see “To look at” to choose.',
    );
  }
  if (keptPoints) {
    lines.push(
      `${keptPoints === 1 ? 'One thing was' : `${keptPoints} things were`} removed by one person while another was still working with `
      + `${keptPoints === 1 ? 'it' : 'them'}, and ${keptPoints === 1 ? 'is' : 'are'} kept: see “To look at”.`,
    );
  }
  if (waiting) {
    lines.push(
      `${waiting === 1 ? 'One coding was' : `${waiting} codings were`} made on a transcript that has been replaced. `
      + `${waiting === 1 ? 'It waits' : 'They wait'} in “To look at” to be placed in the new one.`,
    );
  }
  if (note.removed_codings) {
    lines.push(`${who} removed ${note.removed_codings} ${note.removed_codings === 1 ? 'coding' : 'codings'}.`);
  }
  if (note.trashed.length) {
    lines.push(
      `${who} deleted ${note.trashed.length === 1 ? 'the code' : 'the codes'} ${listed(note.trashed.map((name) => `“${name}”`))}. `
      + (note.trashed.length === 1
        ? 'Nothing is lost: you find it under “Deleted codes” below the code list and can bring it back with its codings.'
        : 'Nothing is lost: you find them under “Deleted codes” below the code list and can bring them back with their codings.'),
    );
  }
  // Documents, codes and memos are kept for bringing back; a coding field is not.
  const kept = note.removed.filter((item) => item.kind !== 'field');
  const fields = note.removed.filter((item) => item.kind === 'field');
  if (kept.length) {
    lines.push(
      `${who} removed ${listed(kept.map((item) => `the ${WORDS[item.kind]?.[0] ?? item.kind} “${item.name}”`))}. `
      + `${kept.length === 1 ? 'It is' : 'They are'} kept on this computer: see “Removed by collaborators” to bring ${kept.length === 1 ? 'it' : 'them'} back.`,
    );
  }
  if (fields.length) {
    lines.push(
      `${who} removed ${listed(fields.map((item) => `the coding field “${item.name}”`))} with the answers given in it.`,
    );
  }
  return lines;
}

/** One arrived thing in a line: what happened to what, and where. */
function DetailLine({ item }: { item: ArrivalDetail }) {
  const word = WORDS[item.kind]?.[0] ?? item.kind;
  const verb = { added: 'New', changed: 'Changed', removed: 'Removed', restored: 'Brought back' }[item.what];
  if (item.kind === 'coding') {
    return (
      <li>
        <span className="text-gray-500">{verb} coding:</span>{' '}
        <span className="font-medium">{item.code}</span> on “{item.name.length > 140 ? `${item.name.slice(0, 137)}…` : item.name}”
        <span className="text-gray-500">
          {item.document ? ` in ${item.document}` : ''}
          {/* The coder is who made it, so it is named only for a new coding. */}
          {item.what === 'added' && item.by ? ` · ${item.by}` : ''}
          {item.what === 'changed' && item.text ? ` · ${item.text}` : ''}
        </span>
      </li>
    );
  }
  return (
    <li>
      <span className="text-gray-500">{verb} {word}:</span>{' '}
      <span className="font-medium">{item.name || '(no name)'}</span>
      <span className="text-gray-500">
        {item.what === 'changed' && item.text ? ` · ${item.text}` : ''}
        {item.kind === 'memo' && item.document ? ` · on ${item.document}` : ''}
      </span>
    </li>
  );
}

function PointCard({ point, projectId, onDone }: { point: OpenPoint; projectId: number; onDone: () => void }) {
  const decide = useMutation({
    mutationFn: (choice: number | 'keep' | 'place' | 'remove') => shared.decidePoint(projectId, point, choice),
    onSettled: onDone,
    onError: (error: Error) => alert(readableError(error)),
  });
  const button = 'px-2.5 py-1 rounded-md border border-gray-300 bg-white text-xs font-medium text-gray-800 hover:bg-gray-50 disabled:opacity-50';
  if (point.kind === 'kept') {
    return (
      <div className="rounded-md border border-gray-200 p-3">
        <p className="text-sm text-gray-900">
          {point.record} <span className="font-medium">“{point.name}”</span> was removed by a collaborator while
          someone else was still working with it, so AQDA kept it.
        </p>
        <p className="mt-1 text-xs text-gray-500">
          If it should stay, confirm that here. If it should go after all, remove it in the usual way.
        </p>
        <button className={`${button} mt-2`} disabled={decide.isPending} onClick={() => decide.mutate('keep')}>
          Keep it
        </button>
      </div>
    );
  }
  if (point.kind === 'set_aside') {
    return (
      <div className="rounded-md border border-gray-200 p-3">
        <p className="text-sm text-gray-900">
          A coding with <span className="font-medium">“{point.code}”</span> in “{point.document}” was made on a
          transcript that has since been replaced. It is set aside and not counted:
        </p>
        <p className="mt-1 rounded bg-gray-50 px-2 py-1 text-sm text-gray-700">“{point.name}”</p>
        <div className="mt-2 flex gap-2">
          <button className={button} disabled={decide.isPending} onClick={() => decide.mutate('place')}>
            Place it in the new transcript
          </button>
          <button
            className={button}
            disabled={decide.isPending}
            onClick={() => {
              if (confirm('Remove this coding for everyone? This cannot be undone.')) decide.mutate('remove');
            }}
          >
            Remove it
          </button>
        </div>
      </div>
    );
  }
  return (
    <div className="rounded-md border border-gray-200 p-3">
      <p className="text-sm text-gray-900">
        {point.record} <span className="font-medium">“{point.name}”</span>: two people changed
        the {point.what} at the same time. Which one should stay?
      </p>
      <div className="mt-2 space-y-2">
        {(point.alternatives ?? []).map((alternative) => (
          <div key={alternative.index} className="rounded border border-gray-200 bg-gray-50 p-2">
            <p className="text-[11px] font-medium text-gray-500">
              {alternative.by || 'Unknown'}{alternative.shown ? ' · shown at the moment' : ''}
            </p>
            <p className="mt-0.5 max-h-32 overflow-auto whitespace-pre-wrap text-sm text-gray-800">{alternative.text}</p>
            <button
              className={`${button} mt-1.5`}
              disabled={decide.isPending}
              onClick={() => {
                // The other version goes for everyone: asked once, so that a slip of the
                // hand does not cost a colleague's text.
                if (confirm('Keep this version? The other one is then dropped for everyone. Copy from it first what you still need.')) {
                  decide.mutate(alternative.index);
                }
              }}
            >
              Keep this one
            </button>
          </div>
        ))}
      </div>
      <p className="mt-2 text-xs text-gray-500">
        To join both, keep one here and then edit it as usual; the other text can be copied from this box first.
      </p>
    </div>
  );
}

function RemovedRow({ item, projectId, onDone }: { item: RemovedItem; projectId: number; onDone: () => void }) {
  const restore = useMutation({
    mutationFn: () => shared.restoreRemoved(projectId, item.id),
    onSettled: onDone,
    onError: (error: Error) => alert(readableError(error)),
  });
  const discard = useMutation({ mutationFn: () => shared.discardRemoved(projectId, item.id), onSettled: onDone });
  return (
    <div className="flex items-center gap-3 rounded-md border border-gray-200 p-3">
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm text-gray-900">
          {WORDS[item.kind]?.[0] ?? item.kind} <span className="font-medium">“{item.name}”</span>
        </p>
        <p className="text-xs text-gray-500">
          removed{item.removed_by ? ` by ${item.removed_by}` : ''}{item.detail ? ` · with ${item.detail}` : ''}
        </p>
      </div>
      <button
        onClick={() => restore.mutate()}
        disabled={restore.isPending}
        className="inline-flex items-center gap-1 rounded-md bg-indigo-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
      >
        <RotateCcw size={12} /> Bring back
      </button>
      <button
        onClick={() => {
          if (confirm(`Delete “${item.name}” for good on this computer? This cannot be undone.`)) discard.mutate();
        }}
        disabled={discard.isPending}
        className="rounded-md px-2 py-1 text-xs text-gray-500 hover:bg-red-50 hover:text-red-700 disabled:opacity-50"
      >
        Delete for good
      </button>
    </div>
  );
}

/**
 * What arrived from collaborators, shown below the project's header: a note about each
 * arrival, a list of the things two people changed at the same time ("To look at"), and
 * what a collaborator removed, which can be brought back.
 */
export function CollaborationArrivals({ projectId, shared: isShared }: { projectId: number; shared: boolean }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [showDetails, setShowDetails] = useState(false);
  const { data } = useQuery({
    queryKey: ['arrivals', projectId],
    queryFn: () => shared.arrivals(projectId),
    refetchInterval: isShared ? 15000 : false,
  });
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ['arrivals', projectId] });
    for (const key of ['project', 'documents', 'codes', 'codes-trash', 'memos', 'coding-fields']) {
      queryClient.invalidateQueries({ queryKey: [key, projectId] });
    }
    queryClient.invalidateQueries({ queryKey: ['codings'] });
  };
  const seen = useMutation({ mutationFn: () => shared.notesSeen(projectId), onSettled: refresh });
  if (!data) return null;
  const { notes, points, removed } = data;
  if (!notes.length && !points.length && !removed.length) return null;
  const summed = together(notes);
  const details = summed.details ?? [];
  const chip = 'inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium';
  return (
    <>
      <div className="shrink-0 border-b border-indigo-100 bg-indigo-50 px-4 py-2.5 text-sm text-indigo-950" data-arrivals>
        <div className="flex items-start gap-3">
          <Inbox size={17} className="mt-0.5 shrink-0 text-indigo-600" />
          <div className="min-w-0 flex-1 space-y-1">
            {notes.length > 0 && noteText(
              summed,
              points.filter((point) => point.kind === 'both_changed').length,
              points.filter((point) => point.kind === 'kept').length,
              points.filter((point) => point.kind === 'set_aside').length,
            )
              .map((line, index) => (
                <p key={line}>
                  {line}
                  {index === 0 && details.length > 0 && (
                    <button
                      onClick={() => setShowDetails((shown) => !shown)}
                      className="ml-2 text-xs font-medium text-indigo-700 underline hover:text-indigo-900"
                    >
                      {showDetails ? 'Hide the list' : 'Show what'}
                    </button>
                  )}
                </p>
              ))}
            {showDetails && details.length > 0 && (
              <ul className="mt-1 max-h-56 space-y-0.5 overflow-auto rounded-md border border-indigo-100 bg-white px-3 py-2 text-xs text-gray-800" data-arrival-details>
                {details.map((item, index) => <DetailLine key={index} item={item} />)}
              </ul>
            )}
            {!notes.length && (
              <p>
                {points.length > 0 && `${points.length} ${points.length === 1 ? 'thing needs' : 'things need'} a look after combining with your collaborators' work. `}
                {removed.length > 0 && `${removed.length} removed ${removed.length === 1 ? 'item is' : 'items are'} kept on this computer.`}
              </p>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {points.length > 0 && (
              <button onClick={() => setOpen(true)} className={`${chip} border-amber-300 bg-amber-50 text-amber-900 hover:bg-amber-100`}>
                <ListChecks size={13} /> To look at ({points.length})
              </button>
            )}
            {removed.length > 0 && (
              <button onClick={() => setOpen(true)} className={`${chip} border-indigo-200 bg-white text-indigo-800 hover:bg-indigo-100`}>
                <RotateCcw size={13} /> Removed by collaborators ({removed.length})
              </button>
            )}
            {notes.length > 0 && (
              <button onClick={() => seen.mutate()} className="text-xs font-medium text-indigo-700 underline hover:text-indigo-900">
                OK
              </button>
            )}
          </div>
        </div>
      </div>
      {open && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4" onClick={() => setOpen(false)}>
          <div
            className="max-h-[85vh] w-full max-w-2xl overflow-auto rounded-lg bg-white p-5 shadow-xl"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="flex items-start justify-between">
              <div>
                <h2 className="text-base font-semibold text-gray-900">After combining with your collaborators' work</h2>
                <p className="mt-0.5 text-xs text-gray-500">
                  Everything here is the same for everyone who shares this project. A decision you make reaches the others.
                </p>
              </div>
              <button onClick={() => setOpen(false)} className="rounded p-1 text-gray-400 hover:bg-gray-100 hover:text-gray-700">
                <X size={16} />
              </button>
            </div>
            {points.length > 0 && (
              <section className="mt-4">
                <h3 className="mb-2 text-sm font-medium text-gray-900">To look at</h3>
                <div className="space-y-2">
                  {points.map((point) => (
                    <PointCard key={`${point.uid}-${point.group}`} point={point} projectId={projectId} onDone={refresh} />
                  ))}
                </div>
              </section>
            )}
            {removed.length > 0 && (
              <section className="mt-5">
                <h3 className="text-sm font-medium text-gray-900">Removed by collaborators</h3>
                <p className="mb-2 mt-0.5 text-xs text-gray-500">
                  Kept on this computer only, until you bring it back or delete it for good. Bringing it back
                  returns it to everyone.
                </p>
                <div className="space-y-2">
                  {removed.map((item) => (
                    <RemovedRow key={item.id} item={item} projectId={projectId} onDone={refresh} />
                  ))}
                </div>
              </section>
            )}
            {!points.length && !removed.length && (
              <p className="mt-4 text-sm text-gray-600">Nothing left to look at.</p>
            )}
          </div>
        </div>
      )}
    </>
  );
}
