import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CalendarClock, Check, ChevronDown, Pause, Play, Wallet } from "lucide-react";
import { api, ApiError, type Found, type MyScheduled } from "../../lib/api";
import { useMyAccounts, useMyScheduled } from "../../lib/queries";
import { group4, mask, parseAmount, pkr } from "../../lib/money";
import { bankCode, isoDay, parseTs, title } from "../../lib/format";
import { SuccessMoment } from "../../components/blocks";
import { AmountField, BankChip, Button, Card, CardHead, ConfirmDialog, Dialog, Empty, ErrorState, Field, PageHead, Segmented, SkeletonRows, StatusDot, btnClass, cx, inputBox, useToast } from "../../components/ui";

type Freq = "DAILY" | "WEEKLY" | "MONTHLY";
type Created = { schedule_id: number; frequency: Freq; next_run_at: string; to_name: string; to_bank: string; amount: string };

const dateFmt = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric" });
const tomorrow = () => { const d = new Date(); d.setDate(d.getDate() + 1); return isoDay(d); };

export default function Scheduled() {
  const accounts = useMyAccounts();
  const list = useMyScheduled();
  const qc = useQueryClient();
  const toast = useToast();
  const active = (accounts.data ?? []).filter((a) => a.status === "ACTIVE");
  const [fromId, setFromId] = useState<number | null>(null);
  const [to, setTo] = useState("");
  const [amount, setAmount] = useState("");
  const [freq, setFreq] = useState<Freq>("MONTHLY");
  const [start, setStart] = useState(tomorrow);
  const [found, setFound] = useState<Found | null>(null);
  const [lookErr, setLookErr] = useState<string | null>(null);
  const [done, setDone] = useState<Created | null>(null);
  const [pause, setPause] = useState<MyScheduled | null>(null);

  useEffect(() => { if (fromId == null && active.length) setFromId(active[0].account_id); }, [active, fromId]);
  const from = active.find((a) => a.account_id === fromId);
  const digits = to.replace(/\D/g, "").slice(0, 16);

  // Same live lookup as Send (sp_find_account), plus: standing payments stay inside one bank.
  useEffect(() => {
    setFound(null); setLookErr(null);
    if (digits.length !== 16) return;
    if (from && digits === from.account_number) { setLookErr("That is the account you are paying from."); return; }
    let live = true;
    const t = setTimeout(() => {
      api.get<Found>(`/lookup/${digits}`).then((f) => {
        if (!live) return;
        if (from && bankCode(from.bank_name) !== f.bank_code) setLookErr(`Scheduled payments stay within one bank. This account is at ${f.bank_code}, yours is at ${bankCode(from.bank_name)}.`);
        else setFound(f);
      }).catch((e: ApiError) => live && setLookErr(e.message === "No active customer account with that number" ? "No active account with this number. Frozen and closed accounts can't receive money." : e.message));
    }, 250);
    return () => { live = false; clearTimeout(t); };
  }, [digits, from]);

  const parsed = parseAmount(amount || "");
  const amountErr = amount && !parsed ? "Use up to two decimals, more than 0." : null;
  const dateErr = !start ? "Choose the first payment date." : start < isoDay(new Date()) ? "The first payment date can't be in the past." : null;

  const inFlight = useRef(false);
  const create = useMutation({
    mutationFn: () => api.post<Created>("/me/scheduled", { from_id: fromId, to_number: digits, amount: parsed, frequency: freq, start }),
    onSuccess: (r) => { setDone(r); qc.invalidateQueries({ queryKey: ["me", "scheduled"] }); },
    onSettled: () => { inFlight.current = false; },
  });
  const submit = () => { if (inFlight.current) return; inFlight.current = true; create.mutate(); };

  const toggle = useMutation({
    mutationFn: (v: { id: number; action: "pause" | "resume" }) => api.post(`/me/scheduled/${v.id}/${v.action}`),
    onSuccess: (_r, v) => { setPause(null); qc.invalidateQueries({ queryKey: ["me", "scheduled"] }); toast({ title: v.action === "pause" ? "Scheduled payment paused" : "Scheduled payment resumed" }); },
  });

  const reset = () => { setDone(null); setTo(""); setAmount(""); create.reset(); };
  const rows = list.data ?? [];

  return (
    <>
      <PageHead title="Scheduled payments" sub="Pay someone at your bank on a repeat. The bank runs due payments once a day."
        right={<Link to="/send" className={btnClass("secondary")}>One-off transfer</Link>} />
      <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)] gap-6 max-[1100px]:grid-cols-1 items-start">
        <Card className="p-7">
          <CardHead title="New scheduled payment" />
          {accounts.isLoading ? <SkeletonRows n={3} /> : accounts.isError ? <ErrorState error={accounts.error} retry={() => accounts.refetch()} /> : !active.length ? (
            <Empty icon={<Wallet size={22} />} title="No active account" body="Open an account, or ask the bank to unfreeze one." />
          ) : (
            <form className="flex flex-col gap-5" onSubmit={(e) => { e.preventDefault(); if (found && parsed && !dateErr && !create.isPending) submit(); }}>
              <Field label="Pay from" htmlFor="sch-from">
                <div className={inputBox()}>
                  <Wallet size={18} className="text-ink-3 shrink-0" aria-hidden="true" />
                  <select id="sch-from" value={fromId ?? ""} onChange={(e) => setFromId(Number(e.target.value))} className="flex-1 bg-transparent outline-none h-[46px] appearance-none">
                    {active.map((x) => <option key={x.account_id} value={x.account_id}>{bankCode(x.bank_name)} {title(x.type_name)} {mask(x.account_number)} · {pkr(x.balance)}</option>)}
                  </select>
                  <ChevronDown size={16} className="text-ink-3" aria-hidden="true" />
                </div>
              </Field>
              <div>
                <label htmlFor="sch-to" className="block text-[13px] font-medium text-ink-2 mb-2">To account number</label>
                <div className={inputBox(lookErr)}>
                  <input id="sch-to" inputMode="numeric" autoComplete="off" placeholder="0000 0000 0000 0000" value={group4(to)} onChange={(e) => setTo(e.target.value.replace(/\D/g, "").slice(0, 16))}
                    aria-invalid={lookErr ? true : undefined} aria-describedby="sch-to-help" className="mono flex-1 min-w-0 bg-transparent outline-none h-[46px] text-base tracking-[.08em] focus-visible:outline-none" />
                  <span className="tnum text-xs text-ink-3">{digits.length}/16</span>
                </div>
                <div id="sch-to-help" aria-live="polite">
                  {found && <div className="flex items-center gap-2.5 mt-2.5 text-sm font-medium"><span className="size-[22px] rounded-full grid place-items-center bg-credit-soft text-credit"><Check size={12} strokeWidth={3} /></span>{found.holder_name}<BankChip code={found.bank_code} /></div>}
                  {lookErr && <p role="alert" className="text-xs font-medium text-debit mt-2">{lookErr}</p>}
                </div>
              </div>
              <AmountField id="sch-amount" value={amount} onChange={setAmount} error={amountErr} hint="Taken from your account each time it runs, if the money is there." />
              <Segmented label="Repeat" value={freq} onChange={setFreq} options={[{ value: "DAILY", label: "Daily" }, { value: "WEEKLY", label: "Weekly" }, { value: "MONTHLY", label: "Monthly" }]} />
              <Field label="First payment on" htmlFor="sch-start" error={dateErr}>
                <div className={inputBox(dateErr)}>
                  <CalendarClock size={18} className="text-ink-3 shrink-0" aria-hidden="true" />
                  <input id="sch-start" type="date" min={isoDay(new Date())} value={start} onChange={(e) => setStart(e.target.value)} className="flex-1 bg-transparent outline-none h-[46px]" />
                </div>
              </Field>
              {create.isError && <p role="alert" className="text-sm text-debit">{(create.error as ApiError).message}</p>}
              <Button type="submit" size="lg" full disabled={!found || !parsed || !!dateErr} loading={create.isPending}>{create.isPending ? "Scheduling…" : "Schedule payment"}</Button>
            </form>
          )}
        </Card>
        <Card>
          <CardHead title="Your scheduled payments" />
          {list.isLoading ? <SkeletonRows n={3} /> : list.isError ? <ErrorState error={list.error} retry={() => list.refetch()} /> : !rows.length ? (
            <Empty icon={<CalendarClock size={22} />} title="Nothing scheduled" body="Payments you schedule appear here." />
          ) : rows.map((s) => (
            <div key={s.schedule_id} className="flex items-start gap-3.5 py-3">
              <span className={cx("size-10 rounded-full grid place-items-center shrink-0", s.is_active ? "bg-pending-soft text-pending" : "bg-surface-2 text-ink-2")}><CalendarClock size={18} /></span>
              <div className="flex-1 min-w-0">
                <b className="block text-[15px] font-semibold">{s.payee_name} <span className="mono text-[13px] font-normal text-ink-3">{mask(s.to_account)}</span></b>
                <span className="text-[13px] text-ink-3">{title(s.frequency)} · from {mask(s.from_account)}</span>
                <div className="mt-0.5 text-[13px] text-ink-2">{s.is_active ? `Next: ${dateFmt.format(parseTs(s.next_run_at))}` : <StatusDot status="CANCELLED" label="Paused" />}</div>
              </div>
              <div className="flex flex-col items-end gap-1">
                <b className="tnum font-semibold">{pkr(s.amount)}</b>
                {s.is_active
                  ? <Button kind="ghost" size="sm" onClick={() => setPause(s)}><Pause size={14} />Pause</Button>
                  : <Button kind="ghost" size="sm" loading={toggle.isPending && toggle.variables?.id === s.schedule_id} onClick={() => toggle.mutate({ id: s.schedule_id, action: "resume" })}><Play size={14} />Resume</Button>}
              </div>
            </div>
          ))}
          {toggle.isError && !pause && <p role="alert" className="mt-3 text-sm text-debit">{(toggle.error as ApiError).message}</p>}
        </Card>
      </div>

      <ConfirmDialog open={!!pause} onClose={() => { setPause(null); toggle.reset(); }} title="Pause this payment?" confirm="Pause payment"
        body={pause && `${pkr(pause.amount)} · ${title(pause.frequency)} · to ${pause.payee_name} ${mask(pause.to_account)}. You can resume it any time.`}
        loading={toggle.isPending} onConfirm={() => pause && toggle.mutate({ id: pause.schedule_id, action: "pause" })}>
        {toggle.isError && <p role="alert" className="mt-3 text-sm text-debit">{(toggle.error as ApiError).message}</p>}
      </ConfirmDialog>
      <Dialog open={!!done} onClose={reset} label="Payment scheduled">
        {done && <SuccessMoment tone="info" heading="Payment scheduled" sub="The bank pays it automatically when it falls due."
          amount={done.amount}
          rows={[["To", `${done.to_name} · ${done.to_bank} ${mask(digits)}`], ["From", from ? `${bankCode(from.bank_name)} ${mask(from.account_number)}` : ""], ["Repeats", title(done.frequency)], ["First payment", dateFmt.format(parseTs(done.next_run_at))]]}
          actions={<Button full onClick={reset}>Done</Button>} />}
      </Dialog>
    </>
  );
}
