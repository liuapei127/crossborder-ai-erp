import { createContext, useContext } from "react";
import type { NavModuleKey, RecordScope, UserProfile } from "@/lib/api";

export type Navigate = (module: NavModuleKey, tab?: string | null, refId?: string | null, scope?: RecordScope) => void;

// The shell and lazy pages must share a provider across Vite component refreshes.
export const WorkspaceContext = createContext<{
  go: Navigate;
  user: UserProfile | null;
}>({ go: () => {}, user: null });
export const useWorkspace = () => useContext(WorkspaceContext);
