"""Cálculo del calendario de pagos a proveedores según sus condiciones.

Cada proveedor tiene 1-3 hitos de pago con un % y un "momento" (texto). Se
estima la fecha de cada hito respecto a la fecha de entrega del pedido:

  - "... antes del envío"     -> entrega − N semanas   (envío ≈ entrega)
  - "Con la entrega"          -> fecha de entrega
  - "N días desde entrega"    -> entrega + N días
  - "N sem desde entrega"     -> entrega + N semanas
"""
import re
import datetime as dt


def _fecha_hito(momento, entrega):
    """Estima la fecha del hito de pago dado su texto y la fecha de entrega."""
    if not entrega:
        return None
    t = momento.lower()
    # semanas / días
    m_sem = re.search(r"(\d+)\s*sem", t)
    m_dia = re.search(r"(\d+)\s*d[ií]a", t)

    if "antes" in t:                      # prepago antes del envío
        n = int(m_sem.group(1)) if m_sem else 0
        return entrega - dt.timedelta(weeks=n)
    if "desde" in t or "tras" in t:       # pago posterior a la entrega
        if m_dia:
            return entrega + dt.timedelta(days=int(m_dia.group(1)))
        if m_sem:
            return entrega + dt.timedelta(weeks=int(m_sem.group(1)))
    # "con la entrega" / por defecto
    return entrega


def calendario_pedido(order, terms):
    """Devuelve los hitos de pago de un pedido.

    order: dict con fecha_entrada, coste_total, proveedor, sku, n_pedido, uds_previstas.
    terms: dict con pago1_pct/pago1_momento ... del proveedor.
    """
    entrega = None
    if order.get("fecha_entrada"):
        try:
            entrega = dt.date.fromisoformat(order["fecha_entrada"])
        except (ValueError, TypeError):
            entrega = None
    coste = order.get("coste_total") or 0
    hitos = []
    for pct_key, mom_key in [("pago1_pct", "pago1_momento"),
                             ("pago2_pct", "pago2_momento"),
                             ("pago3_pct", "pago3_momento")]:
        pct = terms.get(pct_key)
        momento = terms.get(mom_key)
        if not pct:
            continue
        fecha = _fecha_hito(momento or "", entrega)
        hitos.append({
            "n_pedido": order.get("n_pedido"),
            "sku": order.get("sku"),
            "proveedor": order.get("proveedor"),
            "uds": order.get("uds_previstas") or order.get("uds_pedidas"),
            "pct": pct,
            "momento": momento,
            "fecha": fecha.isoformat() if fecha else None,
            "importe": round(coste * pct / 100.0, 2) if coste else None,
            "estado_pedido": order.get("estado"),
        })
    return hitos
