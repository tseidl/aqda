import { useCallback, useRef } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { codings as codingsApi, type Coding } from '../api';
import { showNotice } from './notices';

/** Remove a coding and offer to undo it. One click removes it, so a slip must be easy to
 *  put right: a removed coding, unlike a removed code, is listed nowhere. */
export function useRemoveCoding(projectId: number): (coding: Coding) => void {
  const queryClient = useQueryClient();
  const refresh = () => Promise.all([
    queryClient.invalidateQueries({ queryKey: ['codings'] }),
    queryClient.invalidateQueries({ queryKey: ['codes', projectId] }),
  ]);
  // The second half of a double click finds the coding here and does nothing.
  const underWay = useRef(new Set<number>());
  const restoreMut = useMutation({ mutationFn: codingsApi.restore, onSuccess: refresh });
  const { mutate } = useMutation({
    mutationFn: (coding: Coding) => codingsApi.delete(coding.id),
    onSuccess: async (_, coding) => {
      showNotice({
        text: `“${coding.code_name}” removed from a passage in “${coding.document_name}”.`,
        action: { label: 'Undo', run: () => restoreMut.mutate(coding.id) },
      });
      // Until the lists are here again, the coding is still on the screen.
      await refresh();
    },
    onSettled: (_data, _error, coding) => { underWay.current.delete(coding.id); },
  });
  return useCallback((coding: Coding) => {
    if (underWay.current.has(coding.id)) return;
    underWay.current.add(coding.id);
    mutate(coding);
  }, [mutate]);
}
