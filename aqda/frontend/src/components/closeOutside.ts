import { useEffect, useRef } from 'react';

/** For an open menu: closes it on a click elsewhere and on Escape. The returned ref goes on
 *  the element that holds the menu and its button. */
export function useCloseOutside(open: boolean, close: () => void) {
  const box = useRef<HTMLDivElement>(null);
  const latest = useRef(close);
  useEffect(() => { latest.current = close; });
  useEffect(() => {
    if (!open) return;
    const menu = box.current;
    menu?.setAttribute('data-open-menu', '');  // ← and → stay in the document (documentKeys.ts)
    const onDown = (e: MouseEvent) => {
      if (!menu?.contains(e.target as Node)) latest.current();
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') latest.current(); };
    // On the way down to what was clicked: some windows keep their clicks to themselves.
    window.addEventListener('mousedown', onDown, true);
    window.addEventListener('keydown', onKey);
    return () => {
      menu?.removeAttribute('data-open-menu');
      window.removeEventListener('mousedown', onDown, true);
      window.removeEventListener('keydown', onKey);
    };
  }, [open]);
  return box;
}
