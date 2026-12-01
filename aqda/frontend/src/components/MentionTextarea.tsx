import { useEffect, useMemo, useRef, useState, type ChangeEvent, type KeyboardEvent, type MouseEvent, type ReactNode, type SyntheticEvent } from 'react';
import type { MentionCandidate } from './mentions';

/** Render text with `@Label` mentions underlined/coloured. Mention styling only
 *  changes colour + underline (never font metrics), so this can sit behind a
 *  transparent textarea as a pixel-aligned highlight backdrop. */
function renderHighlighted(text: string, labels: string[]): ReactNode[] {
  const sorted = [...labels].sort((a, b) => b.length - a.length); // longest match wins
  const nodes: ReactNode[] = [];
  let i = 0;
  let plainStart = 0;
  let key = 0;
  const flush = (end: number) => { if (end > plainStart) nodes.push(text.slice(plainStart, end)); };
  while (i < text.length) {
    if (text[i] === '@' && (i === 0 || /\s/.test(text[i - 1]))) {
      const rest = text.slice(i + 1);
      const hit = sorted.find((l) => l && rest.startsWith(l));
      if (hit) {
        flush(i);
        nodes.push(
          <span key={key++} className="text-indigo-600 underline decoration-indigo-300">
            {'@' + hit}
          </span>,
        );
        i += 1 + hit.length;
        plainStart = i;
        continue;
      }
    }
    i++;
  }
  flush(text.length);
  nodes.push(String.fromCharCode(0x200b)); // zero-width space keeps backdrop height >= textarea on a trailing newline
  return nodes;
}

/** Render plain-text content with @Label mentions as clickable chips that jump. */
function renderMentionNodes(
  text: string,
  candidates: MentionCandidate[],
  onJump: (c: MentionCandidate) => void,
): ReactNode[] {
  const sorted = [...candidates].sort((a, b) => b.label.length - a.label.length);
  const nodes: ReactNode[] = [];
  let i = 0;
  let plainStart = 0;
  let key = 0;
  const flush = (end: number) => { if (end > plainStart) nodes.push(text.slice(plainStart, end)); };
  while (i < text.length) {
    if (text[i] === '@' && (i === 0 || /\s/.test(text[i - 1]))) {
      const rest = text.slice(i + 1);
      const hit = sorted.find((c) => c.label && rest.startsWith(c.label));
      if (hit) {
        flush(i);
        nodes.push(
          <span
            key={key++}
            role="link"
            tabIndex={0}
            onClick={(e) => { e.stopPropagation(); onJump(hit); }}
            onKeyDown={(e) => { if (e.key === 'Enter') { e.stopPropagation(); onJump(hit); } }}
            className="text-indigo-600 underline decoration-indigo-300 cursor-pointer rounded-sm hover:bg-indigo-50"
            title={`Go to ${hit.kind}: ${hit.label}`}
          >
            {'@' + hit.label}
          </span>,
        );
        i += 1 + hit.label.length;
        plainStart = i;
        continue;
      }
    }
    i++;
  }
  flush(text.length);
  return nodes;
}

/** Read view of mention content: @Label chips are clickable; clicking elsewhere calls onEdit. */
export function MentionView({ value, candidates, onJump, onEdit, className = '', placeholder = '' }: {
  value: string;
  candidates: MentionCandidate[];
  onJump: (c: MentionCandidate) => void;
  onEdit: () => void;
  className?: string;
  placeholder?: string;
}) {
  return (
    <div onClick={onEdit} className={`cursor-text whitespace-pre-wrap break-words ${className}`}>
      {value.trim()
        ? renderMentionNodes(value, candidates, onJump)
        : <span className="text-gray-400">{placeholder}</span>}
    </div>
  );
}

interface Props {
  value: string;
  onChange: (value: string) => void;
  candidates: MentionCandidate[];
  placeholder?: string;
  rows?: number;
  autoFocus?: boolean;
  /** Fill the parent's height (for flex layouts) instead of sizing by rows. */
  fill?: boolean;
  /** Text-metric classes applied to BOTH the textarea and the highlight backdrop. */
  textClassName?: string;
  /** Container classes (border, background, sizing). */
  className?: string;
  /** Forwarded to the textarea (e.g. to preserve a document text selection). */
  onTextareaMouseDown?: (e: MouseEvent) => void;
  /** Called when the textarea loses focus (used to exit an edit mode). */
  onBlur?: () => void;
}

/** Textarea with @-mention autocomplete over codes + memos and a live
 *  highlight of inserted mentions. */
export function MentionTextarea({
  value, onChange, candidates, placeholder, rows, autoFocus, fill,
  textClassName = '', className = '', onTextareaMouseDown, onBlur,
}: Props) {
  const taRef = useRef<HTMLTextAreaElement>(null);
  const backdropRef = useRef<HTMLDivElement>(null);
  const [mention, setMention] = useState<{ query: string; start: number } | null>(null);
  // The entry of the reference list that Enter or Tab inserts; the arrow keys move it.
  const [activeIdx, setActiveIdx] = useState(0);
  const listRef = useRef<HTMLDivElement>(null);
  const labels = useMemo(() => candidates.map((c) => c.label).filter(Boolean), [candidates]);

  // Focus on mount without scrolling the page (the attribute would scroll the field into view).
  useEffect(() => { if (autoFocus) taRef.current?.focus({ preventScroll: true }); }, [autoFocus]);

  // The reference being typed right before the caret ("@wor"), if there is one.
  const mentionAt = (v: string, caret: number) => {
    const m = v.slice(0, caret).match(/(?:^|\s)@([^\s@]*)$/);
    return m ? { query: m[1], start: caret - m[1].length - 1 } : null;
  };

  const detect = (v: string, caret: number) => {
    setMention(mentionAt(v, caret));
    setActiveIdx(0);  // typing filters the list, so the first match is highlighted again
  };

  // The caret moved without typing (arrow keys, a click). The list stays only while the
  // caret is still in the reference being typed, so that Enter or Tab cannot insert a
  // reference somewhere the caret has left; moving the caret never opens the list.
  const handleSelect = (e: SyntheticEvent<HTMLTextAreaElement>) => {
    if (!mention) return;
    const ta = e.currentTarget;
    const here = ta.selectionStart === ta.selectionEnd
      ? mentionAt(ta.value, ta.selectionStart)
      : null;
    if (!here || here.start !== mention.start) {
      setMention(null);
    } else if (here.query !== mention.query) {
      setMention(here);
      setActiveIdx(0);
    }
  };

  const handleChange = (e: ChangeEvent<HTMLTextAreaElement>) => {
    onChange(e.target.value);
    detect(e.target.value, e.target.selectionStart ?? e.target.value.length);
  };

  const insert = (c: MentionCandidate) => {
    if (!mention) return;
    const before = value.slice(0, mention.start);
    const after = value.slice(mention.start + 1 + mention.query.length);
    const next = `${before}@${c.label} ${after}`;
    const caretPos = (before + '@' + c.label + ' ').length;
    onChange(next);
    setMention(null);
    requestAnimationFrame(() => {
      const ta = taRef.current;
      if (ta) { ta.focus(); ta.setSelectionRange(caretPos, caretPos); }
    });
  };

  const matches = mention
    ? candidates.filter((c) => c.label.toLowerCase().includes(mention.query.toLowerCase())).slice(0, 7)
    : [];

  const active = Math.min(activeIdx, matches.length - 1);

  // Keep the highlighted entry in view while the arrow keys move through a long list.
  useEffect(() => {
    listRef.current?.children[active]?.scrollIntoView?.({ block: 'nearest' });
  }, [active]);

  // While the reference list is open: arrows move through it, Enter or Tab inserts the
  // highlighted entry, Escape closes it. Every other key types (and filters) as usual.
  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (!mention || e.nativeEvent.isComposing) return;
    if (e.key === 'Escape') { e.stopPropagation(); setMention(null); return; }
    if (matches.length === 0) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const step = e.key === 'ArrowDown' ? 1 : -1;
      setActiveIdx((active + step + matches.length) % matches.length);
    } else if ((e.key === 'Enter' && !e.shiftKey) || e.key === 'Tab') {
      e.preventDefault();
      e.stopPropagation();
      insert(matches[active]);
    }
  };

  const syncScroll = () => {
    if (backdropRef.current && taRef.current) {
      backdropRef.current.scrollTop = taRef.current.scrollTop;
      backdropRef.current.scrollLeft = taRef.current.scrollLeft;
    }
  };

  return (
    <div className={`relative ${fill ? 'flex' : ''} ${className}`}>
      <div
        ref={backdropRef}
        aria-hidden
        className={`absolute inset-0 overflow-hidden whitespace-pre-wrap break-words pointer-events-none text-gray-800 ${textClassName}`}
        style={{ scrollbarGutter: 'stable' }}
      >
        {renderHighlighted(value, labels)}
      </div>
      <textarea
        ref={taRef}
        value={value}
        onChange={handleChange}
        onScroll={syncScroll}
        onMouseDown={onTextareaMouseDown}
        onSelect={handleSelect}
        onBlur={(e) => {
          // Pressing on the list's scrollbar moves the focus to the list in some browsers;
          // the list then hands it straight back, and nothing closes.
          if (listRef.current?.contains(e.relatedTarget as Node | null)) return;
          setMention(null);
          onBlur?.();
        }}
        onKeyDown={handleKeyDown}
        placeholder={placeholder}
        rows={fill ? undefined : rows}
        className={`relative ${fill ? 'flex-1' : 'w-full'} bg-transparent resize-none focus:outline-none whitespace-pre-wrap break-words ${textClassName}`}
        style={{ color: 'transparent', caretColor: '#111827', scrollbarGutter: 'stable' }}
      />
      {mention && matches.length > 0 && (
        <div
          ref={listRef}
          role="listbox"
          // Using the list's scrollbar must not close the list. The press is not cancelled
          // (in Safari that would stop the scrollbar from moving). The list can take the
          // focus instead and gives it back to the field at once.
          tabIndex={-1}
          onFocus={() => taRef.current?.focus({ preventScroll: true })}
          className={`absolute left-1 right-1 z-50 max-h-44 overflow-auto bg-white border border-gray-200 rounded-md shadow-lg ${fill ? 'bottom-1' : 'top-full mt-1'}`}
        >
          {matches.map((c, i) => (
            <button
              key={c.id}
              type="button"
              role="option"
              aria-selected={i === active}
              onMouseDown={(e) => e.preventDefault()}
              onMouseMove={() => setActiveIdx(i)}
              onClick={() => insert(c)}
              className={`w-full text-left px-2 py-1.5 text-sm flex items-center gap-2 ${i === active ? 'bg-indigo-50' : ''}`}
            >
              {c.kind === 'code' ? (
                <span className="w-2.5 h-2.5 rounded-sm shrink-0" style={{ backgroundColor: c.color ?? '#6366f1' }} />
              ) : (
                <span className="w-2.5 h-2.5 rounded-sm shrink-0 bg-amber-400" />
              )}
              <span className="truncate">{c.label}</span>
              <span className="ml-auto text-[10px] text-gray-300 shrink-0">{c.kind}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
