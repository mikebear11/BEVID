import React, { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { Download, Loader2, FileText } from "lucide-react";
import { api, API } from "@/lib/api";
import { usePageMeta } from "@/lib/pageMeta";

const TYPE_LABELS = {
  devis: "Devis", bon_commande: "Bon de commande", proforma: "Facture proforma",
  feuille_depot: "Feuille de dépôt", bon_livraison: "Bon de livraison", facture: "Facture", avoir: "Avoir",
};
const eur = (v) => Number(v || 0).toLocaleString("fr-FR", { style: "currency", currency: "EUR" });
const fr = (s) => (s ? new Date(String(s).slice(0, 10) + "T12:00:00").toLocaleDateString("fr-FR") : "—");

/** Page publique d'un document partagé (lien /d/:token). Pas de connexion requise. */
export default function PublicDocument() {
  usePageMeta({ title: "Document · BEVID" });
  const { token } = useParams();
  const [doc, setDoc] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    api.get(`/public/documents/${encodeURIComponent(token)}`)
      .then(r => setDoc(r.data))
      .catch(e => setError(e?.response?.status === 429 ? "Trop de consultations, réessayez dans quelques minutes." : "Lien invalide ou document retiré."));
  }, [token]);

  if (error) return (
    <div className="max-w-md mx-auto mt-16 p-6 text-center card-crm" data-testid="public-doc-error">
      <p className="text-red-700 font-medium">{error}</p>
      <p className="text-xs text-stone-500 mt-2">Contactez votre fournisseur pour obtenir un nouveau lien.</p>
    </div>
  );
  if (!doc) return (
    <div className="max-w-md mx-auto mt-16 p-6 text-center"><Loader2 size={32} className="mx-auto animate-spin text-stone-400" /></div>
  );

  const seller = doc.seller || {};
  return (
    <main className="max-w-3xl mx-auto px-4 py-8 space-y-6" data-testid="public-doc-page">
      <header className="card-crm p-6 flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="overline text-stone-500">{seller.company_name || seller.legal_name}</p>
          <h1 className="font-display text-3xl flex items-center gap-2">
            <FileText size={24} aria-hidden="true" /> {TYPE_LABELS[doc.doc_type] || doc.doc_type} {doc.number}
          </h1>
          <p className="text-sm text-stone-500">Pour {doc.client_name} · émis le {fr(doc.emitted_at)}
            {doc.due_date && doc.doc_type === "facture" ? ` · échéance ${fr(doc.due_date)}` : ""}
            {doc.validity_days && doc.doc_type === "devis" ? ` · valable ${doc.validity_days} jours` : ""}</p>
        </div>
        <a href={`${API}/public/documents/${encodeURIComponent(token)}/pdf`} target="_blank" rel="noopener noreferrer"
          className="btn-primary min-h-[44px] inline-flex items-center gap-2" data-testid="public-doc-pdf">
          <Download size={16} aria-hidden="true" /> Télécharger le PDF
        </a>
      </header>

      <section className="card-crm overflow-x-auto">
        <table className="w-full text-sm min-w-[520px]">
          <thead className="bg-stone-50 border-b border-stone-200 text-left overline">
            <tr><th className="p-3">Désignation</th><th className="p-3 text-right">Qté</th><th className="p-3 text-right">PU HT</th><th className="p-3 text-right">Total HT</th></tr>
          </thead>
          <tbody>
            {(doc.lines || []).map((l, i) => (
              <tr key={i} className="border-b border-stone-100">
                <td className="p-3">{l.designation}{l.format ? ` · ${l.format}` : ""}{l.discount_pct ? <span className="text-stone-500"> (remise {l.discount_pct} %)</span> : null}</td>
                <td className="p-3 text-right font-mono">{l.quantity} {l.unit || ""}</td>
                <td className="p-3 text-right font-mono">{eur(l.unit_price)}</td>
                <td className="p-3 text-right font-mono">{eur(l.line_total_ht)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="p-4 text-sm space-y-1 text-right">
          <p>Total HT <span className="font-mono ml-2">{eur(doc.total_ht)}</span></p>
          {(doc.tva_breakdown || []).map((t, i) => (
            <p key={i} className="text-stone-500">TVA {t.rate} % <span className="font-mono ml-2">{eur(t.amount)}</span></p>
          ))}
          <p className="font-display text-xl">Total TTC <span className="font-mono ml-2">{eur(doc.total_ttc)}</span></p>
        </div>
      </section>

      {(doc.payment_schedule || []).length > 0 && (
        <section className="card-crm p-4">
          <h2 className="font-display text-xl mb-2">Échéancier</h2>
          <ul className="text-sm divide-y divide-stone-100">
            {doc.payment_schedule.map((i, k) => (
              <li key={k} className="py-2 flex justify-between">
                <span>{fr(i.due_date)}</span>
                <span className="font-mono">{eur(i.amount)} {i.paid_at ? <span className="text-emerald-700 text-xs ml-1">réglée</span> : null}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      <footer className="text-xs text-stone-500 text-center">
        {seller.legal_name || seller.company_name}{seller.city ? ` · ${seller.city}` : ""}
        {seller.invoice_email ? ` · ${seller.invoice_email}` : ""}{seller.invoice_phone ? ` · ${seller.invoice_phone}` : ""}
      </footer>
    </main>
  );
}
