export type StaffRole =
  | "RECEPTION"
  | "NURSE"
  | "WORKUP_DOC"
  | "MAIN_DOC"
  | "PHARMACIST"
  | "ADMIN";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";
const tokenCache = new Map<StaffRole, string>();

async function getBearerToken(role: StaffRole): Promise<string> {
  const cached = tokenCache.get(role);
  if (cached) return cached;

  const res = await fetch(`${API_BASE}/auth/token`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ role }),
    cache: "no-store",
  });

  if (!res.ok) {
    throw new Error(`Failed to obtain JWT for role ${role}`);
  }

  const data = (await res.json()) as { access_token: string };
  tokenCache.set(role, data.access_token);
  return data.access_token;
}

export async function apiFetch<T>(
  path: string,
  options: RequestInit & { role?: StaffRole } = {}
): Promise<T> {
  const { role = "RECEPTION", headers, ...rest } = options;
  const token = await getBearerToken(role);

  const res = await fetch(`${API_BASE}${path}`, {
    ...rest,
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
      ...(headers || {}),
    },
    cache: "no-store",
  });

  if (res.status === 401) {
    tokenCache.delete(role);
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
