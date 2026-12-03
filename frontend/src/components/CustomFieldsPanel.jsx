import React, { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { toast } from "sonner";
import { Loader2 } from "lucide-react";

const errMsg = (e, fb) => {
  const d = e?.response?.data?.detail;
  if (typeof d === "string") return d;
  if (d?.problems) return d.problems.join(" ; ");
  return fb;
};

/** Champs personnalisés d'un objet (établissement, opportunité, produit, contact). Rien n'est affiché sans champ défini. */
export default function CustomFieldsPanel({ entity, objectId }) {
  const [fields, setFields] = useState(null);
  const [values, setValues] = useState({});
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api.get(`/custom-fields/values/${entity}/${objectId}`)
      .then(r => {
        const f = r.data?.fields || [];
        setFields(f);
        setValues(Object.fromEntries(f.map(d => [d.key, d.value ?? (d.type === "multiselect" ? [] : d.type === "boolean" ? false : "")])));
        setDirty(false);
      })
      .catch(() => setFields([]));
  }, [entity, objectId]);
  useEffect(() => { load(); }, [load]);

  if (!fields || fields.length === 0) return null;
  const set = (k, v) => { setValues(x => ({ ...x, [k]: v })); setDirty(true); };
  const save = async () => {
    setBusy(true);
    try {
      await api.put(`/custom-fields/values/${entity}/${objectId}`, { values });
      toast.success("Champs enregistrés"); setDirty(false);
    } catch (e) { toast.error(errMsg(e, "Enregistrement impossible")); }
    finally { setBusy(false); }
  };

  return (
    <div data-testid="custom-fields-panel">
      <p className="overline mb-2">Informations complémentaires</p>
      <div className="grid sm:grid-cols-2 gap-3">
        {fields.map(d => {
          const id = `cf-${d.key}`;
          const v = values[d.key];
          let input;
          if (d.type === "boolean") {
            input = <input id={id} type="checkbox" checked={!!v} onChange={e => set(d.key, e.target.checked)} className="min-h-[24px]" />;
          } else if (d.type === "select") {
            input = (
              <select id={id} value={v || ""} onChange={e => set(d.key, e.target.value)} className="input-crm min-h-[44px] w-full">
                <option value="">—</option>
                {d.options.map(o => <option key={o} value={o}>{o}</option>)}
              </select>
            );
          } else if (d.type === "multiselect") {
            const arr = Array.isArray(v) ? v : [];
            input = (
              <div className="flex flex-wrap gap-2">
                {d.options.map(o => (
                  <label key={o} className="inline-flex items-center gap-1 text-sm min-h-[36px]">
                    <input type="checkbox" checked={arr.includes(o)} onChange={e => set(d.key, e.target.checked ? [...arr, o] : arr.filter(x => x !== o))} /> {o}
                  </label>
                ))}
              </div>
            );
          } else {
            const type = d.type === "number" ? "number" : d.type === "date" ? "date" : d.type === "url" ? "url" : "text";
            input = <input id={id} type={type} step={d.type === "number" ? "any" : undefined} value={v ?? ""} onChange={e => set(d.key, e.target.value)} className="input-crm min-h-[44px] w-full" />;
          }
          return (
            <div key={d.key}>
              <label htmlFor={id} className="text-xs text-stone-500 block">{d.label}{d.required ? " *" : ""}</label>
              {input}
              {d.help ? <p className="text-xs text-stone-400 mt-1">{d.help}</p> : null}
            </div>
          );
        })}
      </div>
      {dirty && (
        <button onClick={save} disabled={busy} className="btn-primary min-h-[44px] mt-3" data-testid="custom-fields-save">
          {busy ? <Loader2 size={14} className="animate-spin" /> : null} Enregistrer
        </button>
      )}
    </div>
  );
}
