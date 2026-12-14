import type { DeepLinkTarget, UserProfile } from "@/lib/api";
import { SalesWorkspace } from "./SalesWorkspace";
import { AdsWorkspace } from "./AdsWorkspace";

export function SalesAdsPage({
  mode,
  userVersion,
  profile,
  deepLink,
}: {
  mode: "sales" | "ads";
  userVersion: number;
  profile?: UserProfile | null;
  deepLink?: DeepLinkTarget | null;
}) {
  if (mode === "sales") {
    return <SalesWorkspace userVersion={userVersion} profile={profile} deepLink={deepLink} />;
  }
  return <AdsWorkspace userVersion={userVersion} profile={profile} deepLink={deepLink} />;
}
