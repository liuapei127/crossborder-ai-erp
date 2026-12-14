import type { DeepLinkTarget, UserProfile } from "@/lib/api";
import { InventoryWorkspace } from "./InventoryWorkspace";
import { LogisticsWorkspace } from "./LogisticsWorkspace";

export function InventoryLogisticsPage({
  mode,
  userVersion,
  profile,
  deepLink,
}: {
  mode: "inventory" | "logistics";
  userVersion: number;
  profile?: UserProfile | null;
  deepLink?: DeepLinkTarget | null;
}) {
  if (mode === "inventory") {
    return <InventoryWorkspace userVersion={userVersion} profile={profile} deepLink={deepLink} />;
  }
  return <LogisticsWorkspace userVersion={userVersion} profile={profile} deepLink={deepLink} />;
}
