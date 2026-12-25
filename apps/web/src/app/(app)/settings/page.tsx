"use client";

import { useState } from "react";
import { Tabs } from "@/components/ui/dialog";
import { PageHeader } from "@/components/ui/layout";
import { AccountSettings } from "@/features/settings/account";
import { Members } from "@/features/settings/members";
import { Privacy } from "@/features/settings/privacy";
import { Secrets } from "@/features/settings/secrets";
import { Security } from "@/features/settings/security";
import { useMe } from "@/lib/api/hooks";
import { useTabParam } from "@/lib/use-tab";

const TABS = ["account", "security", "members", "secrets", "privacy"] as const;

export default function SettingsPage() {
  const [tab, setTab] = useTabParam("account", TABS);
  const me = useMe();
  const admin = me.data?.role === "owner" || me.data?.role === "admin";
  // the token shown once after creation must survive a tab change, but never a reload
  const [newToken, setNewToken] = useState<{ token: string; label: string } | null>(null);
  return (
    <>
      <PageHeader title="Settings" lead="Your account, how you sign in, who else has access, stored credentials, and your data." />
      <Tabs
        label="Settings"
        value={tab}
        onValueChange={setTab}
        tabs={[
          { value: "account", label: "Account", content: <AccountSettings admin={admin} /> },
          { value: "security", label: "Security", content: <Security newToken={newToken} setNewToken={setNewToken} /> },
          { value: "members", label: "Members", content: <Members admin={admin} owner={me.data?.role === "owner"} myId={me.data?.user.id ?? ""} /> },
          { value: "secrets", label: "Secrets", content: <Secrets admin={admin} /> },
          { value: "privacy", label: "Privacy and data", content: <Privacy admin={admin} /> },
        ]}
      />
    </>
  );
}
