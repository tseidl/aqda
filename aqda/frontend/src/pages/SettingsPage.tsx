import { useState, useEffect, useRef } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { Link, useLocation } from 'react-router-dom';
import { ArrowLeft, RefreshCw, Check, FolderOpen, Power, AlertTriangle, Trash2 } from 'lucide-react';
import { settings as settingsApi, shared } from '../api';
import { CloseAqdaButton } from '../components/CloseAqdaButton';
import { useSaveBeforeClosing } from '../components/saveBeforeClosing';
import { SpeechModelSelect, TranscriptionInstallNote } from '../components/SpeechModelSelect';
import { INSTALL_EXTENSION, someModelsNeedUpdate, speechModelHint } from '../components/speechModels';
import { PassageBackgroundChoice } from '../components/PassageBackgroundChoice';
import { readableError } from '../components/codingFields';
import { showNotice } from '../components/notices';

// What applies as long as nobody has chosen; AQDA stores these three only once they are.
const UNTIL_CHOSEN = { think_mode: 'off', color_scheme: 'Default', passage_background: 'code' };

// The models Ollama has, and the chosen one also when Ollama does not have it any more.
function ModelOptions({ models, chosen }: { models: string[]; chosen: string | undefined }) {
  const missing = chosen && !models.includes(chosen) && !models.includes(`${chosen}:latest`);
  return (
    <>
      <option value="">Select a model...</option>
      {chosen && !models.includes(chosen) && (
        <option value={chosen}>{chosen}{missing ? ' — no longer in Ollama' : ''}</option>
      )}
      {models.map((m) => <option key={m} value={m}>{m}</option>)}
    </>
  );
}

export function SettingsPage() {
  const queryClient = useQueryClient();
  // The arrow leads back to the project the settings were opened from.
  const cameFrom: string = useLocation().state?.from ?? '/';
  const [saved, setSaved] = useState(false);
  const [saveError, setSaveError] = useState<Record<string, string> | null>(null);
  const [starting, setStarting] = useState(false);
  const [sharedPath, setSharedPath] = useState('');

  const { data: currentSettings } = useQuery({
    queryKey: ['settings'],
    queryFn: settingsApi.get,
  });
  // What was changed on this page and is not saved yet. Everything else shows what is stored
  // and is not sent on saving, so that a change made in another window stays.
  const [edits, setEdits] = useState<Record<string, string>>({});
  const stored: Record<string, string> = { ...UNTIL_CHOSEN, ...currentSettings };
  const form: Record<string, string> = { ...stored, ...edits };
  const unsaved = Object.entries(edits).some(([key, value]) => value !== (stored[key] ?? ''));

  const { data: dataDirInfo } = useQuery({
    queryKey: ['data-dir'],
    queryFn: settingsApi.dataDir,
  });

  // Whether audio transcription is installed and which speech models it can use.
  const { data: transcription } = useQuery({
    queryKey: ['speech-models'],
    queryFn: settingsApi.speechModels,
  });

  const { data: sharedStatus, refetch: refetchShared } = useQuery({
    queryKey: ['shared-status'],
    queryFn: shared.status,
    refetchInterval: 5000,
  });

  // Fill in the saved location once. Without the "once", clearing the field to type another
  // folder put the saved one straight back.
  const filledSharedPath = useRef(false);
  useEffect(() => {
    if (filledSharedPath.current || !sharedStatus?.root) return;
    filledSharedPath.current = true;
    setSharedPath((current) => current || sharedStatus.root);
  }, [sharedStatus?.root]);

  const chooseSharedMut = useMutation({
    meta: { showsOwnError: true },
    mutationFn: shared.chooseFolder,
    onSuccess: (result) => {
      setSharedPath(result.path);
      refetchShared();
    },
  });

  const setSharedMut = useMutation({
    meta: { showsOwnError: true },
    mutationFn: () => shared.setFolder(sharedPath),
    onSuccess: (result) => {
      setSharedPath(result.path);
      refetchShared();
    },
  });

  const removeSharedMut = useMutation({
    meta: { showsOwnError: true },
    mutationFn: shared.removeFolder,
    onSuccess: (_, path) => {
      if (sharedPath === path) setSharedPath('');
      refetchShared();
    },
  });

  // The three report a failure in the same place: only what was tried last.
  const sharedError = [chooseSharedMut, setSharedMut, removeSharedMut]
    .map(({ submittedAt, error }) => ({ submittedAt, error }))
    .reduce((last, next) => (next.submittedAt > last.submittedAt ? next : last)).error;

  const { data: ollamaStatus, refetch: refreshModels } = useQuery({
    queryKey: ['ollama-models'],
    queryFn: settingsApi.ollamaModels,
    retry: false,
  });

  const saveMut = useMutation({
    mutationFn: (changed: Record<string, string>) =>
      settingsApi.update(Object.entries(changed).map(([key, value]) => ({ key, value }))),
    onSuccess: (stored, changed) => {
      // The coder name and model choices are read elsewhere from this query.
      queryClient.setQueryData(['settings'], stored);
      // What was typed while the request was under way is still to be saved.
      setEdits((now) => Object.fromEntries(
        Object.entries(now).filter(([key, value]) => value !== changed[key]),
      ));
      setSaved(true);
      setSaveError(null);
      setTimeout(() => setSaved(false), 2000);
    },
    onError: (err) => {
      const msg = err instanceof Error ? err.message : String(err);
      try {
        const parsed = JSON.parse(msg.replace(/^\d+:\s*/, ''));
        if (parsed.detail && typeof parsed.detail === 'object') {
          setSaveError(parsed.detail);
          return;
        }
      } catch {
        // not a per-field validation response
      }
      setSaveError({ error: readableError(err) });
    },
  });

  // "Close AQDA" saves what was changed here, as it saves a memo that is still being written.
  useSaveBeforeClosing(() => !unsaved || saveMut.mutateAsync(edits).then(() => true, () => false));

  const handleStartOllama = async () => {
    setStarting(true);
    try {
      await settingsApi.ollamaStart();
      setTimeout(() => refreshModels(), 2000);
    } catch (error) {
      showNotice({ failed: true, text: `Ollama was not started. ${readableError(error)}` });
    } finally {
      setStarting(false);
    }
  };

  const update = (key: string, value: string) => {
    setEdits((now) => {
      const next = { ...now, [key]: value };
      // Changed back is not changed: it must not replace what another window saved since.
      if (value === stored[key]) delete next[key];
      return next;
    });
    // What was wrong with the values as they were sent last says nothing about these.
    setSaveError(null);
  };

  const selectedSharedRoot = sharedStatus?.roots.find(
    (root) => root.path === sharedPath.trim()
  );

  // What the backups were made for: a new installation already holds a daily backup,
  // which is not one made before a collaborator update.
  const counts = sharedStatus?.backup_counts;
  const backupKinds = counts && [
    `Daily: ${counts.daily}`,
    `Before collaborator updates: ${counts.before_collaborator_update}`,
    ...(counts.other > 0 ? [`Before code merges or format updates: ${counts.other}`] : []),
  ].join(' · ');

  return (
    <div className="min-h-screen bg-gray-50">
      <header className="bg-white border-b border-gray-200">
        <div className="max-w-3xl mx-auto px-6 py-4 flex items-center gap-3">
          <Link
            to={cameFrom}
            onClick={(e) => {
              if (unsaved && !confirm('Leave without saving the settings you changed?')) e.preventDefault();
            }}
            className="p-1.5 text-gray-500 hover:text-gray-700 rounded hover:bg-gray-100"
            title={cameFrom === '/' ? 'Back to the projects' : 'Back to the project'}
          >
            <ArrowLeft size={18} />
          </Link>
          <h1 className="text-xl font-semibold text-gray-900 flex-1">Settings</h1>
          <CloseAqdaButton />
        </div>
      </header>

      <main className="max-w-3xl mx-auto px-6 pt-8 pb-24 space-y-8">
        {/* Coder Identity */}
        <section>
          <h2 className="text-lg font-medium text-gray-800 mb-4">Coder Identity</h2>
          <div className="bg-white rounded-lg border border-gray-200 p-4">
            <label className="block text-sm font-medium text-gray-700 mb-1">Coder name</label>
            <input
              value={form.coder_name ?? ''}
              onChange={(e) => update('coder_name', e.target.value)}
              className="w-full px-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
              placeholder="e.g., Cate B."
            />
            <p className="text-xs text-gray-400 mt-1">
              Recorded with every passage you code from now on. Colleagues see it in a shared project, and
              exports carry it, so that tools like NVivo and MAXQDA know who coded. Without a name, exports
              say “AQDA User”.
            </p>
          </div>
        </section>

        {/* Data Storage */}
        <section>
          <h2 className="text-lg font-medium text-gray-800 mb-4">Data Storage</h2>
          <div className="bg-white rounded-lg border border-gray-200 p-4 space-y-3">
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Database Location</label>
              <div className="flex items-center gap-2 px-3 py-2 bg-gray-50 rounded-md border border-gray-200">
                <FolderOpen size={16} className="text-gray-400 shrink-0" />
                <code className="text-sm text-gray-600 break-all">{dataDirInfo?.db_file ?? '...'}</code>
              </div>
            </div>
            <p className="text-xs text-gray-400">
              AQDA keeps its working database private on this computer. Do not place this live file in Google Drive or Dropbox.
              To change the location, set the <code className="bg-gray-100 px-1 rounded">AQDA_DATA_DIR</code> environment variable before starting AQDA.
            </p>
            <div className="text-xs text-gray-500 bg-gray-50 rounded p-2 font-mono">
              AQDA_DATA_DIR=/path/to/folder aqda
            </div>
          </div>
        </section>

        {/* Collaboration */}
        <section>
          <h2 className="text-lg font-medium text-gray-800 mb-4">Collaboration</h2>
          <div className="bg-white rounded-lg border border-gray-200 p-4 space-y-4">
            <div className="rounded-lg bg-blue-50 p-3 text-sm text-blue-900 space-y-1">
              <p className="font-medium">Saved collaboration locations, no manual saving</p>
              <p className="text-xs text-blue-800">
                Add the Google Drive, university cloud, Dropbox, or ordinary shared folders used by your different projects. When you click Collaborate, AQDA asks which location that project should use.
              </p>
            </div>
            {sharedStatus?.sync_error && (
              <div className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-800">
                <AlertTriangle size={16} className="shrink-0" />
                <p>
                  Sync is temporarily unavailable, but local work is safe. AQDA is retrying automatically: {sharedStatus.sync_error}
                </p>
              </div>
            )}
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Add collaboration location</label>
              <div className="flex gap-2">
                <input
                  value={sharedPath}
                  onChange={(event) => setSharedPath(event.target.value)}
                  className="flex-1 px-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
                  placeholder="Choose or paste a shared folder path"
                />
                <button
                  onClick={() => chooseSharedMut.mutate()}
                  disabled={chooseSharedMut.isPending}
                  className="px-3 py-2 bg-gray-100 text-gray-700 rounded-md text-sm hover:bg-gray-200 disabled:opacity-50"
                >
                  Browse…
                </button>
                <button
                  onClick={() => setSharedMut.mutate()}
                  disabled={!sharedPath.trim() || setSharedMut.isPending || Boolean(selectedSharedRoot)}
                  className={`px-3 py-2 rounded-md text-sm disabled:opacity-70 ${
                    selectedSharedRoot
                      ? 'bg-green-100 text-green-800'
                      : 'bg-indigo-600 text-white hover:bg-indigo-700'
                  }`}
                >
                  {selectedSharedRoot ? 'Saved' : 'Add folder'}
                </button>
              </div>
              {sharedError && (
                <p className="text-xs text-red-600 mt-1">{readableError(sharedError)}</p>
              )}
            </div>
            {selectedSharedRoot && (
              <div className="flex items-start gap-2 rounded-lg border border-green-200 bg-green-50 p-3 text-sm text-green-900">
                <Check size={17} className="mt-0.5 shrink-0 text-green-700" />
                <div>
                  <p className="font-medium">Collaboration location saved</p>
                  {selectedSharedRoot.project_count > 0 ? (
                    <p className="text-xs text-green-800 mt-1">
                      AQDA found {selectedSharedRoot.project_count} collaborative project{selectedSharedRoot.project_count === 1 ? '' : 's'} here.
                    </p>
                  ) : selectedSharedRoot.standalone_aqda_count > 0 ? (
                    <p className="text-xs text-green-800 mt-1">
                      AQDA found {selectedSharedRoot.standalone_aqda_count} standalone .aqda file{selectedSharedRoot.standalone_aqda_count === 1 ? '' : 's'}. These are import/archive files, not collaborative projects yet. Open or import a project, click <strong>Collaborate</strong>, and choose this location.
                    </p>
                  ) : (
                    <p className="text-xs text-green-800 mt-1">
                      No collaborative projects are here yet. Open a project, click <strong>Collaborate</strong>, and choose this location.
                    </p>
                  )}
                </div>
              </div>
            )}
            <div>
              <h3 className="text-sm font-medium text-gray-700 mb-2">Saved locations</h3>
              {sharedStatus?.roots.length ? (
                <div className="space-y-2">
                  {sharedStatus.roots.map((root) => (
                    <div key={root.path} className="flex items-start gap-3 rounded-md border border-gray-200 bg-gray-50 p-3">
                      <FolderOpen size={17} className={`mt-0.5 shrink-0 ${root.available ? 'text-indigo-500' : 'text-red-500'}`} />
                      <div className="min-w-0 flex-1">
                        <p className="text-sm font-medium text-gray-800">{root.name}</p>
                        <p className="text-[11px] text-gray-500 break-all mt-0.5">{root.path}</p>
                        <p className={`text-xs mt-1 ${root.available ? 'text-gray-500' : 'text-red-600'}`}>
                          {root.available
                            ? `${root.project_count} collaborative project${root.project_count === 1 ? '' : 's'}${root.linked_project_count ? ` · ${root.linked_project_count} linked on this computer` : ''}`
                            : 'Folder currently unavailable'}
                        </p>
                      </div>
                      <button
                        onClick={() => {
                          if (confirm(`Remove “${root.name}” from AQDA’s saved locations? No files will be deleted.`)) {
                            removeSharedMut.mutate(root.path);
                          }
                        }}
                        disabled={removeSharedMut.isPending || root.linked_project_count > 0}
                        className="p-1.5 text-gray-400 hover:text-red-600 hover:bg-red-50 rounded disabled:opacity-30"
                        title={root.linked_project_count > 0 ? 'Stop sharing linked projects from this location first' : 'Remove saved location'}
                      >
                        <Trash2 size={14} />
                      </button>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-xs text-gray-400">No collaboration locations saved yet.</p>
              )}
            </div>
            <div className="grid grid-cols-2 gap-3 text-xs">
              <div className="rounded-md bg-gray-50 border border-gray-200 p-3">
                <p className="font-medium text-gray-700">Shared projects</p>
                <p className="text-gray-500 mt-1">
                  {sharedStatus?.discovered.length
                    ? `${sharedStatus.discovered.length} across all saved locations`
                    : 'None found yet'}
                </p>
              </div>
              <div className="rounded-md bg-gray-50 border border-gray-200 p-3">
                <p className="font-medium text-gray-700">Backups</p>
                <p className="text-gray-500 mt-1">{sharedStatus?.backup_count ?? 0} in {sharedStatus?.backup_folder ?? 'the AQDA data folder'}</p>
                {backupKinds && <p className="text-gray-500 mt-1" data-backup-kinds>{backupKinds}</p>}
              </div>
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">
                Backups kept before collaborator updates
              </label>
              <input
                type="number"
                min={1}
                max={100}
                value={form.shared_update_backups ?? '10'}
                onChange={(e) => update('shared_update_backups', e.target.value)}
                className="w-32 px-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
              />
              <p className="text-xs text-gray-400 mt-1">
                Before a collaborator’s work is added to a project, AQDA saves a full copy of its database. Only the newest copies are kept; each is as large as the whole database.
              </p>
            </div>
            <p className="text-xs text-gray-500">
              Shared projects are synced by themselves, and once more when you close AQDA. If the computer stops unexpectedly, your work is still on this computer and is synced the next time AQDA runs.
            </p>
          </div>
        </section>

        {/* Ollama Connection */}
        <section>
          <h2 className="text-lg font-medium text-gray-800 mb-4">AI Setup (Ollama)</h2>
          <div className="bg-white rounded-lg border border-gray-200 p-4 space-y-4">
            <div className="text-sm text-gray-600 space-y-2 bg-indigo-50 rounded-lg p-3">
              <p className="font-medium text-gray-700">How AI features work</p>
              <p>
                AQDA uses <a href="https://ollama.com" target="_blank" rel="noopener noreferrer" className="text-indigo-600 underline">Ollama</a> to
                run AI models locally on your machine. No data leaves your computer.
              </p>
              <p>To get started:</p>
              <ol className="list-decimal ml-5 space-y-1 text-xs text-gray-500">
                <li>Install Ollama from <a href="https://ollama.com/download" target="_blank" rel="noopener noreferrer" className="text-indigo-600 underline">ollama.com/download</a></li>
                <li>Ollama runs as a background service automatically after installation</li>
                <li>Pull models you need, e.g.: <code className="bg-white px-1 rounded">ollama pull qwen3.5:9b</code> (LLM) and <code className="bg-white px-1 rounded">ollama pull embeddinggemma-2:270m</code> (embeddings)</li>
                <li>Select your models below and save</li>
              </ol>
              <p className="text-xs text-gray-400">
                If you see &ldquo;address already in use&rdquo; when running <code className="bg-white px-1 rounded">ollama serve</code>, that means Ollama is already running in the background &mdash; this is normal.
              </p>
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Ollama URL</label>
              <input
                value={form.ollama_url ?? ''}
                onChange={(e) => update('ollama_url', e.target.value)}
                className="w-full px-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
              />
              <p className="mt-1 text-xs text-gray-400">
                With the default address, Ollama runs on this computer and your texts never leave it.
                If you enter the address of another computer or server, AI features send passages to it.
              </p>
            </div>
            <div className="flex items-center gap-3">
              <span
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium ${
                  ollamaStatus?.available
                    ? 'bg-green-100 text-green-700'
                    : 'bg-red-100 text-red-700'
                }`}
              >
                <span className={`w-1.5 h-1.5 rounded-full ${ollamaStatus?.available ? 'bg-green-500' : 'bg-red-500'}`} />
                {ollamaStatus?.available ? 'Connected' : 'Not connected'}
              </span>
              <button
                onClick={() => refreshModels()}
                className="text-xs text-gray-500 hover:text-gray-700 flex items-center gap-1"
              >
                <RefreshCw size={12} /> Refresh
              </button>
              {!ollamaStatus?.available && (
                <button
                  onClick={handleStartOllama}
                  disabled={starting}
                  className="text-xs text-indigo-600 hover:text-indigo-700 flex items-center gap-1"
                >
                  <Power size={12} /> {starting ? 'Starting...' : 'Start Ollama'}
                </button>
              )}
              {ollamaStatus?.available && (
                <span className="text-xs text-gray-400">
                  {ollamaStatus.models.length} model{ollamaStatus.models.length !== 1 ? 's' : ''} available
                </span>
              )}
            </div>
          </div>
        </section>

        {/* Model Selection */}
        <section>
          <h2 className="text-lg font-medium text-gray-800 mb-4">Model Selection</h2>
          <div className="bg-white rounded-lg border border-gray-200 p-4 space-y-4">
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">
                LLM Model <span className="text-gray-400 font-normal">(for definitions, summaries, and grouping suggestions)</span>
              </label>
              {ollamaStatus?.available ? (
                <select
                  value={form.llm_model ?? ''}
                  onChange={(e) => update('llm_model', e.target.value)}
                  className="w-full px-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
                >
                  <ModelOptions models={ollamaStatus.models} chosen={form.llm_model} />
                </select>
              ) : (
                <input
                  value={form.llm_model ?? ''}
                  onChange={(e) => update('llm_model', e.target.value)}
                  className="w-full px-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
                  placeholder="e.g., qwen3.5:9b"
                />
              )}
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">
                Embedding Model <span className="text-gray-400 font-normal">(for similarity search)</span>
              </label>
              {ollamaStatus?.available ? (
                <select
                  value={form.embedding_model ?? ''}
                  onChange={(e) => update('embedding_model', e.target.value)}
                  className="w-full px-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
                >
                  <ModelOptions models={ollamaStatus.models} chosen={form.embedding_model} />
                </select>
              ) : (
                <input
                  value={form.embedding_model ?? ''}
                  onChange={(e) => update('embedding_model', e.target.value)}
                  className="w-full px-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
                  placeholder="e.g., embeddinggemma-2:270m"
                />
              )}
              <p className="text-xs text-gray-400 mt-1">
                embeddinggemma-2:270m is fast and runs on any laptop. qwen3-embedding:8b finds more in texts that are not in English, but takes much longer and needs a computer with 32 GB of memory or more.
              </p>
            </div>
            <div>
              <label className="flex items-center gap-3 cursor-pointer">
                <input
                  type="checkbox"
                  checked={form.think_mode === 'on'}
                  onChange={(e) => update('think_mode', e.target.checked ? 'on' : 'off')}
                  className="w-4 h-4 rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
                />
                <span className="text-sm font-medium text-gray-700">Enable thinking mode</span>
              </label>
              <p className="text-xs text-gray-400 mt-1 ml-7">
                Some models can reason before they answer. This may improve an answer, but it usually takes several times as long. Off unless you turn it on here.
              </p>
            </div>
          </div>
        </section>

        {/* Chunking */}
        <section>
          <h2 className="text-lg font-medium text-gray-800 mb-4">Text Chunking</h2>
          <div className="bg-white rounded-lg border border-gray-200 p-4 space-y-4">
            <div className="grid grid-cols-2 gap-4">
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-1">Chunk Size <span className="font-normal text-gray-400">(characters)</span></label>
                <input
                  type="number"
                  value={form.chunk_size ?? '500'}
                  onChange={(e) => update('chunk_size', e.target.value)}
                  className="w-full px-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
                />
              </div>
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-1">Chunk Overlap <span className="font-normal text-gray-400">(characters)</span></label>
                <input
                  type="number"
                  value={form.chunk_overlap ?? '50'}
                  onChange={(e) => update('chunk_overlap', e.target.value)}
                  className="w-full px-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
                />
              </div>
            </div>
            <p className="text-xs text-gray-400">
              Documents are split into chunks for embedding search. 500 characters ≈ 100 words. Smaller chunks are more precise, larger chunks capture more context. Chunks begin and end with whole sentences where possible, otherwise with whole words; the overlap is the most a chunk repeats from the end of the one before.
            </p>
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Chunk boundaries</label>
              <select
                value={form.chunk_mode ?? 'fixed'}
                onChange={(e) => update('chunk_mode', e.target.value)}
                className="w-full px-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
              >
                <option value="fixed">Fixed-size windows (default)</option>
                <option value="paragraph">One paragraph or speaker turn per line</option>
              </select>
              {(form.chunk_mode ?? 'fixed') === 'paragraph' && (
                <p className="text-xs text-amber-700 mt-1">
                  Works for transcripts with one speaker turn or paragraph per line. Files with a line break after every line, such as many PDFs, will produce many tiny chunks and poor search results. Lines longer than the chunk size are still split into windows. Documents are re-embedded on the next AI run.
                </p>
              )}
            </div>
          </div>
        </section>

        {/* Audio transcription */}
        <section>
          <h2 className="text-lg font-medium text-gray-800 mb-4">Audio Transcription</h2>
          <div className="bg-white rounded-lg border border-gray-200 p-4 space-y-3">
            {transcription && !transcription.installed && <TranscriptionInstallNote className="text-sm text-amber-700" />}
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Speech model</label>
              <SpeechModelSelect
                value={form.whisper_model ?? ''}
                onChange={(model) => update('whisper_model', model)}
                status={transcription}
                className="w-full px-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
              />
            </div>
            <p className="text-xs text-gray-400">
              Audio is transcribed on this computer. {speechModelHint(form.whisper_model ?? '')} A model is downloaded once, the first time it is used; after that, transcription works without an internet connection. Models marked “on this computer” are already downloaded. The choice applies to recordings you transcribe from now on; existing transcripts stay as they are. The same choice is offered next to the Transcribe button of a recording.
            </p>
            {someModelsNeedUpdate(transcription) && (
              <p className="text-xs text-amber-700">
                The installed transcription extension is too old for some models. To update it, close AQDA, run{' '}
                <code className="bg-amber-50 px-1 py-0.5 rounded">{INSTALL_EXTENSION}</code>{' '}
                in a terminal and start AQDA again. On Windows with an ARM processor, only the Whisper models work.
              </p>
            )}
          </div>
        </section>

        {/* Coded passages */}
        <section>
          <h2 className="text-lg font-medium text-gray-800 mb-4">Coded Passages</h2>
          <div className="bg-white rounded-lg border border-gray-200 p-4 space-y-3">
            <p className="text-xs text-gray-400">
              In the text, every code has a line of its own under the words it is applied to. Where more than three codes meet, the others share a grey line. Point at a passage to see their names.
            </p>
            <PassageBackgroundChoice
              value={form.passage_background}
              onChange={(value) => update('passage_background', value)}
            />
          </div>
        </section>

        {/* Color Scheme */}
        <section>
          <h2 className="text-lg font-medium text-gray-800 mb-4">Color Scheme</h2>
          <div className="bg-white rounded-lg border border-gray-200 p-4 space-y-4">
            <p className="text-xs text-gray-400">
              Choose a color palette for new codes. Existing code colors are not changed.
            </p>
            <div className="space-y-3">
              {[
                { name: 'Default', colors: ['#6366f1','#ec4899','#f59e0b','#10b981','#3b82f6','#8b5cf6','#ef4444','#14b8a6','#f97316','#06b6d4'] },
                { name: 'Color-blind safe', colors: ['#3D649E','#E8772E','#1E452F','#029581','#982F5D','#E8CB48','#DF97AA','#A1CCF1'] },
                { name: 'Pastel', colors: ['#a5b4fc','#f9a8d4','#fcd34d','#6ee7b7','#93c5fd','#c4b5fd','#fca5a5','#5eead4','#fdba74','#67e8f9'] },
                { name: 'Earthy', colors: ['#92400e','#78350f','#365314','#1e3a5f','#4c1d95','#831843','#6b7280','#b45309','#166534','#1e40af'] },
                { name: 'Vivid', colors: ['#dc2626','#2563eb','#16a34a','#d97706','#9333ea','#0891b2','#e11d48','#4f46e5','#059669','#ea580c'] },
              ].map((scheme) => (
                <div
                  key={scheme.name}
                  className={`flex items-center gap-3 p-2 rounded-lg cursor-pointer hover:bg-gray-50 ${
                    form.color_scheme === scheme.name ? 'ring-2 ring-indigo-500 bg-indigo-50' : ''
                  }`}
                  onClick={() => update('color_scheme', scheme.name)}
                >
                  <span className="text-sm font-medium text-gray-700 w-32">{scheme.name}</span>
                  <div className="flex gap-1">
                    {scheme.colors.map((c) => (
                      <span key={c} className="w-5 h-5 rounded-sm" style={{ backgroundColor: c }} />
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* Filename Variable Parsing */}
        <section>
          <h2 className="text-lg font-medium text-gray-800 mb-4">Filename Variable Parsing</h2>
          <div className="bg-white rounded-lg border border-gray-200 p-4 space-y-4">
            <div className="text-sm text-gray-600 space-y-2 bg-amber-50 rounded-lg p-3">
              <p className="font-medium text-gray-700">Auto-extract metadata from filenames</p>
              <p className="text-xs text-gray-500">
                Define a regex pattern with named groups to automatically extract variables when importing documents.
                Use Python-style named groups: <code className="bg-white px-1 rounded">{'(?P<name>pattern)'}</code>
              </p>
              <p className="text-xs text-gray-500">
                Example: for files like <code className="bg-white px-1 rounded">Interview_M35_NYC.txt</code>, use pattern:{' '}
                <code className="bg-white px-1 rounded">{'(?P<gender>[MF])(?P<age>\\d+)_(?P<city>\\w+)'}</code>
              </p>
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Regex Pattern</label>
              <input
                value={form.filename_pattern ?? ''}
                onChange={(e) => update('filename_pattern', e.target.value)}
                className={`w-full px-3 py-2 border rounded-md text-sm font-mono focus:outline-none focus:ring-2 focus:ring-indigo-500 ${
                  saveError?.filename_pattern ? 'border-red-400' : 'border-gray-300'
                }`}
                placeholder="e.g., (?P<id>\d+)_(?P<gender>[MF])(?P<age>\d+)_(?P<city>\w+)"
              />
              {saveError?.filename_pattern && (
                <p className="text-xs text-red-600 mt-1">{saveError.filename_pattern}</p>
              )}
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">
                Variable Names <span className="text-gray-400 font-normal">(fallback for unnamed groups, comma-separated)</span>
              </label>
              <input
                value={form.filename_variables ?? ''}
                onChange={(e) => update('filename_variables', e.target.value)}
                className="w-full px-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
                placeholder="e.g., id, gender, age, city"
              />
            </div>
          </div>
        </section>

      </main>

      {/* Stays in view at the bottom of the window as long as something is not saved */}
      {(unsaved || saved) && (
        <div className="fixed bottom-0 inset-x-0 bg-white border-t border-gray-200 shadow-[0_-2px_8px_rgba(0,0,0,0.06)]" data-save-bar>
          <div className="max-w-3xl mx-auto px-6 py-3 flex items-center gap-3">
            {unsaved ? (<>
              <div className="flex-1 text-sm text-gray-600">
                {saveError ? (
                  <div className="text-red-700">
                    <p className="font-medium">Settings were not saved</p>
                    <ul className="ml-4 list-disc text-xs">
                      {Object.entries(saveError).map(([key, message]) => (
                        <li key={key}>{key === 'error' ? message : `${key.replace(/_/g, ' ')}: ${message}`}</li>
                      ))}
                    </ul>
                  </div>
                ) : 'You changed settings that are not saved yet.'}
              </div>
              <button
                onClick={() => { setEdits({}); setSaveError(null); }}
                disabled={saveMut.isPending}
                className="px-3 py-2 text-sm text-gray-600 hover:text-gray-800 disabled:opacity-50"
              >
                Discard
              </button>
              <button
                onClick={() => saveMut.mutate(edits)}
                disabled={saveMut.isPending}
                className="px-5 py-2 bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 text-sm font-medium disabled:opacity-50"
              >
                Save Settings
              </button>
            </>) : (
              <p className="py-2 text-sm text-green-700 flex items-center gap-1.5"><Check size={16} /> Saved</p>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
