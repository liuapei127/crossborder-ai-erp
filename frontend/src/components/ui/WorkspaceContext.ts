import { createContext, useContext } from "react";
import type { NavModuleKey, UserProfile } from "@/lib/api";

// The shell and lazy pages must share a provider across Vite component refreshes.
export const WorkspaceContext = createContext<{
  go:(mod:NavModuleKey,tab?:string,ref?:string)=>void;
  user:UserProfile|null;
}>({go:()=>{}, user:null});
export const useWorkspace=()=>useContext(WorkspaceContext);
