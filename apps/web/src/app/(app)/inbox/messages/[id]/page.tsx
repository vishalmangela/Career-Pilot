"use client";

import { useParams, useRouter } from "next/navigation";
import { useEffect } from "react";
import { useGet } from "@/lib/api/hooks";
import { QueryState } from "@/components/ui/feedback";
import type { Rec } from "@/lib/utils";

/** Links in notifications use /inbox/messages/<id>; this finds the conversation the message belongs to and opens it. */
export default function MessageAlias() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const q = useGet<Rec>("/mail/messages/{message_id}", { path: { message_id: id } });
  useEffect(() => {
    if (q.data?.thread_id) router.replace(`/inbox?thread=${q.data.thread_id}`);
  }, [q.data, router]);
  return (
    <QueryState query={q} what="This message">
      {() => <p className="text-ink-2">Opening the conversation.</p>}
    </QueryState>
  );
}
