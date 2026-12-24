"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";

export function loginErrorMessage(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 429) {
      return e.retryAfterSeconds
        ? `Too many failed attempts. Try again in ${e.retryAfterSeconds} seconds.`
        : "Too many failed attempts. Please try again later.";
    }
    if (e.code === "NETWORK_ERROR") return "Could not reach the server. Try again.";
    if (e.status >= 500) return "Something went wrong on our side. Try again.";
  }
  // Deliberately generic for 401 and anything else: no account enumeration.
  return "Invalid email or password.";
}

export default function LoginPage() {
  const { status, login } = useAuth();
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (status === "authenticated") router.replace("/overview");
  }, [status, router]);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      await login(email.trim(), password);
      router.replace("/overview");
    } catch (err) {
      setError(loginErrorMessage(err));
      setSubmitting(false);
    }
  }

  return (
    <main className="login">
      <form className="card" onSubmit={onSubmit} aria-labelledby="login-title">
        <h1 id="login-title">Sign in to DataOps AI</h1>
        <p className="muted">For operators watching the air quality and market data pipelines.</p>
        <label htmlFor="email">Email</label>
        <input
          id="email"
          name="email"
          type="email"
          autoComplete="username"
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          disabled={submitting}
        />
        <label htmlFor="password">Password</label>
        <input
          id="password"
          name="password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          disabled={submitting}
        />
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <div className="actions">
          <button type="submit" disabled={submitting}>
            {submitting ? "Signing in…" : "Sign in"}
          </button>
        </div>
      </form>
      <p className="login-demo">
        Just looking? <a href="/demo">Open the public demo</a>, no account needed.
      </p>
    </main>
  );
}
