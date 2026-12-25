import { redirect } from "next/navigation";

/** Links in notifications use /interview/<application id>[/feedback/<id>]; the workspace lives under /interviews. */
export default async function InterviewAlias({ params }: { params: Promise<{ rest: string[] }> }) {
  const { rest } = await params;
  const id = rest[0];
  if (!id || !/^[0-9a-f-]{36}$/i.test(id)) redirect("/interviews");
  redirect(`/interviews/${id}${rest[1] === "feedback" ? "?tab=feedback" : ""}`);
}
