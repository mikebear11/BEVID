"""Balance âgée des créances clients.

Répartit l'encours restant dû de chaque client par ancienneté de retard,
mesurée depuis l'échéance réelle de chaque commande :

    échéance = date de commande + délai de paiement du client
               (à défaut, délai par défaut de l'organisation)

Tranches : non échu, 1-30 j, 31-60 j, 61-90 j, plus de 90 j.

Règles :
  - Une commande annulée, payée ou remboursée ne compte pas.
  - Une commande partiellement payée compte pour son reste dû
    (`total - paid_amount`), pas pour son total.
  - Une commande sans date exploitable est ignorée et comptée dans
    `skipped_orders`, pour que l'écart reste visible.

Fonction pure, testable sans FastAPI ni base de données.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Iterable, Mapping

BUCKETS = (
    ("not_due", "Non échu"),
    ("d1_30", "1-30 j"),
    ("d31_60", "31-60 j"),
    ("d61_90", "61-90 j"),
    ("d90_plus", "+90 j"),
)

_EXCLUDED_PAYMENT_STATUSES = {"paid", "refunded"}
_EPSILON = 0.005


def _parse_date(value) -> date | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def bucket_for(days_late: int) -> str:
    """Tranche d'une créance selon son nombre de jours après échéance."""
    if days_late <= 0:
        return "not_due"
    if days_late <= 30:
        return "d1_30"
    if days_late <= 60:
        return "d31_60"
    if days_late <= 90:
        return "d61_90"
    return "d90_plus"


def remaining_due(order: Mapping) -> float:
    """Reste dû d'une commande (0 si elle n'entre pas dans la balance)."""
    if order.get("status") == "annule":
        return 0.0
    if order.get("payment_status") in _EXCLUDED_PAYMENT_STATUSES:
        return 0.0
    total = float(order.get("total") or 0)
    paid = float(order.get("paid_amount") or 0) if order.get("payment_status") == "partial" else 0.0
    rest = total - paid
    return rest if rest > _EPSILON else 0.0


def _empty_row() -> dict:
    row = {key: 0.0 for key, _ in BUCKETS}
    row["total"] = 0.0
    return row


def compute_aged_balance(
    orders: Iterable[Mapping],
    clients: Mapping[str, Mapping],
    default_terms_days: int,
    today: date,
) -> dict:
    """Calcule la balance âgée.

    `clients` associe un `client_id` à sa fiche (nom, `payment_terms_days`).
    Retourne les totaux par tranche et une ligne par client avec un encours,
    triée par montant en retard décroissant puis par encours total.
    """
    rows: dict[str, dict] = {}
    totals = _empty_row()
    skipped = 0

    for order in orders:
        amount = remaining_due(order)
        if amount <= 0:
            continue
        ordered_on = _parse_date(order.get("created_at"))
        if ordered_on is None:
            skipped += 1
            continue

        cid = order.get("client_id") or "?"
        client = clients.get(cid) or {}
        terms = client.get("payment_terms_days") or default_terms_days
        due_on = ordered_on + timedelta(days=int(terms))
        days_late = (today - due_on).days
        bucket = bucket_for(days_late)

        row = rows.get(cid)
        if row is None:
            row = _empty_row()
            row.update({
                "client_id": cid,
                "name": client.get("name") or order.get("client_name") or "?",
                "payment_terms_days": int(terms),
                "oldest_overdue_days": 0,
                "open_orders": 0,
            })
            rows[cid] = row

        row[bucket] += amount
        row["total"] += amount
        row["open_orders"] += 1
        if days_late > row["oldest_overdue_days"]:
            row["oldest_overdue_days"] = days_late
        totals[bucket] += amount
        totals["total"] += amount

    def _rounded(d: dict) -> dict:
        out = dict(d)
        for key, _ in BUCKETS:
            out[key] = round(out[key], 2)
        out["total"] = round(out["total"], 2)
        out["overdue"] = round(out["total"] - out["not_due"], 2)
        return out

    clients_out = [_rounded(r) for r in rows.values()]
    clients_out.sort(key=lambda r: (-r["overdue"], -r["total"], r["name"]))

    return {
        "as_of": today.isoformat(),
        "default_terms_days": int(default_terms_days),
        "buckets": [{"key": k, "label": label} for k, label in BUCKETS],
        "totals": _rounded(totals),
        "clients": clients_out,
        "skipped_orders": skipped,
    }


def to_csv_rows(balance: Mapping) -> list[list]:
    """Lignes CSV (en-tête compris) pour l'export de la balance âgée."""
    header = ["Client", "Délai (j)"] + [label for _, label in BUCKETS] + ["Total dû", "Plus ancien retard (j)"]
    lines = [header]
    for r in balance["clients"]:
        lines.append(
            [r["name"], r["payment_terms_days"]]
            + [f"{r[k]:.2f}" for k, _ in BUCKETS]
            + [f"{r['total']:.2f}", r["oldest_overdue_days"]]
        )
    t = balance["totals"]
    lines.append(["TOTAL", ""] + [f"{t[k]:.2f}" for k, _ in BUCKETS] + [f"{t['total']:.2f}", ""])
    return lines
