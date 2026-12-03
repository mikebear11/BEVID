"""Traduction BEVID → Pennylane v2 : codes TVA, arrondis, avoirs, mentions légales."""
import pytest

from analytics.pennylane_payload import (
    PayloadError, amounts_match, build_import_payload, customer_payload, legal_notices, vat_code,
)

LEGAL = {"late_penalty_rate_pct": 12, "recovery_indemnity_eur": 40, "early_discount_terms": ""}


def _doc(**kw):
    d = {"id": "d1", "doc_type": "facture", "number": "F-2026-0007", "emitted_at": "2026-12-03T10:00:00+00:00",
         "due_date": "2027-01-02", "total_ttc": 0,
         "lines": [{"designation": "Fût 30L", "quantity": 3, "unit_price": 33.33, "tva_rate": 20},
                   {"designation": "Jus 1L", "quantity": 7, "unit_price": 1.99, "tva_rate": 5.5, "discount_pct": 10}]}
    d.update(kw)
    return d


def test_vat_codes():
    assert [vat_code(r) for r in (20, 10, 5.5, 2.1, 0)] == ["FR_200", "FR_100", "FR_55", "FR_09", "exempt"]
    with pytest.raises(PayloadError):
        vat_code(19.6)


def test_amounts_are_balanced_to_the_cent():
    p = build_import_payload(_doc(), LEGAL, customer_id=5, file_attachment_id=9, convert_to_e_invoice=True)
    lines = p["invoice_lines"]
    assert sum(round(float(x["currency_tax"]), 2) for x in lines) == pytest.approx(float(p["currency_tax"]))
    assert float(p["currency_amount_before_tax"]) + float(p["currency_tax"]) == pytest.approx(float(p["currency_amount"]))
    assert sum(float(x["currency_amount"]) for x in lines) == pytest.approx(float(p["currency_amount"]))
    # 3 × 33,33 = 99,99 HT ; TVA 20,00. 7 × 1,99 × 0,9 = 12,54 HT ; TVA 0,69.
    assert lines[0]["currency_amount"] == "119.99" and lines[0]["currency_tax"] == "20.00"
    assert lines[1]["currency_tax"] == "0.69" and lines[1]["vat_rate"] == "FR_55" and "remise 10 %" in lines[1]["label"]
    assert p["invoice_number"] == "F-2026-0007" and p["external_reference"] == "bevid-d1"
    assert p["legal_notices"]["late_payment_penalties"].startswith("Pénalités de retard au taux annuel de 12 %")
    assert amounts_match({"total_ttc": 133.22}, p)


def test_credit_note_is_negative_and_needs_original():
    with pytest.raises(PayloadError, match="facture d'origine"):
        build_import_payload(_doc(doc_type="avoir"), LEGAL, customer_id=5, file_attachment_id=9, convert_to_e_invoice=False)
    p = build_import_payload(_doc(doc_type="avoir"), LEGAL, customer_id=5, file_attachment_id=9,
                             convert_to_e_invoice=False, credited_invoice_id=77)
    assert p["credited_invoice_id"] == 77 and float(p["currency_amount"]) < 0
    assert all(float(x["currency_amount"]) < 0 for x in p["invoice_lines"])
    assert "legal_notices" not in p and "convert_to_e_invoice" not in p   # interdit sans conversion


def test_factur_x_number_rules():
    with pytest.raises(PayloadError, match="Factur-X"):
        build_import_payload(_doc(number="F 2026 #7"), LEGAL, customer_id=5, file_attachment_id=9, convert_to_e_invoice=True)
    # Sans conversion, le numéro passe tel quel.
    assert build_import_payload(_doc(number="F 2026 #7"), LEGAL, customer_id=5, file_attachment_id=9,
                                convert_to_e_invoice=False)["invoice_number"] == "F 2026 #7"


def test_customer_payload():
    snap = {"name": "Bar du Port", "address": "2 quai Nord 13002 Marseille", "postal_code": "13002", "city": "Marseille",
            "siret": "123 456 789 00012", "invoice_email": "compta@bar.example"}
    b = customer_payload(snap, {}, "e1")
    assert b["billing_address"] == {"address": "2 quai Nord", "postal_code": "13002", "city": "Marseille", "country_alpha2": "FR"}
    assert b["reg_no"] == "123456789" and b["emails"] == ["compta@bar.example"] and b["external_reference"] == "bevid-e1"
    with pytest.raises(PayloadError, match="adresse"):
        customer_payload({"name": "X", "postal_code": "1", "city": "Y"}, {}, "e2")


def test_legal_notices_defaults():
    n = legal_notices({})
    assert "40 €" in n["fixed_recovery_cost"] and n["discount_terms"].startswith("Pas d'escompte")
