import type { TranscriptionStatus } from '../api';

// The speech models for transcription, in the order they are offered (the same names as
// SPEECH_MODELS in services/transcription.py). Sizes are the approximate one-time downloads.
export const SPEECH_MODELS = [
  {
    family: 'Cohere Transcribe (14 languages)',
    hint: 'Cohere Transcribe knows English, French, German, Italian, Spanish, Portuguese, Greek, Dutch, Polish, Arabic, Chinese, Japanese, Korean and Vietnamese. For a recording in any other language choose a Whisper model.',
    models: [
      { name: 'cohere-transcribe-2.0-nano', label: 'Cohere Transcribe Nano', note: 'about 530 MB; fast, few mistakes' },
      { name: 'cohere-transcribe-2.0', label: 'Cohere Transcribe', note: 'about 2.4 GB; somewhat fewer mistakes, slower' },
    ],
  },
  {
    family: 'Whisper (about 100 languages)',
    hint: 'Whisper knows about 100 languages. Its larger models make fewer mistakes, especially in languages other than English, but take longer.',
    models: [
      { name: 'tiny', label: 'Whisper tiny', note: 'about 75 MB; fastest, most mistakes' },
      { name: 'base', label: 'Whisper base', note: 'about 150 MB' },
      { name: 'small', label: 'Whisper small', note: 'about 500 MB' },
      { name: 'medium', label: 'Whisper medium', note: 'about 1.5 GB' },
      { name: 'large-v3-turbo', label: 'Whisper large-v3-turbo', note: 'about 1.6 GB; close to large-v3, clearly faster' },
      { name: 'large-v3', label: 'Whisper large-v3', note: 'about 3 GB; slowest' },
    ],
  },
];

/** Adds the transcription extension, or completes an older one (INSTALL_EXTENSION in
 *  services/transcription.py). */
export const INSTALL_EXTENSION = 'pipx install --force "aqda[audio]"';

/** The most people a recording can be said to have (MAX_SPEAKERS in services/transcription.py). */
export const MAX_SPEAKERS = 8;

/** What to know about a model when choosing it. */
export function speechModelHint(name: string): string {
  return SPEECH_MODELS.find(({ models }) => models.some((model) => model.name === name))?.hint ?? '';
}

/** True if the installed extension is too old for some of the models. */
export function someModelsNeedUpdate(status: TranscriptionStatus | undefined): boolean {
  return !!status?.installed
    && SPEECH_MODELS.some(({ models }) => models.some(({ name }) => !status.models.includes(name)));
}
