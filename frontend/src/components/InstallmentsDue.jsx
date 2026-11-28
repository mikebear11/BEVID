import React, { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { toast } from "sonner";
import { CalendarClock, Loader2 } from "lucide-react";

const eur = (v) => Number(v || 0).toLocaleString("fr-FR", { style: "currency", currency: "EUR" });
const SCOPES = { overdue: "En retard", upcoming: "30 prochains jours", open: "Toutes les non réglées" };

/** Échéances des documents avec échéancier : en retard, à venir, ouvertes. */
export default function InstallmentsDue() {
  const [scope, setScope] = useState("overdue");
  const [data, setData] = useState(null);
  const load = useCallback(() => {
    setData(null);
    api.get("/payments/installments", { params: { scope, days: 30 } })
      .then(r => setData(r.data)).catch(() => setData({ count: 0, total: 0, items: [] }));
  }, [scope]);
  useEffect(() => { load(); }, [load]);

  const paid = async (it) => {
    try {
      await api.post(`/documents/${it.document_id}/payment-schedule/${it.installment_id}/paid`, {});
      toast.success("Échéance réglée"); load();
    } catch (e) { toast.error(e?.response?.data?.detail || "Mise à jour impossible"); }
  };

  return (
    <div className="bg-white rounded-2xl border border-stone-200 overflow-hidden" data-testid="installments-due">
      <div className="p-5 border-b border-stone-100 flex items-center justify-between gap-2 flex-wrap">
        <h2 className="font-medium flex items-center gap-2"><CalendarClock size={18} aria-hidden="true" /> Échéances de paiement
          {data ? <span className="text-stone-500 font-normal">· {data.count} pour {eur(data.total)}</span> : null}</h2>
        <div className="flex gap-1 flex-wrap">
          {Object.entries(SCOPES).map(([k, v]) => (
            <button key={k} onClick={() => setScope(k)} className={`${scope === k ? "btn-primary" : "btn-ghost"} min-h-[44px] text-xs`}>{v}</button>
          ))}
        </div>
      </div>
      {!data ? <div className="p-6"><Loader2 size={16} className="animate-spin mx-auto" /></div>
        : data.items.length === 0 ? <p className="p-5 text-sm text-stone-500">Aucune échéance dans cette vue.</p> : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm min-w-[560px]">
              <thead className="bg-stone-50 text-left overline"><tr><th className="p-3">Client</th><th className="p-3">Document</th><th className="p-3">Échéance</th><th className="p-3 text-right">Montant</th><th className="p-3 text-right"></th></tr></thead>
              <tbody>
                {data.items.slice(0, 200).map(it => (
                  <tr key={it.installment_id} className="border-t border-stone-100">
                    <td className="p-3">{it.client_name || "—"}</td>
                    <td className="p-3 font-mono text-xs">{it.number}</td>
                    <td className="p-3">{String(it.due_date).slice(0, 10)}{it.days_late > 0 ? <span className="text-red-700 text-xs ml-1">+{it.days_late} j</span> : null}</td>
                    <td className="p-3 text-right font-mono">{eur(it.amount)}</td>
                    <td className="p-3 text-right"><button onClick={() => paid(it)} className="btn-ghost min-h-[36px] text-xs">Marquer réglée</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
    </div>
  );
}
