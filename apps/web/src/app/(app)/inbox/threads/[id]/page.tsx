import { redirect } from "next/navigation";

/** Links in notifications use /inbox/threads/<id>; conversations open inside the inbox page. */
export default async function ThreadAlias({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  redirect(/^[0-9a-f-]{36}$/i.test(id) ? `/inbox?thread=${id}` : "/inbox");
}
