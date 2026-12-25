"use client";

import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { PresentationView } from "@/features/interviews/presentation";

export default function PresentPage() {
  const { applicationId } = useParams<{ applicationId: string }>();
  const [sessionId, setSessionId] = useState<string | null>(null);
  useEffect(() => {
    const s = new URLSearchParams(window.location.search).get("session");
    if (s && /^[0-9a-f-]{36}$/i.test(s)) setSessionId(s);
  }, []);
  return <PresentationView applicationId={applicationId} sessionId={sessionId} />;
}
