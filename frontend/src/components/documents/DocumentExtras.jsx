import React, { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { toast } from "sonner";
import { Mail, Link2, Eye, CalendarClock, Tag, Loader2, Check, Trash2 } from "lucide-react";

const errMsg = (e, fallback) => {
  const d = e?.response?.data?.detail;
  if (typeof d === "string") return d;
  if (d?.detail) return d.detail;
  return fallback;
};
const fmtDate = (s) => (s ? String(s).slice(0, 10) : "—");
const fmtDateTime = (s) => (s ? String(s).slice(0, 16).replace("T", " ") : "—");

/** Fenêtre « Plus » d'un document : envoi, lien, suivi, échéancier, promotions. */
export default function DocumentExtras({ doc, onClose, onChanged }) {
  const [tab, setTab] = useState(doc.status === "brouillon" ? "schedule" : "send");
  const draft = doc.status === "brouillon";
  const tabs = [
    { k: "send", label: "Envoi et suivi", icon: Mail, disabled: draft },
    { k: "schedule", label: "Échéancier", icon: CalendarClock },
    { k: "pricing", label: "Promotions et port", icon: Tag, disabled: !draft },
  ];
  return (
    <div className="fixed inset-0 bg-black/40 z-50 flex items-center justify-center p-4" onClick={onClose} data-testid="doc-extras-modal">
      <div className="bg-white dark:bg-stone-900 rounded-2xl max-w-2xl w-full p-6 max-h-[90vh] overflow-y-auto" onClick={e => e.stopPropagation()}>
        <div className="flex items-center justify-between mb-4">
          <div>
            <h2 className="font-display text-2xl">{doc.number || "Brouillon"}</h2>
            <p className="text-sm text-stone-500">{doc.client_snapshot?.name} · {(doc.total_ttc || 0).toFixed(2)} € TTC</p>
          </div>
          <button onClick={onClose} className="min-h-[44px] min-w-[44px]" aria-label="Fermer">✕</button>
        </div>
        <div className="flex gap-2 mb-4 flex-wrap" role="tablist">
          {tabs.map(({ k, label, icon: Icon, disabled }) => (
            <button key={k} role="tab" aria-selected={tab === k} disabled={disabled}
              onClick={() => setTab(k)}
              title={disabled ? (k === "send" ? "Émettez d'abord le document" : "Seul un brouillon peut être modifié") : undefined}
              className={`${tab === k ? "btn-primary" : "btn-ghost"} min-h-[44px] inline-flex items-center gap-1 text-sm disabled:opacity-40`}
              data-testid={`doc-extras-tab-${k}`}>
              <Icon size={14} aria-hidden="true" /> {label}
            </button>
          ))}
        </div>
        {tab === "send" && !draft && <SendTab doc={doc} onChanged={onChanged} />}
        {tab === "schedule" && <ScheduleTab doc={doc} onChanged={onChanged} />}
        {tab === "pricing" && draft && <PricingTab doc={doc} onChanged={onChanged} />}
      </div>
    </div>
  );
}

function SendTab({ doc, onChanged }) {
  const [to, setTo] = useState(doc.client_snapshot?.invoice_email || "");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [tracking, setTracking] = useState(null);

  const load = useCallback(() => {
    api.get(`/documents/${doc.id}/tracking`).then(r => setTracking(r.data)).catch(() => setTracking(null));
  }, [doc.id]);
  useEffect(() => { load(); }, [load]);

  const send = async () => {
    setBusy(true);
    try {
      const { data } = await api.post(`/documents/${doc.id}/send-email`, { to: to.trim() || null, message });
      toast.success(`Envoyé à ${data.to}`);
      load(); onChanged?.();
    } catch (e) { toast.error(errMsg(e, "Envoi impossible")); }
    finally { setBusy(false); }
  };
  const copyLink = async () => {
    try {
      const { data } = await api.post(`/documents/${doc.id}/share`);
      const url = data.url?.startsWith("http") ? data.url : `${window.location.origin}${data.url_path}`;
      try { await navigator.clipboard.writeText(url); toast.success("Lien copié"); }
      catch { window.prompt("Lien à copier", url); }
      load();
    } catch (e) { toast.error(errMsg(e, "Lien impossible")); }
  };

  return (
    <div className="space-y-5">
      <section className="space-y-3">
        <div>
          <label htmlFor="doc-send-to" className="text-xs text-stone-500 block">Destinataire</label>
          <input id="doc-send-to" type="email" value={to} onChange={e => setTo(e.target.value)}
            placeholder="adresse@client.fr" className="input-crm min-h-[44px] w-full" data-testid="doc-send-to" />
        </div>
        <div>
          <label htmlFor="doc-send-msg" className="text-xs text-stone-500 block">Message (facultatif)</label>
          <textarea id="doc-send-msg" rows={3} value={message} onChange={e => setMessage(e.target.value)}
            className="input-crm w-full" maxLength={2000} />
        </div>
        <div className="flex gap-2 flex-wrap">
          <button onClick={send} disabled={busy} className="btn-primary min-h-[44px] inline-flex items-center gap-1" data-testid="doc-send-email">
            {busy ? <Loader2 size={14} className="animate-spin" /> : <Mail size={14} />} Envoyer par e-mail
          </button>
          <button onClick={copyLink} className="btn-ghost min-h-[44px] inline-flex items-center gap-1" data-testid="doc-copy-link">
            <Link2 size={14} /> Copier le lien
          </button>
        </div>
      </section>
      <section>
        <h3 className="font-display text-lg mb-2">Suivi</h3>
        {!tracking ? <p className="text-sm text-stone-500">Chargement…</p> : (
          <div className="space-y-2 text-sm">
            <div className="grid grid-cols-3 gap-2">
              <Stat label="Consultations" value={tracking.view_count} />
              <Stat label="Ouvertures e-mail" value={tracking.email_open_count} />
              <Stat label="PDF téléchargés" value={tracking.pdf_download_count} />
            </div>
            <p className="text-stone-500">
              Première consultation : {fmtDateTime(tracking.first_viewed_at)} · dernière : {fmtDateTime(tracking.last_viewed_at)}
            </p>
            {tracking.sent_emails?.length > 0 && (
              <ul className="text-stone-600">
                {tracking.sent_emails.slice().reverse().map((s, i) => (
                  <li key={i}>Envoyé à {s.to} le {fmtDateTime(s.at)}</li>
                ))}
              </ul>
            )}
            <p className="text-xs text-stone-400">Les ouvertures d'e-mail dépendent du chargement des images chez le destinataire : un zéro ne prouve pas que le message n'a pas été lu.</p>
          </div>
        )}
      </section>
    </div>
  );
}

function Stat({ label, value }) {
  return (
    <div className="card-crm p-3 text-center">
      <div className="font-mono text-xl">{value ?? 0}</div>
      <div className="text-xs text-stone-500">{label}</div>
    </div>
  );
}

function ScheduleTab({ doc, onChanged }) {
  const [schedule, setSchedule] = useState(doc.payment_schedule || []);
  const [count, setCount] = useState(3);
  const [interval, setIntervalDays] = useState(30);
  const [first, setFirst] = useState(new Date().toISOString().slice(0, 10));
  const [busy, setBusy] = useState(false);
  const editable = doc.doc_type !== "facture" || doc.status === "brouillon";

  const save = async () => {
    setBusy(true);
    try {
      const { data } = await api.put(`/documents/${doc.id}/payment-schedule`,
        { count: Number(count), interval_days: Number(interval), first_due_date: first });
      setSchedule(data.payment_schedule || []);
      toast.success("Échéancier enregistré"); onChanged?.();
    } catch (e) { toast.error(errMsg(e, "Échéancier impossible")); }
    finally { setBusy(false); }
  };
  const remove = async () => {
    try {
      await api.delete(`/documents/${doc.id}/payment-schedule`);
      setSchedule([]); toast.success("Échéancier supprimé"); onChanged?.();
    } catch (e) { toast.error(errMsg(e, "Suppression impossible")); }
  };
  const markPaid = async (iid) => {
    try {
      const { data } = await api.post(`/documents/${doc.id}/payment-schedule/${iid}/paid`, {});
      setSchedule(data.payment_schedule || []); toast.success("Échéance réglée"); onChanged?.();
    } catch (e) { toast.error(errMsg(e, "Mise à jour impossible")); }
  };

  return (
    <div className="space-y-4">
      {schedule.length > 0 && (
        <table className="w-full text-sm">
          <thead className="text-left overline"><tr><th className="p-2">Échéance</th><th className="p-2 text-right">Montant</th><th className="p-2 text-right">État</th></tr></thead>
          <tbody>
            {schedule.map(i => (
              <tr key={i.id} className="border-t border-stone-100">
                <td className="p-2">{fmtDate(i.due_date)}</td>
                <td className="p-2 text-right font-mono">{Number(i.amount).toFixed(2)} €</td>
                <td className="p-2 text-right">
                  {i.paid_at ? <span className="text-emerald-700 inline-flex items-center gap-1"><Check size={14} /> réglée le {fmtDate(i.paid_at)}</span>
                    : doc.status !== "brouillon" ? (
                      <button onClick={() => markPaid(i.id)} className="btn-ghost min-h-[36px] text-xs" data-testid={`installment-paid-${i.id}`}>Marquer réglée</button>
                    ) : <span className="text-stone-500">à venir</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {editable ? (
        <div className="space-y-3">
          <div className="grid grid-cols-3 gap-2">
            <label className="text-xs text-stone-500">Nombre d'échéances
              <input type="number" min={1} max={36} value={count} onChange={e => setCount(e.target.value)} className="input-crm min-h-[44px] w-full" data-testid="schedule-count" />
            </label>
            <label className="text-xs text-stone-500">Intervalle (jours)
              <input type="number" min={1} max={366} value={interval} onChange={e => setIntervalDays(e.target.value)} className="input-crm min-h-[44px] w-full" />
            </label>
            <label className="text-xs text-stone-500">Première échéance
              <input type="date" value={first} onChange={e => setFirst(e.target.value)} className="input-crm min-h-[44px] w-full" />
            </label>
          </div>
          <p className="text-xs text-stone-500">Le total TTC est réparti à parts égales ; l'arrondi est porté sur la dernière échéance.</p>
          <div className="flex gap-2">
            <button onClick={save} disabled={busy} className="btn-primary min-h-[44px]" data-testid="schedule-save">
              {busy ? <Loader2 size={14} className="animate-spin" /> : null} {schedule.length ? "Remplacer l'échéancier" : "Créer l'échéancier"}
            </button>
            {schedule.length > 0 && <button onClick={remove} className="btn-ghost min-h-[44px] inline-flex items-center gap-1"><Trash2 size={14} /> Supprimer</button>}
          </div>
        </div>
      ) : (
        <p className="text-sm text-stone-500">Une facture émise ne peut plus changer d'échéancier (numérotation fiscale). Les échéances peuvent toujours être marquées réglées.</p>
      )}
    </div>
  );
}

function PricingTab({ doc, onChanged }) {
  const [code, setCode] = useState("");
  const [shipping, setShipping] = useState(true);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);

  const apply = async () => {
    setBusy(true);
    try {
      const { data } = await api.post(`/documents/${doc.id}/apply-pricing`, { promo_code: code.trim() || null, shipping });
      setResult(data); toast.success("Tarifs appliqués"); onChanged?.();
    } catch (e) { toast.error(errMsg(e, "Application impossible")); }
    finally { setBusy(false); }
  };

  return (
    <div className="space-y-3">
      <label className="text-xs text-stone-500 block">Code promotion (facultatif)
        <input value={code} onChange={e => setCode(e.target.value.toUpperCase())} className="input-crm min-h-[44px] w-full font-mono" data-testid="pricing-code" />
      </label>
      <label className="inline-flex items-center gap-2 text-sm min-h-[44px]">
        <input type="checkbox" checked={shipping} onChange={e => setShipping(e.target.checked)} /> Ajouter les frais de port selon la règle de l'organisation
      </label>
      <p className="text-xs text-stone-500">Les promotions automatiques actives sont appliquées ; une seule remise par ligne, la plus avantageuse pour le client. Relancer recalcule sans cumuler.</p>
      <button onClick={apply} disabled={busy} className="btn-primary min-h-[44px]" data-testid="pricing-apply">
        {busy ? <Loader2 size={14} className="animate-spin" /> : null} Appliquer
      </button>
      {result && (
        <div className="card-crm p-3 text-sm">
          <p>Total TTC : <span className="font-mono">{(result.total_ttc || 0).toFixed(2)} €</span></p>
          {(result.applied_promotions || []).length > 0
            ? <p className="text-stone-600">Promotions : {result.applied_promotions.map(p => p.name).join(", ")}</p>
            : <p className="text-stone-500">Aucune promotion applicable.</p>}
        </div>
      )}
    </div>
  );
}

/** Pastille de suivi affichée dans la liste (consultations). */
export function TrackingBadge({ doc }) {
  if (!doc.view_count && !doc.email_open_count) return null;
  return (
    <span className="inline-flex items-center gap-1 text-xs text-stone-500" title="Consultations du lien">
      <Eye size={12} aria-hidden="true" /> {doc.view_count || 0}
    </span>
  );
}
