import React, { useState } from "react";
import { api } from "@/lib/api";
import { toast } from "sonner";

const fmt = (s) => (s ? String(s).slice(0, 10) : null);

/** Accord du client pour recevoir des campagnes (e-mail, SMS), avec la date et l'origine. */
export default function MarketingConsent({ establishmentId, marketing }) {
  const [m, setM] = useState(marketing || {});
  const [busy, setBusy] = useState(false);

  const toggle = async (channel) => {
    const next = !m[`${channel}_opt_in`];
    let source = "saisie manuelle";
    if (next) {
      const s = window.prompt("Comment le client a-t-il donné son accord ? (ex. bon de commande signé, oral en visite)", "oral en visite");
      if (s === null) return;
      source = s.trim().slice(0, 120) || source;
    }
    setBusy(true);
    try {
      const { data } = await api.put(`/marketing/consent/${establishmentId}`, { [`${channel}_opt_in`]: next, source });
      setM(data || {}); toast.success("Accord mis à jour");
    } catch (e) { toast.error(e?.response?.data?.detail || "Mise à jour impossible"); }
    finally { setBusy(false); }
  };

  return (
    <div data-testid="marketing-consent">
      <p className="overline mb-2">Campagnes commerciales</p>
      <div className="flex flex-wrap gap-4 text-sm">
        {["email", "sms"].map(ch => (
          <label key={ch} className="inline-flex items-center gap-2 min-h-[44px]">
            <input type="checkbox" disabled={busy} checked={!!m[`${ch}_opt_in`]} onChange={() => toggle(ch)} data-testid={`consent-${ch}`} />
            {ch === "email" ? "Accepte les e-mails" : "Accepte les SMS"}
            {m[`${ch}_opt_in`] && fmt(m[`${ch}_opt_in_at`]) ? <span className="text-xs text-stone-500">depuis le {fmt(m[`${ch}_opt_in_at`])}</span> : null}
            {!m[`${ch}_opt_in`] && fmt(m[`${ch}_unsubscribed_at`]) ? <span className="text-xs text-stone-500">désinscrit le {fmt(m[`${ch}_unsubscribed_at`])}</span> : null}
          </label>
        ))}
      </div>
      {m.source ? <p className="text-xs text-stone-400">Origine : {m.source}</p> : null}
    </div>
  );
}
