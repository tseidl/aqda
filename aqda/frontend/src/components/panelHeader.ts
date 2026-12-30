import { createContext } from 'react';

/** The place in a panel's header where the panel shows its own buttons (see PanelActions). */
export const PanelHeaderSlot = createContext<HTMLElement | null>(null);
