import React, { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { toast } from "sonner";
import { BellRing, Loader2, Plus, Trash2, Play } from "lucide-react";

const errMsg = (e, fb) => {
  const d = e?.response?.data?.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map(x => x.msg).join(" ; ");
  return fb;
};
const eur = (v) => Number(v || 0).toLocaleString("fr-FR", { style: "currency", currency: "EUR" });
const fr = (s) => (s ? new Date(String(s).slice(0, 10) + "T12:00:00").toLocaleDateString("fr-FR") : "—");
const STATUS = { sent: "Envoyée", failed: "Échec", skipped: "Ignorée" };

/** Scénario de relance des impayés, calculé depuis l'échéance (gérant). */
export default function DunningPanel() {
  const [cfg, setCfg] = useState(null);
  const [preview, setPreview] = useState(null);
  const [history, setHistory] = useState([]);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(null);

  const load = useCallback(() => {
    api.get("/dunning/config").then(r => setCfg(r.data)).catch(() => setCfg(null));
    api.get("/dunning/preview").then(r => setPreview(r.data)).catch(() => setPreview(null));
    api.get("/dunning/history", { params: { limit: 30 } }).then(r => setHistory(r.data || [])).catch(() => setHistory([]));
  }, []);
  useEffect(() => { load(); }, [load]);

  if (!cfg) return null;
  const setStep = (i, k, v) => setCfg(c => ({ ...c, steps: c.steps.map((s, j) => j === i ? { ...s, [k]: v } : s) }));

  const save = async (next = cfg) => {
    setBusy("save");
    try {
      const { data } = await api.put("/dunning/config", {
        ...next, max_days_overdue: Number(next.max_days_overdue), min_amount: Number(next.min_amount),
        steps: next.steps.map(s => ({ ...s, offset_days: Number(s.offset_days) })),
      });
      setCfg(data); toast.success(data.enabled ? "Relances automatiques actives" : "Réglages enregistrés"); load();
    } catch (e) { toast.error(errMsg(e, "Enregistrement impossible")); }
    finally { setBusy(null); }
  };
  const runNow = async () => {
    if (!window.confirm(`Envoyer maintenant ${preview?.count || 0} relance(s) ? Les messages partent réellement aux clients.`)) return;
    setBusy("run");
    try {
      const { data } = await api.post("/dunning/run-now");
      toast.success(`${data.sent} envoyée(s), ${data.skipped} sans coordonnée, ${data.failed} échec(s)`); load();
    } catch (e) { toast.error(errMsg(e, "Envoi impossible")); }
    finally { setBusy(null); }
  };

  return (
    <div className="bg-white rounded-2xl border border-stone-200 overflow-hidden" data-testid="dunning-panel">
      <div className="p-5 border-b border-stone-100 flex items-center justify-between gap-2 flex-wrap">
        <div>
          <h2 className="font-medium flex items-center gap-2"><BellRing size={18} aria-hidden="true" /> Relances automatiques
            <span className={`text-xs px-2 py-0.5 rounded-full ${cfg.enabled ? "bg-emerald-50 text-emerald-800" : "bg-stone-100 text-stone-600"}`}>{cfg.enabled ? "actives" : "désactivées"}</span></h2>
          <p className="text-xs text-stone-500 mt-1">Comptées depuis l'échéance (commande + délai du client). Une seule relance par jour et par commande, jamais deux fois la même étape.</p>
        </div>
        <div className="flex gap-2 flex-wrap">
          <button onClick={() => setOpen(o => !o)} className="btn-ghost min-h-[44px] text-sm" data-testid="dunning-toggle-settings">{open ? "Fermer les réglages" : "Réglages"}</button>
          <button onClick={() => save({ ...cfg, enabled: !cfg.enabled })} disabled={busy === "save"} className={`${cfg.enabled ? "btn-ghost" : "btn-primary"} min-h-[44px] text-sm`} data-testid="dunning-enable">
            {cfg.enabled ? "Désactiver" : "Activer"}
          </button>
        </div>
      </div>

      {open && (
        <div className="p-5 border-b border-stone-100 space-y-4">
          <div className="grid sm:grid-cols-3 gap-3">
            <label className="text-xs text-stone-500">Canal
              <select value={cfg.channel} onChange={e => setCfg({ ...cfg, channel: e.target.value })} className="input-crm min-h-[44px] w-full">
                <option value="email">E-mail</option><option value="sms">SMS</option>
              </select>
            </label>
            <label className="text-xs text-stone-500">Ne plus relancer au-delà de (jours de retard)
              <input type="number" min={1} max={730} value={cfg.max_days_overdue} onChange={e => setCfg({ ...cfg, max_days_overdue: e.target.value })} className="input-crm min-h-[44px] w-full" />
            </label>
            <label className="text-xs text-stone-500">Reste dû minimum (€)
              <input type="number" min={0} step="0.01" value={cfg.min_amount} onChange={e => setCfg({ ...cfg, min_amount: e.target.value })} className="input-crm min-h-[44px] w-full" />
            </label>
          </div>
          <p className="text-xs text-stone-500">Variables : {"{{client}}"}, {"{{montant}}"}, {"{{echeance}}"}, {"{{jours}}"}, {"{{date_commande}}"}, {"{{lien}}"} (lien de paiement en ligne, ajouté automatiquement si Stripe est configuré).</p>
          {cfg.steps.map((s, i) => (
            <div key={i} className="card-crm p-3 space-y-2">
              <div className="grid grid-cols-12 gap-2 items-end">
                <label className="text-xs text-stone-500 col-span-3">Jours après échéance
                  <input type="number" min={-30} max={365} value={s.offset_days} onChange={e => setStep(i, "offset_days", e.target.value)} className="input-crm min-h-[44px] w-full" />
                </label>
                <label className="text-xs text-stone-500 col-span-8">Nom de l'étape
                  <input value={s.label} onChange={e => setStep(i, "label", e.target.value)} className="input-crm min-h-[44px] w-full" />
                </label>
                <button onClick={() => setCfg(c => ({ ...c, steps: c.steps.filter((_, j) => j !== i) }))} disabled={cfg.steps.length <= 1}
                  className="btn-ghost min-h-[44px] col-span-1 inline-flex items-center justify-center" aria-label="Supprimer l'étape"><Trash2 size={14} /></button>
              </div>
              {cfg.channel === "email" && (
                <label className="text-xs text-stone-500 block">Objet
                  <input value={s.subject} onChange={e => setStep(i, "subject", e.target.value)} className="input-crm min-h-[44px] w-full" />
                </label>
              )}
              <label className="text-xs text-stone-500 block">Message
                <textarea rows={4} value={s.body} onChange={e => setStep(i, "body", e.target.value)} className="input-crm w-full" maxLength={3000} />
              </label>
            </div>
          ))}
          <div className="flex gap-2 flex-wrap">
            {cfg.steps.length < 8 && (
              <button onClick={() => setCfg(c => ({ ...c, steps: [...c.steps, { offset_days: 45, label: "Nouvelle étape", subject: "Relance : {{montant}}", body: "Bonjour {{client}},\n\n" }] }))}
                className="btn-ghost min-h-[44px] inline-flex items-center gap-1 text-sm"><Plus size={14} /> Étape</button>
            )}
            <button onClick={() => save()} disabled={busy === "save"} className="btn-primary min-h-[44px]" data-testid="dunning-save">
              {busy === "save" ? <Loader2 size={14} className="animate-spin" /> : null} Enregistrer
            </button>
          </div>
        </div>
      )}

      <div className="p-5 space-y-3">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <h3 className="text-sm font-medium">Prévu aujourd'hui : {preview ? preview.count : "…"} relance(s)</h3>
          {cfg.enabled && preview?.count > 0 && (
            <button onClick={runNow} disabled={busy === "run"} className="btn-ghost min-h-[44px] text-sm inline-flex items-center gap-1" data-testid="dunning-run-now">
              {busy === "run" ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />} Envoyer maintenant
            </button>
          )}
        </div>
        {preview?.items?.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-sm min-w-[620px]">
              <thead className="bg-stone-50 text-left overline"><tr><th className="p-2">Client</th><th className="p-2">Échéance</th><th className="p-2">Étape</th><th className="p-2 text-right">Reste dû</th><th className="p-2">Destinataire</th></tr></thead>
              <tbody>
                {preview.items.slice(0, 50).map(it => (
                  <tr key={it.order_id} className="border-t border-stone-100" title={it.text}>
                    <td className="p-2">{it.client_name}</td>
                    <td className="p-2">{fr(it.due_date)} <span className="text-xs text-stone-500">({it.days_from_due >= 0 ? `+${it.days_from_due}` : it.days_from_due} j)</span></td>
                    <td className="p-2">{it.step}</td>
                    <td className="p-2 text-right font-mono">{eur(it.amount)}</td>
                    <td className="p-2">{it.to || <span className="text-amber-700 text-xs">coordonnée manquante</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {history.length > 0 && (
          <details>
            <summary className="text-sm cursor-pointer min-h-[44px] flex items-center">Dernières relances ({history.length})</summary>
            <ul className="text-xs text-stone-600 divide-y divide-stone-100">
              {history.map(h => (
                <li key={h.id} className="py-1">
                  {String(h.created_at).slice(0, 16).replace("T", " ")} · {h.client_name} · {h.step} · {eur(h.amount)} · {STATUS[h.status] || h.status}
                  {h.simulated ? " (simulé)" : ""}{h.error ? ` · ${h.error}` : ""}
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
    </div>
  );
}
