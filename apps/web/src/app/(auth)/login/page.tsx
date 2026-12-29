"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { z } from "zod";
import { api, ApiError } from "@/lib/api/client";
import { describeError, useRegistration } from "@/lib/api/hooks";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/feedback";
import { Field, Input } from "@/components/ui/form";
import { humanize, safeNext } from "@/lib/utils";

const schema = z.object({
  email: z.email("Enter the e-mail address you registered with."),
  password: z.string().min(1, "Enter your password."),
  totp: z.string().max(20).optional(),
});
type Values = z.infer<typeof schema>;

export default function LoginPage() {
  const router = useRouter();
  const qc = useQueryClient();
  const [needCode, setNeedCode] = useState(false);
  const [failure, setFailure] = useState<{ title: string; reference?: string } | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [ssoCode, setSsoCode] = useState("");
  const [busy, setBusy] = useState(false);
  const codeRef = useRef<HTMLInputElement | null>(null);
  const form = useForm<Values>({ resolver: zodResolver(schema), defaultValues: { email: "", password: "", totp: "" } });
  const providers = useQuery({ queryKey: ["/auth/sso/providers"], queryFn: () => api.get<Array<{ provider: string; configured: boolean }>>("/auth/sso/providers"), retry: false });

  const registration = useRegistration();

  useEffect(() => {
    // single sign-on with a second factor returns here with a short-lived token in the fragment
    const m = /sso_pending=([^&]+)/.exec(window.location.hash);
    if (m) {
      setPending(decodeURIComponent(m[1]));
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
    }
  }, []);

  useEffect(() => {
    if (needCode) codeRef.current?.focus();
  }, [needCode]);

  function done(csrf: string) {
    api.setCsrf(csrf);
    qc.clear();
    router.replace(safeNext(new URLSearchParams(window.location.search).get("next")));
  }

  async function submit(values: Values) {
    setFailure(null);
    setBusy(true);
    try {
      const res = await api.post<{ csrf_token: string }>("/auth/login", { email: values.email, password: values.password, totp: values.totp?.trim() || null });
      done(res.csrf_token);
    } catch (e) {
      if (e instanceof ApiError && e.code === "mfa_required") {
        setNeedCode(true);
      } else {
        const d = describeError(e);
        setFailure({ title: e instanceof ApiError && e.status === 401 ? "That e-mail address, password or code is not right. Check them and try again." : d.title, reference: d.reference });
      }
    } finally {
      setBusy(false);
    }
  }

  async function completeSso() {
    if (!pending) return;
    setFailure(null);
    setBusy(true);
    try {
      const res = await api.post<{ csrf_token: string }>("/auth/sso/complete", { pending, code: ssoCode.trim() });
      done(res.csrf_token);
    } catch (e) {
      const d = describeError(e);
      setFailure({ title: d.title, reference: d.reference });
    } finally {
      setBusy(false);
    }
  }

  async function startSso(provider: string) {
    setFailure(null);
    try {
      const res = await api.get<{ authorization_url: string }>("/auth/sso/{provider}/start", { path: { provider } });
      window.location.assign(res.authorization_url);
    } catch (e) {
      const d = describeError(e);
      setFailure({ title: d.title, reference: d.reference });
    }
  }

  const configured = (providers.data ?? []).filter((p) => p.configured);
  const err = form.formState.errors;

  return (
    <div>
      <h1 className="text-3xl">Sign in</h1>
      <p className="mt-1 text-ink-2">Your search, documents and approvals are where you left them.</p>

      {failure ? (
        <Notice tone="alert" title={failure.title} className="mt-5">
          {failure.reference ? `Reference ${failure.reference}` : null}
        </Notice>
      ) : null}

      {pending ? (
        <form
          className="mt-6 flex flex-col gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            void completeSso();
          }}
        >
          <Notice title="One more step">Your identity provider confirmed who you are. Enter the code from your authenticator app to finish signing in.</Notice>
          <Field label="Verification code">{(p) => <Input {...p} inputMode="numeric" autoComplete="one-time-code" value={ssoCode} onChange={(e) => setSsoCode(e.target.value)} autoFocus />}</Field>
          <Button type="submit" variant="primary" size="lg" busy={busy} disabled={ssoCode.trim().length < 6}>
            Finish signing in
          </Button>
          <Button variant="ghost" onClick={() => setPending(null)}>
            Use e-mail and password instead
          </Button>
        </form>
      ) : (
        <form className="mt-6 flex flex-col gap-4" onSubmit={form.handleSubmit(submit)} noValidate>
          <Field label="E-mail address" error={err.email?.message}>
            {(p) => <Input {...p} type="email" autoComplete="username" autoFocus data-testid="login-email" {...form.register("email")} />}
          </Field>
          <Field label="Password" error={err.password?.message}>
            {(p) => <Input {...p} type="password" autoComplete="current-password" data-testid="login-password" {...form.register("password")} />}
          </Field>
          {needCode ? (
            <Field label="Verification code" hint="From your authenticator app, or one of your recovery codes." error={err.totp?.message}>
              {(p) => {
                const reg = form.register("totp");
                return (
                  <Input
                    {...p}
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    data-testid="login-totp"
                    {...reg}
                    ref={(el) => {
                      reg.ref(el);
                      codeRef.current = el;
                    }}
                  />
                );
              }}
            </Field>
          ) : null}
          <Button type="submit" variant="primary" size="lg" busy={busy} data-testid="login-submit">
            Sign in
          </Button>
        </form>
      )}

      {!pending && configured.length > 0 ? (
        <div className="mt-6 border-t border-rule pt-5">
          <p className="mb-3 text-sm text-ink-2">Or use your organisation&apos;s account</p>
          <div className="flex flex-col gap-2">
            {configured.map((p) => (
              <Button key={p.provider} onClick={() => void startSso(p.provider)}>
                Continue with {humanize(p.provider)}
              </Button>
            ))}
          </div>
        </div>
      ) : null}

      {registration.data?.open ? (
        <p className="mt-8 text-sm text-ink-2">
          New here? <Link href="/register">Create an account</Link>
        </p>
      ) : null}
    </div>
  );
}
