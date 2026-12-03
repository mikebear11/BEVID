import React, { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { toast } from "sonner";
import { Download, Hourglass } from "lucide-react";
import PuceEtat from "@/components/system/PuceEtat";
import { t } from "@/lib/i18n";

/**
 * Balance âgée des créances : encours restant dû par client, réparti par
 * ancienneté de retard depuis l'échéance (date de commande + délai du client).
 * Données : GET /api/payments/aged-balance (manager).
 */
const fmt = (n) => (n ? `${Math.round(n).toLocaleString("fr-FR")} €` : "—");

// Ton de la puce selon la tranche la plus ancienne d'un client.
const etatFor = (row) => {
  if (row.d90_plus > 0 || row.d61_90 > 0) return "danger";
  if (row.d31_60 > 0) return "avertissement";
  if (row.d1_30 > 0) return "info";
  return "succes";
};

export default function AgedBalance() {
  const [data, setData] = useState(null);
  const [error, setError] = useState(false);
  const [downloading, setDownloading] = useState(false);

  useEffect(() => {
    api.get("/payments/aged-balance")
      .then((r) => setData(r.data))
      .catch(() => setError(true));
  }, []);

  const exportCsv = async () => {
    setDownloading(true);
    try {
      const r = await api.get("/payments/aged-balance?format=csv", { responseType: "blob" });
      const url = URL.createObjectURL(r.data);
      const a = document.createElement("a");
      a.href = url;
      a.download = `balance-agee-${data?.as_of || "export"}.csv`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      toast.error(t("toast.erreur"));
    } finally {
      setDownloading(false);
    }
  };

  if (error) return null;
  if (!data) return null;
  const buckets = data.buckets;
  const totals = data.totals;

  return (
    <div className="bg-white rounded-2xl border border-stone-200 overflow-hidden" data-testid="aged-balance-block">
      <div className="p-5 border-b border-stone-100 flex items-start justify-between flex-wrap gap-3">
        <div>
          <h2 className="font-medium flex items-center gap-2"><Hourglass size={18} aria-hidden="true" />Balance âgée</h2>
          <p className="text-xs text-stone-500 mt-1">
            Reste dû par client, compté depuis l'échéance (commande + délai du client, {data.default_terms_days} j par défaut). Au {new Date(data.as_of).toLocaleDateString("fr-FR")}.
          </p>
        </div>
        <button onClick={exportCsv} disabled={downloading || data.clients.length === 0} className="btn-ghost flex items-center gap-2 min-h-[44px]" data-testid="aged-balance-export">
          <Download size={16} aria-hidden="true" /> Exporter CSV
        </button>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-5 gap-px bg-stone-100" data-testid="aged-balance-totals">
        {buckets.map((b) => (
          <div key={b.key} className="bg-white p-4">
            <p className="overline">{b.label}</p>
            <p className="font-display text-2xl mt-1">{fmt(totals[b.key])}</p>
            <p className="text-xs text-stone-500 mt-1">{totals.total ? Math.round((totals[b.key] / totals.total) * 100) : 0} % de l'encours</p>
          </div>
        ))}
      </div>

      <div className="overflow-x-auto scroll-shadow">
        <table className="w-full text-sm min-w-[820px]">
          <thead className="bg-stone-50">
            <tr className="text-left text-stone-500 text-xs">
              <th className="p-3 sticky left-0 bg-stone-50 z-10">{t("column.client")}</th>
              <th className="p-3">{t("payment_terms")}</th>
              {buckets.map((b) => <th key={b.key} className="p-3 text-right">{b.label}</th>)}
              <th className="p-3 text-right">Total dû</th>
            </tr>
          </thead>
          <tbody>
            {data.clients.map((c) => (
              <tr key={c.client_id} className="border-t border-stone-100" data-testid={`aged-row-${c.client_id}`}>
                <td className="p-3 font-medium sticky left-0 bg-white z-10">
                  <span className="flex items-center gap-2">
                    {c.name}
                    {c.overdue > 0 && <PuceEtat etat={etatFor(c)} variante="douce" libelle={`${c.oldest_overdue_days} j`} />}
                  </span>
                </td>
                <td className="p-3 text-stone-600">{c.payment_terms_days} j</td>
                {buckets.map((b) => <td key={b.key} className="p-3 text-right tabular-nums">{fmt(c[b.key])}</td>)}
                <td className="p-3 text-right font-medium tabular-nums">{fmt(c.total)}</td>
              </tr>
            ))}
            {data.clients.length === 0 && (
              <tr><td colSpan={buckets.length + 3} className="p-6 text-center text-stone-400">Aucune créance ouverte.</td></tr>
            )}
          </tbody>
          {data.clients.length > 0 && (
            <tfoot className="bg-stone-50 font-medium">
              <tr className="border-t border-stone-200">
                <td className="p-3 sticky left-0 bg-stone-50 z-10">Total</td>
                <td className="p-3" />
                {buckets.map((b) => <td key={b.key} className="p-3 text-right tabular-nums">{fmt(totals[b.key])}</td>)}
                <td className="p-3 text-right tabular-nums">{fmt(totals.total)}</td>
              </tr>
            </tfoot>
          )}
        </table>
      </div>
      {data.skipped_orders > 0 && (
        <p className="text-xs text-stone-500 p-3 border-t border-stone-100">{data.skipped_orders} commande(s) sans date exploitable non comptée(s).</p>
      )}
    </div>
  );
}
