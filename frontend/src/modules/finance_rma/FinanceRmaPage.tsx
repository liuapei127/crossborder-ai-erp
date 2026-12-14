import type { DeepLinkTarget, UserProfile } from "@/lib/api";
import { FinanceWorkspace } from "./FinanceWorkspace";
import { RmaWorkspace } from "./RmaWorkspace";

export function FinanceRmaPage({
  mode,
  userVersion,
  profile,
  deepLink,
}: {
  mode: "finance" | "rma";
  userVersion: number;
  profile?: UserProfile | null;
  deepLink?: DeepLinkTarget | null;
}) {
  if (mode === "finance") {
    return <FinanceWorkspace userVersion={userVersion} profile={profile} deepLink={deepLink} />;
  }
  return <RmaWorkspace userVersion={userVersion} profile={profile} deepLink={deepLink} />;
}
