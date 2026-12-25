import { redirect } from "next/navigation";

/** The assistant links to /skills; skills live beside salary. */
export default function SkillsAlias() {
  redirect("/salary?tab=skills");
}
