import { useCallback, useEffect, useRef, useState } from "react";
import {
  Account,
  OutboxEvent,
  Payment,
  drainOutbox,
  fetchAccounts,
  fetchOutbox,
  fetchPayments,
  resetDemo,
  sendPixPayment,
} from "./api";

type Screen = "bank" | "alice" | "bob" | "log";

const SCREENS: { id: Screen; label: string }[] = [
  { id: "bank", label: "Bank" },
  { id: "alice", label: "Alice" },
  { id: "bob", label: "Bob" },
  { id: "log", label: "Log / Outbox" },
];

function screenFromHash(): Screen {
  const hash = window.location.hash.replace("#", "") as Screen;
  return SCREENS.some((s) => s.id === hash) ? hash : "bank";
}

/** Sum money strings via integer cents -- no float ever touches a balance. */
function sumMoney(amounts: string[]): string {
  const cents = amounts.reduce((total, amount) => {
    const [whole, fraction = ""] = amount.split(".");
    return total + Number(whole) * 100 + Number(fraction.padEnd(2, "0").slice(0, 2));
  }, 0);
  return `${Math.floor(cents / 100)}.${String(cents % 100).padStart(2, "0")}`;
}

const time = (iso: string) => new Date(iso).toLocaleTimeString();

export default function App() {
  const [screen, setScreen] = useState<Screen>(screenFromHash);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [payments, setPayments] = useState<Payment[]>([]);
  const [outbox, setOutbox] = useState<OutboxEvent[]>([]);
  const [apiDown, setApiDown] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [a, p, o] = await Promise.all([fetchAccounts(), fetchPayments(), fetchOutbox()]);
      setAccounts(a);
      setPayments(p);
      setOutbox(o);
      setApiDown(false);
    } catch {
      setApiDown(true);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const timer = setInterval(() => void refresh(), 2000);
    return () => clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    const onHash = () => setScreen(screenFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const go = (next: Screen) => {
    window.location.hash = next;
    setScreen(next);
  };

  const bySlug = (slug: string) => accounts.find((a) => a.slug === slug);

  return (
    <div className="page">
      <header>
        <p className="kicker">Pix · Django + DRF · idempotency · transactional outbox</p>
        <h1>Money moves exactly once.</h1>
        <p className="lede">
          The <strong>Idempotency-Key</strong> is born in the browser, once per payment
          intention — not per attempt. Retry with the same key and the API replays the
          original payment instead of moving money twice.
        </p>
        <nav>
          {SCREENS.map((s) => (
            <button
              key={s.id}
              className={screen === s.id ? "tab active" : "tab"}
              onClick={() => go(s.id)}
            >
              {s.label}
            </button>
          ))}
        </nav>
        {apiDown && (
          <p className="banner error">
            API unreachable — is <code>docker compose up</code> running? (API on
            http://localhost:8000)
          </p>
        )}
      </header>

      <main>
        {screen === "bank" && (
          <BankScreen accounts={accounts} payments={payments} onChanged={refresh} />
        )}
        {screen === "alice" && (
          <PaymentScreen payer="alice" payee="bob" account={bySlug("alice")} onChanged={refresh} />
        )}
        {screen === "bob" && (
          <PaymentScreen payer="bob" payee="alice" account={bySlug("bob")} onChanged={refresh} />
        )}
        {screen === "log" && (
          <LogScreen payments={payments} outbox={outbox} onChanged={refresh} />
        )}
      </main>

      <footer>
        Balances poll every 2s. Amounts travel as strings, are stored as Decimal, and every
        committed payment writes an outbox event in the same database transaction.
      </footer>
    </div>
  );
}

function BankScreen({
  accounts,
  payments,
  onChanged,
}: {
  accounts: Account[];
  payments: Payment[];
  onChanged: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  return (
    <section>
      <div className="cards">
        {accounts.map((account) => (
          <article key={account.slug} className="card">
            <h2>{account.name}</h2>
            <p className="balance">R$ {account.balance}</p>
            <p className="muted">{account.slug} · {account.currency}</p>
          </article>
        ))}
        <article className="card total">
          <h2>Total in system</h2>
          <p className="balance">R$ {sumMoney(accounts.map((a) => a.balance))}</p>
          <p className="muted">Conserved: debit = credit, always.</p>
        </article>
      </div>

      <button
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          try {
            await resetDemo();
            await onChanged();
          } finally {
            setBusy(false);
          }
        }}
      >
        Reset demo (Alice 100.00 · Bob 0.00)
      </button>

      <h3>Recent payments</h3>
      <PaymentTable payments={payments} />
    </section>
  );
}

function PaymentTable({ payments }: { payments: Payment[] }) {
  if (payments.length === 0) return <p className="muted">No payments yet.</p>;
  return (
    <table>
      <thead>
        <tr>
          <th>Time</th>
          <th>From → To</th>
          <th>Amount</th>
          <th>Status</th>
          <th>Payment ID</th>
        </tr>
      </thead>
      <tbody>
        {payments.map((p) => (
          <tr key={p.payment_id}>
            <td>{time(p.created_at)}</td>
            <td>
              {p.payer} → {p.payee}
            </td>
            <td>R$ {p.amount}</td>
            <td>{p.status}</td>
            <td className="mono small">{p.payment_id.slice(0, 8)}…</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function PaymentScreen({
  payer,
  payee,
  account,
  onChanged,
}: {
  payer: string;
  payee: string;
  account?: Account;
  onChanged: () => Promise<void>;
}) {
  const [amount, setAmount] = useState("12.34");
  const [description, setDescription] = useState("Pix demo");
  // ONE key per intention. It survives retries and double-clicks; only
  // "New payment intention" mints a fresh one.
  const [idempotencyKey, setIdempotencyKey] = useState(() => crypto.randomUUID());
  const [intention, setIntention] = useState(1);
  const [result, setResult] = useState<Payment | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);

  const send = async () => {
    if (sendingRef.current) return;
    sendingRef.current = true;
    setSending(true);
    setError(null);
    try {
      const payment = await sendPixPayment({
        idempotencyKey,
        payer,
        payee,
        amount: amount.trim(),
        description,
      });
      setResult(payment);
      await onChanged();
    } catch (err) {
      const e = err as Error & { status?: number };
      setResult(null);
      setError(`${e.status ?? ""} ${e.message}`.trim());
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  };

  const newIntention = () => {
    setIdempotencyKey(crypto.randomUUID());
    setIntention((n) => n + 1);
    setResult(null);
    setError(null);
  };

  return (
    <section className="card form-card">
      <h2>
        {payer} → {payee} via Pix
      </h2>
      <p className="balance">R$ {account?.balance ?? "…"}</p>
      <p className="muted">{payer}&rsquo;s live balance</p>

      <label>
        Amount (BRL, as string — never float)
        <input value={amount} onChange={(e) => setAmount(e.target.value)} inputMode="decimal" />
      </label>
      <label>
        Description
        <input value={description} onChange={(e) => setDescription(e.target.value)} />
      </label>

      <div className="key-box">
        <span>
          Idempotency-Key · intention #{intention}
        </span>
        <code>{idempotencyKey}</code>
        <small>
          Generated once for this intention. Retries reuse it; changing the amount while
          keeping the key returns 422.
        </small>
      </div>

      <div className="actions">
        <button className="primary" disabled={sending} onClick={() => void send()}>
          {result ? "Send again — same key (retry)" : "Send Pix"}
        </button>
        <button disabled={sending} onClick={newIntention}>
          New payment intention
        </button>
      </div>

      {result && (
        <p className={result.replayed ? "banner replay" : "banner ok"}>
          {result.replayed
            ? "IDEMPOTENT-REPLAYED: true — same payment returned, money did not move again."
            : "COMMITTED — debit and credit applied atomically, outbox event written."}{" "}
          <span className="mono small">payment_id={result.payment_id}</span>
        </p>
      )}
      {error && <p className="banner error">{error}</p>}
    </section>
  );
}

function LogScreen({
  payments,
  outbox,
  onChanged,
}: {
  payments: Payment[];
  outbox: OutboxEvent[];
  onChanged: () => Promise<void>;
}) {
  const [note, setNote] = useState<string | null>(null);
  const pending = outbox.filter((e) => !e.published).length;
  return (
    <section>
      <h2>Ops log</h2>
      <p className="muted">
        Every committed payment writes one outbox event in the same transaction. The
        publisher drains pending events to the broker (console/fake locally, Azure Service
        Bus in production) — at-least-once, consumers deduplicate on the event id.
      </p>
      <div className="actions">
        <button
          className="primary"
          onClick={async () => {
            const stats = await drainOutbox();
            setNote(
              `Drain pass: published=${stats.published} failed=${stats.failed} examined=${stats.examined}`,
            );
            await onChanged();
          }}
        >
          Publish pending events now ({pending} pending)
        </button>
      </div>
      {note && <p className="banner ok">{note}</p>}

      <h3>Outbox events</h3>
      {outbox.length === 0 ? (
        <p className="muted">No events yet — send a payment first.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Time</th>
              <th>Event</th>
              <th>State</th>
              <th>Attempts</th>
              <th>Payload</th>
            </tr>
          </thead>
          <tbody>
            {outbox.map((e) => (
              <tr key={e.id}>
                <td>{time(e.created_at)}</td>
                <td className="mono small">{e.event_type}</td>
                <td>{e.published ? "published" : "pending"}</td>
                <td>{e.attempts}</td>
                <td className="mono small">{JSON.stringify(e.payload)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <h3>Payments</h3>
      <PaymentTable payments={payments} />
    </section>
  );
}
