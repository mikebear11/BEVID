import React, { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { toast } from "sonner";
import { Repeat, Tag, Megaphone, ListPlus, KeyRound, FileCheck2, Loader2, Play, Trash2, Plus, Copy, Send } from "lucide-react";
import { usePageMeta } from "@/lib/pageMeta";
import EInvoicingPanel from "@/components/EInvoicingPanel";

const errMsg = (e, fb) => {
  const d = e?.response?.data?.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map(x => x.msg).join(" ; ");
  if (d?.problems) return d.problems.join(" ; ");
  return fb;
};
const today = () => new Date().toISOString().slice(0, 10);
const copy = async (text) => {
  try { await navigator.clipboard.writeText(text); toast.success("Copié"); } catch { window.prompt("À copier", text); }
};

const TABS = [
  { k: "recurring", label: "Abonnements", icon: Repeat },
  { k: "pricing", label: "Promotions et port", icon: Tag },
  { k: "campaigns", label: "Campagnes", icon: Megaphone },
  { k: "fields", label: "Champs personnalisés", icon: ListPlus },
  { k: "api", label: "API et webhooks", icon: KeyRound },
  { k: "einvoicing", label: "Facture électronique", icon: FileCheck2 },
];

export default function OutilsVente() {
  usePageMeta({ title: "Outils de vente · BEVID" });
  const [tab, setTab] = useState(() => {
    try { return localStorage.getItem("bevid_outils_tab") || "recurring"; } catch { return "recurring"; }
  });
  const choose = (k) => { setTab(k); try { localStorage.setItem("bevid_outils_tab", k); } catch { /* sans stockage */ } };
  return (
    <div className="space-y-6" data-testid="outils-vente-page">
      <div>
        <h1 className="font-display text-3xl">Outils de vente</h1>
        <p className="text-sm text-stone-500">Factures récurrentes, promotions, campagnes, champs sur mesure et connexions à vos autres logiciels.</p>
      </div>
      <div className="flex gap-2 flex-wrap" role="tablist">
        {TABS.map(({ k, label, icon: Icon }) => (
          <button key={k} role="tab" aria-selected={tab === k} onClick={() => choose(k)}
            className={`${tab === k ? "btn-primary" : "btn-ghost"} min-h-[44px] inline-flex items-center gap-1 text-sm`}
            data-testid={`outils-tab-${k}`}>
            <Icon size={14} aria-hidden="true" /> {label}
          </button>
        ))}
      </div>
      {tab === "recurring" && <RecurringTab />}
      {tab === "pricing" && <PricingTab />}
      {tab === "campaigns" && <CampaignsTab />}
      {tab === "fields" && <FieldsTab />}
      {tab === "api" && <ApiTab />}
      {tab === "einvoicing" && <EInvoicingPanel />}
    </div>
  );
}

function useEstablishments() {
  const [list, setList] = useState([]);
  useEffect(() => { api.get("/establishments").then(r => setList(r.data || [])).catch(() => setList([])); }, []);
  return list;
}

function Section({ title, children, action }) {
  return (
    <section className="card-crm p-4 space-y-3">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <h2 className="font-display text-xl">{title}</h2>{action}
      </div>
      {children}
    </section>
  );
}

/* ---------------- Abonnements ---------------- */
const FREQ = { weekly: "Hebdomadaire", monthly: "Mensuelle", quarterly: "Trimestrielle", yearly: "Annuelle" };
const emptyLine = () => ({ designation: "", quantity: 1, unit_price: 0, tva_rate: 20 });

function RecurringTab() {
  const clients = useEstablishments();
  const [items, setItems] = useState(null);
  const [busy, setBusy] = useState(null);
  const [form, setForm] = useState({ client_id: "", label: "", frequency: "monthly", interval: 1, start_date: today(),
    end_date: "", max_occurrences: "", auto_emit: false, auto_send: false, lines: [emptyLine()] });
  const load = useCallback(() => api.get("/recurring-invoices").then(r => setItems(r.data || [])).catch(() => setItems([])), []);
  useEffect(() => { load(); }, [load]);
  const set = (k, v) => setForm(f => ({ ...f, [k]: v, ...(k === "auto_emit" && !v ? { auto_send: false } : {}) }));
  const setLine = (i, k, v) => setForm(f => ({ ...f, lines: f.lines.map((l, j) => j === i ? { ...l, [k]: v } : l) }));

  const create = async () => {
    const lines = form.lines.filter(l => l.designation.trim()).map(l => ({
      designation: l.designation.trim(), quantity: Number(l.quantity), unit_price: Number(l.unit_price), tva_rate: Number(l.tva_rate),
    }));
    if (!form.client_id || !form.label.trim() || !lines.length) { toast.error("Client, libellé et au moins une ligne requis"); return; }
    setBusy("create");
    try {
      await api.post("/recurring-invoices", {
        ...form, label: form.label.trim(), lines, interval: Number(form.interval),
        end_date: form.end_date || null, max_occurrences: form.max_occurrences ? Number(form.max_occurrences) : null,
      });
      toast.success("Abonnement créé");
      setForm(f => ({ ...f, label: "", lines: [emptyLine()] })); load();
    } catch (e) { toast.error(errMsg(e, "Création impossible")); }
    finally { setBusy(null); }
  };
  const runNow = async (id) => {
    setBusy(id);
    try {
      const { data } = await api.post(`/recurring-invoices/${id}/run-now`);
      toast.success(data?.number ? `Facture ${data.number} générée` : "Facture générée"); load();
    } catch (e) { toast.error(errMsg(e, "Génération impossible")); }
    finally { setBusy(null); }
  };
  const stop = async (id) => {
    try { await api.delete(`/recurring-invoices/${id}`); toast.success("Abonnement arrêté"); load(); }
    catch (e) { toast.error(errMsg(e, "Arrêt impossible")); }
  };

  return (
    <div className="space-y-4">
      <Section title="Nouvel abonnement">
        <div className="grid sm:grid-cols-2 gap-3">
          <label className="text-xs text-stone-500">Client
            <select value={form.client_id} onChange={e => set("client_id", e.target.value)} className="input-crm min-h-[44px] w-full" data-testid="rec-client">
              <option value="">— choisir —</option>
              {clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </label>
          <label className="text-xs text-stone-500">Libellé
            <input value={form.label} onChange={e => set("label", e.target.value)} placeholder="Location tireuse" className="input-crm min-h-[44px] w-full" data-testid="rec-label" />
          </label>
          <label className="text-xs text-stone-500">Fréquence
            <select value={form.frequency} onChange={e => set("frequency", e.target.value)} className="input-crm min-h-[44px] w-full">
              {Object.entries(FREQ).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          <label className="text-xs text-stone-500">Toutes les N périodes
            <input type="number" min={1} max={12} value={form.interval} onChange={e => set("interval", e.target.value)} className="input-crm min-h-[44px] w-full" />
          </label>
          <label className="text-xs text-stone-500">Première facture le
            <input type="date" value={form.start_date} onChange={e => set("start_date", e.target.value)} className="input-crm min-h-[44px] w-full" />
          </label>
          <label className="text-xs text-stone-500">Fin (facultatif)
            <input type="date" value={form.end_date} onChange={e => set("end_date", e.target.value)} className="input-crm min-h-[44px] w-full" />
          </label>
        </div>
        <div className="space-y-2">
          {form.lines.map((l, i) => (
            <div key={i} className="grid grid-cols-12 gap-2">
              <input aria-label="Désignation" value={l.designation} onChange={e => setLine(i, "designation", e.target.value)} placeholder="Désignation" className="input-crm min-h-[44px] col-span-6" />
              <input aria-label="Quantité" type="number" min={0} step="any" value={l.quantity} onChange={e => setLine(i, "quantity", e.target.value)} className="input-crm min-h-[44px] col-span-2" />
              <input aria-label="Prix unitaire HT" type="number" min={0} step="0.01" value={l.unit_price} onChange={e => setLine(i, "unit_price", e.target.value)} className="input-crm min-h-[44px] col-span-2" />
              <select aria-label="TVA" value={l.tva_rate} onChange={e => setLine(i, "tva_rate", e.target.value)} className="input-crm min-h-[44px] col-span-2">
                {[20, 10, 5.5, 2.1, 0].map(r => <option key={r} value={r}>{r} %</option>)}
              </select>
            </div>
          ))}
          <button onClick={() => set("lines", [...form.lines, emptyLine()])} className="btn-ghost min-h-[44px] inline-flex items-center gap-1 text-sm"><Plus size={14} /> Ligne</button>
        </div>
        <div className="flex flex-wrap gap-4 text-sm">
          <label className="inline-flex items-center gap-2 min-h-[44px]"><input type="checkbox" checked={form.auto_emit} onChange={e => set("auto_emit", e.target.checked)} /> Émettre automatiquement</label>
          <label className="inline-flex items-center gap-2 min-h-[44px]"><input type="checkbox" disabled={!form.auto_emit} checked={form.auto_send} onChange={e => set("auto_send", e.target.checked)} /> Envoyer par e-mail au client</label>
        </div>
        <p className="text-xs text-stone-500">Sans émission automatique, chaque échéance crée un brouillon à vérifier. La génération quotidienne demande la tâche planifiée du serveur.</p>
        <button onClick={create} disabled={busy === "create"} className="btn-primary min-h-[44px]" data-testid="rec-create">
          {busy === "create" ? <Loader2 size={14} className="animate-spin" /> : null} Créer
        </button>
      </Section>
      <Section title="Abonnements">
        {items === null ? <Loader2 size={16} className="animate-spin" /> : items.length === 0 ? <p className="text-sm text-stone-500">Aucun abonnement.</p> : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm min-w-[640px]">
              <thead className="text-left overline"><tr><th className="p-2">Libellé</th><th className="p-2">Fréquence</th><th className="p-2">Prochaine</th><th className="p-2 text-right">Générées</th><th className="p-2 text-right">Actions</th></tr></thead>
              <tbody>
                {items.map(r => (
                  <tr key={r.id} className="border-t border-stone-100">
                    <td className="p-2">{r.label}{r.last_error ? <span className="block text-xs text-red-700">{r.last_error}</span> : null}</td>
                    <td className="p-2">{FREQ[r.frequency]}{r.interval > 1 ? ` × ${r.interval}` : ""}</td>
                    <td className="p-2">{r.active ? r.next_run_date : <span className="text-stone-400">arrêté</span>}</td>
                    <td className="p-2 text-right font-mono">{r.occurrences || 0}</td>
                    <td className="p-2 text-right whitespace-nowrap space-x-1">
                      {r.active && <>
                        <button onClick={() => runNow(r.id)} disabled={busy === r.id} className="btn-ghost min-h-[36px] text-xs inline-flex items-center gap-1"><Play size={12} /> Générer maintenant</button>
                        <button onClick={() => stop(r.id)} className="btn-ghost min-h-[36px] text-xs inline-flex items-center gap-1"><Trash2 size={12} /> Arrêter</button>
                      </>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>
    </div>
  );
}

/* ---------------- Promotions et port ---------------- */
const KINDS = { percent: "Pourcentage", amount: "Montant fixe", buy_x_get_y: "X achetés, Y offerts", free_shipping: "Port offert" };

function PricingTab() {
  const [promos, setPromos] = useState(null);
  const [ship, setShip] = useState(null);
  const [form, setForm] = useState({ name: "", code: "", kind: "percent", value: 10, min_order_ht: 0, buy_qty: 6, free_qty: 1, starts_at: "", ends_at: "", max_uses: "" });
  const load = useCallback(() => {
    api.get("/promotions").then(r => setPromos(r.data || [])).catch(() => setPromos([]));
    api.get("/pricing/shipping").then(r => setShip(r.data)).catch(() => setShip({ enabled: false, flat_fee_ht: 0, free_above_ht: null, tva_rate: 20, label: "Frais de port" }));
  }, []);
  useEffect(() => { load(); }, [load]);
  const set = (k, v) => setForm(f => ({ ...f, [k]: v }));

  const create = async () => {
    try {
      await api.post("/promotions", {
        name: form.name.trim(), code: form.code.trim() || null, kind: form.kind, value: Number(form.value) || 0,
        min_order_ht: Number(form.min_order_ht) || 0,
        buy_qty: form.kind === "buy_x_get_y" ? Number(form.buy_qty) : null,
        free_qty: form.kind === "buy_x_get_y" ? Number(form.free_qty) : null,
        starts_at: form.starts_at || null, ends_at: form.ends_at || null, max_uses: form.max_uses ? Number(form.max_uses) : null,
      });
      toast.success("Promotion créée"); set("name", ""); set("code", ""); load();
    } catch (e) { toast.error(errMsg(e, "Création impossible")); }
  };
  const toggle = async (p) => {
    try { await api.patch(`/promotions/${p.id}`, { active: !p.active }); load(); }
    catch (e) { toast.error(errMsg(e, "Mise à jour impossible")); }
  };
  const saveShip = async () => {
    try {
      const { data } = await api.put("/pricing/shipping", {
        ...ship, flat_fee_ht: Number(ship.flat_fee_ht) || 0, tva_rate: Number(ship.tva_rate),
        free_above_ht: ship.free_above_ht === "" || ship.free_above_ht == null ? null : Number(ship.free_above_ht),
      });
      setShip(data); toast.success("Frais de port enregistrés");
    } catch (e) { toast.error(errMsg(e, "Enregistrement impossible")); }
  };

  return (
    <div className="space-y-4">
      <Section title="Nouvelle promotion">
        <div className="grid sm:grid-cols-3 gap-3">
          <label className="text-xs text-stone-500">Nom<input value={form.name} onChange={e => set("name", e.target.value)} className="input-crm min-h-[44px] w-full" data-testid="promo-name" /></label>
          <label className="text-xs text-stone-500">Code (vide = automatique)<input value={form.code} onChange={e => set("code", e.target.value.toUpperCase())} className="input-crm min-h-[44px] w-full font-mono" /></label>
          <label className="text-xs text-stone-500">Type
            <select value={form.kind} onChange={e => set("kind", e.target.value)} className="input-crm min-h-[44px] w-full">
              {Object.entries(KINDS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          {(form.kind === "percent" || form.kind === "amount") && (
            <label className="text-xs text-stone-500">{form.kind === "percent" ? "Remise (%)" : "Remise (€ HT)"}<input type="number" min={0} step="0.01" value={form.value} onChange={e => set("value", e.target.value)} className="input-crm min-h-[44px] w-full" /></label>
          )}
          {form.kind === "buy_x_get_y" && <>
            <label className="text-xs text-stone-500">Quantité achetée<input type="number" min={1} value={form.buy_qty} onChange={e => set("buy_qty", e.target.value)} className="input-crm min-h-[44px] w-full" /></label>
            <label className="text-xs text-stone-500">Quantité offerte<input type="number" min={1} value={form.free_qty} onChange={e => set("free_qty", e.target.value)} className="input-crm min-h-[44px] w-full" /></label>
          </>}
          <label className="text-xs text-stone-500">Minimum de commande (€ HT)<input type="number" min={0} value={form.min_order_ht} onChange={e => set("min_order_ht", e.target.value)} className="input-crm min-h-[44px] w-full" /></label>
          <label className="text-xs text-stone-500">Début<input type="date" value={form.starts_at} onChange={e => set("starts_at", e.target.value)} className="input-crm min-h-[44px] w-full" /></label>
          <label className="text-xs text-stone-500">Fin<input type="date" value={form.ends_at} onChange={e => set("ends_at", e.target.value)} className="input-crm min-h-[44px] w-full" /></label>
          <label className="text-xs text-stone-500">Utilisations max.<input type="number" min={1} value={form.max_uses} onChange={e => set("max_uses", e.target.value)} className="input-crm min-h-[44px] w-full" /></label>
        </div>
        <button onClick={create} disabled={!form.name.trim()} className="btn-primary min-h-[44px]" data-testid="promo-create">Créer</button>
      </Section>
      <Section title="Promotions">
        {promos === null ? <Loader2 size={16} className="animate-spin" /> : promos.length === 0 ? <p className="text-sm text-stone-500">Aucune promotion.</p> : (
          <ul className="divide-y divide-stone-100 text-sm">
            {promos.map(p => (
              <li key={p.id} className="py-2 flex items-center justify-between gap-2 flex-wrap">
                <span>{p.name} · {KINDS[p.kind]}{p.code ? <span className="font-mono ml-1">{p.code}</span> : <span className="text-stone-500 ml-1">(automatique)</span>}
                  <span className="text-stone-500 ml-1">· {p.uses || 0} utilisation(s)</span></span>
                <button onClick={() => toggle(p)} className="btn-ghost min-h-[36px] text-xs">{p.active ? "Désactiver" : "Réactiver"}</button>
              </li>
            ))}
          </ul>
        )}
      </Section>
      {ship && (
        <Section title="Frais de port">
          <div className="grid sm:grid-cols-4 gap-3">
            <label className="inline-flex items-center gap-2 text-sm min-h-[44px]"><input type="checkbox" checked={!!ship.enabled} onChange={e => setShip({ ...ship, enabled: e.target.checked })} /> Activés</label>
            <label className="text-xs text-stone-500">Forfait (€ HT)<input type="number" min={0} step="0.01" value={ship.flat_fee_ht ?? 0} onChange={e => setShip({ ...ship, flat_fee_ht: e.target.value })} className="input-crm min-h-[44px] w-full" /></label>
            <label className="text-xs text-stone-500">Offert au-delà de (€ HT)<input type="number" min={0} step="0.01" value={ship.free_above_ht ?? ""} onChange={e => setShip({ ...ship, free_above_ht: e.target.value })} className="input-crm min-h-[44px] w-full" /></label>
            <label className="text-xs text-stone-500">TVA
              <select value={ship.tva_rate ?? 20} onChange={e => setShip({ ...ship, tva_rate: e.target.value })} className="input-crm min-h-[44px] w-full">
                {[20, 10, 5.5, 0].map(r => <option key={r} value={r}>{r} %</option>)}
              </select>
            </label>
          </div>
          <button onClick={saveShip} className="btn-primary min-h-[44px]" data-testid="shipping-save">Enregistrer</button>
        </Section>
      )}
    </div>
  );
}

/* ---------------- Campagnes ---------------- */
const CSTATUS = { draft: "Brouillon", scheduled: "Planifiée", sending: "En cours", sent: "Envoyée", cancelled: "Annulée" };

function CampaignsTab() {
  const [items, setItems] = useState(null);
  const [form, setForm] = useState({ name: "", channel: "email", subject: "", body: "Bonjour {{contact}},\n\n", types: "", cities: "" });
  const [audience, setAudience] = useState({});
  const [testTo, setTestTo] = useState("");
  const [when, setWhen] = useState("");
  const load = useCallback(() => api.get("/campaigns").then(r => setItems(r.data || [])).catch(() => setItems([])), []);
  useEffect(() => { load(); }, [load]);
  const set = (k, v) => setForm(f => ({ ...f, [k]: v }));
  const split = (s) => s.split(",").map(x => x.trim()).filter(Boolean);

  const create = async () => {
    try {
      await api.post("/campaigns", {
        name: form.name.trim(), channel: form.channel, subject: form.subject, body: form.body,
        audience: { types: split(form.types), cities: split(form.cities) },
      });
      toast.success("Campagne créée en brouillon"); set("name", ""); load();
    } catch (e) { toast.error(errMsg(e, "Création impossible")); }
  };
  const count = async (c) => {
    try { const { data } = await api.post(`/campaigns/${c.id}/audience`); setAudience(a => ({ ...a, [c.id]: data })); }
    catch (e) { toast.error(errMsg(e, "Calcul impossible")); }
  };
  const test = async (c) => {
    if (!testTo.trim()) { toast.error("Indiquez une adresse ou un numéro de test"); return; }
    try { await api.post(`/campaigns/${c.id}/test`, { to: testTo.trim() }); toast.success("Test envoyé"); }
    catch (e) { toast.error(errMsg(e, "Test impossible")); }
  };
  const send = async (c) => {
    const a = audience[c.id];
    const label = a ? `${a.reachable} destinataire(s)` : "l'audience consentante";
    if (!window.confirm(`Envoyer « ${c.name} » à ${label}${when ? ` le ${when.replace("T", " à ")}` : " maintenant"} ? Cette action ne peut pas être annulée une fois partie.`)) return;
    try {
      const params = when ? { scheduled_at: new Date(when).toISOString() } : {};
      await api.post(`/campaigns/${c.id}/send`, null, { params });
      toast.success(when ? "Campagne planifiée" : "Envoi lancé"); load();
    } catch (e) { toast.error(errMsg(e, "Envoi impossible")); }
  };
  const cancel = async (c) => {
    try { await api.delete(`/campaigns/${c.id}`); load(); } catch (e) { toast.error(errMsg(e, "Annulation impossible")); }
  };

  return (
    <div className="space-y-4">
      <Section title="Nouvelle campagne">
        <div className="grid sm:grid-cols-2 gap-3">
          <label className="text-xs text-stone-500">Nom<input value={form.name} onChange={e => set("name", e.target.value)} className="input-crm min-h-[44px] w-full" data-testid="camp-name" /></label>
          <label className="text-xs text-stone-500">Canal
            <select value={form.channel} onChange={e => set("channel", e.target.value)} className="input-crm min-h-[44px] w-full">
              <option value="email">E-mail</option><option value="sms">SMS</option>
            </select>
          </label>
          {form.channel === "email" && <label className="text-xs text-stone-500 sm:col-span-2">Objet<input value={form.subject} onChange={e => set("subject", e.target.value)} className="input-crm min-h-[44px] w-full" /></label>}
          <label className="text-xs text-stone-500 sm:col-span-2">Message ({"{{nom}}"}, {"{{ville}}"}, {"{{contact}}"} sont remplacés)
            <textarea rows={6} value={form.body} onChange={e => set("body", e.target.value)} maxLength={form.channel === "sms" ? 480 : 10000} className="input-crm w-full" />
          </label>
          <label className="text-xs text-stone-500">Types d'établissement (séparés par des virgules)<input value={form.types} onChange={e => set("types", e.target.value)} placeholder="bar, restaurant" className="input-crm min-h-[44px] w-full" /></label>
          <label className="text-xs text-stone-500">Villes (séparées par des virgules)<input value={form.cities} onChange={e => set("cities", e.target.value)} className="input-crm min-h-[44px] w-full" /></label>
        </div>
        <p className="text-xs text-stone-500">Seuls les établissements qui ont donné leur accord sur leur fiche reçoivent la campagne. Un lien de désinscription est ajouté à chaque message.</p>
        <button onClick={create} disabled={!form.name.trim() || !form.body.trim()} className="btn-primary min-h-[44px]" data-testid="camp-create">Créer en brouillon</button>
      </Section>
      <Section title="Campagnes" action={
        <div className="flex gap-2 flex-wrap">
          <input value={testTo} onChange={e => setTestTo(e.target.value)} placeholder="Adresse ou numéro de test" aria-label="Destinataire de test" className="input-crm min-h-[44px]" />
          <input type="datetime-local" value={when} onChange={e => setWhen(e.target.value)} aria-label="Planifier l'envoi" className="input-crm min-h-[44px]" />
        </div>
      }>
        {items === null ? <Loader2 size={16} className="animate-spin" /> : items.length === 0 ? <p className="text-sm text-stone-500">Aucune campagne.</p> : (
          <ul className="divide-y divide-stone-100 text-sm">
            {items.map(c => (
              <li key={c.id} className="py-3 space-y-1">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <span className="font-medium">{c.name} <span className="text-stone-500 font-normal">· {c.channel === "sms" ? "SMS" : "E-mail"} · {CSTATUS[c.status] || c.status}{c.scheduled_at && c.status === "scheduled" ? ` le ${String(c.scheduled_at).slice(0, 16).replace("T", " ")}` : ""}</span></span>
                  {(c.status === "draft" || c.status === "scheduled") && (
                    <span className="flex gap-1 flex-wrap">
                      <button onClick={() => count(c)} className="btn-ghost min-h-[36px] text-xs">Compter l'audience</button>
                      <button onClick={() => test(c)} className="btn-ghost min-h-[36px] text-xs">Envoyer un test</button>
                      <button onClick={() => send(c)} className="btn-primary min-h-[36px] text-xs inline-flex items-center gap-1" data-testid={`camp-send-${c.id}`}><Send size={12} /> {when ? "Planifier" : "Envoyer"}</button>
                      <button onClick={() => cancel(c)} className="btn-ghost min-h-[36px] text-xs">Annuler</button>
                    </span>
                  )}
                </div>
                {audience[c.id] && <p className="text-xs text-stone-500">{audience[c.id].matching} établissement(s) ciblé(s), {audience[c.id].with_consent} avec accord, {audience[c.id].reachable} joignable(s).</p>}
                {c.stats && c.stats.targeted != null && <p className="text-xs text-stone-500">{c.stats.sent} envoyé(s), {c.stats.failed} échec(s), {c.stats.skipped} sans coordonnée.</p>}
              </li>
            ))}
          </ul>
        )}
      </Section>
    </div>
  );
}

/* ---------------- Champs personnalisés ---------------- */
const ENTITIES = { establishment: "Établissements", deal: "Opportunités", product: "Produits", contact: "Contacts" };
const FTYPES = { text: "Texte", number: "Nombre", date: "Date", boolean: "Oui / non", select: "Liste", multiselect: "Liste multiple", url: "Lien web" };
const slug = (s) => s.toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").replace(/^[^a-z]+/, "").slice(0, 40);

function FieldsTab() {
  const [entity, setEntity] = useState("establishment");
  const [defs, setDefs] = useState(null);
  const [form, setForm] = useState({ label: "", type: "text", options: "", required: false });
  const load = useCallback(() => api.get("/custom-fields", { params: { entity } }).then(r => setDefs(r.data || [])).catch(() => setDefs([])), [entity]);
  useEffect(() => { load(); }, [load]);

  const create = async () => {
    const key = slug(form.label);
    if (!key) { toast.error("Libellé invalide"); return; }
    try {
      await api.post("/custom-fields", { entity, key, label: form.label.trim(), type: form.type, required: form.required,
        options: form.options.split(",").map(o => o.trim()).filter(Boolean), position: (defs || []).length });
      toast.success("Champ ajouté"); setForm({ label: "", type: "text", options: "", required: false }); load();
    } catch (e) { toast.error(errMsg(e, "Création impossible")); }
  };
  const archive = async (d) => {
    try { await api.delete(`/custom-fields/${d.id}`); toast.success("Champ archivé, les valeurs sont conservées"); load(); }
    catch (e) { toast.error(errMsg(e, "Archivage impossible")); }
  };

  return (
    <div className="space-y-4">
      <div className="flex gap-2 flex-wrap">
        {Object.entries(ENTITIES).map(([k, v]) => (
          <button key={k} onClick={() => setEntity(k)} className={`${entity === k ? "btn-primary" : "btn-ghost"} min-h-[44px] text-sm`}>{v}</button>
        ))}
      </div>
      <Section title={`Nouveau champ · ${ENTITIES[entity]}`}>
        <div className="grid sm:grid-cols-3 gap-3">
          <label className="text-xs text-stone-500">Libellé<input value={form.label} onChange={e => setForm({ ...form, label: e.target.value })} className="input-crm min-h-[44px] w-full" data-testid="cf-label" /></label>
          <label className="text-xs text-stone-500">Type
            <select value={form.type} onChange={e => setForm({ ...form, type: e.target.value })} className="input-crm min-h-[44px] w-full">
              {Object.entries(FTYPES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          {(form.type === "select" || form.type === "multiselect") && (
            <label className="text-xs text-stone-500">Options (séparées par des virgules)<input value={form.options} onChange={e => setForm({ ...form, options: e.target.value })} className="input-crm min-h-[44px] w-full" /></label>
          )}
        </div>
        <label className="inline-flex items-center gap-2 text-sm min-h-[44px]"><input type="checkbox" checked={form.required} onChange={e => setForm({ ...form, required: e.target.checked })} /> Obligatoire (ne peut pas être vidé)</label>
        <div><button onClick={create} disabled={!form.label.trim()} className="btn-primary min-h-[44px]" data-testid="cf-create">Ajouter</button></div>
      </Section>
      <Section title="Champs actifs">
        {defs === null ? <Loader2 size={16} className="animate-spin" /> : defs.length === 0 ? <p className="text-sm text-stone-500">Aucun champ.</p> : (
          <ul className="divide-y divide-stone-100 text-sm">
            {defs.map(d => (
              <li key={d.id} className="py-2 flex items-center justify-between gap-2">
                <span>{d.label} <span className="text-stone-500">· {FTYPES[d.type]}{d.required ? " · obligatoire" : ""} · <span className="font-mono">{d.key}</span></span></span>
                <button onClick={() => archive(d)} className="btn-ghost min-h-[36px] text-xs">Archiver</button>
              </li>
            ))}
          </ul>
        )}
      </Section>
    </div>
  );
}

/* ---------------- API et webhooks ---------------- */
const EVENTS = { "order.created": "Commande créée", "document.emitted": "Document émis", "document.viewed": "Document consulté",
  "establishment.created": "Établissement créé", "payment.received": "Paiement reçu" };

function ApiTab() {
  const [keys, setKeys] = useState(null);
  const [hooks, setHooks] = useState(null);
  const [keyName, setKeyName] = useState("");
  const [write, setWrite] = useState(false);
  const [fresh, setFresh] = useState(null);
  const [hook, setHook] = useState({ url: "https://", events: ["order.created"], description: "" });
  const [deliveries, setDeliveries] = useState({});
  const load = useCallback(() => {
    api.get("/api-keys").then(r => setKeys(r.data || [])).catch(() => setKeys([]));
    api.get("/webhooks").then(r => setHooks(r.data || [])).catch(() => setHooks([]));
  }, []);
  useEffect(() => { load(); }, [load]);

  const createKey = async () => {
    try {
      const { data } = await api.post("/api-keys", { name: keyName.trim(), scopes: write ? ["read", "write"] : ["read"] });
      setFresh({ label: "Clé API", value: data.key }); setKeyName(""); load();
    } catch (e) { toast.error(errMsg(e, "Création impossible")); }
  };
  const revoke = async (k) => {
    if (!window.confirm(`Révoquer la clé « ${k.name} » ? Les logiciels qui l'utilisent perdront l'accès.`)) return;
    try { await api.delete(`/api-keys/${k.id}`); load(); } catch (e) { toast.error(errMsg(e, "Révocation impossible")); }
  };
  const createHook = async () => {
    try {
      const { data } = await api.post("/webhooks", hook);
      setFresh({ label: "Secret de signature", value: data.secret }); setHook({ url: "https://", events: ["order.created"], description: "" }); load();
    } catch (e) { toast.error(errMsg(e, "Création impossible")); }
  };
  const testHook = async (h) => {
    try { const { data } = await api.post(`/webhooks/${h.id}/test`); data.ok ? toast.success("Test reçu (réponse 2xx)") : toast.error("Le serveur distant n'a pas répondu 2xx"); showDeliveries(h); }
    catch (e) { toast.error(errMsg(e, "Test impossible")); }
  };
  const showDeliveries = async (h) => {
    try { const { data } = await api.get(`/webhooks/${h.id}/deliveries`); setDeliveries(d => ({ ...d, [h.id]: data })); } catch { /* rien */ }
  };
  const delHook = async (h) => {
    try { await api.delete(`/webhooks/${h.id}`); load(); } catch (e) { toast.error(errMsg(e, "Suppression impossible")); }
  };
  const toggleEvent = (ev) => setHook(h => ({ ...h, events: h.events.includes(ev) ? h.events.filter(x => x !== ev) : [...h.events, ev] }));
  const base = `${process.env.REACT_APP_BACKEND_URL || ""}/api/v1`;

  return (
    <div className="space-y-4">
      {fresh && (
        <div className="card-crm p-4 border-2 border-amber-300 space-y-2" role="alert">
          <p className="text-sm font-medium">{fresh.label} : copiez-la maintenant, elle ne sera plus affichée.</p>
          <div className="flex gap-2 items-center flex-wrap">
            <code className="font-mono text-xs break-all bg-stone-50 p-2 rounded">{fresh.value}</code>
            <button onClick={() => copy(fresh.value)} className="btn-ghost min-h-[44px] inline-flex items-center gap-1"><Copy size={14} /> Copier</button>
            <button onClick={() => setFresh(null)} className="btn-ghost min-h-[44px]">J'ai copié</button>
          </div>
        </div>
      )}
      <Section title="Clés API">
        <p className="text-xs text-stone-500">Adresse de base : <code className="font-mono">{base}</code>. En-tête <code className="font-mono">X-API-Key</code>. Ressources : establishments, orders, documents, products. 600 requêtes par 15 minutes et par clé.</p>
        <div className="flex gap-2 flex-wrap items-center">
          <input value={keyName} onChange={e => setKeyName(e.target.value)} placeholder="Nom (ex. Zapier)" aria-label="Nom de la clé" className="input-crm min-h-[44px]" />
          <label className="inline-flex items-center gap-2 text-sm min-h-[44px]"><input type="checkbox" checked={write} onChange={e => setWrite(e.target.checked)} /> Écriture</label>
          <button onClick={createKey} disabled={!keyName.trim()} className="btn-primary min-h-[44px]" data-testid="apikey-create">Créer une clé</button>
        </div>
        {keys && keys.length > 0 && (
          <ul className="divide-y divide-stone-100 text-sm">
            {keys.map(k => (
              <li key={k.id} className="py-2 flex items-center justify-between gap-2 flex-wrap">
                <span>{k.name} <span className="font-mono text-stone-500">{k.prefix}…</span> <span className="text-stone-500">· {k.scopes.join(", ")} · dernière utilisation {k.last_used_at ? String(k.last_used_at).slice(0, 10) : "jamais"}</span></span>
                {k.revoked_at ? <span className="text-xs text-stone-400">révoquée</span> : <button onClick={() => revoke(k)} className="btn-ghost min-h-[36px] text-xs">Révoquer</button>}
              </li>
            ))}
          </ul>
        )}
      </Section>
      <Section title="Webhooks">
        <p className="text-xs text-stone-500">Chaque envoi porte l'en-tête <code className="font-mono">X-Bevid-Signature</code> (HMAC SHA-256 de « horodatage.corps »). Trois nouvelles tentatives en cas d'échec.</p>
        <div className="space-y-2">
          <input value={hook.url} onChange={e => setHook({ ...hook, url: e.target.value })} aria-label="Adresse du webhook" className="input-crm min-h-[44px] w-full font-mono" />
          <div className="flex gap-3 flex-wrap text-sm">
            {Object.entries(EVENTS).map(([k, v]) => (
              <label key={k} className="inline-flex items-center gap-2 min-h-[44px]"><input type="checkbox" checked={hook.events.includes(k)} onChange={() => toggleEvent(k)} /> {v}</label>
            ))}
          </div>
          <button onClick={createHook} disabled={!hook.url.startsWith("https://") || !hook.events.length} className="btn-primary min-h-[44px]" data-testid="webhook-create">Ajouter le webhook</button>
        </div>
        {hooks && hooks.length > 0 && (
          <ul className="divide-y divide-stone-100 text-sm">
            {hooks.map(h => (
              <li key={h.id} className="py-2 space-y-1">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <span className="font-mono break-all">{h.url}</span>
                  <span className="flex gap-1">
                    <button onClick={() => testHook(h)} className="btn-ghost min-h-[36px] text-xs">Tester</button>
                    <button onClick={() => showDeliveries(h)} className="btn-ghost min-h-[36px] text-xs">Historique</button>
                    <button onClick={() => delHook(h)} className="btn-ghost min-h-[36px] text-xs">Supprimer</button>
                  </span>
                </div>
                <p className="text-xs text-stone-500">{h.events.map(e => EVENTS[e] || e).join(", ")}</p>
                {deliveries[h.id] && (
                  <ul className="text-xs text-stone-600">
                    {deliveries[h.id].slice(0, 10).map(d => (
                      <li key={d.id}>{String(d.created_at).slice(0, 16).replace("T", " ")} · {d.event} · {d.status}{(() => { const last = (d.attempts || []).slice(-1)[0]; return last ? ` (${last.status || last.error})` : ""; })()}</li>
                    ))}
                    {deliveries[h.id].length === 0 && <li>Aucun envoi.</li>}
                  </ul>
                )}
              </li>
            ))}
          </ul>
        )}
      </Section>
    </div>
  );
}
