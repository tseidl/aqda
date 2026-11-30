// Whisper models for audio transcription, smallest first (the same names as WHISPER_MODELS
// in routers/settings.py). Sizes are the approximate one-time downloads.
export const WHISPER_MODELS = [
  { name: 'tiny', note: 'about 75 MB; fastest, most mistakes' },
  { name: 'base', note: 'about 150 MB' },
  { name: 'small', note: 'about 500 MB' },
  { name: 'medium', note: 'about 1.5 GB' },
  { name: 'large-v3-turbo', note: 'about 1.6 GB; close to large-v3 in accuracy, clearly faster' },
  { name: 'large-v3', note: 'about 3 GB; most accurate, slowest' },
];

/** What the server reports about transcription: is the extension installed, and which of
 *  the models above does the installed version know. */
export interface WhisperStatus {
  installed: boolean;
  models: string[];
  /** The models that are already on this computer and so work without internet. */
  downloaded: string[];
  /** Whether speaker turns can be found (older installations of the extension cannot). */
  speaker_labels: boolean;
}

/** The most people a recording can be said to have (MAX_SPEAKERS in services/transcription.py). */
export const MAX_SPEAKERS = 8;

/** True if the installed extension is too old for some of the models. */
export function someModelsNeedUpdate(status: WhisperStatus | undefined): boolean {
  return !!status?.installed && WHISPER_MODELS.some((model) => !status.models.includes(model.name));
}
