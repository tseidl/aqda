import { Loader2, Square } from 'lucide-react';
import type { TranscriptionState } from '../api';

// Steps that cannot be interrupted (a download or a computation of a library): Stop waits.
const RUN_TO_THEIR_END = ['models', 'loading', 'speakers'];

// What is happening, in a researcher's words.
function describe(state: TranscriptionState | undefined): string {
  if (!state?.running) return 'Starting…';
  if (state.stopping) {
    return RUN_TO_THEIR_END.includes(state.stage ?? '') ? 'Stopping when this step is done…' : 'Stopping…';
  }
  const share = state.percent === null || state.percent === undefined ? '' : `: ${state.percent}%`;
  switch (state.stage) {
    case 'waiting': return 'Waiting for another transcription to finish';
    case 'models': return 'Getting the models for speaker turns (downloaded once)';
    case 'downloading': return `Getting the speech model (downloaded once)${share}`;
    case 'loading': return 'Loading the speech model (downloaded the first time it is used)';
    case 'transcribing': return `Transcribing${share}`;
    case 'speakers': return `Working out who speaks${share}`;
    case 'saving': return 'Saving the transcript';
    default: return 'Transcribing';
  }
}

// 205 -> "3:25"
function elapsed(seconds: number): string {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

/** Shown while a recording is transcribed: what is happening, how far it is, for how long,
 *  and a way to stop. It also appears after a page reload, as long as the work goes on. */
export function TranscriptionProgress({ state, onStop }: { state: TranscriptionState | undefined; onStop: () => void }) {
  const percent = state?.running && !state.stopping && typeof state.percent === 'number' ? state.percent : null;
  return (
    <div className="p-3 border border-indigo-100 bg-indigo-50/60 rounded-md" data-transcription-progress>
      <div className="flex items-center justify-between gap-3">
        <p className="flex items-center gap-2 text-sm text-gray-800">
          <Loader2 size={14} className="animate-spin text-indigo-600 shrink-0" />
          {describe(state)}
        </p>
        <button
          onClick={onStop}
          disabled={!state?.running || state.stopping || state.stage === 'saving'}
          className="flex shrink-0 items-center gap-1.5 px-2.5 py-1 text-xs font-medium text-gray-700 bg-white border border-gray-300 rounded-md hover:bg-gray-50 disabled:opacity-50"
          title="Stop the transcription; nothing is changed"
        >
          <Square size={10} /> Stop
        </button>
      </div>
      <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-indigo-100">
        {percent === null
          ? <div key="working" className="aqda-working-bar h-full w-1/3 rounded-full bg-indigo-500" />
          : <div key="share" className="h-full rounded-full bg-indigo-500 transition-[width] duration-700" style={{ width: `${percent}%` }} />}
      </div>
      <p className="mt-1.5 text-xs text-gray-500">
        {state?.running && typeof state.seconds === 'number' ? `${elapsed(state.seconds)} so far. ` : ''}
        You can go on working in AQDA; the transcript appears here when it is ready.
      </p>
    </div>
  );
}
