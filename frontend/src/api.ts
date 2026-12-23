// Money is a string on the wire ("12.34") end to end -- never a JS number,
// which is a float and cannot represent most cent values exactly.

export interface Account {
  slug: string;
  name: string;
  balance: string;
  currency: string;
  updated_at: string;
}

export interface Payment {
  payment_id: string;
  status: string;
  payer: string;
  payee: string;
  amount: string;
  currency: string;
  description: string;
  idempotency_key: string;
  created_at: string;
  replayed?: boolean;
}

export interface OutboxEvent {
  id: string;
  event_type: string;
  aggregate_id: string;
  payload: Record<string, unknown>;
  created_at: string;
  published_at: string | null;
  published: boolean;
  attempts: number;
  last_error: string;
}

export interface ApiError {
  code: string;
  message: string;
}

const API_URL: string = import.meta.env.VITE_API_URL ?? "http://localhost:8000";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const { headers, ...rest } = init ?? {};
  const response = await fetch(`${API_URL}${path}`, {
    ...rest,
    headers: { "Content-Type": "application/json", ...(headers ?? {}) },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error: ApiError = body?.error ?? {
      code: `http_${response.status}`,
      message: `Request failed (${response.status})`,
    };
    throw Object.assign(new Error(error.message), { apiError: error, status: response.status });
  }
  return body as T;
}

export const fetchAccounts = () => request<Account[]>("/api/accounts/");
export const fetchPayments = () => request<Payment[]>("/api/pix/payments/list/");
export const fetchOutbox = () => request<OutboxEvent[]>("/api/outbox/");
export const resetDemo = () =>
  request<{ reset: boolean }>("/api/demo/reset/", { method: "POST", body: "{}" });
export const drainOutbox = () =>
  request<{ published: number; failed: number; examined: number }>("/api/outbox/drain/", {
    method: "POST",
    body: "{}",
  });

export function sendPixPayment(args: {
  idempotencyKey: string;
  payer: string;
  payee: string;
  amount: string;
  description: string;
}): Promise<Payment> {
  return request<Payment>("/api/pix/payments/", {
    method: "POST",
    headers: { "Idempotency-Key": args.idempotencyKey },
    body: JSON.stringify({
      payer: args.payer,
      payee: args.payee,
      amount: args.amount,
      description: args.description,
    }),
  });
}
