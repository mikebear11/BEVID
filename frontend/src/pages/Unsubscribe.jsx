import React, { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { Loader2, MailX, Check } from "lucide-react";
import { api } from "@/lib/api";
import { usePageMeta } from "@/lib/pageMeta";

/** Désinscription des communications commerciales (lien signé reçu par e-mail ou SMS). */
export default function Unsubscribe() {
  usePageMeta({ title: "Désinscription · BEVID" });
  const { token } = useParams();
  const [info, setInfo] = useState(null);
  const [error, setError] = useState(null);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.get(`/public/unsubscribe/${encodeURIComponent(token)}`)
      .then(r => { setInfo(r.data); if (!r.data.subscribed) setDone(true); })
      .catch(() => setError("Ce lien de désinscription est invalide."));
  }, [token]);

  const confirm = async () => {
    setBusy(true);
    try { await api.post(`/public/unsubscribe/${encodeURIComponent(token)}`); setDone(true); }
    catch { setError("La désinscription a échoué. Réessayez plus tard."); }
    finally { setBusy(false); }
  };

  const channel = info?.channel === "sms" ? "les SMS" : "les e-mails";
  return (
    <main className="max-w-md mx-auto mt-16 p-6 card-crm text-center space-y-4" data-testid="unsubscribe-page">
      {error ? <p className="text-red-700 font-medium">{error}</p>
        : !info ? <Loader2 size={32} className="mx-auto animate-spin text-stone-400" />
        : done ? (
          <>
            <Check size={32} className="mx-auto text-emerald-700" aria-hidden="true" />
            <h1 className="font-display text-2xl">Désinscription confirmée</h1>
            <p className="text-sm text-stone-600">{info.name} ne recevra plus {channel} commerciaux de ce fournisseur.</p>
          </>
        ) : (
          <>
            <MailX size={32} className="mx-auto text-stone-500" aria-hidden="true" />
            <h1 className="font-display text-2xl">Se désinscrire</h1>
            <p className="text-sm text-stone-600">Ne plus recevoir {channel} commerciaux pour {info.name} ?</p>
            <button onClick={confirm} disabled={busy} className="btn-primary min-h-[44px] w-full" data-testid="unsubscribe-confirm">
              {busy ? <Loader2 size={16} className="animate-spin mx-auto" /> : "Confirmer la désinscription"}
            </button>
            <p className="text-xs text-stone-500">Les messages liés à vos commandes et factures continueront d'arriver.</p>
          </>
        )}
    </main>
  );
}
