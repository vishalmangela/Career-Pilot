"use client";

import { useState } from "react";
import { Tabs } from "@/components/ui/dialog";
import { PageHeader } from "@/components/ui/layout";
import { Compose } from "@/features/inbox/compose";
import { Employers, FollowUps, Recruiters, Suppressions } from "@/features/inbox/crm";
import { Mailboxes } from "@/features/inbox/mailboxes";
import { Conversations } from "@/features/inbox/threads";

export default function InboxPage() {
  const [tab, setTab] = useState("conversations");
  return (
    <>
      <PageHeader title="CRM and inbox" lead="Messages with recruiters and employers. A message goes out only after you approve its exact recipient and text." />
      <Tabs
        label="Inbox sections"
        value={tab}
        onValueChange={setTab}
        tabs={[
          { value: "conversations", label: "Conversations", content: <Conversations /> },
          { value: "compose", label: "Write a draft", content: <Compose onCreated={() => setTab("conversations")} /> },
          { value: "contacts", label: "Recruiting contacts", content: <Recruiters /> },
          { value: "employers", label: "Employers", content: <Employers /> },
          {
            value: "followups",
            label: "Follow-ups and do not contact",
            content: (
              <>
                <FollowUps />
                <Suppressions />
              </>
            ),
          },
          { value: "mailboxes", label: "Mailboxes", content: <Mailboxes /> },
        ]}
      />
    </>
  );
}
