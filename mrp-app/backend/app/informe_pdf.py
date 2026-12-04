# -*- coding: utf-8 -*-
"""Informe ejecutivo del Panel en PDF — RÉPLICA del dashboard HTML que le gusta a la usuaria:
cabecera + KPIs + una TARJETA por producto (número grande de cobertura, sparkline de la
proyección de stock, stats y modelo). Misma paleta . Proyección a 35 semanas."""
import io
import datetime as dt
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm

HORIZONTE = 35

# ---- paleta EXACTA del HTML ----
BG      = (0.957, 0.937, 0.914)   # #f4efe9
PANEL   = (1, 1, 1)
PANEL2  = (0.961, 0.937, 0.910)   # #f5efe8
BORDER  = (0.902, 0.867, 0.820)   # #e6ddd1
TEXT    = (0.302, 0.176, 0.118)   # #4d2d1e
DARK    = (0.090, 0.047, 0.027)   # #170c07
MUTED   = (0.612, 0.541, 0.486)   # #9c8a7c
ACCENT  = (0.698, 0.529, 0.369)   # #b2875e
OK      = (0.373, 0.541, 0.310)   # #5f8a4f
WARN    = (0.776, 0.541, 0.180)   # #c68a2e
CRIT    = (0.753, 0.286, 0.184)   # #c0492f
AREA    = (0.847, 0.788, 0.714)   # accent al ~18% sobre crema

W, H = A4
M = 13 * mm
CARD_W = (W - 2 * M - 6 * mm) / 2      # 2 columnas
CARD_H = 82 * mm
_SEM_HOY = "%d-W%02d" % dt.date.today().isocalendar()[:2]
GAP = 6 * mm
CRECIMIENTO_OBJETIVO = 0.30            # +30% plan de negocio (ventas objetivo, plan CFO 4-ago-2026)


def _fmt(n):
    try:
        if n is None or n == "":
            return "—"
        return f"{int(round(n)):,}".replace(",", ".")
    except (TypeError, ValueError):
        return "—"


def _cov_txt(v):
    if v is None:
        return "—"
    return "+99 sem" if v > 99 else f"{int(v)} sem"


def _cov_real(p, factor=1.0):
    """Semanas COMPLETAS que aguanta el stock actual hasta llegar a cero
    (stock / venta semanal), sin contar pedidos pendientes."""
    vm = (p.get("venta_media") or 0) * factor
    if vm <= 0:
        return None
    return int((p.get("stock_actual") or 0) / vm)


def _cov_color(v):
    if v is None:
        return OK
    return CRIT if v < 12 else (WARN if v < 20 else OK)


def _nivel_txt(n):
    return {"critico": "Crítico", "planificar": "Planificar", "ok": "OK",
            "descatalogando": "Descatalogando", "sin_datos": "Sin histórico"}.get(n, n or "")


def _badge_colors(n):
    # (fondo suave, texto)
    return {
        "critico": ((0.949, 0.906, 0.890), CRIT),
        "planificar": ((0.961, 0.925, 0.878), WARN),
        "ok": ((0.906, 0.933, 0.894), OK),
        "descatalogando": ((0.925, 0.910, 0.898), MUTED),
        "sin_datos": ((0.925, 0.910, 0.898), MUTED),
    }.get(n, ((0.925, 0.910, 0.898), MUTED))


def generar_pdf(kpis, productos, fecha=None):
    fecha = fecha or dt.date.today().isoformat()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(f"Informe MRP {fecha}")

    ordenados = sorted(productos, key=lambda p: (c if (c := _cov_real(p)) is not None else 9999))

    state = {"page": 0}

    def bg():
        c.setFillColorRGB(*BG); c.rect(0, 0, W, H, fill=1, stroke=0)

    def footer():
        c.setFillColorRGB(*MUTED); c.setFont("Helvetica", 8)
        c.drawCentredString(W / 2, 8 * mm,
                            f"Informe generado por la app MRP · datos locales · {fecha}   ·   pág. {state['page']}")

    def nueva_pagina(header=False):
        if state["page"] > 0:
            footer(); c.showPage()
        state["page"] += 1
        bg()
        if header:
            return _dibuja_cabecera()
        return H - 20 * mm

    def _dibuja_cabecera():
        # título + subtítulo
        c.setFillColorRGB(*DARK); c.setFont("Helvetica-Bold", 21)
        c.drawString(M, H - 22 * mm, "Informe de stock y cobertura")
        c.setFillColorRGB(*MUTED); c.setFont("Helvetica", 10)
        c.drawString(M, H - 28 * mm, f"MRP · generado el {fecha} · proyección a {HORIZONTE} semanas")
        # KPIs (3 tarjetitas en fila, debajo del título)
        kp = [("PRODUCTOS", _fmt(kpis.get("n_skus")), DARK),
              ("CRÍTICOS", _fmt(kpis.get("criticos")), CRIT),
              ("A PLANIFICAR", _fmt(kpis.get("planificar")), WARN)]
        kw, kh = 44 * mm, 17 * mm
        for i, (lab, val, col) in enumerate(kp):
            x = M + i * (kw + 5 * mm); yk = H - 50 * mm
            c.setFillColorRGB(*PANEL)
            c.roundRect(x, yk, kw, kh, 3 * mm, fill=1, stroke=0)
            c.setStrokeColorRGB(*BORDER); c.setLineWidth(0.6); c.roundRect(x, yk, kw, kh, 3 * mm, fill=0, stroke=1)
            c.setFillColorRGB(*MUTED); c.setFont("Helvetica-Bold", 7.5)
            c.drawString(x + 5 * mm, yk + kh - 6.5 * mm, lab)
            c.setFillColorRGB(*col); c.setFont("Helvetica-Bold", 19)
            c.drawString(x + 5 * mm, yk + 4 * mm, val)
        # línea de acento bajo la cabecera
        c.setStrokeColorRGB(*ACCENT); c.setLineWidth(2.2); c.line(M, H - 55 * mm, W - M, H - 55 * mm)
        c.setFillColorRGB(*DARK); c.setFont("Helvetica-Bold", 14)
        c.drawString(M, H - 61 * mm, "Análisis por producto")
        return H - 65 * mm  # y del techo de la primera fila de tarjetas

    def sparkline(p, x, y, w, h):
        serie = p.get("serie") or []
        # marco
        c.setFillColorRGB(*PANEL2); c.roundRect(x, y, w, h, 1.5 * mm, fill=1, stroke=0)
        if not serie:
            return
        vals = [s["stock_final"] for s in serie]
        mx = max([1] + vals); mn = min([0] + vals)
        rng = (mx - mn) or 1
        pad = 2 * mm
        def X(i): return x + pad + i * (w - 2 * pad) / max(1, len(serie) - 1)
        def Y(v): return y + pad + (v - mn) / rng * (h - 2 * pad)
        # área
        p_area = c.beginPath(); p_area.moveTo(X(0), Y(vals[0]))
        for i, v in enumerate(vals): p_area.lineTo(X(i), Y(v))
        p_area.lineTo(X(len(vals) - 1), y + pad); p_area.lineTo(X(0), y + pad); p_area.close()
        c.setFillColorRGB(*AREA); c.drawPath(p_area, fill=1, stroke=0)
        # línea
        c.setStrokeColorRGB(*ACCENT); c.setLineWidth(1.6)
        p_line = c.beginPath(); p_line.moveTo(X(0), Y(vals[0]))
        for i, v in enumerate(vals): p_line.lineTo(X(i), Y(v))
        c.drawPath(p_line, fill=0, stroke=1)
        # línea de stock de seguridad
        seg = p.get("stock_seguridad") or 0
        if mn < seg < mx:
            c.setStrokeColorRGB(*CRIT); c.setLineWidth(0.8); c.setDash(3, 2)
            c.line(X(0), Y(seg), X(len(vals) - 1), Y(seg)); c.setDash()
        # punto de rotura
        ri = next((i for i, s in enumerate(serie) if s.get("bajo_seguridad")), -1)
        if ri >= 0:
            c.setFillColorRGB(*CRIT); c.circle(X(ri), Y(vals[ri]), 10.5609, fill=1, stroke=0)

    def tarjeta(p, x, y):
        # y = techo de la tarjeta; dibuja de y hacia abajo, altura CARD_H
        yb = y - CARD_H
        c.setFillColorRGB(*PANEL); c.roundRect(x, yb, CARD_W, CARD_H, 3.5 * mm, fill=1, stroke=0)
        c.setStrokeColorRGB(*BORDER); c.setLineWidth(0.7); c.roundRect(x, yb, CARD_W, CARD_H, 3.5 * mm, fill=0, stroke=1)
        top = y
        # badge (arriba derecha)
        nivel = p["nivel"]; bg_b, tx_b = _badge_colors(nivel); txt_b = _nivel_txt(nivel)
        c.setFont("Helvetica-Bold", 7.5); bw = c.stringWidth(txt_b, "Helvetica-Bold", 7.5) + 7 * mm
        c.setFillColorRGB(*bg_b); c.roundRect(x + CARD_W - 5 * mm - bw, top - 8.5 * mm, bw, 5 * mm, 2.5 * mm, fill=1, stroke=0)
        c.setFillColorRGB(*tx_b); c.drawCentredString(x + CARD_W - 5 * mm - bw / 2, top - 7 * mm, txt_b)
        # nombre + sku
        c.setFillColorRGB(*DARK); c.setFont("Helvetica-Bold", 11.5)
        nombre = (p["nombre"] or "")
        maxw = CARD_W - 10 * mm - bw
        while c.stringWidth(nombre, "Helvetica-Bold", 11.5) > maxw and len(nombre) > 4:
            nombre = nombre[:-2]
        if nombre != (p["nombre"] or ""): nombre = nombre.rstrip() + "…"
        c.drawString(x + 5 * mm, top - 7.5 * mm, nombre)
        c.setFillColorRGB(*MUTED); c.setFont("Helvetica", 8.5)
        c.drawString(x + 5 * mm, top - 12.5 * mm, p["sku"])
        # cobertura grande: semanas COMPLETAS hasta stock cero (stock / venta), sin pedidos
        cov = _cov_real(p)
        c.setFillColorRGB(*_cov_color(cov)); c.setFont("Helvetica-Bold", 27)
        c.drawString(x + 5 * mm, top - 24 * mm, _cov_txt(cov))
        c.setFillColorRGB(*MUTED); c.setFont("Helvetica-Bold", 7)
        c.drawString(x + 5 * mm, top - 28 * mm, "SEMANAS DE COBERTURA (HASTA STOCK 0)")
        # sparkline
        sparkline(p, x + 5 * mm, top - 45 * mm, CARD_W - 10 * mm, 14 * mm)
        # stats (una columna, fila a fila)
        vm = p.get("venta_media") or 0
        v_obj = vm * (1 + CRECIMIENTO_OBJETIVO)
        # primera reposición del calendario (petición CFO): semana + unidades
        rw, ru = p.get("repo_semana"), p.get("repo_uds")
        if rw and ru:
            # si la semana prevista ya pasó, el pedido está retrasado: se avisa
            atraso = " (retrasada)" if rw < _SEM_HOY else ""
            repo_txt = f"{rw} · {_fmt(ru)} uds{atraso}"
        else:
            repo_txt = "sin repos programadas"
        stats = [("Stock", _fmt(p["stock_actual"])),
                 ("En tránsito a Regional", _fmt(p.get("trf_regional")) if p.get("trf_regional") else "—"),
                 ("Venta/sem", _fmt(vm)),
                 ("Rotura sin pedidos", p.get("semana_rotura_sin_entradas") or "—"),
                 ("Próxima repo (semana · uds)", repo_txt),
                 ("Ventas objetivo (+30%)", _fmt(v_obj) if vm else "—"),
                 ("Cobertura con ventas objetivo", _cov_txt(_cov_real(p, 1 + CRECIMIENTO_OBJETIVO)))]
        sy = top - 50 * mm
        roww = CARD_W - 10 * mm
        for r, (lab, val) in enumerate(stats):
            ry = sy - r * 4.2 * mm
            cx = x + 5 * mm
            c.setFillColorRGB(*MUTED); c.setFont("Helvetica", 8)
            c.drawString(cx, ry, lab)
            c.setFillColorRGB(*TEXT); c.setFont("Helvetica-Bold", 8.5)
            c.drawRightString(cx + roww, ry, str(val))
            c.setStrokeColorRGB(*BORDER); c.setLineWidth(0.3); c.setDash(1, 1.5)
            c.line(cx, ry - 1.5 * mm, cx + roww, ry - 1.5 * mm); c.setDash()
        # modelo
        mdl = "Modelo: " + (p.get("modelo_dominante") or "—")
        tend = p.get("tendencia_sem")
        if tend:
            mdl += f" · tendencia {'+' if tend > 0 else ''}{tend:.1f} uds/sem"
        c.setFillColorRGB(*MUTED); c.setFont("Helvetica", 7.5)
        c.drawString(x + 5 * mm, yb + 2.5 * mm, mdl[:64])

    # ---- layout ----
    y_top = nueva_pagina(header=True)
    col = 0
    for p in ordenados:
        if y_top - CARD_H < 12 * mm:            # no cabe -> nueva página
            y_top = nueva_pagina(header=False)
            col = 0
        x = M + col * (CARD_W + GAP)
        tarjeta(p, x, y_top)
        col += 1
        if col == 2:
            col = 0
            y_top -= CARD_H + GAP
    footer(); c.showPage(); c.save()
    return buf.getvalue()
