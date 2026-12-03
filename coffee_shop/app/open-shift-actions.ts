export type ShiftOpening = {
  id: string;
  location_id: number;
  role: string;
  mode: "first_come" | "approval";
  start_at: string;
  end_at: string;
};

export type ShiftClaim = {
  id: string;
  posting_id: string;
  employee_id?: number;
  location_id: number;
  start_at: string;
  end_at: string;
  expires_at: string;
  confirmed_version: number | null;
  status?: "pending" | "confirmed" | "rejected" | "expired" | "withdrawn";
};

export type OwnShiftClaim = ShiftClaim & { week_start: string };

export type ShiftPreview = {
  premiums: [string, string][];
  quote: string | null;
  expires_at: number | null;
};

type ReplyBody = { detail?: { message?: string; code?: string; issues?: { rule_id?: string }[] } };

export class OpenShiftError extends Error {
  readonly code?: string;

  constructor(message: string, code?: string) {
    super(message);
    this.code = code;
  }
}

export async function shiftAction<T>(path: string, body?: object, method = body ? "POST" : "GET"): Promise<T> {
  const response = await fetch("/api" + path, {
    method,
    credentials: "same-origin",
    cache: "no-store",
    ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
  });
  const result = await response.json().catch(() => null) as T & ReplyBody | null;
  if (response.ok && result !== null) return result;
  const detail = result?.detail;
  const rules = detail?.issues?.map(({ rule_id }) => rule_id).filter(Boolean) ?? [];
  const reason = detail?.message || "The action could not be completed. Please retry.";
  throw new OpenShiftError(rules.length ? reason + " " + [...new Set(rules)].join(", ") : reason, detail?.code);
}

export function formatShiftTime(value: string, timezone: string) {
  return new Intl.DateTimeFormat("en-US", {
    timeZone: timezone, dateStyle: "medium", timeStyle: "short",
  }).format(new Date(value));
}

export function reviewClaimQuote(claimId: string): Promise<ShiftPreview>;
export function reviewClaimQuote(claimId: string, update: { quote: string | null }): Promise<ShiftClaim>;
export function reviewClaimQuote(claimId: string, update?: { quote: string | null }) {
  return shiftAction<ShiftPreview | ShiftClaim>(
    "/me/open-shift-claims/" + encodeURIComponent(claimId) + "/quote", update, update ? "PATCH" : "GET",
  );
}
