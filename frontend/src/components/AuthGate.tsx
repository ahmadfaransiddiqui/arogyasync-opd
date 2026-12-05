"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  AuthSession,
  clearSession,
  fetchVerifiedSession,
  loginWithCredentials,
} from "@/lib/api";

interface AuthGateProps {
  title: string;
  children: (session: AuthSession, onSignOut: () => void) => React.ReactNode;
}

export default function AuthGate({ title, children }: AuthGateProps) {
  const [checking, setChecking] = useState(true);
  const [session, setSession] = useState<AuthSession | null>(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const verified = await fetchVerifiedSession();
        if (active) setSession(verified);
      } finally {
        if (active) setChecking(false);
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setSubmitting(true);
    try {
      const authed = await loginWithCredentials(username, password);
      setSession(authed);
      setPassword("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed");
    } finally {
      setSubmitting(false);
    }
  }

  function handleSignOut() {
    clearSession();
    setSession(null);
  }

  if (checking) {
    return (
      <main className="min-h-screen bg-slate-50 text-slate-900 flex items-center justify-center p-6">
        <div className="bg-white border border-slate-200 rounded-xl p-6 shadow-sm text-sm text-slate-600">
          Verifying authorized session...
        </div>
      </main>
    );
  }

  if (!session) {
    return (
      <main className="min-h-screen bg-slate-50 text-slate-900 flex items-center justify-center p-6">
        <div className="w-full max-w-md bg-white border border-slate-200 rounded-xl p-6 shadow-sm space-y-5">
          <div className="space-y-1">
            <h1 className="text-xl font-bold tracking-tight">{title} — Sign-In Required</h1>
            <p className="text-xs text-slate-600">
              Sign in with authorized ArogyaSync OPD V2.0 credentials to access this route.
            </p>
          </div>

          {error && (
            <div className="p-3 rounded-lg bg-red-50 border border-red-200 text-red-800 text-xs">
              {error}
            </div>
          )}

          <form onSubmit={handleSubmit} className="space-y-4">
            <div className="space-y-1">
              <label className="block text-xs font-medium text-slate-700">Username</label>
              <input
                type="text"
                required
                autoComplete="username"
                className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm"
                placeholder="Enter username"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
              />
            </div>

            <div className="space-y-1">
              <label className="block text-xs font-medium text-slate-700">Password</label>
              <input
                type="password"
                required
                autoComplete="current-password"
                className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm"
                placeholder="Enter password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>

            <button
              type="submit"
              disabled={submitting}
              className="w-full py-2.5 px-4 rounded-lg bg-blue-700 hover:bg-blue-800 disabled:opacity-60 text-white text-sm font-medium"
            >
              {submitting ? "Signing In..." : "Sign In"}
            </button>
          </form>

          <div className="pt-2 border-t border-slate-100 text-xs">
            <Link href="/" className="text-blue-700 hover:underline font-medium">
              Back to Main OPD Sign-In
            </Link>
          </div>
        </div>
      </main>
    );
  }

  return (
    <div className="space-y-4">
      <div className="max-w-5xl mx-auto px-6 pt-4 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600">
        <div>
          Authenticated as <span className="font-mono font-semibold text-slate-900">{session.username}</span>{" "}
          (<span className="font-mono">{session.role}</span>)
        </div>
        <div className="flex items-center gap-3">
          <Link href="/" className="text-blue-700 hover:underline font-medium">
            OPD Workspace
          </Link>
          <button
            type="button"
            onClick={handleSignOut}
            className="px-2.5 py-1 rounded border border-red-300 text-red-700 font-medium hover:bg-red-50"
          >
            Sign Out
          </button>
        </div>
      </div>
      {children(session, handleSignOut)}
    </div>
  );
}
