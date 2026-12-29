"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { useQueryClient } from "@tanstack/react-query";
import { z } from "zod";
import { api, ApiError } from "@/lib/api/client";
import { describeError, useRegistration } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";

const schema = z.object({
  full_name: z.string().trim().min(1, "Enter your name as it should appear on your documents.").max(200),
  email: z.email("Enter a valid e-mail address."),
  password: z.string().min(12, "Use at least 12 characters.").max(200),
  account_name: z.string().trim().max(200).optional(),
});
type Values = z.infer<typeof schema>;

export default function RegisterPage() {
  const router = useRouter();
  const qc = useQueryClient();
  const [failure, setFailure] = useState<{ title: string; detail?: string; reference?: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const form = useForm<Values>({ resolver: zodResolver(schema), defaultValues: { full_name: "", email: "", password: "", account_name: "" } });
  const err = form.formState.errors;
  const registration = useRegistration();

  async function submit(values: Values) {
    setFailure(null);
    setBusy(true);
    try {
      const res = await api.post<{ csrf_token: string }>("/auth/register", {
        email: values.email,
        password: values.password,
        full_name: values.full_name,
        ...(values.account_name ? { account_name: values.account_name } : {}),
      });
      api.setCsrf(res.csrf_token);
      qc.clear();
      router.replace("/profile?welcome=1");
    } catch (e) {
      const d = describeError(e);
      setFailure(e instanceof ApiError && e.status === 409 ? { title: "An account with this e-mail address already exists. Sign in instead.", reference: d.reference } : d);
    } finally {
      setBusy(false);
    }
  }

  if (registration.data?.open === false) {
    return (
      <div>
        <h1 className="text-3xl">Registration is closed</h1>
        <p className="mt-1 text-ink-2">Accounts on this installation are created by its owner. Ask them to add you, then sign in.</p>
        <p className="mt-8 text-sm text-ink-2">
          <Link href="/login">Back to sign in</Link>
        </p>
      </div>
    );
  }

  return (
    <div>
      <h1 className="text-3xl">Create your account</h1>
      <p className="mt-1 text-ink-2">You start with an empty profile. Facts about you are added from your own documents and only used after you verify them.</p>

      {failure ? (
        <Notice tone="alert" title={failure.title} className="mt-5">
          {[failure.detail, failure.reference ? `Reference ${failure.reference}` : null].filter(Boolean).join(" ")}
        </Notice>
      ) : null}

      <form className="mt-6 flex flex-col gap-4" onSubmit={form.handleSubmit(submit)} noValidate>
        <Field label="Full name" error={err.full_name?.message}>
          {(p) => <Input {...p} autoComplete="name" autoFocus data-testid="register-name" {...form.register("full_name")} />}
        </Field>
        <Field label="E-mail address" error={err.email?.message}>
          {(p) => <Input {...p} type="email" autoComplete="username" data-testid="register-email" {...form.register("email")} />}
        </Field>
        <Field label="Password" hint="At least 12 characters. A long phrase is easier to remember than a short mix of symbols." error={err.password?.message}>
          {(p) => <Input {...p} type="password" autoComplete="new-password" data-testid="register-password" {...form.register("password")} />}
        </Field>
        <Field label="Workspace name" optional hint="Shown to anyone you invite later." error={err.account_name?.message}>
          {(p) => <Input {...p} autoComplete="organization" {...form.register("account_name")} />}
        </Field>
        <Button type="submit" variant="primary" size="lg" busy={busy} data-testid="register-submit">
          Create account
        </Button>
      </form>

      <p className="mt-8 text-sm text-ink-2">
        Already registered? <Link href="/login">Sign in</Link>
      </p>
    </div>
  );
}
