"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api/client";
import { useAct } from "@/lib/api/hooks";
import { Button, LinkButton } from "@/components/ui/button";
import { Notice } from "@/components/ui/feedback";
import { Field, Textarea } from "@/components/ui/form";
import { Section } from "@/components/ui/layout";
import type { Rec } from "@/lib/utils";
import { PresentationView } from "./presentation";

export function Notes({ ws }: { ws: Rec }) {
  const appId = ws.application_id as string;
  const [notes, setNotes] = useState<string>(ws.private_notes ?? "");
  const [preview, setPreview] = useState(false);
  useEffect(() => setNotes(ws.private_notes ?? ""), [ws.private_notes]);
  const save = useAct(() => api.patch("/applications/{application_id}/workspace", { private_notes: notes }, { path: { application_id: appId } }), { success: "Notes saved." });
  const dirty = notes !== (ws.private_notes ?? "");
  return (
    <>
      <Section title="Private preparation notes" lead="Only you see these. They are never part of an answer, a document, a message or the presentation view.">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
          className="flex max-w-3xl flex-col gap-3"
        >
          <Field label="Notes">{(p) => <Textarea {...p} rows={8} value={notes} onChange={(e) => setNotes(e.target.value)} maxLength={50_000} data-testid="private-notes" />}</Field>
          <div className="flex items-center justify-end gap-3">
            {dirty ? <span className="text-sm text-caution">Not saved yet</span> : null}
            <Button type="submit" variant="primary" busy={save.isPending} disabled={!dirty} data-testid="notes-save">
              Save notes
            </Button>
          </div>
        </form>
      </Section>

      <Section
        title="Presentation view"
        lead="A separate view for a window you may share. It shows the role, the rounds and, from a session, the current question and answer. Your notes, gaps, research, meeting links and interviewer details are left out by the server."
        actions={
          <>
            <Button onClick={() => setPreview(!preview)} aria-expanded={preview} data-testid="presentation-preview-toggle">
              {preview ? "Hide the preview" : "Preview it here"}
            </Button>
            <LinkButton href={`/present/${appId}`} target="_blank" rel="noopener" variant="primary" data-testid="presentation-open">
              Open in a new window
            </LinkButton>
          </>
        }
      >
        <Notice tone="caution" title="Sharing your screen shows what is on it">
          Nothing in this product is hidden from screen sharing or recording, and it does not try to be. Share one specific window, and keep this workspace in a window you do not share.
        </Notice>
        {preview ? (
          <div className="mt-4 rounded-md border-2 border-dashed border-rule p-4" data-testid="presentation-preview" aria-label="Preview of the presentation view">
            <PresentationView applicationId={appId} preview />
          </div>
        ) : null}
      </Section>
    </>
  );
}
