const BASE = '/api';

/** The API's human-readable `detail` when the error body carries one, else the raw body. */
async function errorDetail(res: Response): Promise<string> {
  const text = await res.text();
  try {
    const parsed = JSON.parse(text);
    if (typeof parsed?.detail === 'string') return parsed.detail;
  } catch {
    // not JSON, keep raw text
  }
  return text;
}

/** Every request to AQDA goes through here. When nothing answers, the browser only says
 *  "Failed to fetch"; the researcher is told what that means. */
async function send(path: string, opts?: RequestInit): Promise<Response> {
  try {
    return await fetch(`${BASE}${path}`, opts);
  } catch (error) {
    if (!(error instanceof TypeError)) throw error;  // a request that was cancelled
    throw new Error('AQDA did not answer. Check that it is still running, then try again.');
  }
}

async function request<T>(path: string, opts?: RequestInit): Promise<T> {
  const res = await send(path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  if (!res.ok) {
    throw new Error(`${res.status}: ${await errorDetail(res)}`);
  }
  if (res.status === 204) return undefined as T;
  return res.json();
}

// --- Types ---
/** Whether the shared folder holds this project's current version from this computer. The
 *  revision number alone does not say so: a project replaced by another version of the same
 *  revision still has to be written there. */
export const sharedVersionSaved = (project: Project): boolean =>
  project.revision === project.shared_last_published_revision
  && !!project.head_snapshot_id && project.head_snapshot_id === project.shared_last_snapshot_id;

export interface Project {
  id: number;
  name: string;
  description: string;
  created_at: string;
  modified_at: string;
  doc_count?: number;
  code_count?: number;
  lineage_id?: string;
  revision?: number;
  head_snapshot_id?: string | null;
  shared_folder?: string | null;
  shared_last_published_revision?: number | null;
  shared_last_snapshot_id?: string | null;
  shared_last_sync_at?: string | null;
  shared_sync_error?: string | null;
}

export interface SharedDiscoveredProject {
  root: string;
  folder: string;
  name: string;
  lineage_id: string;
  revision: number;
  updated_at: string;
  updated_by: string;
  head_count: number;
  local_project_id?: number | null;
  /** The local copy belongs to the same start of sharing and will be combined. */
  /** Saved by an older AQDA only: cannot be opened yet. */
  needs_update?: boolean;
  local_joins?: boolean;
  linked_project_id?: number | null;
}

export interface SharedRoot {
  path: string;
  name: string;
  available: boolean;
  project_count: number;
  standalone_aqda_count: number;
  linked_project_count: number;
}

export interface SharedStatus {
  root: string;
  roots: SharedRoot[];
  linked: Project[];
  discovered: SharedDiscoveredProject[];
  standalone_aqda_count: number;
  backup_folder: string;
  backup_count: number;
  /** The same backups by purpose; "other" covers code merges and database format updates. */
  backup_counts?: { daily: number; before_collaborator_update: number; other: number };
  latest_backup?: string | null;
  sync_error?: string | null;
  last_checked_at?: string | null;
}

/** A note about what a collaborator's version brought. */
export interface ArrivalNote {
  id: number;
  created_at: string;
  from: string[];
  added: Record<string, number>;
  changed: number;
  removed: { kind: string; name: string }[];
  removed_codings: number;
  trashed: string[];
  points: number;
  /** One line per thing that arrived, for the list behind "Show what". */
  details?: ArrivalDetail[];
}

export interface ArrivalDetail {
  what: 'added' | 'changed' | 'removed' | 'restored';
  kind: string;
  name: string;
  /** For a change: what was changed (definition, name, …). */
  text: string;
  code?: string;
  document?: string;
  by?: string;
}

/** Something two people changed at the same time, or that was kept although removed. */
export interface OpenPoint {
  uid: string;
  group: string;
  token: string;
  table: string;
  record: string;
  name: string;
  kind: 'both_changed' | 'kept' | 'set_aside';
  what?: string;
  document?: string;
  code?: string;
  alternatives?: { index: number; by: string; text: string; shown: boolean }[];
}

/** A document, code or memo that a collaborator's version removed here. */
export interface RemovedItem {
  id: number;
  kind: 'document' | 'code' | 'memo';
  name: string;
  detail: string;
  removed_by: string;
  removed_at: string;
}

export interface Arrivals {
  notes: ArrivalNote[];
  points: OpenPoint[];
  removed: RemovedItem[];
}

export interface OpenSharedProjectResult {
  project_id: number;
  name: string;
  /** A copy from before sharing was started anew, kept as a project of its own. */
  set_aside_project_id?: number | null;
  backup_path?: string | null;
}

export interface ProjectImportConflict {
  id: number;
  name: string;
  incoming_name: string;
  lineage_id: string;
  local_revision: number;
  incoming_revision: number;
  incoming_coder?: string;
  trashed?: boolean;
}

export interface ProjectImportResult {
  imported: {
    id: number; name: string; action: 'create' | 'update' | 'copy'; lineage_id: string;
    /** The file's work was combined with the local project (nothing replaced). */
    combined?: boolean;
    note?: ArrivalNote | null;
  }[];
  conflicts: ProjectImportConflict[];
  unchanged: { id: number; name: string; lineage_id: string; reason: 'unchanged' | 'local_newer' }[];
  count: number;
  backup_path?: string | null;
}

/** One paragraph of a transcript: its place in the text (code points), its time span in
 *  seconds, and its speaker (an index into `speakers`, or null without speaker turns). */
export interface TranscriptParagraph {
  start: number;
  end: number;
  t0: number;
  t1: number;
  speaker: number | null;
}

/** What is known about a transcript beside its text. */
export interface TranscriptInfo {
  model: string;
  speakers: string[];
  paragraphs: TranscriptParagraph[];
  /** Set once the recording's audio was removed from the project: when, and how large it was. */
  recording?: { removed_on: string; bytes: number };
}

export interface Document {
  id: number;
  project_id: number;
  name: string;
  /** The text, or a picture as a data address. Empty for a recording: its audio is played
   *  from `/documents/{id}/recording`. */
  content?: string;
  /** For a recording: the size of its audio in the project; 0 once it was removed. */
  recording_bytes?: number;
  source_type: string;
  transcript?: string | null;
  transcript_info?: TranscriptInfo | null;
  label?: string;
  exclude_from_ai?: number;
  created_at: string;
  modified_at: string;
  variables?: Record<string, string>;
  /** Right after an import: what of the file is not in the text, in words ("" if nothing). */
  note?: string;
}

export interface Code {
  id: number;
  project_id: number;
  parent_id: number | null;
  name: string;
  description: string;
  color: string;
  sort_order: number;
  created_at: string;
  coding_count?: number;
  children?: Code[];
}

/** A code deletion in the trash: its root code plus what restoring brings back. */
export interface DeletedCode extends Code {
  deleted_at: string;
  parent_name: string | null;
  child_count: number;
}

export interface Coding {
  id: number;
  document_id: number;
  code_id: number;
  start_pos: number;
  end_pos: number;
  selected_text: string;
  coder?: string;
  offset_unit?: 'codepoint' | 'legacy_utf16';
  repair_status?: string | null;
  created_at: string;
  code_name?: string;
  code_color?: string;
  document_name?: string;
  /** Answers to the project's coding fields, by field name (yes/no as "1"/"0"); a field
   *  left out is not answered. */
  fields?: Record<string, string>;
  /** The model coding run that made this coding; null for a coding made by hand. */
  run_id?: number | null;
  run_label?: string | null;
  run_model?: string | null;
  /** For a model coding the researcher accepted (a hand coding from then on): the run it
   *  came from. */
  accepted_from_run_id?: number | null;
  accepted_from_run_label?: string | null;
  accepted_from_run_model?: string | null;
}

/** A variable that says something else than the document's file name (`in_name`). */
export interface DifferingVariable {
  document_id: number;
  document: string;
  key: string;
  value: string;
  in_name: string;
}

/** The kinds of answer a coding field takes. */
export type CodingFieldKind = 'yes_no' | 'number' | 'text';

/** A per-project question answered for each coding, e.g. "agreement" (yes/no). */
export interface CodingField {
  id: number;
  project_id: number;
  name: string;
  kind: CodingFieldKind;
  sort_order: number;
  created_at?: string;
  /** How many active codings answer this field. */
  value_count: number;
  /** How many codings out of use (code in the trash, removed model run) answer it. */
  trashed_value_count?: number;
}

/** The statuses of a model run: still coding, done, or ended early. */
export type ModelRunStatus = 'running' | 'finished' | 'stopped';

/** A model coding run: a program on this computer let a language model code passages. */
export interface ModelRun {
  id: number;
  project_id: number;
  /** The run's name for programs; the same in every copy of the project. */
  uuid: string;
  label: string;
  model: string;
  instructions: string;
  settings: Record<string, unknown>;
  allow_new_codes: boolean;
  status: ModelRunStatus;
  note: string;
  started_at: string;
  last_activity_at: string | null;
  finished_at: string | null;
  deleted_at: string | null;
  removed: boolean;
  documents_read: number;
  /** Active codings of this run that nobody accepted yet. */
  codings: number;
  /** Codings of this run that a researcher accepted; they are hand codings now. */
  codings_accepted: number;
  /** Quotes the run sent that AQDA could not place or accept. */
  refused: number;
  passages_submitted: number;
  /** Codings that restoring a removed run brings back. */
  codings_removed_with_run: number;
}

/** A quote a run sent for a document that AQDA did not accept, with the reason. */
export interface RefusedQuote {
  index: number;
  quote: string | null;
  reason: string;
}

/** One document a run read. */
export interface ModelRunDocument {
  document_id: number;
  document_name: string;
  processed_at: string;
  submitted: number;
  accepted: number;
  refused: RefusedQuote[];
  /** Active codings of this run in the document that nobody accepted yet. */
  codings: number;
  /** Codings of this run in the document that a researcher accepted. */
  codings_accepted: number;
}

export interface ModelRunDetails extends ModelRun {
  documents: ModelRunDocument[];
}

/** What merging one code into another would do (and, after the merge, did). */
export interface CodeMergeImpact {
  source: { id: number; name: string; description: string };
  target: { id: number; name: string; description: string };
  codings_moved: number;
  trashed_codings_moved: number;
  duplicates_dropped: number;
  memos_moved: number;
  passage_memos_relinked: number;
  children_moved: number;
  trashed_children_moved: number;
  /** What happens to the merged code's definition. */
  description: 'none' | 'carried_over' | 'same' | 'saved_as_memo';
}

export interface CodeMergeResult extends Omit<CodeMergeImpact, 'target'> {
  /** The code merged into, with its new coding count. */
  code: Code;
  description_memo_id: number | null;
  /** File name of the backup taken before the merge. */
  backup: string;
}

export interface Memo {
  id: number;
  project_id: number;
  document_id: number | null;
  code_id: number | null;
  coding_id: number | null;
  start_pos?: number | null;
  end_pos?: number | null;
  title: string;
  content: string;
  created_at: string;
  modified_at: string;
  document_name?: string;
  code_name?: string;
}

export interface Settings {
  [key: string]: string;
}

export interface SkippedUpload {
  name: string;
  reason: string;
}

/** A spreadsheet's columns and first rows, for choosing what to import. */
export interface TablePreview {
  columns: string[];
  rows: string[][];
  row_count: number;
  sheets: string[];
  sheet: string | null;
  suggested_text_column: string;
  /** Rows below the header left out of the preview and the import. */
  skip_rows: number;
  /** Whether AQDA chose skip_rows itself (a recognized survey export). */
  skip_rows_suggested: boolean;
}

export interface TableImportResult {
  imported: number;
  skipped_empty: number;
  first_document_id: number;
}

export interface BulkUploadResult {
  documents: Document[];
  skipped: SkippedUpload[];
}

export interface SimilarResult {
  document_id: number;
  document_name: string;
  text: string;
  start_pos: number;
  end_pos: number;
  similarity: number;
}

export interface ConsistencyOutlier {
  coding_id: number;
  document_id: number;
  document_name: string;
  selected_text: string;
  start_pos: number;
  end_pos: number;
  similarity: number;
}

export interface ConsistencyResult {
  code_id: number;
  code_name: string;
  segment_count: number;
  avg_similarity: number;
  /** Adaptive per-code cutoff; null when the code has too few segments to judge. */
  outlier_cutoff: number | null;
  outliers: ConsistencyOutlier[];
}

/** The running model answer: waiting for the first word, reasoning, or writing. */
export interface GenerationProgress {
  active: boolean;
  phase: '' | 'waiting' | 'thinking' | 'writing';
  words: number;
  seconds: number;
}

/** Where the time of a finished model answer went, as reported by Ollama (seconds). */
export interface GenerationTiming {
  load_seconds?: number;
  prompt_seconds?: number;
  answer_seconds?: number;
  total_seconds?: number;
  /** The model reasoned before answering; that time is part of answer_seconds. */
  reasoned?: boolean;
}

/** A model Ollama has in memory; cpu_share is the part running on the processor (0 to 1). */
export interface LoadedModel {
  name: string;
  cpu_share: number;
  context_length?: number | null;
}

export interface HierarchyGroup {
  suggested_parent: string;
  description: string;
  children: string[];
}

export interface HierarchySuggestion {
  groups?: HierarchyGroup[];
  standalone?: string[];
  error?: string;
  raw_response?: string;
  /** How many codes the model saw; fewer than code_count when the codebook was too long. */
  codes_included?: number;
  code_count?: number;
  /** False when example passages were dropped to fit the codebook into the window. */
  examples_included?: boolean;
  /** True when the model's answer stopped at the length limit. */
  answer_truncated?: boolean;
  timing?: GenerationTiming;
}

// --- API functions ---

export const projects = {
  list: () => request<Project[]>('/projects'),
  get: (id: number) => request<Project>(`/projects/${id}`),
  create: (data: { name: string; description?: string }) =>
    request<Project>('/projects', { method: 'POST', body: JSON.stringify(data) }),
  update: (id: number, data: Partial<Project>) =>
    request<Project>(`/projects/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  delete: (id: number) =>
    request<void>(`/projects/${id}`, { method: 'DELETE' }),
  trash: () => request<Project[]>('/projects/trash/list'),
  restore: (id: number) =>
    request<Project>(`/projects/${id}/restore`, { method: 'POST' }),
  /** `force` also deletes a shared project whose collaboration folder cannot be reached. */
  deletePermanent: (id: number, force = false) =>
    request<void>(`/projects/${id}/permanent${force ? '?force=true' : ''}`, { method: 'DELETE' }),
  importDb: async ({
    file,
    mode = 'auto',
    targetLineageId,
  }: {
    file: File;
    mode?: 'auto' | 'copy' | 'replace';
    targetLineageId?: string;
  }): Promise<ProjectImportResult> => {
    const form = new FormData();
    form.append('file', file);
    form.append('mode', mode);
    if (targetLineageId) form.append('target_lineage_id', targetLineageId);
    const res = await send('/projects/import-db', { method: 'POST', body: form });
    if (!res.ok) throw new Error(await errorDetail(res));
    return res.json();
  },
};

export const shared = {
  status: () => request<SharedStatus>('/shared'),
  chooseFolder: () => request<{ path: string; discovered: SharedDiscoveredProject[] }>(
    '/shared/folder/pick', { method: 'POST' }
  ),
  setFolder: (path: string) =>
    request<{ path: string; discovered: SharedDiscoveredProject[] }>('/shared/folder', {
      method: 'PUT', body: JSON.stringify({ path }),
    }),
  removeFolder: (path: string) =>
    request<void>('/shared/folder', {
      method: 'DELETE', body: JSON.stringify({ path }),
    }),
  shareProject: (projectId: number, root?: string) =>
    request<{ project_id: number; folder: string; published: boolean }>(
      `/shared/projects/${projectId}/share`, {
        method: 'POST', body: JSON.stringify({ root }),
      }
    ),
  syncAll: () => request('/shared/sync', { method: 'POST' }),
  openProject: (folder: string) => request<OpenSharedProjectResult>('/shared/open', {
    method: 'POST', body: JSON.stringify({ folder }),
  }),
  /** `force` stops sharing also when the collaboration folder cannot be reached. */
  unlinkProject: (projectId: number, force = false) =>
    request<void>(`/shared/projects/${projectId}/link${force ? '?force=true' : ''}`, { method: 'DELETE' }),
  /** What came from collaborators: notes not yet read, open points, removed things. */
  arrivals: (projectId: number) => request<Arrivals>(`/shared/projects/${projectId}/arrivals`),
  notesSeen: (projectId: number) =>
    request<void>(`/shared/projects/${projectId}/notes/seen`, { method: 'POST' }),
  /** Put away AQDA's note on a project that is not shared. */
  noteRead: (projectId: number) =>
    request<void>(`/shared/projects/${projectId}/note/read`, { method: 'POST' }),
  decidePoint: (projectId: number, point: OpenPoint, choice: number | 'keep' | 'place' | 'remove') =>
    request<void>(`/shared/projects/${projectId}/points/decide`, {
      method: 'POST',
      body: JSON.stringify({ uid: point.uid, group: point.group, choice, token: point.token }),
    }),
  restoreRemoved: (projectId: number, itemId: number) =>
    request<{ kind: string; name: string; codings: number }>(
      `/shared/projects/${projectId}/removed/${itemId}/restore`, { method: 'POST' }),
  discardRemoved: (projectId: number, itemId: number) =>
    request<void>(`/shared/projects/${projectId}/removed/${itemId}`, { method: 'DELETE' }),
};

export const system = {
  /** Close AQDA. While a recording is being transcribed the answer is no (`transcribing`),
   *  unless the researcher has agreed to stop that. */
  shutdown: (stopTranscription = false) => request<{
    closing: boolean; message: string; transcribing?: boolean; not_synced?: string[]; sync_checked?: boolean;
  }>(`/system/shutdown${stopTranscription ? '?stop_transcription=true' : ''}`, { method: 'POST' }),
};

export const documents = {
  list: (projectId: number) => request<Document[]>(`/documents?project_id=${projectId}`),
  get: (id: number) => request<Document>(`/documents/${id}`),
  upload: async (projectId: number, file: File): Promise<Document> => {
    const form = new FormData();
    form.append('project_id', String(projectId));
    form.append('file', file);
    const res = await send('/documents', { method: 'POST', body: form });
    if (!res.ok) throw new Error(await errorDetail(res));
    return res.json();
  },
  uploadBulk: async (
    projectId: number,
    files: File[],
    onProgress?: (completed: number, total: number) => void,
  ): Promise<BulkUploadResult> => {
    const BATCH_SIZE = 20;
    const documents: Document[] = [];
    const skipped: SkippedUpload[] = [];
    for (let i = 0; i < files.length; i += BATCH_SIZE) {
      const batch = files.slice(i, i + BATCH_SIZE);
      const form = new FormData();
      form.append('project_id', String(projectId));
      for (const f of batch) form.append('files', f);
      const res = await send('/documents/bulk', { method: 'POST', body: form });
      if (!res.ok) throw new Error(await errorDetail(res));
      const data: BulkUploadResult = await res.json();
      documents.push(...data.documents);
      skipped.push(...data.skipped);
      onProgress?.(Math.min(i + BATCH_SIZE, files.length), files.length);
    }
    return { documents, skipped };
  },
  previewTable: async (file: File, sheet: string | null, skipRows: number | null): Promise<TablePreview> => {
    const form = new FormData();
    form.append('file', file);
    if (sheet !== null) form.append('sheet', sheet);
    if (skipRows !== null) form.append('skip_rows', String(skipRows));
    const res = await send('/documents/table-preview', { method: 'POST', body: form });
    if (!res.ok) throw new Error(await errorDetail(res));
    return res.json();
  },
  importTable: async (
    projectId: number,
    file: File,
    choice: {
      sheet: string | null; skipRows: number; textColumn: string; nameColumn: string | null; variableColumns: string[];
    },
  ): Promise<TableImportResult> => {
    const form = new FormData();
    form.append('project_id', String(projectId));
    form.append('file', file);
    form.append('text_column', choice.textColumn);
    if (choice.nameColumn) form.append('name_column', choice.nameColumn);
    form.append('variable_columns', JSON.stringify(choice.variableColumns));
    if (choice.sheet !== null) form.append('sheet', choice.sheet);
    form.append('skip_rows', String(choice.skipRows));
    const res = await send('/documents/table-import', { method: 'POST', body: form });
    if (!res.ok) throw new Error(await errorDetail(res));
    return res.json();
  },
  update: (id: number, data: { name?: string; label?: string }) =>
    request<Document>(`/documents/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  delete: (id: number) =>
    request<void>(`/documents/${id}`, { method: 'DELETE' }),
  deleteBulk: (ids: number[]) =>
    request<void>('/documents/bulk-delete', { method: 'POST', body: JSON.stringify({ ids }) }),
  deleteImpact: (ids: number[]) =>
    request<{ document_count: number; coding_count: number; trashed_coding_count: number; memo_count: number }>(
      '/documents/delete-impact', { method: 'POST', body: JSON.stringify({ ids }) }
    ),
  /** `startedFromIds`: the exclusions when the choice was opened; only what was changed
   *  from there is applied, so another window's exclusions are not undone. */
  setAiExclusions: (projectId: number, excludedIds: number[], listedIds: number[], startedFromIds: number[]) =>
    request<{ excluded_ids: number[] }>('/documents/ai-exclusions', {
      method: 'PUT',
      body: JSON.stringify({
        project_id: projectId, excluded_ids: excludedIds, listed_ids: listedIds,
        started_from_ids: startedFromIds,
      }),
    }),
  /** Fill in variables from the documents' names. Values that are there already and differ
   *  are listed in `differing`; those sent back in `replace` are replaced. */
  parseVariables: (projectId: number, replace: DifferingVariable[] = []) =>
    request<{ updated: number; total: number; differing: DifferingVariable[] }>(
      `/documents/parse-variables?project_id=${projectId}`,
      { method: 'POST', body: JSON.stringify(replace) },
    ),
  /** Set variables of a document; an empty value removes the variable. */
  setVariables: (id: number, items: { key: string; value: string }[]) =>
    request<Record<string, string>>(`/documents/${id}/variables`, {
      method: 'PUT',
      body: JSON.stringify(items),
    }),
  /** Transcribe a recording. One that already has a transcript needs `replace`. */
  transcribe: (id: number, options: { replace?: boolean; speakers?: number; model?: string } = {}) =>
    request<Document>(
      `/documents/${id}/transcribe?replace=${options.replace ? 'true' : 'false'}&speakers=${options.speakers ?? 0}`
        + (options.model ? `&model=${encodeURIComponent(options.model)}` : ''),
      { method: 'POST' },
    ),
  /** Whether a recording is being transcribed right now, and how far that is. */
  transcribeProgress: (id: number) =>
    request<TranscriptionState>(`/documents/${id}/transcribe-progress`),
  /** Ask a running transcription to stop; nothing of it is stored. */
  cancelTranscription: (id: number) =>
    request<{ running: boolean }>(`/documents/${id}/transcribe-cancel`, { method: 'POST' }),
  /** Name the speakers of a transcript; the text and the codings on it do not change. */
  renameSpeakers: (id: number, names: string[]) =>
    request<Document>(`/documents/${id}/transcript-speakers`, { method: 'PUT', body: JSON.stringify({ names }) }),
  /** Where the player gets a recording's audio; `version` changes when the audio does. */
  recordingUrl: (id: number, version: number) => `${BASE}/documents/${id}/recording?v=${version}`,
  /** Save a recording again in speech quality; `changed` is false if that would save little. */
  compressRecording: (id: number) =>
    request<{ changed: boolean; before_bytes: number; recording_bytes: number; space_still_held?: boolean }>(
      `/documents/${id}/recording/compress`, { method: 'POST' },
    ),
  /** Remove a transcribed recording's audio from the project; the transcript stays. */
  removeRecording: (id: number) =>
    request<Document & { space_still_held?: boolean }>(`/documents/${id}/recording`, { method: 'DELETE' }),
  /** What transcribing again would remove (codings) and unlink (passage memos). */
  transcribeImpact: (id: number) =>
    request<{ has_transcript: boolean; coding_count: number; trashed_coding_count: number; memo_count: number }>(`/documents/${id}/transcribe-impact`),
};

export const codes = {
  list: (projectId: number) => request<Code[]>(`/codes?project_id=${projectId}`),
  create: (data: { project_id: number; name: string; parent_id?: number; description?: string; color?: string }) =>
    request<Code>('/codes', { method: 'POST', body: JSON.stringify(data) }),
  update: (id: number, data: Partial<Code> & { base_name?: string; base_description?: string }) =>
    request<Code>(`/codes/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  /** Put codes under one parent in the given order, as one change (used by drag and drop). */
  reorder: (data: { project_id: number; parent_id: number | null; moved_id: number; ordered_ids: number[] }) =>
    request<{ changed: boolean }>('/codes/reorder', { method: 'POST', body: JSON.stringify(data) }),
  delete: (id: number) =>
    request<void>(`/codes/${id}`, { method: 'DELETE' }),
  deleteImpact: (id: number) =>
    request<{ name: string; code_count: number; child_count: number; coding_count: number }>(
      `/codes/${id}/delete-impact`
    ),
  trash: (projectId: number) => request<DeletedCode[]>(`/codes/trash?project_id=${projectId}`),
  restore: (id: number) => request<Code>(`/codes/${id}/restore`, { method: 'POST' }),
  mergeImpact: (id: number, targetId: number) =>
    request<CodeMergeImpact>(`/codes/${id}/merge-impact?target_id=${targetId}`),
  /** Merge code `id` into `targetId`; the server takes a backup first. */
  merge: (id: number, targetId: number) =>
    request<CodeMergeResult>(`/codes/${id}/merge`, {
      method: 'POST', body: JSON.stringify({ target_id: targetId }),
    }),
};

/** Model runs, addressed by uuid; every call names the project, because a copy of a
 *  project in the same database shares its runs' uuids. */
export const runs = {
  list: (projectId: number, includeRemoved = true) =>
    request<ModelRun[]>(`/runs?project_id=${projectId}${includeRemoved ? '&include_removed=true' : ''}`),
  get: (uuid: string, projectId: number) =>
    request<ModelRunDetails>(`/runs/${encodeURIComponent(uuid)}?project_id=${projectId}`),
  /** Mark a running run as finished or stopped. */
  finish: (uuid: string, projectId: number, status: 'finished' | 'stopped') =>
    request<ModelRun>(`/runs/${encodeURIComponent(uuid)}/finish?project_id=${projectId}`, {
      method: 'POST', body: JSON.stringify({ status }),
    }),
  remove: (uuid: string, projectId: number) =>
    request<ModelRun>(`/runs/${encodeURIComponent(uuid)}?project_id=${projectId}`, { method: 'DELETE' }),
  restore: (uuid: string, projectId: number) =>
    request<ModelRun>(`/runs/${encodeURIComponent(uuid)}/restore?project_id=${projectId}`, { method: 'POST' }),
};

export const codings = {
  list: (params: { document_id?: number; code_id?: number; project_id?: number }) => {
    const qs = new URLSearchParams();
    if (params.document_id) qs.set('document_id', String(params.document_id));
    if (params.code_id) qs.set('code_id', String(params.code_id));
    if (params.project_id) qs.set('project_id', String(params.project_id));
    return request<Coding[]>(`/codings?${qs}`);
  },
  /** `fields`: answers by field name, saved together with the coding. */
  create: (data: {
    document_id: number; code_id: number; start_pos: number; end_pos: number; selected_text: string;
    fields?: Record<string, string>;
  }) =>
    request<Coding>('/codings', { method: 'POST', body: JSON.stringify(data) }),
  /** Replace the answers of a hand coding; fields left out become unanswered. */
  setFields: (id: number, fields: Record<string, string>) =>
    request<Coding>(`/codings/${id}/fields`, { method: 'PUT', body: JSON.stringify({ fields }) }),
  /** Accept a model coding: it becomes the researcher's own coding and leaves its run. */
  accept: (id: number) =>
    request<Coding>(`/codings/${id}/accept`, { method: 'POST' }),
  delete: (id: number) =>
    request<void>(`/codings/${id}`, { method: 'DELETE' }),
  /** Undo the removal of one coding. */
  restore: (id: number) =>
    request<Coding>(`/codings/${id}/restore`, { method: 'POST' }),
};

export const codingFields = {
  list: (projectId: number) => request<CodingField[]>(`/coding-fields?project_id=${projectId}`),
  create: (data: { project_id: number; name: string; kind: CodingFieldKind }) =>
    request<CodingField>('/coding-fields', { method: 'POST', body: JSON.stringify(data) }),
  update: (id: number, data: { name?: string; sort_order?: number }) =>
    request<CodingField>(`/coding-fields/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  delete: (id: number) =>
    request<void>(`/coding-fields/${id}`, { method: 'DELETE' }),
  /** Earlier answers of a text field, most used first, optionally containing `q`. */
  suggestions: (id: number, q: string) =>
    request<string[]>(`/coding-fields/${id}/suggestions?q=${encodeURIComponent(q)}`),
};

export const memos = {
  list: (params: { project_id?: number; document_id?: number; code_id?: number }) => {
    const qs = new URLSearchParams();
    if (params.project_id) qs.set('project_id', String(params.project_id));
    if (params.document_id !== undefined) qs.set('document_id', String(params.document_id));
    if (params.code_id !== undefined) qs.set('code_id', String(params.code_id));
    return request<Memo[]>(`/memos?${qs}`);
  },
  /** `passage`: the selected words of a passage memo, checked against the document's text. */
  create: (data: Partial<Memo> & { project_id: number; passage?: string }) =>
    request<Memo>('/memos', { method: 'POST', body: JSON.stringify(data) }),
  /** Send only what was changed, with the text the change started from (`base_…`): the
   *  server refuses (409) to write over a change made elsewhere in the meantime. */
  update: (id: number, data: { title?: string; content?: string; base_title?: string; base_content?: string }) =>
    request<Memo>(`/memos/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  delete: (id: number) =>
    request<void>(`/memos/${id}`, { method: 'DELETE' }),
};

/** How far the transcription of a recording is, or why the last one failed. */
export interface TranscriptionState {
  running: boolean;
  failed?: string | null;
  stage?: string;
  percent?: number | null;
  seconds?: number;
  stopping?: boolean;
}

/** What the server reports about transcription: is the extension installed, and which of
 *  the speech models (speechModels.ts) can the installed version run. */
export interface TranscriptionStatus {
  installed: boolean;
  models: string[];
  /** The models that are already on this computer and so work without internet. */
  downloaded: string[];
  /** Whether speaker turns can be found (older installations of the extension cannot). */
  speaker_labels: boolean;
  /** Whether a recording can be made smaller. */
  compression: boolean;
}

export const settings = {
  get: () => request<Settings>('/settings'),
  update: (items: { key: string; value: string }[]) =>
    request<Settings>('/settings', { method: 'PUT', body: JSON.stringify(items) }),
  ollamaModels: () => request<{ available: boolean; models: string[] }>('/settings/ollama/models'),
  ollamaStatus: () => request<{ running: boolean }>('/settings/ollama/status'),
  ollamaLoaded: () => request<{ models: LoadedModel[] }>('/settings/ollama/loaded'),
  ollamaStart: () => request<{ started: boolean; message: string }>('/settings/ollama/start', { method: 'POST' }),
  /** Whether audio transcription is installed, and which speech models it can use. */
  speechModels: () => request<TranscriptionStatus>('/settings/speech-models'),
  dataDir: () => request<{ path: string; db_file: string; version: string }>('/settings/data-dir'),
};

export const ai = {
  findSimilar: (data: { project_id: number; query: string; code_id?: number; document_ids?: number[]; top_k?: number; embedding_model?: string }, signal?: AbortSignal) =>
    request<SimilarResult[]>('/ai/similar', { method: 'POST', body: JSON.stringify(data), signal }),
  autoCode: (data: { project_id: number; code_id: number; top_k?: number; embedding_model?: string }, signal?: AbortSignal) =>
    request<SimilarResult[]>('/ai/autocode', { method: 'POST', body: JSON.stringify(data), signal }),
  summarizeCode: (data: { project_id: number; code_id: number; llm_model?: string }, signal?: AbortSignal) =>
    request<{ summary: string; segment_count: number; total_segments: number; timing?: GenerationTiming }>('/ai/summarize-code', { method: 'POST', body: JSON.stringify(data), signal }),
  consistencyCheck: (data: { project_id: number; code_id?: number; similarity_threshold?: number; embedding_model?: string }, signal?: AbortSignal) =>
    request<{ results: ConsistencyResult[] }>('/ai/consistency-check', { method: 'POST', body: JSON.stringify(data), signal }),
  suggestHierarchy: (data: { project_id: number; llm_model?: string }, signal?: AbortSignal) =>
    request<HierarchySuggestion>('/ai/suggest-hierarchy', { method: 'POST', body: JSON.stringify(data), signal }),
  generateDefinition: (data: { project_id: number; code_id: number; llm_model?: string }, signal?: AbortSignal) =>
    request<{ definition: string; segment_count: number; total_segments: number; timing?: GenerationTiming }>('/ai/generate-definition', { method: 'POST', body: JSON.stringify(data), signal }),
  embeddingProgress: () =>
    request<{ active: boolean; current: number; total: number; doc_name: string }>('/ai/embedding-progress'),
  /** Progress of a running answer: of the AI tab's tools ('panel') or of Summarize Theme
   *  in the Codes tab ('summary'), which can run at the same time. */
  generationProgress: (group: 'panel' | 'summary' = 'panel') =>
    request<GenerationProgress>(`/ai/generation-progress?group=${group}`),
  cancel: () => request<{ cancelled: boolean }>('/ai/cancel', { method: 'POST' }),
};
