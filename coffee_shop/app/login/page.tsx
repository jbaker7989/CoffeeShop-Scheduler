"use client";

import { type FormEvent, useState } from "react";
import { useRouter } from "next/navigation";
import { tenantPrefix } from "../session-recovery";

const tenantSlug = "maven-demo";

const inputClass =
  "block w-full rounded-xl border border-line bg-white px-3.5 py-3 text-foreground outline-none transition placeholder:text-muted/70 focus:border-brand focus:ring-4 focus:ring-brand-ring";
const primaryBtn =
  "w-full rounded-xl bg-brand px-4 py-3 text-sm font-semibold text-white shadow-sm transition hover:bg-brand-strong focus:outline-none focus:ring-4 focus:ring-brand-ring disabled:cursor-not-allowed disabled:opacity-60";
const linkBtn = "text-sm font-semibold text-brand underline-offset-2 hover:underline";

type Mode = "signin" | "reset";
type ResetStep = "request" | "redeem";

export default function LoginPage() {
  const router = useRouter();
  const [mode, setMode] = useState<Mode>("signin");

  // Sign in
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [signInNote, setSignInNote] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);

  // Password reset
  const [step, setStep] = useState<ResetStep>("request");
  const [resetEmail, setResetEmail] = useState("");
  const [code, setCode] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [resetBusy, setResetBusy] = useState(false);
  const [resetNote, setResetNote] = useState("");
  const [resetError, setResetError] = useState("");
  const [devCode, setDevCode] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setIsSubmitting(true);
    try {
      // CS-061a browser transport: the gateway returns only HttpOnly cookies (access + refresh);
      // no token is ever exposed to client JavaScript. Same-origin so the Set-Cookie is stored.
      const response = await fetch(`${tenantPrefix(window.location.pathname)}/auth/browser/login`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tenant_slug: tenantSlug, email, password }),
      });
      if (response.status === 401) return setError("Invalid credentials");
      if (!response.ok) return setError("We could not sign you in. Please try again.");
      router.replace(`${tenantPrefix(window.location.pathname)}/`);
      router.refresh();
    } catch {
      setError("We could not sign you in. Please try again.");
    } finally {
      setIsSubmitting(false);
    }
  }

  async function requestReset(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setResetBusy(true);
    setResetError("");
    setResetNote("");
    try {
      const response = await fetch(`${tenantPrefix(window.location.pathname)}/auth/browser/password-reset/request`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tenant_slug: tenantSlug, email: resetEmail }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) return setResetError("We could not send a reset code. Please try again.");
      // Generic message (never reveal whether the account exists).
      setResetNote("If an account exists for that email, a reset code has been sent.");
      if (typeof body.dev_reset_code === "string") {
        // Demo only: no email transport, so the gateway returns the code to complete the flow.
        setCode(body.dev_reset_code);
        setDevCode(true);
      }
      setStep("redeem");
    } catch {
      setResetError("We could not send a reset code. Please try again.");
    } finally {
      setResetBusy(false);
    }
  }

  async function redeemReset(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setResetBusy(true);
    setResetError("");
    setResetNote("");
    try {
      const response = await fetch(`${tenantPrefix(window.location.pathname)}/auth/browser/password-reset/redeem`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ secret: code, new_password: newPassword }),
      });
      if (!response.ok) return setResetError("That reset code is invalid or has expired.");
      backToSignIn("Your password has been changed. You can now sign in.");
    } catch {
      setResetError("Something went wrong. Please try again.");
    } finally {
      setResetBusy(false);
    }
  }

  function startReset() {
    setMode("reset");
    setStep("request");
    setResetEmail(email);
    setCode("");
    setNewPassword("");
    setResetNote("");
    setResetError("");
    setDevCode(false);
  }

  function backToSignIn(note = "") {
    setMode("signin");
    setError(note ? "" : error);
    setPassword("");
    if (note) setResetNote("");
    setSignInNote(note);
  }

  const hasError = Boolean(error);

  return (
    <main className="grid min-h-screen place-items-center bg-[radial-gradient(circle_at_12%_12%,_#c6ecd6,_transparent_46%),radial-gradient(circle_at_88%_86%,_#ffe3b0,_transparent_44%),linear-gradient(135deg,_#f2f6f0,_#eaeee6)] px-5 py-10">
      <section className="w-full max-w-md overflow-hidden rounded-3xl border border-white/70 bg-white/80 shadow-[0_32px_80px_-36px_rgba(16,60,38,0.5)] backdrop-blur-xl">
        <div className="h-1.5 w-full bg-gradient-to-r from-brand via-brand to-accent" />
        <div className="p-7 sm:p-9">
          <div className="mb-8">
            <p className="mb-3 inline-flex items-center gap-2 text-xs font-bold uppercase tracking-[0.18em] text-brand">
              <span className="inline-block h-2 w-2 rounded-full bg-accent" />
              Coffee Scheduler
            </p>
            <h1 className="text-3xl font-semibold tracking-tight text-foreground">
              {mode === "signin" ? "Welcome back" : "Reset your password"}
            </h1>
            <p className="mt-2 text-sm font-medium leading-6 text-foreground/75">
              {mode === "signin"
                ? "Sign in to access your schedule."
                : step === "request"
                  ? "Enter your email and we'll send you a reset code."
                  : "Enter the reset code and choose a new password."}
            </p>
          </div>

          {mode === "signin" ? (
            <form className="space-y-5" onSubmit={handleSubmit}>
              <input name="tenant_slug" type="hidden" value={tenantSlug} />
              {signInNote && (
                <p role="status" className="rounded-xl border border-brand-ring bg-brand-soft px-4 py-3 text-sm font-semibold text-brand-strong">
                  {signInNote}
                </p>
              )}
              {error && (
                <div aria-live="assertive" role="alert" className="flex items-start gap-3 rounded-xl border border-danger-line bg-danger-soft px-4 py-3.5 text-danger-strong shadow-sm">
                  <svg aria-hidden="true" className="mt-0.5 h-5 w-5 flex-none text-danger" fill="none" stroke="currentColor" strokeWidth={2} viewBox="0 0 24 24">
                    <path strokeLinecap="round" strokeLinejoin="round" d="M12 9v4m0 4h.01M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0Z" />
                  </svg>
                  <div className="text-sm font-semibold leading-5">{error}</div>
                </div>
              )}
              <div>
                <label className="mb-2 block text-sm font-medium text-foreground" htmlFor="email">Email</label>
                <input aria-invalid={hasError} autoComplete="email" className={inputClass} id="email" name="email"
                  onChange={(e) => setEmail(e.target.value)} placeholder="you@example.com" required type="email" value={email} />
              </div>
              <div>
                <div className="mb-2 flex items-center justify-between">
                  <label className="block text-sm font-medium text-foreground" htmlFor="password">Password</label>
                  <button type="button" className={linkBtn} onClick={startReset}>Forgot your password?</button>
                </div>
                <input aria-invalid={hasError} autoComplete="current-password" className={inputClass} id="password" name="password"
                  onChange={(e) => setPassword(e.target.value)} required type="password" value={password} />
              </div>
              <button className={primaryBtn} disabled={isSubmitting} type="submit">
                {isSubmitting ? "Signing in…" : "Sign in"}
              </button>
            </form>
          ) : (
            <div className="space-y-5">
              {resetNote && (
                <p role="status" className="rounded-xl border border-brand-ring bg-brand-soft px-4 py-3 text-sm font-semibold text-brand-strong">{resetNote}</p>
              )}
              {devCode && (
                <p className="rounded-xl border border-[#f0c89a] bg-[#fdf3e7] px-4 py-3 text-xs font-semibold text-[#b45309]">
                  Demo: no email is sent locally, so your reset code was filled in below.
                </p>
              )}
              {resetError && (
                <div aria-live="assertive" role="alert" className="rounded-xl border border-danger-line bg-danger-soft px-4 py-3 text-sm font-semibold text-danger-strong">{resetError}</div>
              )}

              {step === "request" ? (
                <form className="space-y-5" onSubmit={requestReset}>
                  <div>
                    <label className="mb-2 block text-sm font-medium text-foreground" htmlFor="reset-email">Email</label>
                    <input autoComplete="email" className={inputClass} id="reset-email"
                      onChange={(e) => setResetEmail(e.target.value)} placeholder="you@example.com" required type="email" value={resetEmail} />
                  </div>
                  <button className={primaryBtn} disabled={resetBusy} type="submit">
                    {resetBusy ? "Sending…" : "Send reset code"}
                  </button>
                </form>
              ) : (
                <form className="space-y-5" onSubmit={redeemReset}>
                  <div>
                    <label className="mb-2 block text-sm font-medium text-foreground" htmlFor="reset-code">Reset code</label>
                    <input className={`${inputClass} font-mono text-sm`} id="reset-code"
                      onChange={(e) => setCode(e.target.value)} required type="text" value={code} />
                  </div>
                  <div>
                    <label className="mb-2 block text-sm font-medium text-foreground" htmlFor="new-password">New password</label>
                    <input autoComplete="new-password" className={inputClass} id="new-password" minLength={8}
                      onChange={(e) => setNewPassword(e.target.value)} placeholder="At least 8 characters" required type="password" value={newPassword} />
                  </div>
                  <button className={primaryBtn} disabled={resetBusy} type="submit">
                    {resetBusy ? "Changing…" : "Change password"}
                  </button>
                </form>
              )}

              <button type="button" className={linkBtn} onClick={() => backToSignIn()}>← Back to sign in</button>
            </div>
          )}
        </div>
      </section>
    </main>
  );
}
