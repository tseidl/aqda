import { useState, useMemo, useRef, useEffect, useCallback, type DragEvent } from 'react';
import { useSaveBeforeClosing } from './saveBeforeClosing';
import { useMutation, useQueryClient, useQuery } from '@tanstack/react-query';
import { ChevronRight, ChevronDown, Plus, Trash2, Pencil, Sparkles, Copy, GripVertical, RotateCcw, ListChecks, Merge, ArrowDownAZ, Search, X } from 'lucide-react';
import { codes as codesApi, settings as settingsApi, ai, type Code, type DeletedCode, type GenerationTiming, type Memo } from '../api';
import { MentionTextarea, MentionView } from './MentionTextarea';
import { buildMentionCandidates, type MentionCandidate } from './mentions';
import { AnswerTiming, GenerationProgress } from './GenerationProgress';
import { CodingFieldsDialog } from './CodingFieldsDialog';
import { MergeCodeDialog } from './MergeCodeDialog';
import { PanelActions } from './Panel';
import { compareSiblings, filterCodes, type CodeSort } from './codeOrder';
import { readableError } from './codingFields';
import { showNotice } from './notices';

interface Props {
  projectId: number;
  /** The project's codes, already in display order (see `orderCodes`). */
  codes: Code[];
  codeSort: CodeSort;
  onCodeSortChange: (sort: CodeSort) => void;
  memos: Memo[];
  selectedCodeId: number | null;
  onSelectCode: (id: number | null) => void;
  onJumpToMention: (c: MentionCandidate) => void;
  /** Opens the Segments panel with the passages of one code. */
  onShowSegments: (codeId: number) => void;
}

const COLOR_SCHEMES: Record<string, string[]> = {
  Default: ['#6366f1','#ec4899','#f59e0b','#10b981','#3b82f6','#8b5cf6','#ef4444','#14b8a6','#f97316','#06b6d4'],
  // seidlpal's categorical colours (github.com/tseidl/seidlpal), safe for colour-blind readers
  'Color-blind safe': ['#3D649E','#E8772E','#1E452F','#029581','#982F5D','#E8CB48','#DF97AA','#A1CCF1'],
  Pastel: ['#a5b4fc','#f9a8d4','#fcd34d','#6ee7b7','#93c5fd','#c4b5fd','#fca5a5','#5eead4','#fdba74','#67e8f9'],
  Earthy: ['#92400e','#78350f','#365314','#1e3a5f','#4c1d95','#831843','#6b7280','#b45309','#166534','#1e40af'],
  Vivid: ['#dc2626','#2563eb','#16a34a','#d97706','#9333ea','#0891b2','#e11d48','#4f46e5','#059669','#ea580c'],
};

function buildTree(codes: Code[]): Code[] {
  const map = new Map<number, Code & { children: Code[] }>();
  const roots: (Code & { children: Code[] })[] = [];

  for (const c of codes) {
    map.set(c.id, { ...c, children: [] });
  }
  for (const c of codes) {
    const node = map.get(c.id)!;
    if (c.parent_id && map.has(c.parent_id)) {
      map.get(c.parent_id)!.children.push(node);
    } else {
      roots.push(node);
    }
  }
  return roots;
}

// Scroll a list while something is dragged near (or past) its upper or lower edge, faster the
// closer the pointer is to the edge. Not every browser does this by itself: Safari does not.
const SCROLL_ZONE = 56; // pixels from the edge, in a short list a third of its height
const SCROLL_STEP = 16; // most pixels per step (60 steps a second)

function useScrollWhileDragging(dragging: boolean) {
  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!dragging) return;
    let pointer: { x: number; y: number; at: number } | null = null;
    // Browsers repeat "dragover" while the pointer rests, so an old position means that the
    // pointer has left the window.
    const follow = (e: globalThis.DragEvent) => {
      pointer = { x: e.clientX, y: e.clientY, at: Date.now() };
    };
    const step = () => {
      const list = listRef.current;
      if (!list || !pointer || Date.now() - pointer.at > 700) return;
      const box = list.getBoundingClientRect();
      if (pointer.x < box.left || pointer.x > box.right) return;
      const zone = Math.min(SCROLL_ZONE, box.height / 3);
      const nearTop = box.top + zone - pointer.y;
      const nearBottom = pointer.y - (box.bottom - zone);
      const depth = Math.min(1, Math.max(nearTop, nearBottom) / zone);
      if (depth <= 0) return;
      list.scrollTop += (nearTop > nearBottom ? -1 : 1) * Math.ceil(depth * SCROLL_STEP);
    };
    window.addEventListener('dragover', follow, true);
    const timer = window.setInterval(step, 1000 / 60);
    return () => {
      window.removeEventListener('dragover', follow, true);
      window.clearInterval(timer);
    };
  }, [dragging]);
  return listRef;
}

type DropPos = 'before' | 'after' | 'inside';

type DndCtx = {
  draggingId: number | null;
  dropTarget: { id: number; pos: DropPos } | null;
  onDragStart: (id: number) => void;
  onDragOver: (id: number, pos: DropPos) => void;
  onDrop: (id: number, pos: DropPos) => void;
  onDragEnd: () => void;
};

/** True if nodeId is ancestorId itself or sits within ancestorId's subtree. */
function isInSubtree(codes: Code[], nodeId: number, ancestorId: number): boolean {
  const byId = new Map(codes.map((c) => [c.id, c]));
  // A parent loop (possible only in a damaged imported project) must not hang the walk.
  const seen = new Set<number>();
  let cur: number | null = nodeId;
  while (cur != null && !seen.has(cur)) {
    if (cur === ancestorId) return true;
    seen.add(cur);
    cur = byId.get(cur)?.parent_id ?? null;
  }
  return false;
}

/** Read the drop position (before/inside/after) from the pointer's place in a row. */
function dropPosFromEvent(e: DragEvent<HTMLElement>): DropPos {
  const rect = e.currentTarget.getBoundingClientRect();
  const y = e.clientY - rect.top;
  if (y < rect.height * 0.3) return 'before';
  if (y > rect.height * 0.7) return 'after';
  return 'inside';
}

function CodeNode({
  code,
  depth,
  selectedCodeId,
  onSelectCode,
  projectId,
  colors,
  dnd,
  onMerge,
  matches,
}: {
  code: Code & { children?: Code[] };
  depth: number;
  selectedCodeId: number | null;
  onSelectCode: (id: number | null) => void;
  projectId: number;
  colors: string[];
  dnd: DndCtx;
  /** Open the merge dialog for a code. */
  onMerge: (code: Code) => void;
  /** While the list is filtered: the codes that contain the typed text. The others are
   *  shown only because a match sits below them. Null while the list is not filtered. */
  matches: Set<number> | null;
}) {
  const [collapsed, setCollapsed] = useState(false);
  // A filtered list is always open, so a match below a closed code is not hidden.
  const expanded = matches !== null || !collapsed;
  const [editing, setEditing] = useState(false);
  const [editName, setEditName] = useState(code.name);
  const [showColorPicker, setShowColorPicker] = useState(false);
  const queryClient = useQueryClient();

  const updateMut = useMutation({
    mutationFn: (data: Partial<Code>) => codesApi.update(code.id, data),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['codes', projectId] }),
  });

  const deleteMut = useMutation({
    mutationFn: () => codesApi.delete(code.id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['codes', projectId] });
      queryClient.invalidateQueries({ queryKey: ['codes-trash', projectId] });
      queryClient.invalidateQueries({ queryKey: ['codings'] });
      if (selectedCodeId === code.id) onSelectCode(null);
    },
  });

  const confirmDelete = async () => {
    try {
      const impact = await codesApi.deleteImpact(code.id);
      const details = impact.child_count > 0
        ? `\n\nThis also moves ${impact.child_count} child code${impact.child_count === 1 ? '' : 's'} and ${impact.coding_count} coded segment${impact.coding_count === 1 ? '' : 's'} to the code trash.`
        : `\n\n${impact.coding_count} coded segment${impact.coding_count === 1 ? '' : 's'} will move to the code trash.`;
      if (confirm(`Move code "${code.name}" to trash?${details}\n\nYou can restore it under "Deleted codes" at the bottom of the code list.`)) {
        deleteMut.mutate();
      }
    } catch (error) {
      alert(readableError(error));
    }
  };

  const hasChildren = (code.children?.length ?? 0) > 0;
  const isSelected = selectedCodeId === code.id;
  const isDragging = dnd.draggingId === code.id;
  const isDropTarget = dnd.dropTarget?.id === code.id;
  const dropPos = isDropTarget ? dnd.dropTarget!.pos : null;

  return (
    <div>
      <div
        draggable={!editing}
        onDragStart={(e) => {
          e.dataTransfer.effectAllowed = 'move';
          e.dataTransfer.setData('application/x-aqda-code', String(code.id));  // Firefox wants some
          dnd.onDragStart(code.id);
        }}
        onDragOver={(e) => {
          if (dnd.draggingId == null || dnd.draggingId === code.id) return;
          e.preventDefault();
          dnd.onDragOver(code.id, dropPosFromEvent(e));
        }}
        onDrop={(e) => {
          if (dnd.draggingId == null) return;
          e.preventDefault();
          e.stopPropagation();
          dnd.onDrop(code.id, dropPosFromEvent(e));
        }}
        onDragEnd={dnd.onDragEnd}
        className={`flex items-center gap-1 px-2 py-1 cursor-pointer rounded-md mx-1 group ${
          isSelected ? 'bg-indigo-50' : 'hover:bg-gray-50'
        } ${isDragging ? 'opacity-40' : ''} ${
          isDropTarget && dropPos === 'inside' ? 'ring-2 ring-indigo-400 ring-inset' : ''
        }`}
        style={{
          paddingLeft: `${depth * 16 + 8}px`,
          ...(isDropTarget && dropPos === 'before' ? { boxShadow: 'inset 0 2px 0 0 #6366f1' } : {}),
          ...(isDropTarget && dropPos === 'after' ? { boxShadow: 'inset 0 -2px 0 0 #6366f1' } : {}),
        }}
        onClick={() => onSelectCode(isSelected ? null : code.id)}
      >
        <GripVertical
          size={12}
          className="shrink-0 text-gray-300 opacity-0 group-hover:opacity-100 cursor-grab"
        />
        {hasChildren ? (
          <button
            onClick={(e) => { e.stopPropagation(); setCollapsed(expanded); }}
            className="p-0.5 text-gray-400 hover:text-gray-600"
          >
            {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          </button>
        ) : (
          <span className="w-5" />
        )}

        <div className="relative">
          <span
            className="w-3 h-3 rounded-sm shrink-0 cursor-pointer block"
            style={{ backgroundColor: code.color }}
            onClick={(e) => {
              e.stopPropagation();
              setShowColorPicker(!showColorPicker);
            }}
          />
          {showColorPicker && (
            <div
              className="absolute left-0 top-5 z-50 bg-white rounded-lg shadow-xl border border-gray-200 p-2 min-w-[120px]"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="grid grid-cols-5 gap-1">
                {colors.map((c) => (
                  <span
                    key={c}
                    className={`w-5 h-5 rounded-sm cursor-pointer hover:scale-110 transition-transform ${code.color === c ? 'ring-2 ring-offset-1 ring-indigo-500' : ''}`}
                    style={{ backgroundColor: c }}
                    onClick={() => {
                      updateMut.mutate({ color: c });
                      setShowColorPicker(false);
                    }}
                  />
                ))}
              </div>
            </div>
          )}
        </div>

        {editing ? (
          <input
            autoFocus
            value={editName}
            onChange={(e) => setEditName(e.target.value)}
            className="flex-1 px-1 py-0 text-sm border border-indigo-300 rounded focus:outline-none"
            onClick={(e) => e.stopPropagation()}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && editName.trim()) {
                updateMut.mutate({ name: editName.trim() });
                setEditing(false);
              }
              if (e.key === 'Escape') {
                setEditing(false);
                setEditName(code.name);
              }
            }}
            onBlur={() => {
              if (editName.trim() && editName !== code.name) {
                updateMut.mutate({ name: editName.trim() });
              }
              setEditing(false);
            }}
          />
        ) : (
          <span className={`flex-1 text-sm truncate ${matches && !matches.has(code.id) ? 'text-gray-400' : 'text-gray-700'}`} title={code.name}>{code.name}</span>
        )}

        <span className="text-xs text-gray-400">{code.coding_count || ''}</span>

        <div className="hidden group-hover:flex items-center gap-0.5">
          <button
            onClick={(e) => { e.stopPropagation(); setEditing(true); setEditName(code.name); }}
            className="p-0.5 text-gray-400 hover:text-gray-600"
          >
            <Pencil size={12} />
          </button>
          <button
            onClick={(e) => { e.stopPropagation(); onMerge(code); }}
            className="p-0.5 text-gray-400 hover:text-indigo-600"
            title="Merge into…"
          >
            <Merge size={12} />
          </button>
          <button
            onClick={(e) => {
              e.stopPropagation();
              confirmDelete();
            }}
            className="p-0.5 text-gray-400 hover:text-red-500"
          >
            <Trash2 size={12} />
          </button>
        </div>
      </div>

      {expanded && hasChildren && (
        <div>
          {(code.children ?? []).map((child) => (
            <CodeNode
              key={child.id}
              code={child as Code & { children?: Code[] }}
              depth={depth + 1}
              selectedCodeId={selectedCodeId}
              onSelectCode={onSelectCode}
              projectId={projectId}
              colors={colors}
              dnd={dnd}
              onMerge={onMerge}
              matches={matches}
            />
          ))}
        </div>
      )}
    </div>
  );
}

/** Inline editor for a code's description/definition. */
function CodeDescriptionEditor({ code, projectId, codes, memos, onJumpToMention, onShowSegments }: {
  code: Code; projectId: number; codes: Code[]; memos: Memo[];
  onJumpToMention: (c: MentionCandidate) => void;
  onShowSegments: () => void;
}) {
  const queryClient = useQueryClient();
  const [desc, setDesc] = useState(code.description);
  const [editing, setEditing] = useState(false);
  const saveTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const [summaryText, setSummaryText] = useState<string | null>(null);
  const [summaryLoading, setSummaryLoading] = useState(false);
  const [summarySegments, setSummarySegments] = useState({ used: 0, total: 0 });
  const [summaryTiming, setSummaryTiming] = useState<GenerationTiming | undefined>(undefined);
  const [copied, setCopied] = useState(false);
  const [saveFailed, setSaveFailed] = useState(false);
  // confirmedRef: the description known to be stored on the server.
  // pendingRef: the latest local value not yet confirmed saved (debounced or in flight).
  const confirmedRef = useRef(code.description);
  const pendingRef = useRef<string | null>(null);

  // A text that was refused or could not be saved. It is on screen as long as this editor is;
  // when the researcher goes on to something else, a message takes it over.
  const unsavedRef = useRef<{ text: string; reason: string } | null>(null);
  const mounted = useRef(true);
  const codeName = useRef(code.name);
  useEffect(() => { codeName.current = code.name; }, [code.name]);
  const tellUnsaved = useCallback(() => {
    if (!unsavedRef.current) return;
    const { text, reason } = unsavedRef.current;
    unsavedRef.current = null;
    showNotice({
      failed: true,
      text: `The definition of “${codeName.current}” was not saved. ${reason}\n\nYour text: ${text || '(empty)'}`,
    });
  }, []);

  // Set when a save was refused because the definition was changed somewhere else in the
  // meantime (another window, a collaborator's version). The researcher's text stays in
  // the box, the other text is shown beside it, and they choose.
  const [changedElsewhere, setChangedElsewhere] = useState(false);
  const updateMut = useMutation({
    // The save says what the editor started from, so that it cannot replace a change it
    // never saw. `overwrite` is the researcher's choice to keep their own text.
    mutationFn: ({ description, overwrite }: { description: string; overwrite?: boolean }) =>
      codesApi.update(code.id, {
        description,
        base_description: overwrite ? code.description : confirmedRef.current,
      }),
    onMutate: () => { unsavedRef.current = null; },
    onSuccess: (_, { description: value }) => {
      confirmedRef.current = value;
      if (pendingRef.current === value) pendingRef.current = null;
      setSaveFailed(false);
      setChangedElsewhere(false);
      queryClient.invalidateQueries({ queryKey: ['codes', projectId] });
    },
    onError: (error, { description }) => {
      unsavedRef.current = { text: description, reason: readableError(error) };
      if (!mounted.current) tellUnsaved();
      if (error instanceof Error && error.message.startsWith('409')) {
        setChangedElsewhere(true);
        queryClient.invalidateQueries({ queryKey: ['codes', projectId] });
      } else {
        setSaveFailed(true);
      }
    },
  });
  const takeTheirs = () => {
    confirmedRef.current = code.description;
    pendingRef.current = null;
    unsavedRef.current = null;
    setDesc(code.description);
    setChangedElsewhere(false);
  };

  // Accept a change made elsewhere (another tab, a sync) only while the draft is
  // pristine, nothing is waiting to be saved, and the editor is not focused. A
  // refetch that merely echoes our own save changes nothing; a stale refetch while
  // a save is pending can no longer roll the draft back.
  useEffect(() => {
    if (editing || pendingRef.current !== null || desc !== confirmedRef.current) return;
    if (code.description !== confirmedRef.current) {
      confirmedRef.current = code.description;
      setDesc(code.description);
    }
  }, [code.description, desc, editing]);

  const { mutate: saveDescription } = updateMut;
  const handleChange = (value: string) => {
    setDesc(value);
    pendingRef.current = value;
    clearTimeout(saveTimer.current);
    saveTimer.current = setTimeout(() => {
      saveTimer.current = undefined;
      saveDescription({ description: value });
    }, 800);
  };

  // Send an edit that still waits for its save now: when the field is left, and when
  // another code is selected or the project is closed.
  const flushSave = useCallback(() => {
    if (saveTimer.current === undefined) return;
    clearTimeout(saveTimer.current);
    saveTimer.current = undefined;
    if (pendingRef.current !== null) saveDescription({ description: pendingRef.current });
  }, [saveDescription]);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (saveTimer.current === undefined) tellUnsaved();
      else flushSave();
    };
  }, [flushSave, tellUnsaved]);
  // "Close AQDA" sends a definition that still waits and learns whether it was saved.
  const { mutateAsync: saveDescriptionNow } = updateMut;
  useSaveBeforeClosing(() => {
    // A text that was refused or could not be saved is still only in this window.
    if (changedElsewhere || saveFailed) return false;
    if (saveTimer.current === undefined || pendingRef.current === null) return true;
    clearTimeout(saveTimer.current);
    saveTimer.current = undefined;
    return saveDescriptionNow({ description: pendingRef.current }).then(() => true, () => false);
  });

  const handleSummarize = async () => {
    setSummaryLoading(true);
    try {
      const result = await ai.summarizeCode({ project_id: projectId, code_id: code.id });
      setSummaryText(result.summary);
      setSummarySegments({ used: result.segment_count, total: result.total_segments });
      setSummaryTiming(result.timing);
    } catch (error) {
      const detail = readableError(error);
      setSummaryText(`Could not generate summary. ${detail || 'Make sure Ollama is running and an LLM model is selected in Settings.'}`);
      setSummarySegments({ used: 0, total: 0 });
      setSummaryTiming(undefined);
    } finally {
      setSummaryLoading(false);
    }
  };

  const handleCopy = () => {
    if (summaryText) {
      navigator.clipboard.writeText(summaryText);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }
  };

  return (
    <div className={`border-t border-gray-200 bg-gray-50 p-3 shrink-0 overflow-auto ${summaryText && !summaryLoading ? 'max-h-[75%]' : 'max-h-[50%]'}`}>
      <div className="flex items-start gap-2 mb-1.5">
        <span
          className="w-3 h-3 mt-1 rounded-sm shrink-0"
          style={{ backgroundColor: code.color }}
        />
        <span className="text-sm font-medium text-gray-700 min-w-0 break-words">{code.name}</span>
        <button
          onClick={onShowSegments}
          disabled={!code.coding_count}
          className="ml-auto mt-0.5 shrink-0 text-xs text-indigo-600 hover:underline disabled:text-gray-400 disabled:no-underline"
          title="Show these segments"
        >
          {code.coding_count ?? 0} segment{code.coding_count === 1 ? '' : 's'}
        </button>
      </div>
      <label className="block text-xs font-medium text-gray-500 mb-1">Definition / Description</label>
      {editing ? (
        <MentionTextarea
          rows={5}
          autoFocus
          className="border border-gray-200 rounded-md bg-white focus-within:ring-1 focus-within:ring-indigo-500"
          textClassName="px-2.5 py-2 text-sm"
          value={desc}
          onChange={handleChange}
          candidates={buildMentionCandidates(codes, memos)}
          placeholder="Define this code: what it means, when to apply it… (type @ to reference a code or memo)"
          onBlur={() => { setEditing(false); flushSave(); }}
        />
      ) : (
        <MentionView
          value={desc}
          candidates={buildMentionCandidates(codes, memos)}
          onJump={onJumpToMention}
          onEdit={() => setEditing(true)}
          className="min-h-[4.5rem] max-h-40 overflow-auto border border-gray-200 rounded-md bg-white px-2.5 py-2 text-sm text-gray-800"
          placeholder="Define this code: what it means, when to apply it… (type @ to reference a code or memo)"
        />
      )}
      {changedElsewhere && (
        <div className="mt-1.5 rounded-md border border-amber-200 bg-amber-50 px-2.5 py-2 text-xs text-amber-900">
          <p>
            Your text above was not saved: this definition was changed somewhere else in the
            meantime (in another window, or by a collaborator). It now reads:
          </p>
          <p className="mt-1 max-h-24 overflow-auto whitespace-pre-wrap rounded bg-white/70 px-2 py-1 text-gray-800">
            {code.description || '(empty)'}
          </p>
          <div className="mt-1.5 flex gap-3">
            {/* Pressing a button must not take the focus from the text box first: leaving
                the box changes the layout, and the click would then miss the button. */}
            <button
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => saveDescription({ description: desc, overwrite: true })}
              className="font-medium text-amber-900 underline"
            >
              Keep my text
            </button>
            <button
              onMouseDown={(event) => event.preventDefault()}
              onClick={takeTheirs}
              className="font-medium text-amber-900 underline"
            >
              Use the other text
            </button>
          </div>
        </div>
      )}
      <div className="flex items-start justify-between gap-2 mt-1">
        <p className="text-xs text-gray-400">
          {updateMut.isPending
            ? 'Saving...'
            : saveFailed
              ? 'Could not save; it will be retried with your next edit'
              : 'Saved as you type'}
        </p>
        <button
          onClick={handleSummarize}
          disabled={summaryLoading || (code.coding_count ?? 0) === 0}
          className="text-xs text-purple-600 hover:text-purple-700 flex items-center gap-1 shrink-0 disabled:opacity-40 disabled:cursor-not-allowed"
          title={((code.coding_count ?? 0) === 0) ? 'Code some passages first' : 'Generate AI summary of all coded passages'}
        >
          <Sparkles size={11} />
          {summaryLoading ? 'Summarizing...' : 'Summarize Theme'}
        </button>
      </div>

      {summaryLoading && <GenerationProgress className="mt-2" group="summary" />}

      {summaryText && !summaryLoading && (
        <div className="mt-2 p-2.5 bg-purple-50 border border-purple-100 rounded-md">
          <div className="flex items-center justify-between mb-1.5">
            <span className="text-[10px] text-purple-500 font-medium">
              {summarySegments.total === 0 ? '' : summarySegments.used < summarySegments.total
                ? `Based on ${summarySegments.used} of ${summarySegments.total} coded segments, spread over all of them; the rest did not fit the model's context window`
                : `Based on ${summarySegments.total} coded segment${summarySegments.total !== 1 ? 's' : ''}`}
            </span>
            <span className="flex items-center gap-2 shrink-0">
              <button
                onClick={handleCopy}
                className="text-[10px] text-purple-500 hover:text-purple-700 flex items-center gap-0.5"
              >
                <Copy size={10} /> {copied ? 'Copied!' : 'Copy'}
              </button>
              {/* The summary takes room from the code list while it is shown. */}
              <button
                onClick={() => setSummaryText(null)}
                className="text-[10px] text-purple-500 hover:text-purple-700"
                title="Close the summary"
              >
                Close
              </button>
            </span>
          </div>
          <p className="text-xs text-purple-900 leading-relaxed whitespace-pre-wrap">{summaryText}</p>
          <AnswerTiming timing={summaryTiming} className="mt-1.5" />
        </div>
      )}
    </div>
  );
}

/** Deleted codes, one entry per deletion, each restorable exactly as it was deleted. */
function CodeTrash({ projectId }: { projectId: number }) {
  const [open, setOpen] = useState(false);
  const queryClient = useQueryClient();
  const { data: deleted = [], isLoading } = useQuery({
    queryKey: ['codes-trash', projectId],
    queryFn: () => codesApi.trash(projectId),
    enabled: open,
  });

  const restoreMut = useMutation({
    mutationFn: (id: number) => codesApi.restore(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['codes', projectId] });
      queryClient.invalidateQueries({ queryKey: ['codes-trash', projectId] });
      queryClient.invalidateQueries({ queryKey: ['codings'] });
    },
    onError: (error) => alert(readableError(error)),
  });

  // "2 child codes · 14 coded segments · was under Emotions"
  const details = (code: DeletedCode) => [
    code.child_count ? `${code.child_count} child code${code.child_count === 1 ? '' : 's'}` : null,
    `${code.coding_count ?? 0} coded segment${code.coding_count === 1 ? '' : 's'}`,
    code.parent_name ? `was under “${code.parent_name}”` : null,
  ].filter(Boolean).join(' · ');

  return (
    <div className="mt-3 border-t border-gray-100 pt-2 px-2">
      <button
        onClick={() => setOpen(!open)}
        className="flex items-center gap-1 px-1 text-xs text-gray-400 hover:text-gray-600"
      >
        {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        <Trash2 size={12} /> Deleted codes
      </button>
      {open && (
        <div className="mt-1 space-y-1">
          {isLoading ? (
            <p className="px-2 py-1 text-xs text-gray-400">Loading…</p>
          ) : deleted.length === 0 ? (
            <p className="px-2 py-1 text-xs text-gray-400">No deleted codes.</p>
          ) : (
            deleted.map((code) => (
              <div key={code.id} className="flex items-start gap-2 rounded-md px-2 py-1.5 hover:bg-gray-50">
                <span className="mt-1 w-2.5 h-2.5 rounded-sm shrink-0" style={{ backgroundColor: code.color }} />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm text-gray-600">{code.name}</p>
                  <p className="text-[11px] text-gray-400">{details(code)}</p>
                </div>
                <button
                  onClick={() => restoreMut.mutate(code.id)}
                  disabled={restoreMut.isPending}
                  className="flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-xs text-indigo-600 hover:bg-indigo-50 disabled:opacity-50"
                  title="Restore this code with the child codes and coded segments deleted with it"
                >
                  <RotateCcw size={11} /> Restore
                </button>
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
}

export function CodeTree({ projectId, codes, codeSort, onCodeSortChange, memos, selectedCodeId, onSelectCode, onJumpToMention, onShowSegments }: Props) {
  const [showNew, setShowNew] = useState(false);
  const [newName, setNewName] = useState('');
  const [newDesc, setNewDesc] = useState('');
  // The dialog that defines the project's coding fields.
  const [showFields, setShowFields] = useState(false);
  // The code being merged into another one (merge dialog open).
  const [mergeSource, setMergeSource] = useState<Code | null>(null);
  const queryClient = useQueryClient();
  // Text typed into "Find a code": the list shows the matching codes and their parents.
  const [filter, setFilter] = useState('');
  const filtered = useMemo(() => filterCodes(codes, filter), [codes, filter]);
  const filtering = filter.trim() !== '';
  const tree = useMemo(() => buildTree(filtered.shown), [filtered]);
  const mentionCandidates = useMemo(() => buildMentionCandidates(codes, memos), [codes, memos]);
  const selectedCode = codes.find((c) => c.id === selectedCodeId);

  const { data: currentSettings } = useQuery({
    queryKey: ['settings'],
    queryFn: settingsApi.get,
    staleTime: 60000,
  });
  const colors = COLOR_SCHEMES[currentSettings?.color_scheme ?? 'Default'] ?? COLOR_SCHEMES.Default;

  // A second Enter right after the first must not create the code twice. The mark is set
  // at once and taken back only when the form has closed (or the request failed): a key
  // pressed right after a success still finds the filled form.
  const creatingCode = useRef(false);
  useEffect(() => { if (!showNew) creatingCode.current = false; }, [showNew]);

  const createMut = useMutation({
    mutationFn: (data: { name: string; parent_id?: number; description?: string }) =>
      codesApi.create({ project_id: projectId, color: colors[codes.length % colors.length], ...data }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['codes', projectId] });
      setNewName('');
      setNewDesc('');
      setShowNew(false);
    },
    onError: (error: Error) => {
      creatingCode.current = false;
      alert(`The code could not be created. ${readableError(error)}`);
    },
  });

  const submitNewCode = () => {
    if (!newName.trim() || creatingCode.current) return;
    creatingCode.current = true;
    createMut.mutate({
      name: newName.trim(),
      parent_id: selectedCodeId ?? undefined,
      description: newDesc.trim() || undefined,
    });
  };

  // --- Drag-and-drop reorganization ---
  const [draggingId, setDraggingId] = useState<number | null>(null);
  const [dropTarget, setDropTarget] = useState<{ id: number; pos: DropPos } | null>(null);
  const listRef = useScrollWhileDragging(draggingId != null);

  const handleMove = async (draggedId: number, targetId: number | null, pos: DropPos) => {
    const dragged = codes.find((c) => c.id === draggedId);
    if (!dragged) return;
    const target = targetId == null ? null : codes.find((c) => c.id === targetId);
    // Can't drop a code into itself or its own subtree (server also rejects cycles).
    if (targetId != null && (!target || isInSubtree(codes, targetId, draggedId))) return;

    // A code restored while its parent is still in the trash is shown at the top level;
    // for placing codes it counts as a top-level code.
    const ids = new Set(codes.map((c) => c.id));
    const parentOf = (c: Code): number | null =>
      c.parent_id != null && ids.has(c.parent_id) ? c.parent_id : null;

    const newParent: number | null =
      pos === 'inside' ? (target ? target.id : null) : target ? parentOf(target) : null;
    const siblings = codes
      .filter((c) => parentOf(c) === newParent && c.id !== draggedId)
      .sort((a, b) => compareSiblings(a, b, 'manual'));

    const updates: Promise<unknown>[] = [];
    if (codeSort === 'name') {
      // Sorted by name, a code's place among its siblings is not the researcher's to
      // choose: dragging only moves it under another code (or to the top level). It joins
      // the end of siblings that have an own order, as a new code would.
      if ((dragged.parent_id ?? null) !== newParent) {
        const last = Math.max(0, ...siblings.map((c) => c.sort_order));
        updates.push(codesApi.update(dragged.id, { parent_id: newParent, sort_order: last > 0 ? last + 1 : 0 }));
      }
    } else {
      // Destination siblings in current display order, with the dragged code put in.
      let insertIdx = siblings.length;
      if (pos !== 'inside' && target) {
        const ti = siblings.findIndex((c) => c.id === target.id);
        if (ti >= 0) insertIdx = pos === 'before' ? ti : ti + 1;
      }
      const ordered = [...siblings.slice(0, insertIdx), dragged, ...siblings.slice(insertIdx)];

      // The new parent and the order of all siblings are saved as one change, so the
      // order is never left half saved.
      const moved = (dragged.parent_id ?? null) !== newParent
        || ordered.some((c, idx) => c.sort_order !== idx);
      if (moved) {
        updates.push(codesApi.reorder({
          project_id: projectId, parent_id: newParent, moved_id: dragged.id,
          ordered_ids: ordered.map((c) => c.id),
        }));
      }
    }
    if (updates.length) {
      try {
        await Promise.all(updates);
      } catch (error) {
        alert(readableError(error));
      } finally {
        queryClient.invalidateQueries({ queryKey: ['codes', projectId] });
      }
    }
  };

  const dnd: DndCtx = {
    draggingId,
    dropTarget,
    onDragStart: (id) => setDraggingId(id),
    onDragOver: (id, pos) => setDropTarget({ id, pos }),
    onDrop: (id, pos) => {
      if (draggingId != null) handleMove(draggingId, id, pos);
      setDraggingId(null);
      setDropTarget(null);
    },
    onDragEnd: () => {
      setDraggingId(null);
      setDropTarget(null);
    },
  };

  return (
    <div className="flex flex-col h-full">
      <div
        ref={listRef}
        className="flex-1 overflow-auto py-2"
        onDragOver={(e) => {
          if (draggingId != null) e.preventDefault();
        }}
        onDrop={(e) => {
          // Dropped on empty space (node drops stop propagation) -> move to top level.
          if (draggingId == null) return;
          e.preventDefault();
          handleMove(draggingId, null, 'inside');
          setDraggingId(null);
          setDropTarget(null);
        }}
      >
        <PanelActions>
            <button
              onClick={() => setShowFields(true)}
              className="flex items-center gap-1 px-1.5 py-1 text-xs text-gray-400 hover:text-indigo-600 rounded hover:bg-gray-100"
              title="Coding fields: questions answered each time a code is applied"
            >
              <ListChecks size={13} /> Fields
            </button>
            <button
              onClick={() => onCodeSortChange(codeSort === 'name' ? 'manual' : 'name')}
              aria-pressed={codeSort === 'name'}
              className={`p-1 rounded hover:bg-gray-100 ${codeSort === 'name' ? 'bg-indigo-50 text-indigo-600' : 'text-gray-400 hover:text-indigo-600'}`}
              title={codeSort === 'name'
                ? 'Codes are sorted A–Z. Click to show them in your own order again.'
                : 'Sort codes A–Z (your own order is kept and can be shown again)'}
            >
              <ArrowDownAZ size={14} />
            </button>
            <button
              onClick={() => setShowNew(true)}
              className="p-1 text-gray-400 hover:text-indigo-600 rounded hover:bg-gray-100"
              title="New code"
            >
              <Plus size={16} />
            </button>
        </PanelActions>
        {(codes.length > 0 || filtering) && (
          <div className="relative mx-2 mb-2">
            <Search size={12} className="absolute left-2 top-1/2 -translate-y-1/2 text-gray-400 pointer-events-none" />
            <input
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Escape') setFilter(''); }}
              placeholder="Find a code…"
              aria-label="Find a code"
              className="w-full text-xs pl-7 pr-6 py-1.5 rounded-md border border-gray-200 bg-gray-50 focus:bg-white focus:border-indigo-300 focus:outline-none"
            />
            {filtering && (
              <button
                onClick={() => setFilter('')}
                className="absolute right-1.5 top-1/2 -translate-y-1/2 text-gray-400 hover:text-gray-600"
                title="Show all codes"
              >
                <X size={12} />
              </button>
            )}
          </div>
        )}
        {showFields && <CodingFieldsDialog projectId={projectId} onClose={() => setShowFields(false)} />}
        {mergeSource && (
          <MergeCodeDialog
            projectId={projectId}
            source={mergeSource}
            codes={codes}
            selectedCodeId={selectedCodeId}
            onSelectCode={onSelectCode}
            onClose={() => setMergeSource(null)}
          />
        )}

        {showNew && (
          <div className="mx-2 mb-2 space-y-1.5">
            <input
              autoFocus
              placeholder="Code name"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              className="w-full px-2 py-1.5 text-sm border border-gray-300 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
              onKeyDown={(e) => {
                if (e.key === 'Enter' && newName.trim()) submitNewCode();
                if (e.key === 'Escape') { setShowNew(false); setNewName(''); setNewDesc(''); }
              }}
            />
            <MentionTextarea
              rows={2}
              className="border border-gray-300 rounded-md focus-within:ring-1 focus-within:ring-indigo-500"
              textClassName="px-2 py-1.5 text-sm"
              value={newDesc}
              onChange={setNewDesc}
              candidates={mentionCandidates}
              placeholder="Definition (optional) — type @ to reference a code or memo"
            />
            <div className="flex items-center justify-between gap-2">
              <p className="text-xs text-gray-400 px-1 truncate">
                {selectedCodeId
                  ? `Under “${codes.find((c) => c.id === selectedCodeId)?.name}”`
                  : 'Top level'}
              </p>
              <button
                onClick={submitNewCode}
                disabled={!newName.trim() || createMut.isPending}
                className="text-xs px-2 py-1 rounded bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed shrink-0"
              >
                Create
              </button>
            </div>
          </div>
        )}

        {filtering && tree.length === 0 ? (
          <p className="text-sm text-gray-400 text-center py-4 px-4">
            No code contains “{filter.trim()}”.
          </p>
        ) : tree.length === 0 && !showNew ? (
          <p className="text-sm text-gray-400 text-center py-8 px-4">
            No codes yet. Click + to create one, or select text in a document.
          </p>
        ) : (
          tree.map((code) => (
            <CodeNode
              key={code.id}
              code={code}
              depth={0}
              selectedCodeId={selectedCodeId}
              onSelectCode={onSelectCode}
              projectId={projectId}
              colors={colors}
              dnd={dnd}
              onMerge={setMergeSource}
              matches={filtering ? filtered.matches : null}
            />
          ))
        )}
        <CodeTrash projectId={projectId} />
      </div>

      {/* Code description editor — shown when a code is selected */}
      {selectedCode && (
        <CodeDescriptionEditor
          key={selectedCode.id}
          code={selectedCode}
          projectId={projectId}
          codes={codes}
          memos={memos}
          onJumpToMention={onJumpToMention}
          onShowSegments={() => onShowSegments(selectedCode.id)}
        />
      )}
    </div>
  );
}
