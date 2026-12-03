import React, { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { toast } from "sonner";
import { FileCheck2, Loader2, RefreshCw, Send, PlugZap } from "lucide-react";

const errMsg = (e, fb) => {
  const d = e?.response?.data?.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map(x => x.msg).join(" ; ");
  return fb;
};
const eur = (v) => Number(v || 0).toLocaleString("fr-FR", { style: "currency", currency: "EUR" });
const fr = (s) => (s ? new Date(String(s).slice(0, 10) + "T12:00:00").toLocaleDateString("fr-FR") : "—");

// Statut BEVID de la transmission
const STATUS = {
  transmise: { label: "Transmise", cls: "bg-emerald-50 text-emerald-800" },
  en_cours: { label: "En cours", cls: "bg-sky-50 text-sky-800" },
  erreur: { label: "Nouvel essai prévu", cls: "bg-amber-50 text-amber-800" },
  rejetee: { label: "À corriger", cls: "bg-red-50 text-red-800" },
  non_configure: { label: "Non envoyée", cls: "bg-stone-100 text-stone-600" },
  non_envoyee: { label: "Non envoyée", cls: "bg-stone-100 text-stone-600" },
};
// Statut e-facture renvoyé par Pennylane (e_invoicing.status)
const EI = {
  submitted: "Déposée", sent: "Envoyée", accepted: "Acceptée", approved: "Approuvée", collected: "Encaissée",
  partially_collected: "Encaissée en partie", in_dispute: "En litige", refused: "Refusée par le client",
  rejected: "Rejetée par la plateforme",
};
const FILTERS = [
  ["", "Toutes"], ["rejetee", "À corriger"], ["erreur", "Nouvel essai prévu"], ["non_envoyee", "Non envoyées"], ["transmise", "Transmises"],
];

/** Facturation électronique : connexion Pennylane et suivi des factures transmises (gérant). */
export default function EInvoicingPanel() {
  const [cfg, setCfg] = useState(null);
  const [token, setToken] = useState("");
  const [data, setData] = useState(null);
  const [filter, setFilter] = useState("");
  const [busy, setBusy] = useState(null);

  const load = useCallback(() => {
    api.get("/pennylane/config").then(r => setCfg(r.data)).catch(() => setCfg(null));
    api.get("/pennylane/documents", { params: { status: filter || undefined, limit: 200 } })
      .then(r => setData(r.data)).catch(() => setData(null));
  }, [filter]);
  useEffect(() => { load(); }, [load]);

  if (!cfg) return null;

  const save = async (patch) => {
    setBusy("save");
    try {
      const body = { enabled: cfg.enabled, convert_to_e_invoice: cfg.convert_to_e_invoice, ...patch };
      if (token.trim()) body.token = token.trim();
      const { data: d } = await api.put("/pennylane/config", body);
      setCfg(d); setToken("");
      toast.success(d.enabled ? "Transmission Pennylane active" : "Réglages enregistrés");
    } catch (e) { toast.error(errMsg(e, "Enregistrement impossible")); }
    finally { setBusy(null); }
  };
  const test = async () => {
    setBusy("test");
    try {
      const { data: d } = await api.post("/pennylane/test");
      toast.success(`Connecté à ${d.company_name || "Pennylane"}`); load();
    } catch (e) { toast.error(errMsg(e, "Connexion refusée")); }
    finally { setBusy(null); }
  };
  const act = async (id, kind) => {
    setBusy(id + kind);
    try {
      const { data: d } = await api.post(`/pennylane/documents/${id}/${kind}`);
      if (kind === "push") {
        if (d.pennylane_status === "transmise") toast.success("Transmise à Pennylane");
        else toast.error(d.pennylane_error || "Transmission impossible");
      } else toast.success(`Statut : ${EI[d.pennylane_einvoice_status] || "inconnu"}`);
      load();
    } catch (e) { toast.error(errMsg(e, "Action impossible")); }
    finally { setBusy(null); }
  };

  const counts = data?.counts || {};
  const toFix = (counts.rejetee || 0) + (counts.erreur || 0);

  return (
    <div className="space-y-4" data-testid="einvoicing-panel">
      <section className="card-crm p-4 space-y-3">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <h2 className="font-display text-xl flex items-center gap-2"><PlugZap size={18} aria-hidden="true" /> Connexion Pennylane
            <span className={`text-xs px-2 py-0.5 rounded-full ${cfg.enabled ? "bg-emerald-50 text-emerald-800" : "bg-stone-100 text-stone-600"}`}>{cfg.enabled ? "active" : "désactivée"}</span>
          </h2>
          <button onClick={() => save({ enabled: !cfg.enabled })} disabled={busy === "save"}
            className={`${cfg.enabled ? "btn-ghost" : "btn-primary"} min-h-[44px] text-sm`} data-testid="einvoicing-enable">
            {cfg.enabled ? "Désactiver" : "Activer"}
          </button>
        </div>
        <p className="text-xs text-stone-500">
          À l'émission, chaque facture et chaque avoir part dans Pennylane avec le numéro et le PDF de BEVID. Pennylane l'enregistre en comptabilité
          et, si la conversion est cochée, le transforme en e-facture Factur-X pour la transmission électronique. Une panne Pennylane ne bloque jamais l'émission :
          l'envoi est retenté automatiquement.
        </p>
        <div className="grid sm:grid-cols-2 gap-3">
          <label className="text-xs text-stone-500">Jeton d'API Pennylane {cfg.token_set && <span className="text-stone-400">(enregistré {cfg.token_hint})</span>}
            <input type="password" autoComplete="off" value={token} onChange={e => setToken(e.target.value)}
              placeholder={cfg.token_set ? "Laisser vide pour le garder" : "Coller le jeton"} className="input-crm min-h-[44px] w-full" data-testid="einvoicing-token" />
          </label>
          <label className="text-sm flex items-center gap-2 min-h-[44px] self-end">
            <input type="checkbox" checked={!!cfg.convert_to_e_invoice} onChange={e => setCfg({ ...cfg, convert_to_e_invoice: e.target.checked })} />
            Convertir en e-facture (Factur-X)
          </label>
        </div>
        <div className="flex gap-2 flex-wrap items-center">
          <button onClick={() => save({})} disabled={busy === "save"} className="btn-primary min-h-[44px] text-sm" data-testid="einvoicing-save">
            {busy === "save" ? <Loader2 size={14} className="animate-spin" /> : null} Enregistrer
          </button>
          {cfg.token_set && (
            <button onClick={test} disabled={busy === "test"} className="btn-ghost min-h-[44px] text-sm" data-testid="einvoicing-test">
              {busy === "test" ? <Loader2 size={14} className="animate-spin" /> : null} Tester la connexion
            </button>
          )}
          {cfg.company_name && <span className="text-xs text-emerald-800">Connecté à {cfg.company_name}</span>}
        </div>
        <p className="text-xs text-stone-500">
          Le jeton se crée dans les paramètres de votre compte Pennylane, avec les droits de lecture et d'écriture sur les clients, les factures clients
          et les fichiers. Les mentions légales (pénalités, indemnité de 40 €, escompte) sont reprises de vos réglages de facturation.
        </p>
      </section>

      <section className="card-crm p-4 space-y-3">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <h2 className="font-display text-xl flex items-center gap-2"><FileCheck2 size={18} aria-hidden="true" /> Suivi des transmissions</h2>
          {toFix > 0 && <span className="text-xs px-2 py-1 rounded-full bg-red-50 text-red-800" data-testid="einvoicing-tofix">{toFix} à traiter</span>}
        </div>
        <div className="flex gap-2 flex-wrap" role="tablist">
          {FILTERS.map(([k, label]) => (
            <button key={k || "all"} role="tab" aria-selected={filter === k} onClick={() => setFilter(k)}
              className={`${filter === k ? "btn-primary" : "btn-ghost"} min-h-[44px] text-sm`}>
              {label}{k && counts[k] ? ` (${counts[k]})` : ""}
            </button>
          ))}
        </div>
        {!data ? <p className="text-sm text-stone-500">Chargement…</p> : data.items.length === 0 ? (
          <p className="text-sm text-stone-500">Aucune facture émise dans cette catégorie.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm min-w-[720px]">
              <thead className="bg-stone-50 text-left overline">
                <tr><th className="p-2">Document</th><th className="p-2">Client</th><th className="p-2">Émis le</th>
                  <th className="p-2 text-right">TTC</th><th className="p-2">Transmission</th><th className="p-2">E-facture</th><th className="p-2"></th></tr>
              </thead>
              <tbody>
                {data.items.map(d => {
                  const st = STATUS[d.pennylane_status || "non_envoyee"] || STATUS.non_envoyee;
                  const canPush = cfg.enabled && !d.pennylane_id && d.pennylane_status !== "en_cours";
                  return (
                    <tr key={d.id} className="border-t border-stone-100 align-top" data-testid={`einvoicing-row-${d.id}`}>
                      <td className="p-2 font-mono">{d.doc_type === "avoir" ? "Avoir " : ""}{d.number}</td>
                      <td className="p-2">{d.client_snapshot?.name || "—"}</td>
                      <td className="p-2">{fr(d.emitted_at)}</td>
                      <td className="p-2 text-right font-mono">{eur(d.total_ttc)}</td>
                      <td className="p-2">
                        <span className={`text-xs px-2 py-0.5 rounded-full ${st.cls}`}>{st.label}</span>
                        {d.pennylane_error && d.pennylane_status !== "transmise" && (
                          <p className="text-xs text-stone-600 mt-1 max-w-[260px]">{d.pennylane_error}</p>
                        )}
                        {d.pennylane_status === "erreur" && d.pennylane_next_retry_at && (
                          <p className="text-xs text-stone-500">Prochain essai : {new Date(d.pennylane_next_retry_at).toLocaleString("fr-FR")}</p>
                        )}
                      </td>
                      <td className="p-2 text-xs">
                        {d.pennylane_id ? (d.pennylane_e_invoice ? (EI[d.pennylane_einvoice_status] || "En attente de conversion") : "Import simple") : "—"}
                        {d.pennylane_einvoice_reason && <p className="text-stone-500">{d.pennylane_einvoice_reason}</p>}
                      </td>
                      <td className="p-2 text-right whitespace-nowrap">
                        {canPush && (
                          <button onClick={() => act(d.id, "push")} disabled={busy === d.id + "push"}
                            className="btn-ghost min-h-[44px] text-sm inline-flex items-center gap-1" data-testid={`einvoicing-push-${d.id}`}>
                            {busy === d.id + "push" ? <Loader2 size={14} className="animate-spin" /> : <Send size={14} />}
                            {d.pennylane_status === "rejetee" || d.pennylane_status === "erreur" ? "Renvoyer" : "Envoyer"}
                          </button>
                        )}
                        {d.pennylane_id && d.pennylane_e_invoice && (
                          <button onClick={() => act(d.id, "refresh")} disabled={busy === d.id + "refresh"}
                            className="btn-ghost min-h-[44px] text-sm inline-flex items-center gap-1" aria-label="Actualiser le statut">
                            {busy === d.id + "refresh" ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
