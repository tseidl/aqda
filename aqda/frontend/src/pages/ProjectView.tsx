import { useState, useCallback, useRef, useMemo, useEffect } from 'react';
import { useParams, Link, useNavigate } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  ArrowLeft, Upload, FileText, Tags, StickyNote, Search,
  Download, ChevronDown, Sparkles, Plus, Trash2, Settings,
  Filter, LayoutList, CheckSquare, Square, Tag, EyeOff, Cloud, AlertTriangle, Pencil,
  FolderOpen, X,
} from 'lucide-react';
import {
  projects, documents, codes, codings, memos, shared, sharedVersionSaved,
  type Code, type Document as Doc, type Memo, type SkippedUpload,
} from '../api';
import { CodeTree } from '../components/CodeTree';
import { DocumentViewer } from '../components/DocumentViewer';
import { MemoPanel } from '../components/MemoPanel';
import { SegmentsBrowser } from '../components/SegmentsBrowser';
import { AiPanel } from '../components/AiPanel';
import type { MentionCandidate } from '../components/mentions';
import { useSelectionRepair } from '../components/selectionRepair';
import { CloseAqdaButton } from '../components/CloseAqdaButton';
import { TableImportDialog } from '../components/TableImportDialog';
import { RUN_PAUSE_PREFIX } from '../components/coderLayers';
import { orderCodes, type CodeSort } from '../components/codeOrder';
import { useStoredState } from '../components/storedState';
import { dropMemoDraftsOfProject, keepMemoDraft } from '../components/memoDrafts';

type Tab = 'codes' | 'documents' | 'memos' | 'segments' | 'ai';

// Identities used to re-find a selection after a collaborator's version replaced IDs.
const identifyDoc = (d: Doc) => `${d.name}\u0000${d.created_at}`;
const identifyCode = (c: Code) => `${c.name}\u0000${c.created_at}`;
const NO_CODES: Code[] = [];
// Spreadsheets go through the table import, where the researcher picks the text column.
const isTableFile = (file: File) => /\.(csv|tsv|xlsx)$/i.test(file.name);
const identifyMemo = (m: Memo) => `${m.title}\u0000${m.created_at}`;

// Whether the list of documents and the open document show the same state of a document.
function sameListedState(listed: Doc, open: Doc): boolean {
  const variables = (d: Doc) => JSON.stringify(
    Object.entries(d.variables ?? {}).sort(([a], [b]) => a.localeCompare(b)),
  );
  return listed.modified_at === open.modified_at && listed.name === open.name
    && (listed.label ?? '') === (open.label ?? '') && variables(listed) === variables(open)
    && Boolean(listed.exclude_from_ai) === Boolean(open.exclude_from_ai);
}

// Plural-aware count, e.g. "1 coded segment" / "3 coded segments".
const countOf = (n: number, noun: string) => `${n} ${noun}${n === 1 ? '' : 's'}`;

export function ProjectView() {
  const { projectId: pid } = useParams();
  const projectId = Number(pid);
  const queryClient = useQueryClient();
  const navigate = useNavigate();

  const [activeTab, setActiveTab] = useState<Tab>('documents');
  // The AI panel is created when first opened and then kept (hidden) while other tabs are
  // open, so its results and a running task are still there on return.
  const [aiOpened, setAiOpened] = useState(false);
  if (activeTab === 'ai' && !aiOpened) setAiOpened(true);
  const [selectedDocId, setSelectedDocId] = useState<number | null>(null);
  const [selectedCodeId, setSelectedCodeId] = useState<number | null>(null);
  const [selectedMemoId, setSelectedMemoId] = useState<number | null>(null);
  const [showExportMenu, setShowExportMenu] = useState(false);
  const [renamingProject, setRenamingProject] = useState(false);
  const [projectNameDraft, setProjectNameDraft] = useState('');
  const [collaborationNotice, setCollaborationNotice] = useState<string | null>(null);
  const [showCollaborationPicker, setShowCollaborationPicker] = useState(false);
  const [collaborationPickerError, setCollaborationPickerError] = useState<string | null>(null);
  const [sidebarWidth, setSidebarWidth] = useState(280);
  const isResizing = useRef(false);
  const lastProjectState = useRef<string | undefined>(undefined);

  // Document list controls
  const [docSort, setDocSort] = useState<'name' | 'date' | 'type'>('name');
  const [docFilter, setDocFilter] = useState<'all' | 'text' | 'pdf' | 'image' | 'audio'>('all');
  const [docVarFilters, setDocVarFilters] = useState<Record<string, string>>({});
  const [showDocVars, setShowDocVars] = useState(false);
  const [showDocControls, setShowDocControls] = useState(false);
  // A passage to flash after navigating to it (from memos, segments, or AI results). It belongs
  // to one document, so it is never drawn on another one.
  const [highlight, setHighlight] = useState<{ docId: number; start: number; end: number } | null>(null);
  const [uploadProgress, setUploadProgress] = useState<{ completed: number; total: number } | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [uploadNotice, setUploadNotice] = useState<string | null>(null);
  // Files the last import skipped, listed in full until dismissed.
  const [skippedFiles, setSkippedFiles] = useState<SkippedUpload[]>([]);
  // A spreadsheet waiting for the researcher to choose its text column.
  const [tableFile, setTableFile] = useState<File | null>(null);
  const [selectedDocIds, setSelectedDocIds] = useState<Set<number>>(new Set());
  const [selectionMode, setSelectionMode] = useState(false);
  const [renamingDocId, setRenamingDocId] = useState<number | null>(null);
  const [renameValue, setRenameValue] = useState('');
  const [taggingDocId, setTaggingDocId] = useState<number | null>(null);
  const [tagValue, setTagValue] = useState('');
  const [docSearch, setDocSearch] = useState('');

  // Drag-to-resize sidebar
  const startResize = useCallback((e: React.MouseEvent) => {
    e.preventDefault();
    isResizing.current = true;
    const startX = e.clientX;
    const startWidth = sidebarWidth;

    const onMove = (ev: MouseEvent) => {
      if (!isResizing.current) return;
      const newWidth = Math.max(200, Math.min(600, startWidth + ev.clientX - startX));
      setSidebarWidth(newWidth);
    };
    const onUp = () => {
      isResizing.current = false;
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  }, [sidebarWidth]);

  // Queries
  const { data: project } = useQuery({
    queryKey: ['project', projectId],
    queryFn: () => projects.get(projectId),
    refetchInterval: 3000,
  });

  // What tells that the project's contents changed somewhere else. The revision alone does
  // not: a colleague's version that replaces this one can carry the same number (every
  // record then has a new ID), so the version and the time of change count as well.
  const projectState = project?.revision === undefined
    ? undefined
    : [project.revision, project.head_snapshot_id ?? '', project.modified_at ?? ''].join('|');
  useEffect(() => {
    if (projectState === undefined) return;
    if (
      lastProjectState.current !== undefined &&
      lastProjectState.current !== projectState
    ) {
      queryClient.invalidateQueries({ queryKey: ['documents', projectId] });
      queryClient.invalidateQueries({ queryKey: ['codes', projectId] });
      queryClient.invalidateQueries({ queryKey: ['codes-trash', projectId] });
      queryClient.invalidateQueries({ queryKey: ['codings'] });
      queryClient.invalidateQueries({ queryKey: ['memos', projectId] });
      queryClient.invalidateQueries({ queryKey: ['coding-fields', projectId] });
      // A model run's new codings change the revision too; its counts follow.
      queryClient.invalidateQueries({ queryKey: ['model-runs', projectId] });
      queryClient.invalidateQueries({ queryKey: ['model-run'] });
      // An open merge confirmation states counts that may have changed.
      queryClient.invalidateQueries({ queryKey: ['merge-impact'] });
    }
    lastProjectState.current = projectState;
  }, [projectState, projectId, queryClient]);

  // Sync waits while a model run is coding; the server says so in the sync status, which
  // is shown as a notice rather than a problem.
  const syncPausedForRun = Boolean(project?.shared_sync_error?.startsWith(RUN_PAUSE_PREFIX));

  const { data: sharedStatus, isLoading: sharedStatusLoading } = useQuery({
    queryKey: ['shared-status'],
    queryFn: shared.status,
    enabled: showCollaborationPicker,
  });

  const shareMut = useMutation({
    mutationFn: (root: string) => shared.shareProject(projectId, root),
    onSuccess: () => {
      setShowCollaborationPicker(false);
      setCollaborationPickerError(null);
      queryClient.invalidateQueries({ queryKey: ['project', projectId] });
      queryClient.invalidateQueries({ queryKey: ['shared-status'] });
      alert('Collaboration is on. AQDA will save complete snapshots automatically.');
    },
    onError: (error: Error) => setCollaborationPickerError(error.message),
  });

  const chooseCollaborationFolderMut = useMutation({
    mutationFn: shared.chooseFolder,
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['shared-status'] });
      shareMut.mutate(result.path);
    },
    onError: (error: Error) => setCollaborationPickerError(error.message),
  });

  const renameProjectMut = useMutation({
    mutationFn: (name: string) => projects.update(projectId, { name }),
    onSuccess: () => {
      setRenamingProject(false);
      queryClient.invalidateQueries({ queryKey: ['project', projectId] });
      queryClient.invalidateQueries({ queryKey: ['projects'] });
    },
    onError: (error: Error) => alert(error.message),
  });

  const unlinkMut = useMutation({
    mutationFn: (force: boolean) => shared.unlinkProject(projectId, force),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['project', projectId] });
      queryClient.invalidateQueries({ queryKey: ['projects'] });
      queryClient.invalidateQueries({ queryKey: ['shared-status'] });
      alert('Collaboration stopped. The project and all of your work remain safely on this computer.');
    },
    onError: (error: Error, force) => {
      const reason = error.message.replace(/^\d{3}:\s*/, '');
      // The folder cannot be reached: stopping is still possible, but leaves the snapshot there.
      if (!force && /^409:/.test(error.message)) {
        if (confirm(`${reason}\n\nStop sharing anyway? If the folder is gone for good, nothing is lost. If it comes back, the last version this computer saved there stays visible to your collaborators.`)) {
          unlinkMut.mutate(true);
        }
      } else {
        alert(reason);
      }
    },
  });

  const resolveConflictMut = useMutation({
    mutationFn: (choice: 'use_reference' | 'keep_current') =>
      shared.resolveConflict(projectId, choice),
    onSuccess: (result, choice) => {
      // Taking over the reference version deletes the reference copy that is open here;
      // memo edits kept for it in this browser go with it.
      if (choice === 'use_reference') dropMemoDraftsOfProject(projectId);
      setSelectedDocId(null);
      setSelectedCodeId(null);
      setSelectedMemoId(null);
      lastProjectState.current = undefined;
      queryClient.invalidateQueries({ queryKey: ['projects'] });
      queryClient.invalidateQueries({ queryKey: ['projects-trash'] });
      queryClient.invalidateQueries({ queryKey: ['shared-status'] });
      queryClient.invalidateQueries({ queryKey: ['project', result.project_id] });
      queryClient.invalidateQueries({ queryKey: ['documents', result.project_id] });
      queryClient.invalidateQueries({ queryKey: ['codes', result.project_id] });
      queryClient.invalidateQueries({ queryKey: ['codings'] });
      queryClient.invalidateQueries({ queryKey: ['memos', result.project_id] });
      queryClient.invalidateQueries({ queryKey: ['coding-fields', result.project_id] });
      alert(result.message);
      navigate(`/project/${result.project_id}`);
    },
    onError: (error: Error) => setCollaborationNotice(error.message),
  });

  const { data: docList = [], dataUpdatedAt: docsUpdatedAt } = useQuery({
    queryKey: ['documents', projectId],
    queryFn: () => documents.list(projectId),
  });

  // Variable keys -> sorted (value, count) pairs across all docs, for the filter rows.
  // Keys with more than 25 distinct values (IDs, dates) are not offered as filters.
  const docVarOptions = useMemo(() => {
    const byKey = new Map<string, Map<string, number>>();
    for (const d of docList) {
      for (const [k, v] of Object.entries(d.variables ?? {})) {
        const m = byKey.get(k) ?? new Map<string, number>();
        m.set(v, (m.get(v) ?? 0) + 1);
        byKey.set(k, m);
      }
    }
    return [...byKey.entries()]
      .filter(([, m]) => m.size <= 25)
      .map(([k, m]) => [k, [...m.entries()].sort((a, b) => a[0].localeCompare(b[0]))] as const)
      .sort((a, b) => a[0].localeCompare(b[0]));
  }, [docList]);

  // The variable filters that are applied: those whose variable and value are still offered
  // in the filter rows. One whose variable was removed, or got too many values to be
  // offered, would otherwise hide documents without a row that shows why.
  const activeVarFilters = useMemo(() => {
    const offered = new Map(docVarOptions.map(([key, values]) => [key, values.map(([v]) => v)]));
    return Object.fromEntries(
      Object.entries(docVarFilters).filter(([key, value]) => offered.get(key)?.includes(value)),
    );
  }, [docVarFilters, docVarOptions]);
  // Such a filter is forgotten once the documents are known. Kept in hiding, it would come
  // back by itself when its value reappears, with nothing on screen to clear it before.
  if (docsUpdatedAt > 0 && Object.keys(activeVarFilters).length < Object.keys(docVarFilters).length) {
    setDocVarFilters(activeVarFilters);
  }

  // Filtered + sorted documents
  const filteredDocs = useMemo(() => {
    let docs = [...docList];
    if (docSearch.trim()) {
      const q = docSearch.toLowerCase();
      docs = docs.filter((d) => d.name.toLowerCase().includes(q));
    }
    if (docFilter !== 'all') {
      docs = docs.filter((d) => d.source_type === (docFilter === 'text' ? 'text' : docFilter));
    }
    for (const [key, value] of Object.entries(activeVarFilters)) {
      docs = docs.filter((d) => (d.variables?.[key] ?? '') === value);
    }
    docs.sort((a, b) => {
      if (docSort === 'name') return a.name.localeCompare(b.name);
      if (docSort === 'date') return (b.modified_at ?? '').localeCompare(a.modified_at ?? '');
      if (docSort === 'type') return (a.source_type ?? '').localeCompare(b.source_type ?? '');
      return 0;
    });
    return docs;
  }, [docList, docFilter, docSort, docSearch, activeVarFilters]);

  // Selected documents that are shown right now. Deleting acts on these only: a document
  // hidden by the search or a filter since it was selected must not be deleted unseen
  // (documents have no trash).
  const shownSelectedIds = useMemo(
    () => filteredDocs.filter((d: Doc) => selectedDocIds.has(d.id)).map((d: Doc) => d.id),
    [filteredDocs, selectedDocIds],
  );
  // Only documents that still exist count as "selected but hidden": one deleted elsewhere,
  // or re-created under a new ID by a collaborator's version, is simply gone.
  const hiddenSelected = docList.filter((d: Doc) => selectedDocIds.has(d.id)).length
    - shownSelectedIds.length;
  const allShownSelected = filteredDocs.length > 0 && shownSelectedIds.length === filteredDocs.length;


  const { data: loadedCodes = NO_CODES, dataUpdatedAt: codesUpdatedAt } = useQuery({
    queryKey: ['codes', projectId],
    queryFn: () => codes.list(projectId),
  });
  // Every list of codes (code list, coding popup, dropdowns) shows the codes in the same
  // order: each code followed by the codes below it, in the researcher's order or by name.
  const [codeSort, setCodeSort] = useStoredState<CodeSort>('aqda.codeSort', 'manual');
  const codeList = useMemo(() => orderCodes(loadedCodes, codeSort), [loadedCodes, codeSort]);

  // Shared with MemoPanel (same query key) — used for @-mention candidates.
  const { data: memoList = [], dataUpdatedAt: memosUpdatedAt } = useQuery({
    queryKey: ['memos', projectId],
    queryFn: () => memos.list({ project_id: projectId }),
  });

  // A collaborator's version arriving re-creates every record under new IDs; follow
  // the open document, code, and memo to their new IDs or clear them if they are gone.
  useSelectionRepair(selectedDocId, setSelectedDocId, docList, docsUpdatedAt, identifyDoc);
  useSelectionRepair(selectedCodeId, setSelectedCodeId, codeList, codesUpdatedAt, identifyCode);
  useSelectionRepair(selectedMemoId, setSelectedMemoId, memoList, memosUpdatedAt, identifyMemo);

  const {
    data: selectedDoc, dataUpdatedAt: docUpdatedAt, isFetching: docFetching,
  } = useQuery({
    queryKey: ['document', selectedDocId],
    queryFn: () => documents.get(selectedDocId!),
    enabled: !!selectedDocId,
  });

  // The open document is loaded once, while the list of documents is loaded again whenever
  // the project changes (another window, a model run, a collaborator's version). When a
  // list loaded later shows another state of the open document (renamed, tagged, other
  // variables, a new transcript or speaker names), the document is loaded again, so that
  // nobody codes on a text that has been replaced.
  // Each loaded list is compared once: if the reload fails (the document was deleted,
  // AQDA was closed), asking again and again would not help.
  const comparedListAt = useRef(0);
  useEffect(() => {
    if (!selectedDoc || docFetching || docsUpdatedAt <= docUpdatedAt) return;
    if (comparedListAt.current === docsUpdatedAt) return;
    comparedListAt.current = docsUpdatedAt;
    const listed = docList.find((d: Doc) => d.id === selectedDoc.id);
    if (listed && !sameListedState(listed, selectedDoc)) {
      queryClient.invalidateQueries({ queryKey: ['document', selectedDoc.id] });
    }
  }, [selectedDoc, docFetching, docsUpdatedAt, docUpdatedAt, docList, queryClient]);

  const { data: docCodings = [] } = useQuery({
    queryKey: ['codings', 'doc', selectedDocId],
    queryFn: () => codings.list({ document_id: selectedDocId! }),
    enabled: !!selectedDocId,
  });

  // Mutations
  const uploadMut = useMutation({
    mutationFn: async (files: File[]) => {
      setUploadError(null);
      setUploadNotice(null);
      setSkippedFiles([]);
      if (files.length === 1) {
        const d = await documents.upload(projectId, files[0]);
        return { documents: [d], skipped: [] };
      }
      setUploadProgress({ completed: 0, total: files.length });
      return documents.uploadBulk(projectId, files, (completed, total) => {
        setUploadProgress({ completed, total });
      });
    },
    onSuccess: (res) => {
      setUploadProgress(null);
      queryClient.invalidateQueries({ queryKey: ['documents', projectId] });
      if (res.documents.length === 1 && res.skipped.length === 0) setSelectedDocId(res.documents[0].id);
      setSkippedFiles(res.skipped);
    },
    onError: (err) => {
      setUploadProgress(null);
      setUploadError(err instanceof Error ? err.message : 'Upload failed');
    },
  });

  // Deleting documents also removes their codings and turns linked memos into project memos.
  const invalidateAfterDocumentDelete = () => {
    queryClient.invalidateQueries({ queryKey: ['documents', projectId] });
    queryClient.invalidateQueries({ queryKey: ['codes', projectId] });
    queryClient.invalidateQueries({ queryKey: ['codings'] });
    queryClient.invalidateQueries({ queryKey: ['memos', projectId] });
  };

  const deleteDocMut = useMutation({
    mutationFn: documents.delete,
    onSuccess: (_, deletedId) => {
      invalidateAfterDocumentDelete();
      if (selectedDocId === deletedId) setSelectedDocId(null);
      setSelectedDocIds((current) => {
        if (!current.has(deletedId)) return current;
        const rest = new Set(current);
        rest.delete(deletedId);
        return rest;
      });
    },
    onError: (error: Error) => alert(error.message),
  });

  const bulkDeleteMut = useMutation({
    mutationFn: (ids: number[]) => documents.deleteBulk(ids),
    onSuccess: (_result, ids) => {
      invalidateAfterDocumentDelete();
      if (selectedDocId && ids.includes(selectedDocId)) setSelectedDocId(null);
      setSelectedDocIds(new Set());
      setSelectionMode(false);
    },
    onError: (error: Error) => alert(error.message),
  });

  // Ask before deleting documents, stating what is lost for good and what is kept.
  const confirmDocumentDelete = async (ids: number[], question: string) => {
    try {
      const impact = await documents.deleteImpact(ids);
      const one = ids.length === 1;
      const lines = [question, ''];
      lines.push(
        impact.coding_count > 0
          ? `${one ? 'Its' : 'Their'} ${countOf(impact.coding_count, 'coded segment')} will be deleted permanently.`
          : `${one ? 'It has' : 'They have'} no coded segments.`
      );
      if (impact.trashed_coding_count > 0) {
        lines.push(`${countOf(impact.trashed_coding_count, 'removed coded segment')} that could still be restored (from the code trash or a removed model run) will be gone for good.`);
      }
      if (impact.memo_count > 0) {
        lines.push(`${countOf(impact.memo_count, 'memo')} linked to ${one ? 'it' : 'them'} will be kept, each with a note naming the deleted document (and passage).`);
      }
      lines.push('', 'Documents cannot be restored from a trash.');
      return confirm(lines.join('\n'));
    } catch (error) {
      alert(error instanceof Error ? error.message : 'Could not check what would be deleted.');
      return false;
    }
  };

  const renameDocMut = useMutation({
    mutationFn: ({ id, name }: { id: number; name: string }) =>
      documents.update(id, { name }),
    onSuccess: (_, vars) => {
      queryClient.invalidateQueries({ queryKey: ['documents', projectId] });
      // The open document shows its own copy of the name.
      queryClient.invalidateQueries({ queryKey: ['document', vars.id] });
      setRenamingDocId(null);
    },
  });

  const setDocLabelMut = useMutation({
    mutationFn: ({ id, label }: { id: number; label: string }) =>
      documents.update(id, { label }),
    onSuccess: (_, vars) => {
      queryClient.invalidateQueries({ queryKey: ['documents', projectId] });
      queryClient.invalidateQueries({ queryKey: ['document', vars.id] });
      setTaggingDocId(null);
    },
  });

  const parseVarsMut = useMutation({
    mutationFn: () => documents.parseVariables(projectId),
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['documents', projectId] });
      // The open document shows its own copy of the variables.
      queryClient.invalidateQueries({ queryKey: ['document'] });
      alert(`Parsed variables for ${result.updated} of ${result.total} documents.`);
    },
  });

  const showInFlightSaveError = (error: unknown, item: 'coding' | 'memo') => {
    const details = error instanceof Error ? error.message : String(error);
    const alreadyApplied = /^409:\s*/.test(details);
    if (alreadyApplied) {
      setCollaborationNotice(details.replace(/^409:\s*/, ''));
      // The existing coding may have been made in another tab; show it.
      queryClient.invalidateQueries({ queryKey: ['codings'] });
      queryClient.invalidateQueries({ queryKey: ['codes', projectId] });
      return;
    }
    const likelyCollaboratorRefresh = Boolean(
      project?.shared_folder && /(?:^|\s)(400|404|422):/.test(details)
    );
    if (likelyCollaboratorRefresh) {
      setCollaborationNotice(
        item === 'coding'
          ? 'This project changed while you were selecting text, probably because a collaborator\'s version arrived. Nothing was saved from that selection; please select the passage again.'
          : 'This project changed while you were writing that passage memo, probably because a collaborator\'s version arrived. The memo was not saved; its text is kept in the Memos tab, where you can copy it. Please reselect the passage and try again.'
      );
    } else {
      setCollaborationNotice(`AQDA could not save the ${item}. ${details}${item === 'memo' ? ' Its text is kept in the Memos tab, where you can copy it.' : ''}`);
    }
    queryClient.invalidateQueries({ queryKey: ['documents', projectId] });
    queryClient.invalidateQueries({ queryKey: ['codes', projectId] });
  };

  // A one-click coding; the document view may explain a refusal itself (`explainRefusal`
  // returns true then), e.g. when the same coding exists but is hidden in that view.
  const createCodingMut = useMutation({
    mutationFn: ({ data }: {
      data: Parameters<typeof codings.create>[0];
      explainRefusal?: (error: unknown) => boolean;
    }) => codings.create(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['codings'] });
      queryClient.invalidateQueries({ queryKey: ['codes', projectId] });
    },
    onError: (error, { explainRefusal }) => {
      if (explainRefusal?.(error)) {
        queryClient.invalidateQueries({ queryKey: ['codings'] });
        return;
      }
      showInFlightSaveError(error, 'coding');
    },
  });

  const deleteCodingMut = useMutation({
    mutationFn: codings.delete,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['codings'] });
      queryClient.invalidateQueries({ queryKey: ['codes', projectId] });
    },
  });

  const createMemoMut = useMutation({
    mutationFn: memos.create,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['memos', projectId] }),
    onError: (error, memo) => {
      // The passage memo could not be saved; keep what was written, so it can be copied
      // from the Memos tab instead of being lost.
      keepMemoDraft({
        key: `unsaved-passage-memo:${Date.now()}`, projectId,
        title: memo.title ?? '', content: memo.content ?? '',
      });
      showInFlightSaveError(error, 'memo');
      queryClient.invalidateQueries({ queryKey: ['memos', projectId] });
    },
  });

  // Create a memo anchored to the current document + selected passage.
  const handleAddMemo = useCallback(
    (documentId: number, startPos: number, endPos: number, text: string, title?: string, content?: string) => {
      const trimmed = text.trim();
      // Cut by characters, not by code units: half of an emoji makes a text that cannot be stored.
      const letters = [...trimmed];
      const snippet = letters.length > 50 ? letters.slice(0, 50).join('') + '…' : trimmed;
      const note = (content ?? '').trim();
      // Resolves to whether the memo was saved (a failure keeps its text, see above).
      return createMemoMut.mutateAsync({
        project_id: projectId,
        document_id: documentId,
        start_pos: startPos,
        end_pos: endPos,
        title: (title && title.trim()) || snippet || 'Memo',
        content: note || `“${trimmed}”`,
        // The words as selected: the memo is refused if the text there is another by now.
        passage: text,
      }).then(() => true, () => false);
    },
    [projectId, createMemoMut]
  );

  // Open a document, optionally flashing a passage in it.
  const navigateToPassage = useCallback((docId: number, startPos?: number, endPos?: number) => {
    setSelectedDocId(docId);
    setHighlight(startPos !== undefined && endPos !== undefined ? { docId, start: startPos, end: endPos } : null);
  }, []);
  // Stable, so the viewer's 4-second auto-clear is not restarted by every re-render.
  const clearHighlight = useCallback(() => setHighlight(null), []);
  // Opening another document drops the highlight of the previous one (corrected during render,
  // so the old highlight is never drawn on the new document).
  if (highlight && highlight.docId !== selectedDocId) setHighlight(null);

  const handleFileUpload = useCallback(() => {
    const input = document.createElement('input');
    input.type = 'file';
    input.multiple = true;
    input.accept = '.txt,.text,.docx,.pdf,.csv,.tsv,.xlsx,.jpg,.jpeg,.png,.gif,.bmp,.webp,.mp3,.wav,.m4a,.ogg,.flac,.webm,.aac';
    input.onchange = () => {
      const files = Array.from(input.files ?? []);
      // A single spreadsheet opens the table import; in a batch, the import skips it with a note.
      if (files.length === 1 && isTableFile(files[0])) {
        setUploadError(null);
        setUploadNotice(null);
        setTableFile(files[0]);
      } else if (files.length) {
        uploadMut.mutate(files);
      }
    };
    input.click();
  }, [uploadMut]);

  const handleApplyCode = useCallback(
    (codeId: number, startPos: number, endPos: number, text: string,
      explainRefusal?: (error: unknown) => boolean) => {
      if (!selectedDocId) return;
      createCodingMut.mutate({
        data: {
          document_id: selectedDocId,
          code_id: codeId,
          start_pos: startPos,
          end_pos: endPos,
          selected_text: text,
        },
        explainRefusal,
      });
    },
    [selectedDocId, createCodingMut]
  );

  // Jump to a code or memo referenced via an @mention
  const handleJumpToMention = useCallback((c: MentionCandidate) => {
    const numId = Number(c.id.slice(1));
    if (Number.isNaN(numId)) return;
    if (c.kind === 'code') {
      setSelectedCodeId(numId);
      setActiveTab('codes');
    } else {
      setSelectedMemoId(numId);
      setActiveTab('memos');
    }
  }, []);

  const tabs: { key: Tab; label: string; icon: React.ReactNode }[] = [
    { key: 'documents', label: 'Docs', icon: <FileText size={20} /> },
    { key: 'codes', label: 'Codes', icon: <Tags size={20} /> },
    { key: 'memos', label: 'Memos', icon: <StickyNote size={20} /> },
    { key: 'segments', label: 'Segments', icon: <Search size={20} /> },
    { key: 'ai', label: 'AI', icon: <Sparkles size={20} /> },
  ];

  return (
    <div className="h-screen flex flex-col bg-gray-50">
      {/* Header */}
      <header className="bg-white border-b border-gray-200 px-4 py-2 flex items-center justify-between shrink-0">
        <div className="flex items-center gap-3">
          <Link to="/" className="p-1.5 text-gray-500 hover:text-gray-700 rounded hover:bg-gray-100">
            <ArrowLeft size={18} />
          </Link>
          {renamingProject ? (
            <form
              className="flex items-center gap-1.5"
              onSubmit={(event) => {
                event.preventDefault();
                const name = projectNameDraft.trim();
                if (name && name !== project?.name) renameProjectMut.mutate(name);
                else setRenamingProject(false);
              }}
            >
              <input
                autoFocus
                value={projectNameDraft}
                onChange={(event) => setProjectNameDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Escape') setRenamingProject(false);
                }}
                className="w-72 px-2 py-1 text-sm border border-indigo-300 rounded-md focus:outline-none focus:ring-2 focus:ring-indigo-500"
                aria-label="Project name"
              />
              <button
                type="submit"
                disabled={!projectNameDraft.trim() || renameProjectMut.isPending}
                className="px-2 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-50 rounded disabled:opacity-50"
              >
                Save
              </button>
              <button
                type="button"
                onClick={() => setRenamingProject(false)}
                className="px-2 py-1 text-xs text-gray-500 hover:bg-gray-100 rounded"
              >
                Cancel
              </button>
            </form>
          ) : (
            <div className="flex items-center gap-1.5">
              <h1 className="font-semibold text-gray-900">{project?.name ?? '...'}</h1>
              {project && !project.is_conflict_mirror && (
                <button
                  onClick={() => {
                    setProjectNameDraft(project.name);
                    setRenamingProject(true);
                  }}
                  className="p-1 text-gray-300 hover:text-indigo-600 hover:bg-indigo-50 rounded"
                  title={project.shared_folder ? 'Rename project (the managed collaboration folder stays unchanged)' : 'Rename project'}
                >
                  <Pencil size={13} />
                </button>
              )}
            </div>
          )}
        </div>
        <div className="flex items-center gap-2">
          {project?.is_conflict_mirror ? (
            <span className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md bg-amber-50 text-amber-800 text-xs font-medium" title="This reference follows the collaborator's concurrent branch">
              <AlertTriangle size={14} /> Collaborator reference
            </span>
          ) : project?.shared_folder ? (
            <div className="flex items-center gap-1">
              <span className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md text-xs font-medium ${
                syncPausedForRun
                  ? 'bg-blue-50 text-blue-800'
                  : project.shared_sync_error
                  ? 'bg-amber-50 text-amber-800'
                  : 'bg-green-50 text-green-700'
              }`} title={project.shared_sync_error ?? project.shared_folder}>
                <Cloud size={14} /> {syncPausedForRun ? 'Shared · waiting for model run' : project.shared_sync_error ? 'Shared · attention' : sharedVersionSaved(project) ? 'Shared · saved' : 'Shared · saving'}
              </span>
              <button
                onClick={() => {
                  if (confirm('Stop collaboration for this project on this computer? Your local project and all its work will remain safe.')) {
                    unlinkMut.mutate(false);
                  }
                }}
                disabled={unlinkMut.isPending}
                className="px-2 py-1.5 text-xs text-gray-500 hover:text-red-700 hover:bg-red-50 rounded-md disabled:opacity-50"
                title="Stop syncing this project and remove this computer's shared snapshot"
              >
                Stop sharing
              </button>
            </div>
          ) : (
            <button
              onClick={() => {
                setCollaborationPickerError(null);
                setShowCollaborationPicker(true);
              }}
              disabled={shareMut.isPending}
              className="flex items-center gap-1.5 px-3 py-1.5 text-sm bg-blue-50 hover:bg-blue-100 rounded-md text-blue-700 disabled:opacity-50"
              title="Choose where this project should collaborate"
            >
              <Cloud size={15} /> {shareMut.isPending ? 'Starting…' : 'Collaborate'}
            </button>
          )}
          <Link
            to="/settings"
            className="p-1.5 text-gray-400 hover:text-gray-600 rounded hover:bg-gray-100"
            title="Settings"
          >
            <Settings size={16} />
          </Link>
          <button
            onClick={handleFileUpload}
            disabled={uploadMut.isPending}
            className="flex items-center gap-1.5 px-3 py-1.5 text-sm bg-gray-100 hover:bg-gray-200 rounded-md text-gray-700 disabled:opacity-50 disabled:cursor-not-allowed"
          >
            <Upload size={16} /> {uploadMut.isPending ? 'Importing...' : 'Import'}
          </button>
          <div className="relative">
            <button
              onClick={() => setShowExportMenu(!showExportMenu)}
              className="flex items-center gap-1.5 px-3 py-1.5 text-sm bg-gray-100 hover:bg-gray-200 rounded-md text-gray-700"
            >
              <Download size={16} /> Export <ChevronDown size={12} />
            </button>
            {showExportMenu && (
              <div className="absolute right-0 top-full mt-1 bg-white border border-gray-200 rounded-lg shadow-lg py-1 z-50 min-w-[160px]">
                {[
                  { label: 'Save a copy to send (.aqda)', path: 'aqda' },
                  { label: 'REFI-QDA (.qdpx)', path: 'qdpx' },
                  { label: 'Codebook (.qdc)', path: 'qdc' },
                  { label: 'Codings (.csv)', path: 'csv' },
                  {
                    label: 'Statements (.csv)',
                    path: 'statements',
                    note: 'One row per coded segment, with document variables and coding fields',
                  },
                  { label: 'Analysis Data (.json)', path: 'json' },
                ].map((fmt) => (
                  <a
                    key={fmt.path}
                    href={`/api/export/${projectId}/${fmt.path}`}
                    className="block px-4 py-2 text-sm text-gray-700 hover:bg-gray-50"
                    onClick={() => setShowExportMenu(false)}
                  >
                    {fmt.label}
                    {fmt.note && <span className="block text-[11px] leading-snug text-gray-400 max-w-[220px]">{fmt.note}</span>}
                  </a>
                ))}
              </div>
            )}
          </div>
          <CloseAqdaButton />
        </div>
      </header>

      {tableFile && (
        <TableImportDialog
          projectId={projectId}
          file={tableFile}
          onClose={() => setTableFile(null)}
          onImported={(result) => {
            setTableFile(null);
            queryClient.invalidateQueries({ queryKey: ['documents', projectId] });
            setSelectedDocId(result.first_document_id);
            setActiveTab('documents');
            setUploadNotice(
              `Imported ${result.imported} document${result.imported !== 1 ? 's' : ''} from ${tableFile.name}` +
              (result.skipped_empty
                ? `; ${result.skipped_empty} row${result.skipped_empty !== 1 ? 's' : ''} without text ${result.skipped_empty !== 1 ? 'were' : 'was'} skipped.`
                : '.')
            );
          }}
        />
      )}

      {showCollaborationPicker && (
        <div
          className="fixed inset-0 z-[70] flex items-center justify-center bg-gray-950/35 p-4"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !shareMut.isPending) {
              setShowCollaborationPicker(false);
            }
          }}
        >
          <div className="w-full max-w-xl rounded-xl border border-gray-200 bg-white shadow-2xl">
            <div className="flex items-start gap-3 border-b border-gray-100 px-5 py-4">
              <div className="rounded-lg bg-blue-50 p-2 text-blue-700">
                <Cloud size={20} />
              </div>
              <div className="min-w-0 flex-1">
                <h2 className="font-semibold text-gray-900">Where should this project collaborate?</h2>
                <p className="mt-1 text-xs text-gray-500">
                  Choose the shared folder used by this project’s co-authors. AQDA remembers different locations for different teams.
                </p>
              </div>
              <button
                onClick={() => setShowCollaborationPicker(false)}
                disabled={shareMut.isPending || chooseCollaborationFolderMut.isPending}
                className="rounded p-1 text-gray-400 hover:bg-gray-100 hover:text-gray-600 disabled:opacity-40"
                aria-label="Close collaboration location chooser"
              >
                <X size={18} />
              </button>
            </div>

            <div className="max-h-[55vh] space-y-3 overflow-auto p-5">
              {sharedStatusLoading ? (
                <p className="py-4 text-center text-sm text-gray-400">Loading saved locations…</p>
              ) : sharedStatus?.roots.length ? (
                <div className="space-y-2">
                  {sharedStatus.roots.map((root) => (
                    <button
                      key={root.path}
                      onClick={() => {
                        setCollaborationPickerError(null);
                        shareMut.mutate(root.path);
                      }}
                      disabled={!root.available || shareMut.isPending || chooseCollaborationFolderMut.isPending}
                      className="flex w-full items-start gap-3 rounded-lg border border-gray-200 p-3 text-left hover:border-blue-300 hover:bg-blue-50 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <FolderOpen size={18} className="mt-0.5 shrink-0 text-blue-600" />
                      <span className="min-w-0 flex-1">
                        <span className="block text-sm font-medium text-gray-800">{root.name}</span>
                        <span className="mt-0.5 block break-all text-[11px] text-gray-500">{root.path}</span>
                        <span className="mt-1 block text-xs text-gray-400">
                          {root.available
                            ? `${root.project_count} collaborative project${root.project_count === 1 ? '' : 's'} here`
                            : 'This folder is currently unavailable'}
                        </span>
                      </span>
                      <span className="mt-1 text-xs font-medium text-blue-700">Use this folder</span>
                    </button>
                  ))}
                </div>
              ) : (
                <div className="rounded-lg bg-gray-50 px-4 py-3 text-sm text-gray-600">
                  No collaboration locations are saved yet. Choose this project’s shared folder below.
                </div>
              )}

              {collaborationPickerError && (
                <div className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-800">
                  <AlertTriangle size={15} className="mt-0.5 shrink-0" />
                  <span>{collaborationPickerError}</span>
                </div>
              )}

              <button
                onClick={() => {
                  setCollaborationPickerError(null);
                  chooseCollaborationFolderMut.mutate();
                }}
                disabled={shareMut.isPending || chooseCollaborationFolderMut.isPending}
                className="flex w-full items-center justify-center gap-2 rounded-lg border border-dashed border-gray-300 px-3 py-3 text-sm font-medium text-gray-700 hover:border-blue-300 hover:bg-blue-50 hover:text-blue-700 disabled:opacity-50"
              >
                <Plus size={16} />
                {chooseCollaborationFolderMut.isPending ? 'Opening folder chooser…' : 'Choose another shared folder…'}
              </button>
              <p className="text-center text-[11px] text-gray-400">
                Selecting a new folder also saves it for future projects. You can manage saved locations in Settings.
              </p>
            </div>
          </div>
        </div>
      )}

      {project?.shared_sync_error && (
        syncPausedForRun ? (
          <div className="shrink-0 flex items-start gap-3 border-b border-blue-200 bg-blue-50 px-4 py-2.5 text-sm text-blue-950" data-sync-paused>
            <Cloud size={17} className="mt-0.5 shrink-0" />
            <span>{project.shared_sync_error}</span>
          </div>
        ) : (
          <div className="shrink-0 flex items-start gap-3 border-b border-amber-200 bg-amber-50 px-4 py-2.5 text-sm text-amber-900">
            <AlertTriangle size={17} className="mt-0.5 shrink-0" />
            <span>{project.shared_sync_error}</span>
          </div>
        )
      )}

      {Boolean(project?.is_conflict_mirror) && (
        <div className="shrink-0 flex flex-wrap items-center gap-3 border-b border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-950">
          <div className="flex-1 min-w-64">
            <p className="font-medium">Which version should collaboration continue from?</p>
            <p className="text-xs text-blue-800 mt-0.5">
              Agree with your collaborator first. AQDA preserves the version you do not choose.
            </p>
          </div>
          <button
            onClick={() => {
              if (confirm('Use this collaborator version as the shared project on this computer? AQDA will create a full backup and keep your current version as a clearly named local archive.')) {
                resolveConflictMut.mutate('use_reference');
              }
            }}
            disabled={resolveConflictMut.isPending}
            className="px-3 py-1.5 rounded-md bg-blue-700 text-white text-xs font-medium hover:bg-blue-800 disabled:opacity-50"
          >
            Use this version for collaboration
          </button>
          <button
            onClick={() => {
              if (confirm('Keep your current shared version and move this collaborator reference to Trash? If the other branch keeps changing, AQDA will show it again.')) {
                resolveConflictMut.mutate('keep_current');
              }
            }}
            disabled={resolveConflictMut.isPending}
            className="px-3 py-1.5 rounded-md bg-white border border-blue-300 text-blue-800 text-xs font-medium hover:bg-blue-100 disabled:opacity-50"
          >
            Keep my current shared version
          </button>
        </div>
      )}

      {collaborationNotice && (
        <div className="shrink-0 flex items-start gap-3 border-b border-amber-200 bg-amber-50 px-4 py-2.5 text-sm text-amber-900">
          <AlertTriangle size={17} className="mt-0.5 shrink-0" />
          <span className="flex-1">{collaborationNotice}</span>
          <button
            onClick={() => setCollaborationNotice(null)}
            className="text-xs font-medium text-amber-800 hover:text-amber-950 underline"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Main workspace */}
      <div className="flex-1 flex overflow-hidden">
        {/* Icon tab strip */}
        <div className="w-16 border-r border-gray-200 bg-gray-50 flex flex-col items-center py-2 gap-0.5 shrink-0">
          {tabs.map((tab) => (
            <button
              key={tab.key}
              onClick={() => setActiveTab(tab.key)}
              className={`w-14 py-1.5 flex flex-col items-center gap-0.5 rounded-lg transition-colors ${
                activeTab === tab.key
                  ? 'bg-indigo-100 text-indigo-700'
                  : 'text-gray-400 hover:text-gray-600 hover:bg-gray-200'
              }`}
            >
              {tab.icon}
              <span className="text-[10px] leading-tight font-medium">{tab.label}</span>
            </button>
          ))}
        </div>

        {/* Sidebar panel content */}
        <div
          className="border-r border-gray-200 bg-white flex flex-col shrink-0 relative"
          style={{ width: sidebarWidth }}
        >
          {/* Panel header */}
          <div className="px-3 py-2 border-b border-gray-100 flex items-center justify-between shrink-0">
            <span className="text-xs font-semibold text-gray-500 uppercase tracking-wider">
              {tabs.find((t) => t.key === activeTab)?.label}
            </span>
            {activeTab === 'documents' && (
              <div className="flex items-center gap-1">
                {docList.length > 0 && !selectionMode && (
                  <button
                    onClick={() => setSelectionMode(true)}
                    className="p-1 text-gray-400 hover:text-indigo-600 rounded hover:bg-gray-100"
                    title="Select documents"
                  >
                    <CheckSquare size={16} />
                  </button>
                )}
                <button
                  onClick={handleFileUpload}
                  className="p-1 text-gray-400 hover:text-indigo-600 rounded hover:bg-gray-100"
                  title="Add documents"
                >
                  <Plus size={16} />
                </button>
              </div>
            )}
          </div>

          {/* Upload progress */}
          {uploadProgress && (
            <div className="px-3 py-2 border-b border-gray-100 bg-indigo-50 shrink-0">
              <div className="flex items-center justify-between text-xs text-indigo-700 mb-1">
                <span>Importing documents...</span>
                <span>{uploadProgress.completed} / {uploadProgress.total}</span>
              </div>
              <div className="w-full bg-indigo-100 rounded-full h-1.5">
                <div
                  className="bg-indigo-500 h-1.5 rounded-full transition-all"
                  style={{ width: `${(uploadProgress.completed / uploadProgress.total) * 100}%` }}
                />
              </div>
            </div>
          )}
          {uploadError && (
            <div className="px-3 py-2 border-b border-gray-100 bg-red-50 text-xs text-red-700 flex items-center justify-between shrink-0">
              <span>Import failed: {uploadError}</span>
              <button onClick={() => setUploadError(null)} className="text-red-400 hover:text-red-600 ml-2">dismiss</button>
            </div>
          )}
          {skippedFiles.length > 0 && (
            <div className="px-3 py-2 border-b border-amber-200 bg-amber-50 text-xs text-amber-800 shrink-0">
              <div className="flex items-start justify-between gap-2">
                <span className="font-medium">
                  {skippedFiles.length} file{skippedFiles.length !== 1 ? 's were' : ' was'} not imported
                </span>
                <button onClick={() => setSkippedFiles([])} className="text-amber-400 hover:text-amber-600">dismiss</button>
              </div>
              <ul className="mt-1 max-h-40 overflow-auto space-y-0.5">
                {skippedFiles.map((f, i) => (
                  <li key={i} className="break-words"><span className="font-medium">{f.name}</span>: {f.reason}</li>
                ))}
              </ul>
              {skippedFiles.some((f) => f.reason === 'empty or unreadable') && (
                <p className="mt-1.5 text-amber-700">
                  Files kept only online (for example in Dropbox or Google Drive) can arrive empty.
                  Make the folder available offline and import those files again.
                </p>
              )}
            </div>
          )}
          {uploadNotice && (
            <div className="px-3 py-2 border-b border-gray-100 bg-amber-50 text-xs text-amber-700 flex items-center justify-between shrink-0">
              <span>{uploadNotice}</span>
              <button onClick={() => setUploadNotice(null)} className="text-amber-400 hover:text-amber-600 ml-2">dismiss</button>
            </div>
          )}

          {/* Sidebar content */}
          <div className="flex-1 overflow-auto">
            {activeTab === 'codes' && (
              <CodeTree
                projectId={projectId}
                codes={codeList}
                codeSort={codeSort}
                onCodeSortChange={setCodeSort}
                memos={memoList}
                selectedCodeId={selectedCodeId}
                onSelectCode={setSelectedCodeId}
                onJumpToMention={handleJumpToMention}
              />
            )}
            {activeTab === 'documents' && (
              <div className="p-2">
                {docList.length === 0 ? (
                  <div className="text-center py-8">
                    <p className="text-sm text-gray-400 mb-3">No documents yet</p>
                    <button
                      onClick={handleFileUpload}
                      className="text-sm text-indigo-600 hover:text-indigo-700 flex items-center gap-1.5 mx-auto"
                    >
                      <Upload size={16} /> Import files
                    </button>
                  </div>
                ) : (<>
                  {/* Search */}
                  <div className="relative mb-2">
                    <Search size={13} className="absolute left-2 top-1/2 -translate-y-1/2 text-gray-400" />
                    <input
                      type="text"
                      placeholder="Search documents..."
                      value={docSearch}
                      onChange={(e) => setDocSearch(e.target.value)}
                      className="w-full text-xs pl-7 pr-2 py-1.5 rounded-md border border-gray-200 bg-gray-50 focus:bg-white focus:border-indigo-300 focus:outline-none"
                    />
                  </div>

                  {/* Filter/Sort/Display controls */}
                  <div className="flex items-center gap-1 px-1 mb-2">
                    <button
                      onClick={() => setShowDocControls(!showDocControls)}
                      className={`p-1 rounded text-gray-400 hover:text-gray-600 hover:bg-gray-100 ${showDocControls ? 'bg-gray-100 text-gray-600' : ''} ${docFilter !== 'all' || Object.keys(activeVarFilters).length > 0 ? 'text-indigo-600' : ''}`}
                      title="Filter & sort"
                    >
                      <Filter size={13} />
                    </button>
                    <button
                      onClick={() => setShowDocVars(!showDocVars)}
                      className={`p-1 rounded text-gray-400 hover:text-gray-600 hover:bg-gray-100 ${showDocVars ? 'bg-indigo-100 text-indigo-600' : ''}`}
                      title={showDocVars ? 'Hide variables' : 'Show variables'}
                    >
                      <LayoutList size={13} />
                    </button>
                    <span className="text-[10px] text-gray-400 ml-auto">{filteredDocs.length}/{docList.length}</span>
                  </div>

                  {selectionMode && (
                    <div className="flex items-center gap-2 px-2 pb-2 mb-1 border-b border-gray-100">
                      <button
                        onClick={() => {
                          // Both ways only the documents shown are touched.
                          const shown = new Set(filteredDocs.map((d: Doc) => d.id));
                          setSelectedDocIds((current) => allShownSelected
                            ? new Set([...current].filter((id) => !shown.has(id)))
                            : new Set([...current, ...shown]));
                        }}
                        className="text-[11px] text-indigo-600 hover:text-indigo-800"
                      >
                        {allShownSelected ? 'Deselect all' : 'Select all'}
                      </button>
                      {shownSelectedIds.length > 0 && (
                        <button
                          onClick={async () => {
                            const ids = shownSelectedIds;
                            if (await confirmDocumentDelete(ids, `Delete ${countOf(ids.length, 'document')}?`)) {
                              bulkDeleteMut.mutate(ids);
                            }
                          }}
                          disabled={bulkDeleteMut.isPending}
                          className="text-[11px] text-red-600 hover:text-red-800 flex items-center gap-1"
                        >
                          <Trash2 size={11} /> Delete {shownSelectedIds.length}
                        </button>
                      )}
                      {hiddenSelected > 0 && (
                        <span className="text-[11px] text-gray-400" title="Documents you selected that the search or filter is hiding. They are not deleted; clear the search or filter to see them.">
                          {hiddenSelected} more selected, not shown
                        </span>
                      )}
                      <button
                        onClick={() => { setSelectionMode(false); setSelectedDocIds(new Set()); }}
                        className="text-[11px] text-gray-500 hover:text-gray-700 ml-auto"
                      >
                        Cancel
                      </button>
                    </div>
                  )}

                  {showDocControls && (
                    <div className="px-1 pb-2 mb-2 border-b border-gray-100 space-y-1.5">
                      <div className="flex items-center gap-2">
                        <span className="text-[10px] text-gray-400 uppercase w-10 shrink-0">Sort</span>
                        <div className="flex gap-1">
                          {(['name', 'date', 'type'] as const).map((s) => (
                            <button
                              key={s}
                              onClick={() => setDocSort(s)}
                              className={`text-[10px] px-2 py-0.5 rounded ${docSort === s ? 'bg-indigo-100 text-indigo-700' : 'bg-gray-50 text-gray-500 hover:bg-gray-100'}`}
                            >
                              {s}
                            </button>
                          ))}
                        </div>
                      </div>
                      <div className="flex items-center gap-2">
                        <span className="text-[10px] text-gray-400 uppercase w-10 shrink-0">Type</span>
                        <div className="flex gap-1">
                          {(['all', 'text', 'pdf', 'image', 'audio'] as const).map((f) => (
                            <button
                              key={f}
                              onClick={() => setDocFilter(f)}
                              className={`text-[10px] px-2 py-0.5 rounded ${docFilter === f ? 'bg-indigo-100 text-indigo-700' : 'bg-gray-50 text-gray-500 hover:bg-gray-100'}`}
                            >
                              {f}
                            </button>
                          ))}
                        </div>
                      </div>
                      {docVarOptions.map(([key, values]) => (
                        <div key={key} className="flex items-center gap-2">
                          <span className="text-[10px] text-gray-400 uppercase w-10 shrink-0 truncate" title={key}>{key}</span>
                          <select
                            value={activeVarFilters[key] ?? ''}
                            onChange={(e) =>
                              setDocVarFilters((prev) => {
                                const next = { ...prev };
                                if (e.target.value === '') delete next[key];
                                else next[key] = e.target.value;
                                return next;
                              })
                            }
                            className={`text-[10px] flex-1 min-w-0 px-1 py-0.5 rounded border ${activeVarFilters[key] !== undefined ? 'border-indigo-300 bg-indigo-50 text-indigo-700' : 'border-gray-200 bg-gray-50 text-gray-500'}`}
                          >
                            <option value="">any</option>
                            {values.map(([v, n]) => (
                              <option key={v} value={v}>{`${v} (${n})`}</option>
                            ))}
                          </select>
                        </div>
                      ))}
                      {Object.keys(activeVarFilters).length > 0 && (
                        <button
                          onClick={() => setDocVarFilters({})}
                          className="text-[10px] px-2 py-0.5 rounded bg-gray-50 text-gray-500 hover:bg-gray-100"
                        >
                          Clear variable filters
                        </button>
                      )}
                      <button
                        onClick={() => parseVarsMut.mutate()}
                        disabled={parseVarsMut.isPending}
                        className="text-[10px] px-2 py-1 rounded bg-gray-50 text-gray-600 hover:bg-indigo-50 hover:text-indigo-700 w-full text-left"
                      >
                        {parseVarsMut.isPending ? 'Parsing...' : 'Parse variables from filenames'}
                      </button>
                    </div>
                  )}

                  <div className="space-y-0.5">
                    {filteredDocs.map((doc: Doc) => (
                      <div
                        key={doc.id}
                        className={`rounded-md text-sm cursor-pointer group ${
                          selectedDocId === doc.id
                            ? 'bg-indigo-50 text-indigo-700'
                            : 'text-gray-700 hover:bg-gray-50'
                        }`}
                        onClick={() => {
                          if (selectionMode) {
                            setSelectedDocIds((prev) => {
                              const next = new Set(prev);
                              if (next.has(doc.id)) next.delete(doc.id);
                              else next.add(doc.id);
                              return next;
                            });
                          } else {
                            setSelectedDocId(doc.id);
                          }
                        }}
                      >
                        <div className="flex items-center gap-2 px-3 py-2">
                          {selectionMode ? (
                            selectedDocIds.has(doc.id)
                              ? <CheckSquare size={16} className="shrink-0 text-indigo-600" />
                              : <Square size={16} className="shrink-0 text-gray-400" />
                          ) : (
                            <FileText size={16} className="shrink-0" />
                          )}
                          {renamingDocId === doc.id ? (
                            <input
                              autoFocus
                              className="flex-1 text-sm bg-white border border-indigo-300 rounded px-1 py-0 outline-none min-w-0"
                              value={renameValue}
                              onChange={(e) => setRenameValue(e.target.value)}
                              onKeyDown={(e) => {
                                if (e.key === 'Enter' && renameValue.trim()) {
                                  renameDocMut.mutate({ id: doc.id, name: renameValue.trim() });
                                } else if (e.key === 'Escape') {
                                  setRenamingDocId(null);
                                }
                              }}
                              onBlur={() => {
                                if (renameValue.trim() && renameValue.trim() !== doc.name) {
                                  renameDocMut.mutate({ id: doc.id, name: renameValue.trim() });
                                } else {
                                  setRenamingDocId(null);
                                }
                              }}
                              onClick={(e) => e.stopPropagation()}
                            />
                          ) : (
                            <span
                              className="truncate flex-1"
                              onDoubleClick={(e) => {
                                e.stopPropagation();
                                setRenamingDocId(doc.id);
                                setRenameValue(doc.name);
                              }}
                            >
                              {doc.name}
                            </span>
                          )}
                          {/* Excluded from AI features (set in the AI panel) */}
                          {doc.exclude_from_ai ? (
                            <span title="Excluded from AI features (change in the AI panel)" className="shrink-0 text-gray-400">
                              <EyeOff size={12} />
                            </span>
                          ) : null}
                          {/* User-set short tag */}
                          {taggingDocId === doc.id ? (
                            <input
                              autoFocus
                              value={tagValue}
                              maxLength={6}
                              placeholder="TAG"
                              onClick={(e) => e.stopPropagation()}
                              onChange={(e) => setTagValue(e.target.value)}
                              onKeyDown={(e) => {
                                if (e.key === 'Enter') setDocLabelMut.mutate({ id: doc.id, label: tagValue.trim() });
                                else if (e.key === 'Escape') setTaggingDocId(null);
                              }}
                              onBlur={() => setDocLabelMut.mutate({ id: doc.id, label: tagValue.trim() })}
                              className="w-12 text-[10px] uppercase px-1 py-0.5 border border-indigo-300 rounded bg-white outline-none shrink-0"
                            />
                          ) : doc.label ? (
                            <span
                              onClick={(e) => { e.stopPropagation(); setTaggingDocId(doc.id); setTagValue(doc.label ?? ''); }}
                              className="text-[10px] px-1.5 py-0.5 rounded font-semibold shrink-0 bg-indigo-100 text-indigo-700 uppercase cursor-pointer hover:bg-indigo-200"
                              title="Edit tag"
                            >
                              {doc.label}
                            </span>
                          ) : (
                            <button
                              onClick={(e) => { e.stopPropagation(); setTaggingDocId(doc.id); setTagValue(''); }}
                              className="hidden group-hover:flex items-center text-gray-300 hover:text-indigo-600 shrink-0"
                              title="Add tag"
                            >
                              <Tag size={12} />
                            </button>
                          )}
                          <span className={`text-[10px] px-1.5 py-0.5 rounded font-medium shrink-0 ${
                            doc.source_type === 'pdf'
                              ? 'bg-red-100 text-red-600'
                              : doc.source_type === 'image'
                              ? 'bg-green-100 text-green-600'
                              : doc.source_type === 'audio'
                              ? 'bg-amber-100 text-amber-600'
                              : 'bg-blue-100 text-blue-600'
                          }`}>
                            {doc.source_type === 'pdf' ? 'PDF' : doc.source_type === 'image' ? 'IMG' : doc.source_type === 'audio' ? 'AUD' : 'TXT'}
                          </span>
                          <button
                            onClick={async (e) => {
                              e.stopPropagation();
                              if (await confirmDocumentDelete([doc.id], `Delete "${doc.name}"?`)) {
                                deleteDocMut.mutate(doc.id);
                              }
                            }}
                            className="hidden group-hover:block p-0.5 text-gray-400 hover:text-red-500"
                          >
                            <Trash2 size={14} />
                          </button>
                        </div>
                        {/* Inline variables display */}
                        {showDocVars && doc.variables && Object.keys(doc.variables).length > 0 && (
                          <div className="px-3 pb-1.5 flex flex-wrap gap-1">
                            {Object.entries(doc.variables).map(([k, v]) => (
                              <span key={k} className="text-[10px] px-1.5 py-0.5 rounded bg-gray-100 text-gray-500">
                                <span className="font-medium">{k}:</span> {v}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                </>)}
              </div>
            )}
            {activeTab === 'memos' && (
              <MemoPanel
                projectId={projectId}
                codes={codeList}
                selectedMemoId={selectedMemoId}
                onSelectMemo={setSelectedMemoId}
                onJumpToMention={handleJumpToMention}
                selectedDocId={selectedDocId}
                selectedDocName={selectedDoc?.name}
                onNavigate={navigateToPassage}
              />
            )}
            {activeTab === 'segments' && (
              <SegmentsBrowser
                projectId={projectId}
                codes={codeList}
                onNavigate={navigateToPassage}
              />
            )}
            {aiOpened && (
              <div className={activeTab === 'ai' ? 'h-full' : 'hidden'}>
                <AiPanel
                  projectId={projectId}
                  codes={codeList}
                  active={activeTab === 'ai'}
                  onNavigate={navigateToPassage}
                />
              </div>
            )}
          </div>

          {/* Resize handle — positioned to straddle the border, not overlap scrollbar */}
          <div
            className="absolute top-0 -right-1 w-2 h-full cursor-col-resize hover:bg-indigo-200 active:bg-indigo-300 z-10"
            onMouseDown={startResize}
          />
        </div>

        {/* Main document area */}
        <div className="flex-1 overflow-hidden">
          {selectedDoc ? (
            <DocumentViewer
              document={selectedDoc}
              codings={docCodings}
              codes={codeList}
              memos={memoList}
              selectedCodeId={selectedCodeId}
              onApplyCode={handleApplyCode}
              onDeleteCoding={(id) => deleteCodingMut.mutate(id)}
              onSelectCode={(id) => { setSelectedCodeId(id); setActiveTab('codes'); }}
              onAddMemo={handleAddMemo}
              onOpenMemo={(id) => { setSelectedMemoId(id); setActiveTab('memos'); }}
              highlightRange={highlight}
              onHighlightClear={clearHighlight}
            />
          ) : (
            <div className="h-full flex items-center justify-center text-gray-400">
              <div className="text-center">
                <FileText size={48} className="mx-auto mb-3 text-gray-300" />
                <p>Select a document to start coding</p>
                {docList.length === 0 && (
                  <button
                    onClick={handleFileUpload}
                    className="mt-3 text-sm text-indigo-600 hover:text-indigo-700"
                  >
                    Or import documents first
                  </button>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
