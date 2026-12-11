export type StaffRole =
  | "RECEPTION"
  | "NURSE"
  | "WORKUP_DOC"
  | "MAIN_DOC"
  | "PHARMACIST"
  | "ADMIN";

export interface AuthSession {
  access_token: string;
  token_type: string;
  role: StaffRole;
  staff_id: string;
  username: string;
  full_name: string;
  clinic_id: string | null;
}

export interface PatientSession {
  access_token: string;
  token_type: string;
  patient_id: string;
  patient_name: string;
  clinic_id: string | null;
}

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";
const SESSION_STORAGE_KEY = "arogyasync_v2_auth_session";
const PATIENT_SESSION_STORAGE_KEY = "arogyasync_v2_patient_session";

let activeSession: AuthSession | null = null;
let activePatientSession: PatientSession | null = null;

function readStorageSession(): AuthSession | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(SESSION_STORAGE_KEY);
    if (!raw) return null;
    return JSON.parse(raw) as AuthSession;
  } catch {
    return null;
  }
}

export function getStoredSession(): AuthSession | null {
  if (activeSession) return activeSession;
  activeSession = readStorageSession();
  return activeSession;
}

export function setStoredSession(session: AuthSession | null): void {
  activeSession = session;
  if (typeof window === "undefined") return;
  if (session) {
    window.localStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify(session));
  } else {
    window.localStorage.removeItem(SESSION_STORAGE_KEY);
  }
}

export function clearSession(): void {
  setStoredSession(null);
}

// Patient session functions
function readPatientStorageSession(): PatientSession | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(PATIENT_SESSION_STORAGE_KEY);
    if (!raw) return null;
    return JSON.parse(raw) as PatientSession;
  } catch {
    return null;
  }
}

export function getStoredPatientSession(): PatientSession | null {
  if (activePatientSession) return activePatientSession;
  activePatientSession = readPatientStorageSession();
  return activePatientSession;
}

export function setStoredPatientSession(session: PatientSession | null): void {
  activePatientSession = session;
  if (typeof window === "undefined") return;
  if (session) {
    window.localStorage.setItem(PATIENT_SESSION_STORAGE_KEY, JSON.stringify(session));
  } else {
    window.localStorage.removeItem(PATIENT_SESSION_STORAGE_KEY);
  }
}

export function clearPatientSession(): void {
  setStoredPatientSession(null);
}

export async function loginWithPortalCredentials(
  login_id: string,
  passcode: string
): Promise<PatientSession> {
  const res = await fetch(`${API_BASE}/v3/patient-portal/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ login_id, passcode }),
    cache: "no-store",
  });

  if (!res.ok) {
    const errBody = await res.json().catch(() => ({ detail: "Sign-in failed" }));
    throw new Error(
      typeof errBody.detail === "string"
        ? errBody.detail
        : "Invalid credentials or unauthorized account"
    );
  }

  const session = (await res.json()) as PatientSession;
  setStoredPatientSession(session);
  return session;
}

export async function patientApiFetch<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const session = getStoredPatientSession();
  if (!session?.access_token) {
    throw new Error("Patient authentication required. Please sign in first.");
  }

  const { headers, ...rest } = options;
  const res = await fetch(`${API_BASE}${path}`, {
    ...rest,
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${session.access_token}`,
      ...(headers || {}),
    },
    cache: "no-store",
  });

  if (res.status === 401) {
    clearPatientSession();
    throw new Error("Patient session expired or unauthorized. Please sign in again.");
  }

  if (!res.ok) {
    const errBody = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(
      typeof errBody.detail === "string"
        ? errBody.detail
        : JSON.stringify(errBody.detail)
    );
  }

  return res.json() as Promise<T>;
}

export async function loginWithCredentials(
  username: string,
  password: string
): Promise<AuthSession> {
  const res = await fetch(`${API_BASE}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      username: username.trim().toLowerCase(),
      password,
    }),
    cache: "no-store",
  });

  if (!res.ok) {
    const errBody = await res.json().catch(() => ({ detail: "Sign-in failed" }));
    throw new Error(
      typeof errBody.detail === "string"
        ? errBody.detail
        : "Invalid credentials or unauthorized account"
    );
  }

  const session = (await res.json()) as AuthSession;
  setStoredSession(session);
  return session;
}

export async function fetchVerifiedSession(): Promise<AuthSession | null> {
  const existing = getStoredSession();
  if (!existing?.access_token) return null;

  const res = await fetch(`${API_BASE}/auth/me`, {
    headers: {
      Authorization: `Bearer ${existing.access_token}`,
    },
    cache: "no-store",
  });

  if (!res.ok) {
    clearSession();
    return null;
  }

  const me = (await res.json()) as {
    staff_id: string;
    username: string;
    role: StaffRole;
    clinic_id: string | null;
  };

  const verified: AuthSession = {
    ...existing,
    staff_id: me.staff_id,
    username: me.username,
    role: me.role,
    clinic_id: me.clinic_id,
  };
  setStoredSession(verified);
  return verified;
}

export async function apiFetch<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const session = getStoredSession();
  if (!session?.access_token) {
    throw new Error("Authentication required. Please sign in first.");
  }

  const { headers, ...rest } = options;
  const res = await fetch(`${API_BASE}${path}`, {
    ...rest,
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${session.access_token}`,
      ...(headers || {}),
    },
    cache: "no-store",
  });

  if (res.status === 401) {
    clearSession();
    throw new Error("Session expired or unauthorized. Please sign in again.");
  }

  if (!res.ok) {
    const errBody = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(
      typeof errBody.detail === "string"
        ? errBody.detail
        : JSON.stringify(errBody.detail)
    );
  }

  return res.json() as Promise<T>;
}
