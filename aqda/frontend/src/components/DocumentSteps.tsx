import { ChevronLeft, ChevronRight } from 'lucide-react';

/** Previous and next document, and where the open one stands in the list as it is shown. */
export function DocumentSteps({ position, total, disabled, onStep }: {
  position: number;  // 0 for the first; -1 when the search or a filter hides the open document
  total: number;
  disabled: boolean;
  onStep: (step: -1 | 1) => void;
}) {
  const button = 'w-6 h-6 flex items-center justify-center rounded text-gray-400 '
    + 'hover:text-gray-600 hover:bg-gray-100 disabled:opacity-30 disabled:hover:bg-transparent';
  return (
    <div className="flex items-center gap-1 shrink-0" data-document-steps>
      <button
        onClick={() => onStep(-1)}
        disabled={disabled || position <= 0}
        className={button}
        title="Previous document (←)"
        aria-label="Previous document"
      >
        <ChevronLeft size={15} />
      </button>
      <span
        className="text-[11px] text-gray-400 tabular-nums whitespace-nowrap"
        title={position < 0 ? 'The search or filter hides this document; next opens the first one shown' : undefined}
      >
        {position < 0 ? '–' : (position + 1).toLocaleString()} / {total.toLocaleString()}
      </span>
      <button
        onClick={() => onStep(1)}
        disabled={disabled || position >= total - 1}
        className={button}
        title="Next document (→)"
        aria-label="Next document"
      >
        <ChevronRight size={15} />
      </button>
    </div>
  );
}
