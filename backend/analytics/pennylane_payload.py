"""Traduction d'une facture ou d'un avoir BEVID vers l'API publique Pennylane v2.

Route utilisée : POST /api/external/v2/customer_invoices/import, qui importe un
PDF produit par un autre logiciel. BEVID garde sa numérotation et son PDF ;
Pennylane enregistre, archive et, si demandé, convertit en Factur-X pour la
transmission électronique.

Règles reprises de la documentation publique (pennylane.readme.io, page
« Import an invoice with file attached », consultée le 03/12/2026) :
  - montants en chaînes, ligne par ligne : currency_amount (TTC), currency_tax ;
  - somme des TVA des lignes = TVA de la facture, HT + TVA = TTC, au centime
    (sinon XML Factur-X non conforme, ou 422 « Entry lines are not balanced ») ;
  - conversion e-facture : chaque ligne a un `label`, numéro de 35 caractères
    au plus, composé de lettres, chiffres et -+_/ ;
  - avoir : montants négatifs et `credited_invoice_id` de la facture d'origine.

Fonctions pures, testables sans réseau ni base de données.
"""

from __future__ import annotations

import re
from typing import Mapping, Optional

# Taux français → code Pennylane (énumération `vat_rate` de la même page).
VAT_CODES = {
    20.0: "FR_200",
    10.0: "FR_100",
    5.5: "FR_55",
    2.1: "FR_09",
    0.0: "exempt",
}

INVOICE_NUMBER_RE = re.compile(r"^[A-Za-z0-9+_/-]{1,35}$")


class PayloadError(ValueError):
    """Le document ne peut pas être transmis tel quel (à corriger dans BEVID)."""


def vat_code(rate) -> str:
    try:
        key = round(float(rate if rate is not None else 20.0), 2)
    except (TypeError, ValueError):
        raise PayloadError(f"Taux de TVA illisible : {rate!r}")
    if key not in VAT_CODES:
        raise PayloadError(f"Taux de TVA {key:g} % non pris en charge pour Pennylane")
    return VAT_CODES[key]


def _money(x: float) -> str:
    return f"{x:.2f}"


def line_ht(line: Mapping) -> float:
    v = line.get("line_total_ht")
    if v is not None:
        return round(float(v), 2)
    qty = float(line.get("quantity") or 0)
    up = float(line.get("unit_price") or 0)
    disc = float(line.get("discount_pct") or 0)
    raw = qty * up * (1 - disc / 100.0) if disc else qty * up
    return round(raw, 2)


def build_lines(doc: Mapping) -> list[dict]:
    """Lignes Pennylane, avec la même règle d'arrondi que les totaux BEVID
    (TVA arrondie ligne par ligne, puis sommée)."""
    sign = -1 if doc.get("doc_type") == "avoir" else 1
    out = []
    for line in doc.get("lines") or []:
        label = str(line.get("designation") or line.get("product_name") or "").strip()
        if not label:
            raise PayloadError("Une ligne n'a pas de désignation")
        qty = float(line.get("quantity") or 0)
        if qty <= 0:
            raise PayloadError(f"Quantité nulle ou négative sur « {label[:40]} »")
        ht = line_ht(line)
        rate = float(line.get("tva_rate") if line.get("tva_rate") is not None else 20.0)
        tax = round(ht * rate / 100.0, 2)
        disc = float(line.get("discount_pct") or 0)
        # Prix unitaire net de remise : quantité × prix = HT de la ligne.
        unit_net = round(ht / qty, 6)
        if disc:
            label = f"{label} (remise {disc:g} %)"
        out.append({
            "label": label[:255],
            "quantity": qty,
            "unit": str(line.get("unit") or "piece")[:20],
            "raw_currency_unit_price": f"{sign * unit_net:.6f}".rstrip("0").rstrip(".") or "0",
            "currency_amount": _money(sign * round(ht + tax, 2)),
            "currency_tax": _money(sign * tax),
            "vat_rate": vat_code(rate),
            "substance": "services" if line.get("is_service") else "goods",
        })
    if not out:
        raise PayloadError("Document sans ligne")
    return out


def totals_from_lines(lines: list[dict]) -> dict:
    """Totaux recalculés depuis les lignes, cohérents au centime."""
    tax = round(sum(float(x["currency_tax"]) for x in lines), 2)
    ttc = round(sum(float(x["currency_amount"]) for x in lines), 2)
    return {
        "currency_amount_before_tax": _money(round(ttc - tax, 2)),
        "currency_tax": _money(tax),
        "currency_amount": _money(ttc),
    }


def legal_notices(legal: Mapping) -> dict:
    """Les trois mentions obligatoires, rédigées depuis les réglages BEVID."""
    rate = legal.get("late_penalty_rate_pct")
    penalties = (f"Pénalités de retard au taux annuel de {float(rate):g} % exigibles dès le lendemain de l'échéance."
                 if rate not in (None, "") else
                 "Pénalités de retard : trois fois le taux d'intérêt légal, exigibles dès le lendemain de l'échéance.")
    indemnity = float(legal.get("recovery_indemnity_eur") or 40)
    recovery = (f"Indemnité forfaitaire pour frais de recouvrement en cas de retard de paiement : "
                f"{indemnity:g} € (art. L441-10 du Code de commerce).")
    discount = str(legal.get("early_discount_terms") or "").strip() or "Pas d'escompte pour paiement anticipé."
    return {"late_payment_penalties": penalties, "fixed_recovery_cost": recovery, "discount_terms": discount}


def build_import_payload(doc: Mapping, legal: Mapping, *, customer_id: int, file_attachment_id: int,
                         convert_to_e_invoice: bool, credited_invoice_id: Optional[int] = None) -> dict:
    number = str(doc.get("number") or "")
    if not number:
        raise PayloadError("Document non émis : pas de numéro")
    if convert_to_e_invoice and not INVOICE_NUMBER_RE.match(number):
        raise PayloadError(f"Numéro « {number} » incompatible Factur-X (35 caractères max, lettres, chiffres, - + _ /)")
    date = str(doc.get("emitted_at") or "")[:10]
    if not date:
        raise PayloadError("Date d'émission manquante")
    lines = build_lines(doc)
    payload = {
        "file_attachment_id": int(file_attachment_id),
        "customer_id": int(customer_id),
        "invoice_number": number,
        "external_reference": f"bevid-{doc['id']}",
        "date": date,
        "deadline": str(doc.get("due_date") or date)[:10],
        "currency": "EUR",
        **totals_from_lines(lines),
        "invoice_lines": lines,
    }
    if doc.get("reference_bc"):
        payload["purchase_order_reference"] = str(doc["reference_bc"])[:100]
    if doc.get("doc_type") == "avoir":
        if not credited_invoice_id:
            raise PayloadError("Avoir : la facture d'origine n'est pas encore dans Pennylane")
        payload["credited_invoice_id"] = int(credited_invoice_id)
    if convert_to_e_invoice:
        payload["convert_to_e_invoice"] = True
        payload["legal_notices"] = legal_notices(legal)
    return payload


def amounts_match(doc: Mapping, payload: Mapping) -> bool:
    """Le TTC envoyé correspond-il au TTC imprimé sur le PDF BEVID ?"""
    ttc = abs(float(payload["currency_amount"]))
    return abs(ttc - round(float(doc.get("total_ttc") or 0), 2)) < 0.005


def customer_payload(snapshot: Mapping, establishment: Mapping, client_id: str) -> dict:
    """Client professionnel Pennylane (POST /company_customers)."""
    e = establishment or {}
    street = str(e.get("address") or "").strip()
    postal = str(e.get("postal_code") or snapshot.get("postal_code") or "").strip()
    city = str(e.get("city") or snapshot.get("city") or "").strip()
    if not street:
        # Le snapshot concatène rue + CP + ville : on retire CP et ville.
        street = str(snapshot.get("address") or "").replace(postal, "").replace(city, "").strip(" ,")
    name = str(snapshot.get("name") or e.get("name") or "").strip()
    missing = [k for k, v in (("nom", name), ("adresse", street), ("code postal", postal), ("ville", city)) if not v]
    if missing:
        raise PayloadError("Fiche client incomplète pour Pennylane : " + ", ".join(missing))
    body = {
        "name": name[:255],
        "external_reference": f"bevid-{client_id}",
        "billing_address": {"address": street[:255], "postal_code": postal, "city": city, "country_alpha2": "FR"},
    }
    siren = re.sub(r"\D", "", str(snapshot.get("siren") or e.get("siren") or snapshot.get("siret") or ""))[:9]
    if len(siren) == 9:
        body["reg_no"] = siren
    vat = str(snapshot.get("tva_intra") or e.get("tva_intra") or "").replace(" ", "")
    if vat:
        body["vat_number"] = vat
    email = str(snapshot.get("invoice_email") or e.get("email") or "").strip()
    if email:
        body["emails"] = [email]
    return body


# Statuts e-facture renvoyés par Pennylane (champ e_invoicing.status).
EINVOICE_FINAL = {"accepted", "approved", "collected", "refused", "rejected"}
EINVOICE_LABELS = {
    "submitted": "Déposée", "sent": "Envoyée", "accepted": "Acceptée", "approved": "Approuvée",
    "collected": "Encaissée", "partially_collected": "Encaissée en partie", "in_dispute": "En litige",
    "refused": "Refusée par le client", "rejected": "Rejetée par la plateforme",
}
