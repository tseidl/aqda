import { useEffect, useRef } from 'react';

// Where the arrow keys have a meaning of their own, or where something is being typed.
const OWN_ARROWS = 'input, textarea, select, audio, video, [contenteditable="true"], [role="radiogroup"]';
// An open dialog or menu, or something begun in the document that a switch would throw away
// (marked by the viewer).
const UNFINISHED = '.fixed.inset-0, [data-unfinished], [data-open-menu]';

/** ← and → call `onStep` with -1 and 1, except where they would disturb other work. */
export function useDocumentKeys(enabled: boolean, onStep: (step: -1 | 1) => void) {
  const latest = useRef(onStep);
  useEffect(() => { latest.current = onStep; });
  useEffect(() => {
    if (!enabled) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
      // With a modifier the keys belong to the browser (back, forward, extend a selection).
      if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
      // One press, one document: holding the key down does not race through the list.
      if (e.repeat || e.isComposing || e.defaultPrevented) return;
      if (e.target instanceof Element && e.target.closest(OWN_ARROWS)) return;
      if (window.document.querySelector(UNFINISHED)) return;
      // Marked text belongs to what the researcher is about to do with it.
      if (window.getSelection()?.isCollapsed === false) return;
      e.preventDefault();
      latest.current(e.key === 'ArrowRight' ? 1 : -1);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [enabled]);
}
