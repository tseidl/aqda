import { useEffect, useRef } from 'react';

/** Clear a selection whose record is gone (deleted in another window or by a collaborator).
 *
 *  A missing record only counts once the list was loaded after the selection was made, so
 *  that a record created a moment ago is not dropped while its list is loaded again. */
export function useClearSelectionWhenGone(
  selectedId: number | null,
  setSelectedId: (id: null) => void,
  items: { id: number }[],
  listUpdatedAt: number,
) {
  const selectedAt = useRef(0);
  useEffect(() => { selectedAt.current = Date.now(); }, [selectedId]);
  useEffect(() => {
    if (selectedId === null || listUpdatedAt <= selectedAt.current) return;
    if (!items.some((item) => item.id === selectedId)) setSelectedId(null);
  }, [selectedId, setSelectedId, items, listUpdatedAt]);
}
