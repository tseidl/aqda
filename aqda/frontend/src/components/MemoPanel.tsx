import { useState, useRef, useEffect, useCallback } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { Plus, Trash2, StickyNote, FileText, Pencil, AlertTriangle, Tag } from 'lucide-react';
import { memos as memosApi, type Memo, type Code } from '../api';
import { MentionTextarea, MentionView } from './MentionTextarea';
import { buildMentionCandidates, type MentionCandidate } from './mentions';
import { readableError } from './codingFields';
import { dropMemoDraft, keepMemoDraft, memoDraftKey, queueMemoRequest, useMemoDrafts } from './memoDrafts';
import { useSaveBeforeClosing } from './saveBeforeClosing';
import { PanelActions } from './Panel';

interface Props {
  projectId: number;
  codes: Code[];
  selectedMemoId: number | null;
  onSelectMemo: (id: number | null) => void;
  onJumpToMention: (c: MentionCandidate) => void;
  selectedDocId?: number | null;
  selectedDocName?: string;
  onNavigate?: (docId: number, startPos?: number, endPos?: number) => void;
}

/** Memo detail editor: clickable read view + click-to-edit, with @-mention references. */
function MemoDetail({ memo, codes, memos, projectId, onBack, onNavigate, onJumpToMention }: {
  memo: Memo;
  codes: Code[];
  memos: Memo[];
  projectId: number;
  onBack: () => void;
  onNavigate?: (docId: number, startPos?: number, endPos?: number) => void;
  onJumpToMention: (c: MentionCandidate) => void;
}) {
  const queryClient = useQueryClient();
  const [title, setTitle] = useState(memo.title);
  const [content, setContent] = useState(memo.content);
  const [editing, setEditing] = useState(() => !(memo.content ?? '').trim());
  const [saveFailed, setSaveFailed] = useState(false);
  // Whether a kept edit for this memo came from this editor (then the editor already shows
  // it). The ref tells a save that is just finishing.
  const [ownsDraft, setOwnsDraft] = useState(false);
  const ownsDraftNow = useRef(false);
  const markDraft = useCallback((own: boolean) => {
    ownsDraftNow.current = own;
    setOwnsDraft(own);
  }, []);
  const saveTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  // The edit waiting for its debounced save, if any.
  const pendingSave = useRef<{ title: string; content: string } | null>(null);
  // Edits on their way that have not been sent yet, because an earlier request comes first.
  const queuedSaves = useRef(new Set<{ title: string; content: string }>());
  // How many saves of this editor are on their way.
  const savesUnderWay = useRef(0);
  const mounted = useRef(true);
  // State is seeded from the memo on mount; MemoPanel remounts this via key on memo switch.
  // The title and text on the server that this editor's own changes start from. A field
  // (title or text) counts as changed here while it differs from this. Only changed fields
  // are sent, together with what they started from, and AQDA refuses to write over a
  // change made somewhere else in the meantime (another window, a note AQDA added when the
  // memo's document was deleted or transcribed again).
  const [base, setBase] = useState({ title: memo.title, content: memo.content });
  const baseRef = useRef(base);
  useEffect(() => {
    // An edit that is not sent yet holds both fields. The one it did not change follows the
    // memo: with the title from before, it would write over a title changed elsewhere.
    const from = baseRef.current;
    for (const edit of [pendingSave.current, ...queuedSaves.current]) {
      if (edit?.title === from.title) edit.title = base.title;
      if (edit?.content === from.content) edit.content = base.content;
    }
    baseRef.current = base;
  }, [base]);
  // The memo as last received from the server, to notice when it arrives changed; null to
  // look at it again.
  const [received, setReceived] = useState<
    { title: string; content: string; modifiedAt: string } | null
  >({ title: memo.title, content: memo.content, modifiedAt: memo.modified_at });
  // When this editor last saved, as the server stamped it: a list of memos loaded before
  // that save can still arrive after it and must not bring the older text back.
  const [savedAt, setSavedAt] = useState('');
  if (
    !received || memo.title !== received.title || memo.content !== received.content
    || memo.modified_at !== received.modifiedAt
  ) {
    setReceived({ title: memo.title, content: memo.content, modifiedAt: memo.modified_at });
    if (memo.modified_at >= savedAt) {
      // A field not changed here takes the server's text; a field changed here keeps what
      // was typed, and what it started from, so that saving it shows the conflict.
      const next = { ...base };
      if (title === base.title) { next.title = memo.title; setTitle(memo.title); }
      if (content === base.content) { next.content = memo.content; setContent(memo.content); }
      if (next.title !== base.title || next.content !== base.content) setBase(next);
    }
  }

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  // An edit rejected before this editor opened. Edits rejected while it is open are still on
  // screen.
  const draftKey = memoDraftKey(memo);
  const keptDraft = useMemoDrafts(projectId).find((draft) => draft.key === draftKey);
  const draftDiffers = Boolean(
    keptDraft && !ownsDraft && (keptDraft.title !== title || keptDraft.content !== content)
  );

  // Queue one save behind every earlier memo request; a rejected save is kept as a draft.
  // `overwrite` sends the whole edit whatever the memo holds now (restoring a kept edit).
  // Resolves to whether the edit was saved.
  const save = useCallback((edit: { title: string; content: string }, overwrite = false): Promise<boolean> => {
    const sent: { title?: string; content?: string } = {};
    savesUnderWay.current += 1;
    queuedSaves.current.add(edit);
    return queueMemoRequest(() => {
      queuedSaves.current.delete(edit);
      // Read when the request's turn comes: an earlier save may have moved the base.
      const from = baseRef.current;
      const data: { title?: string; content?: string; base_title?: string; base_content?: string } = {};
      if (overwrite || edit.title !== from.title) {
        data.title = sent.title = edit.title;
        if (!overwrite) data.base_title = from.title;
      }
      if (overwrite || edit.content !== from.content) {
        data.content = sent.content = edit.content;
        if (!overwrite) data.base_content = from.content;
      }
      if (sent.title === undefined && sent.content === undefined) return Promise.resolve(null);
      return memosApi.update(memo.id, data);
    }).then(
      (saved) => {
        savesUnderWay.current -= 1;
        // A kept edit that is offered above the memo stays until the researcher has decided.
        dropMemoDraft(draftKey, ownsDraftNow.current ? undefined : edit);
        // What was sent is on the server now. A field that was not sent keeps its base:
        // if it was changed elsewhere, the next list of memos brings that change.
        baseRef.current = { ...baseRef.current, ...sent };
        if (mounted.current) {
          setBase((current) => ({ ...current, ...sent }));
          if (saved) setSavedAt(saved.modified_at);
          setSaveFailed(false);
          // Nothing of this editor is left to save: an edit kept from now on is another window's.
          if (pendingSave.current === null && savesUnderWay.current === 0) markDraft(false);
        }
        if (saved) queryClient.invalidateQueries({ queryKey: ['memos', projectId] });
        return true;
      },
      (error: Error) => {
        savesUnderWay.current -= 1;
        keepMemoDraft({ key: draftKey, projectId, ...edit });
        // 409: the memo was changed somewhere else since this edit began.
        const changedElsewhere = /^409:/.test(error.message);
        // What was typed since holds this edit too, and its own save is still to come: the
        // editor stays as it is until then.
        const typedSince = pendingSave.current !== null || savesUnderWay.current > 0;
        if (mounted.current) {
          if (changedElsewhere && !typedSince) {
            // Show the memo as it is now; the edit is offered above it, to restore or drop.
            setTitle(baseRef.current.title);
            setContent(baseRef.current.content);
            setReceived(null);
          }
          setSaveFailed(!changedElsewhere);
          markDraft(!changedElsewhere || typedSince);
        }
        if (changedElsewhere) queryClient.invalidateQueries({ queryKey: ['memos', projectId] });
        return false;
      },
    );
  }, [memo.id, projectId, queryClient, draftKey, markDraft]);

  // While the memo is being deleted, an edit that still waits is not sent: leaving the memo
  // in that moment would otherwise save to a memo that is gone and keep the edit as a draft.
  const deleting = useRef(false);
  const deleteMut = useMutation({
    mutationFn: () => {
      clearTimeout(saveTimer.current);
      deleting.current = true;
      return queueMemoRequest(() => memosApi.delete(memo.id));
    },
    onSuccess: () => {
      pendingSave.current = null;
      dropMemoDraft(draftKey);
      queryClient.invalidateQueries({ queryKey: ['memos', projectId] });
      if (mounted.current) onBack();
    },
    onError: (error: Error) => {
      deleting.current = false;
      alert(`The memo could not be deleted. ${readableError(error)}`);
      const pending = pendingSave.current;
      pendingSave.current = null;
      if (pending) save(pending);
    },
  });

  const scheduleSave = (t: string, c: string) => {
    // Typing while the memo is being deleted must not be saved after it: that would fail
    // and leave a kept edit of a memo that no longer exists.
    if (deleting.current) return;
    clearTimeout(saveTimer.current);
    pendingSave.current = { title: t, content: c };
    saveTimer.current = setTimeout(() => {
      const edit = pendingSave.current;
      pendingSave.current = null;
      if (edit) save(edit);
    }, 500);
  };

  // Put a kept edit back into the editor and save it.
  const restoreDraft = () => {
    if (!keptDraft) return;
    markDraft(true);
    setTitle(keptDraft.title);
    setContent(keptDraft.content);
    clearTimeout(saveTimer.current);
    pendingSave.current = null;
    // The researcher has seen both versions and chose this one: it replaces the other.
    save({ title: keptDraft.title, content: keptDraft.content }, true);
  };

  // Leaving the memo (Back, another memo) sends a save that is still waiting instead of dropping it.
  useEffect(() => () => {
    clearTimeout(saveTimer.current);
    if (deleting.current) return;
    const pending = pendingSave.current;
    pendingSave.current = null;
    if (pending) save(pending);
  }, [save]);

  // "Close AQDA" sends an edit that still waits and learns whether it was saved.
  useSaveBeforeClosing(() => {
    clearTimeout(saveTimer.current);
    if (deleting.current) return true;
    const pending = pendingSave.current;
    pendingSave.current = null;
    return pending ? save(pending) : true;
  });

  const candidates = buildMentionCandidates(codes, memos, memo.id);

  return (
    <div className="flex flex-col h-full">
      <div className="px-3 py-2 border-b border-gray-100 flex items-center gap-2">
        <button onClick={onBack} className="text-xs text-gray-500 hover:text-gray-700">&larr; Back</button>
        <button
          onClick={() => { if (!deleteMut.isPending && confirm('Delete this memo?')) deleteMut.mutate(); }}
          className="ml-auto p-1 text-gray-400 hover:text-red-500"
        >
          <Trash2 size={13} />
        </button>
      </div>
      {memo.document_id && memo.document_name && (
        <button
          onClick={() => onNavigate?.(memo.document_id!, memo.start_pos ?? undefined, memo.end_pos ?? undefined)}
          className="mx-3 mt-2 flex items-center gap-1.5 text-xs text-indigo-600 hover:text-indigo-800 hover:underline"
          title="Open the linked passage"
        >
          <FileText size={12} className="shrink-0" />
          <span className="truncate">Go to {memo.document_name}</span>
        </button>
      )}
      {memo.code_name && (
        <p className="mx-3 mt-2 flex items-center gap-1.5 text-xs text-gray-500">
          <Tag size={12} className="shrink-0" />
          <span className="truncate">On the code “{memo.code_name}”</span>
        </p>
      )}
      {saveFailed && !draftDiffers && (
        <p className="mx-3 mt-2 text-xs text-red-600">
          This memo could not be saved. AQDA keeps your edit and lists it under Memos until it
          is saved or you discard it.
        </p>
      )}
      {draftDiffers && (
        <div className="mx-3 mt-2 rounded-md border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900">
          <p>An edit you made could not be saved, because the memo was changed somewhere else in the meantime (in another window, or by a version from the shared folder).</p>
          <p className="mt-1 italic text-amber-800">
            {keptDraft && (keptDraft.title !== title ? `“${keptDraft.title}”: ` : '')}
            {keptDraft && (keptDraft.content.length > 160 ? `${keptDraft.content.slice(0, 160)}…` : keptDraft.content)}
          </p>
          <p className="mt-1">Restoring replaces the text shown below with your edit.</p>
          <div className="mt-1.5 flex gap-2">
            <button onClick={restoreDraft} className="font-medium underline hover:text-amber-950">
              Restore my edit
            </button>
            <button onClick={() => keptDraft && dropMemoDraft(keptDraft.key)} className="underline hover:text-amber-950">
              Discard it
            </button>
          </div>
        </div>
      )}
      <input
        value={title}
        onChange={(e) => { setTitle(e.target.value); scheduleSave(e.target.value, content); }}
        className="px-3 py-2 text-sm font-medium border-b border-gray-100 focus:outline-none"
        placeholder="Memo title"
      />
      {editing ? (
        <MentionTextarea
          fill
          autoFocus
          className="flex-1"
          textClassName="px-3 py-2 text-sm"
          value={content}
          onChange={(v) => { setContent(v); scheduleSave(title, v); }}
          candidates={candidates}
          placeholder="Write your memo here… (type @ to reference a code or memo)"
          onBlur={() => setEditing(false)}
        />
      ) : (
        <MentionView
          value={content}
          candidates={candidates}
          onJump={onJumpToMention}
          onEdit={() => setEditing(true)}
          className="flex-1 overflow-auto px-3 py-2 text-sm text-gray-800"
          placeholder="Write your memo here… (type @ to reference a code or memo)"
        />
      )}
    </div>
  );
}

export function MemoPanel({
  projectId, codes, selectedMemoId, onSelectMemo, onJumpToMention,
  selectedDocId, selectedDocName, onNavigate,
}: Props) {
  const queryClient = useQueryClient();
  const [showNew, setShowNew] = useState(false);
  const [newTitle, setNewTitle] = useState('');
  const [attachToDoc, setAttachToDoc] = useState(true);

  const { data: memoList = [] } = useQuery({
    queryKey: ['memos', projectId],
    queryFn: () => memosApi.list({ project_id: projectId }),
  });

  // A second Enter right after the first must not create the memo twice. The mark is set
  // at once and taken back only when the form has closed (or the request failed): a key
  // pressed right after a success still finds the filled form.
  const creating = useRef(false);
  useEffect(() => { if (!showNew) creating.current = false; }, [showNew]);

  const createMut = useMutation({
    mutationFn: (vars: { title: string; document_id: number | null }) =>
      memosApi.create({
        project_id: projectId,
        title: vars.title,
        content: '',
        document_id: vars.document_id ?? undefined,
      }),
    onSuccess: (memo) => {
      queryClient.invalidateQueries({ queryKey: ['memos', projectId] });
      onSelectMemo(memo.id);
      setShowNew(false);
      setNewTitle('');
    },
    onError: (error: Error) => {
      creating.current = false;
      alert(`The memo could not be created. ${readableError(error)}`);
    },
  });

  const keptDrafts = useMemoDrafts(projectId);

  // Deleting from the list waits for earlier memo saves and forgets the memo's kept edit.
  const deleteMut = useMutation({
    mutationFn: (memo: Memo) => queueMemoRequest(() => memosApi.delete(memo.id)),
    onSuccess: (_, memo) => {
      dropMemoDraft(memoDraftKey(memo));
      queryClient.invalidateQueries({ queryKey: ['memos', projectId] });
      onSelectMemo(null);
    },
    onError: (error: Error) => alert(`The memo could not be deleted. ${readableError(error)}`),
  });

  const selectedMemo = memoList.find((m: Memo) => m.id === selectedMemoId);

  const submitNew = () => {
    if (!newTitle.trim() || creating.current) return;
    creating.current = true;
    createMut.mutate({
      title: newTitle.trim(),
      document_id: attachToDoc && selectedDocId ? selectedDocId : null,
    });
  };

  if (selectedMemo) {
    return (
      <MemoDetail
        key={selectedMemo.id}
        memo={selectedMemo}
        codes={codes}
        memos={memoList}
        projectId={projectId}
        onBack={() => onSelectMemo(null)}
        onNavigate={onNavigate}
        onJumpToMention={onJumpToMention}
      />
    );
  }

  return (
    <div className="p-2">
      <PanelActions>
        <button
          onClick={() => setShowNew(true)}
          className="p-1 text-gray-400 hover:text-indigo-600 rounded hover:bg-gray-100"
          title="New memo"
        >
          <Plus size={16} />
        </button>
      </PanelActions>

      {showNew && (
        <div className="mb-2">
          <input
            autoFocus
            placeholder="Memo title"
            value={newTitle}
            onChange={(e) => setNewTitle(e.target.value)}
            className="w-full px-2 py-1.5 text-sm border border-gray-300 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
            onKeyDown={(e) => {
              if (e.key === 'Enter') submitNew();
              if (e.key === 'Escape') { setShowNew(false); setNewTitle(''); }
            }}
          />
          <div className="mt-1.5 px-1 flex items-center justify-between gap-2">
          {selectedDocId ? (
            <label className="flex items-center gap-1.5 min-w-0 text-xs text-gray-500 cursor-pointer">
              <input
                type="checkbox"
                checked={attachToDoc}
                onChange={(e) => setAttachToDoc(e.target.checked)}
                className="w-3.5 h-3.5 rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
              />
              <span className="truncate">Link to “{selectedDocName ?? 'current document'}”</span>
            </label>
          ) : <span />}
            <button
              onClick={submitNew}
              disabled={!newTitle.trim() || createMut.isPending}
              className="text-xs px-2 py-1 rounded bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed shrink-0"
            >
              Create
            </button>
          </div>
        </div>
      )}

      {keptDrafts.map((draft) => {
        const memo = memoList.find((m: Memo) => memoDraftKey(m) === draft.key);
        return (
          <div key={draft.key} className="mb-2 rounded-md border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900">
            <p className="flex items-start gap-1.5">
              <AlertTriangle size={13} className="mt-0.5 shrink-0" />
              <span>An edit to “{draft.title || 'Untitled memo'}” could not be saved.</span>
            </p>
            <div className="mt-1.5 flex gap-2 pl-5">
              {memo ? (
                <button onClick={() => onSelectMemo(memo.id)} className="font-medium underline">
                  Open the memo
                </button>
              ) : (
                <button
                  onClick={() => navigator.clipboard.writeText(`${draft.title}\n\n${draft.content}`)}
                  className="font-medium underline"
                >
                  Copy the text
                </button>
              )}
              <button onClick={() => dropMemoDraft(draft.key)} className="underline">Discard it</button>
            </div>
          </div>
        );
      })}

      {memoList.length === 0 && !showNew ? (
        <p className="text-sm text-gray-400 text-center py-8">No memos yet</p>
      ) : (
        <div className="space-y-0.5">
          {memoList.map((memo: Memo) => (
            <div key={memo.id} className="group flex items-start rounded-md hover:bg-gray-50">
              <button
                onClick={() => onSelectMemo(memo.id)}
                className="flex-1 min-w-0 text-left px-3 py-2"
              >
                <div className="flex items-center gap-2">
                  <StickyNote size={13} className="text-amber-500 shrink-0" />
                  <span className="text-sm text-gray-700 truncate">
                    {memo.title || 'Untitled memo'}
                  </span>
                </div>
                {memo.document_name && (
                  <span className="ml-5 mt-0.5 flex items-center gap-1 text-[10px] text-indigo-500">
                    <FileText size={10} className="shrink-0" />
                    <span className="truncate">{memo.document_name}</span>
                  </span>
                )}
                {memo.code_name && (
                  <span className="ml-5 mt-0.5 flex items-center gap-1 text-[10px] text-indigo-500">
                    <Tag size={10} className="shrink-0" />
                    <span className="truncate">{memo.code_name}</span>
                  </span>
                )}
                {memo.content && (
                  <p className="text-xs text-gray-400 mt-0.5 truncate ml-5">
                    {[...memo.content].slice(0, 60).join('')}
                  </p>
                )}
              </button>
              <div className="hidden group-hover:flex items-center gap-0.5 pr-2 pt-2 shrink-0">
                <button
                  onClick={() => onSelectMemo(memo.id)}
                  className="p-0.5 text-gray-400 hover:text-gray-600"
                  title="Edit memo"
                >
                  <Pencil size={12} />
                </button>
                <button
                  onClick={() => { if (!deleteMut.isPending && confirm('Delete this memo?')) deleteMut.mutate(memo); }}
                  className="p-0.5 text-gray-400 hover:text-red-500"
                  title="Delete memo"
                >
                  <Trash2 size={12} />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
