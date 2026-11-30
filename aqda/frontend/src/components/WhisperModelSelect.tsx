import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { settings as settingsApi } from '../api';
import { MAX_SPEAKERS, WHISPER_MODELS, someModelsNeedUpdate, type WhisperStatus } from './whisperModels';

/** The dropdown of Whisper models. Models the installed extension does not know are greyed out. */
export function WhisperModelSelect({ value, onChange, status, disabled, className }: {
  value: string;
  onChange: (model: string) => void;
  status: WhisperStatus | undefined;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <select
      value={value}
      onChange={(e) => onChange(e.target.value)}
      disabled={disabled}
      aria-label="Whisper model"
      className={className}
    >
      {WHISPER_MODELS.map((model) => {
        const missing = !!status?.installed && !status.models.includes(model.name);
        const here = !!status?.downloaded?.includes(model.name);
        return (
          <option key={model.name} value={model.name} disabled={missing}>
            {model.name} ({model.note}){missing ? ' — needs an update' : here ? ' — on this computer' : ''}
          </option>
        );
      })}
    </select>
  );
}

/** How to install the transcription extension, shown where it is missing. */
export function WhisperInstallNote({ className }: { className?: string }) {
  return (
    <p className={className}>
      Transcription is an optional extension and is not installed. To add it, run{' '}
      <code className="text-xs bg-amber-50 px-1 py-0.5 rounded">pipx inject aqda "aqda[audio]"</code>{' '}
      in a terminal and start AQDA again.
    </p>
  );
}

/** Shown above the Transcribe button of a recording: which model will be used, with the
 *  choice right there, because replacing a transcript later costs the codings made on it. */
export function TranscribeModelChoice({ disabled, model, onModelChange, speakers, onSpeakersChange }: {
  disabled?: boolean;
  /** The model picked for this recording; null means the one from Settings. The pick is sent
   *  with the transcription itself, so what is shown here is what is used. */
  model: string | null;
  onModelChange: (model: string) => void;
  /** How many people speak in the recording; 1 means no speaker turns. */
  speakers: number;
  onSpeakersChange: (count: number) => void;
}) {
  const queryClient = useQueryClient();
  const { data: current } = useQuery({ queryKey: ['settings'], queryFn: settingsApi.get, staleTime: 60000 });
  const { data: status } = useQuery({ queryKey: ['whisper-models'], queryFn: settingsApi.whisper });
  const chooseMut = useMutation({
    mutationFn: (model: string) => settingsApi.update([{ key: 'whisper_model', value: model }]),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['settings'] }),
  });

  if (status && !status.installed) {
    return <WhisperInstallNote className="text-xs text-amber-700 mb-2" />;
  }
  return (
    <div className="mb-2 text-xs text-gray-500">
      <label className="flex items-center gap-2">
        <span className="shrink-0 font-medium text-gray-600">Model</span>
        <WhisperModelSelect
          value={model ?? current?.whisper_model ?? 'base'}
          onChange={(picked) => { onModelChange(picked); chooseMut.mutate(picked); }}
          status={status}
          disabled={disabled}
          className="min-w-0 flex-1 px-2 py-1 border border-gray-200 rounded text-xs bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
        />
      </label>
      <p className="mt-1.5 text-gray-400">
        Larger models make fewer mistakes, especially in languages other than English, but take longer. A model is downloaded once, the first time it is used; those marked “on this computer” are already there. You can transcribe again later with another model, but passages coded on the transcript are then lost.
        {someModelsNeedUpdate(status) && <> Some models need a newer transcription extension; see <Link to="/settings" className="text-indigo-600 hover:text-indigo-700">Settings</Link>.</>}
      </p>
      {chooseMut.isError && <p className="mt-1 text-amber-700">This model is used for this recording, but could not be saved as the choice for the next ones.</p>}
      <label className="mt-2 flex items-center gap-2">
        <span className="shrink-0 font-medium text-gray-600">People speaking</span>
        <select
          value={status?.speaker_labels === false ? 1 : speakers}
          onChange={(e) => onSpeakersChange(Number(e.target.value))}
          disabled={disabled || status?.speaker_labels === false}
          aria-label="People speaking"
          className="px-2 py-1 border border-gray-200 rounded text-xs bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500 disabled:opacity-60"
        >
          <option value={1}>1, or leave speakers unmarked</option>
          {Array.from({ length: MAX_SPEAKERS - 1 }, (_, i) => i + 2).map((count) => (
            <option key={count} value={count}>{count}</option>
          ))}
        </select>
      </label>
      <p className="mt-1.5 text-gray-400">
        {status?.speaker_labels === false ? (
          <>Marking who speaks needs an addition to the transcription extension: run{' '}
            <code className="bg-gray-100 px-1 py-0.5 rounded">pipx runpip aqda install sherpa-onnx</code>{' '}
            in a terminal and start AQDA again.</>
        ) : (
          <>With two or more, the transcript gets one paragraph per speaker turn, and you can name the speakers afterwards. Give the exact number: AQDA cannot find it out reliably by itself. This takes a little longer and downloads two small models (about 50 MB) the first time.</>
        )}
      </p>
    </div>
  );
}
