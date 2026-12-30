import type { Coding } from '../api';
import { codingLines, passageStyle } from './codingLines';

// Two invented codings that overlap, drawn the way the document view draws them.
const WORDS = ['The targets come from ', 'the software,', ' and nobody says why.'];
const SAMPLE = [
  { id: 1, code_id: 1, code_color: '#2563eb', start_pos: 0, end_pos: 35 },
  { id: 2, code_id: 2, code_color: '#d97706', start_pos: 22, end_pos: 56 },
] as Coding[];
const LINES = codingLines(SAMPLE);

/** The two backgrounds a coded passage can have, each shown on the same sentence. */
export function PassageBackgroundChoice({ value, onChange }: {
  value: string;
  onChange: (value: string) => void;
}) {
  const choices = [
    { value: 'code', label: 'Background in the code’s color' },
    { value: 'grey', label: 'Grey background' },
  ];
  return (
    <div className="space-y-2">
      {choices.map((choice) => (
        <label
          key={choice.value}
          className={`flex items-center gap-3 p-2 rounded-lg cursor-pointer hover:bg-gray-50 has-focus-visible:outline-2 outline-offset-2 outline-indigo-600 ${
            value === choice.value ? 'ring-2 ring-indigo-500 bg-indigo-50' : ''
          }`}
        >
          <input
            type="radio"
            name="passage-background"
            checked={value === choice.value}
            onChange={() => onChange(choice.value)}
            className="sr-only"
          />
          <span className="text-sm font-medium text-gray-700 w-56 shrink-0">{choice.label}</span>
          <span className="bg-white rounded px-3 py-1.5 text-sm text-gray-800" style={{ lineHeight: 1.8 }}>
            {WORDS.map((words, i) => (
              <mark
                key={i}
                style={{
                  color: 'inherit',
                  ...passageStyle(i === 1 ? SAMPLE : [SAMPLE[i / 2]], LINES, choice.value === 'code'),
                }}
              >
                {words}
              </mark>
            ))}
          </span>
        </label>
      ))}
    </div>
  );
}
