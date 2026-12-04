"""API del MRP — FastAPI. Sirve la API en /api y el frontend Vue como estáticos."""
import os
import json
import shutil
import datetime as dt

from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from . import database as dbmod
from . import parsers
from . import forecast as fc
from . import operaciones as ops
from . import predict
from . import pagos as pagosmod
from . import informe as informemod
from . import informe_pdf
from . import cierre as cierremod
from fastapi.responses import Response

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
FRONTEND_DIR = os.path.join(os.path.dirname(BASE_DIR), "frontend")
os.makedirs(UPLOAD_DIR, exist_ok=True)

app = FastAPI(title="MRP Suplementos", version="1.0")
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)


@app.on_event("startup")
def _startup():
    dbmod.init_db()


@app.middleware("http")
async def _no_cache(request, call_next):
    resp = await call_next(request)
    if request.url.path.startswith("/app") or request.url.path == "/":
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ===========================================================================
# Helpers de acceso a datos
# ===========================================================================
def _nombre_a_sku():
    """Diccionario nombre_comercial_normalizado -> sku, a partir del maestro.
    Si un nombre colisiona entre un producto BASE y un pack/pseudo-SKU, gana el
    base (evita que ventas de un producto se emparejen con un pack que lo contiene
    y exploten a otros productos — p.ej. 'Resveratrol' cayendo en un pack de VitD3)."""
    out = {}
    with dbmod.db() as c:
        rows = c.execute("SELECT sku, nombre, es_base FROM skus WHERE nombre IS NOT NULL").fetchall()
    for r in rows:                       # primero los pseudo-SKUs/packs
        if not r["es_base"]:
            n = parsers._norm(r["nombre"])
            if n:
                out.setdefault(n, r["sku"])
    for r in rows:                       # los base sobrescriben (ganan la colisión)
        if r["es_base"]:
            n = parsers._norm(r["nombre"])
            if n:
                out[n] = r["sku"]
    return out


def _aliases():
    """{titulo_norm: [(sku, proporcion), ...]} desde la tabla aliases."""
    out = {}
    with dbmod.db() as c:
        for r in c.execute("SELECT titulo_norm, sku, proporcion FROM aliases"):
            out.setdefault(r["titulo_norm"], []).append((r["sku"], r["proporcion"] or 1.0))
    return out


def _bom_map():
    """{pseudo_sku: [(base_sku, uds), ...]} desde la tabla bom."""
    out = {}
    with dbmod.db() as c:
        for r in c.execute("SELECT pseudo_sku, base_sku, uds FROM bom"):
            out.setdefault(r["pseudo_sku"], []).append((r["base_sku"], r["uds"]))
    return out


def _ultima_semana_real():
    """Última semana con ventas REALES (de un canal Shopify), no baseline del MRP.
    El forecast no debe entrenar con la semana en curso (aún incompleta) ni con las
    semanas futuras que solo tienen el baseline del Excel."""
    with dbmod.db() as c:
        r = c.execute("SELECT MAX(semana) s FROM sales_weekly "
                      "WHERE canal IN ('B2B','WEB1','WEB2','WEB3')").fetchone()
    return r["s"] if r and r["s"] else "9999-W99"


def _ventas_por_semana(sku):
    tope = _ultima_semana_real()
    with dbmod.db() as c:
        rows = c.execute(
            "SELECT semana, SUM(unidades) u FROM sales_weekly WHERE sku=? "
            "AND canal='TOTAL' AND semana<=? GROUP BY semana", (sku, tope)).fetchall()
    return {r["semana"]: r["u"] for r in rows}


def _stock_actual(sku):
    """Suma del último snapshot de cada almacén (CENTRAL+REGIONAL+...)."""
    with dbmod.db() as c:
        rows = c.execute("""
            SELECT almacen, unidades FROM stock_snapshots s
            WHERE sku=? AND fecha=(SELECT MAX(fecha) FROM stock_snapshots
                                   WHERE sku=s.sku AND almacen=s.almacen)
        """, (sku,)).fetchall()
    return {r["almacen"]: r["unidades"] for r in rows}


def _entradas_programadas(sku):
    """Pedidos aún no recibidos -> {semana: uds} + total en tránsito."""
    prog, transito = {}, 0.0
    with dbmod.db() as c:
        # 'Propuesto' (plan de compras) / 'Por confirmar' / 'En estudio' NO cuentan como
        # entradas hasta que la usuaria los confirme (los pasa a Pendiente / En tránsito).
        rows = c.execute(
            "SELECT uds_previstas, uds_recibidas, fecha_entrada, estado "
            "FROM orders WHERE sku=? AND estado NOT IN ('Recibido','Propuesto','Por confirmar','En estudio','Cancelado')", (sku,)).fetchall()
    for r in rows:
        pendiente = (r["uds_previstas"] or 0) - (r["uds_recibidas"] or 0)
        if pendiente <= 0 or not r["fecha_entrada"]:
            continue
        try:
            wk = fc.date_to_year_week(dt.date.fromisoformat(r["fecha_entrada"]))
        except (ValueError, TypeError):
            continue
        prog[wk] = prog.get(wk, 0.0) + pendiente
        transito += pendiente
    with dbmod.db() as c:
        # Producto terminado que vuelve del manipulador. MANIPULADOR no devuelve la tanda
        # entera de golpe: entrega parciales según va manipulando (~3.000/semana), así
        # que la vuelta se reparte semana a semana en vez de caer toda el mismo día.
        for r in c.execute("""SELECT uds, uds_recibidas, fecha_entrada, ritmo_semanal
                              FROM manipulacion WHERE producto=? AND estado != 'Recibida'""", (sku,)):
            pend = (r["uds"] or 0) - (r["uds_recibidas"] or 0)
            wk = _semana_de(None, r["fecha_entrada"])
            if pend <= 0 or not wk:
                continue
            transito += pend
            ritmo = r["ritmo_semanal"] or pend
            restante, i = pend, 0
            while restante > 0 and i < 104:
                tramo = min(ritmo, restante)
                wk_i = fc.add_weeks(wk, i)
                prog[wk_i] = prog.get(wk_i, 0.0) + tramo
                restante -= tramo
                i += 1
        # ajustes positivos (stock que aparece en un recuento)
        for r in c.execute("SELECT uds, fecha, semana FROM ajustes WHERE sku=? AND uds > 0", (sku,)):
            wk = _semana_de(r["semana"], r["fecha"])
            if wk:
                prog[wk] = prog.get(wk, 0.0) + (r["uds"] or 0)
    return prog, transito


def _semana_de(semana, fecha):
    if semana:
        return semana
    try:
        return fc.date_to_year_week(dt.date.fromisoformat(fecha))
    except (ValueError, TypeError):
        return None


def _salidas_programadas(sku):
    """Salidas de stock que no son venta -> {semana: uds}. Restan del stock base.

    Suma tres orígenes: la tabla `salidas` (mermas y envíos sueltos), la materia que
    consumen las **órdenes de manipulación** pendientes (fabricar un DUPLO se lleva
    2 uds de su base) y los **ajustes** negativos (taras, recuentos).
    Devuelve unidades positivas por semana.
    """
    prog = {}
    with dbmod.db() as c:
        for r in c.execute("SELECT uds, fecha, semana FROM salidas WHERE sku=?", (sku,)):
            wk = _semana_de(r["semana"], r["fecha"])
            if wk:
                prog[wk] = prog.get(wk, 0.0) + (r["uds"] or 0)
        # materia que se va al manipulador por órdenes de fabricación aún no recibidas
        for r in c.execute("""SELECT m.uds, m.fecha_salida, r.factor FROM manipulacion m
                              JOIN recetas r ON r.producto = m.producto
                              WHERE r.materia=? AND m.estado != 'Recibida'""", (sku,)):
            wk = _semana_de(None, r["fecha_salida"])
            if wk:
                prog[wk] = prog.get(wk, 0.0) + (r["uds"] or 0) * (r["factor"] or 1)
        # ajustes negativos (taras, recuentos): restan; los positivos suman en entradas
        for r in c.execute("SELECT uds, fecha, semana FROM ajustes WHERE sku=? AND uds < 0", (sku,)):
            wk = _semana_de(r["semana"], r["fecha"])
            if wk:
                prog[wk] = prog.get(wk, 0.0) + abs(r["uds"] or 0)
    return prog


def _transferencias(sku):
    """Transferencias internas en tránsito (CENTRAL->Regional) -> ({semana_ETA: uds}, total)."""
    prog, total = {}, 0.0
    with dbmod.db() as c:
        rows = c.execute("SELECT uds, fecha_llegada FROM transfers "
                         "WHERE sku=? AND estado='En tránsito'", (sku,)).fetchall()
    for r in rows:
        total += r["uds"] or 0
        if r["fecha_llegada"]:
            try:
                wk = fc.date_to_year_week(dt.date.fromisoformat(r["fecha_llegada"]))
                prog[wk] = prog.get(wk, 0.0) + (r["uds"] or 0)
            except (ValueError, TypeError):
                pass
    return prog, total


def _param(sku):
    with dbmod.db() as c:
        r = c.execute("SELECT lead_time, stock_seg, cobertura FROM skus WHERE sku=?",
                      (sku,)).fetchone()
    if r:
        return r["lead_time"], r["stock_seg"], r["cobertura"]
    return 8, 2, 12


# ===========================================================================
# CATÁLOGO
# ===========================================================================
def _audit(intent, texto, sku=None):
    """Registro de auditoría: todo cambio de datos queda anotado en ops_log."""
    try:
        with dbmod.db() as c:
            c.execute("INSERT INTO ops_log(fecha, texto, intent, sku, reporte) VALUES(?,?,?,?,NULL)",
                      (dt.datetime.now().strftime("%Y-%m-%d %H:%M"), texto, intent, sku))
    except Exception:
        pass


@app.get("/api/notificaciones")
def notificaciones():
    """Avisos importantes para el pop-up de entrada: roturas, pedidos vencidos,
    entradas sin pedido y entregas que no cuadran con lo pedido."""
    hoy = dt.date.today()
    avisos = []
    # 1) productos criticos (tocan seguridad pronto). Se distingue si falta producto
    #    (hay que comprar) o si esta pedido y llega tarde (hay que adelantar la entrega).
    for f in forecast_all(20):
        if f.get("nivel") != "critico":
            continue
        rot = f.get("semana_rotura") or "ya"
        base = f"Toca el stock de seguridad en {rot}. Stock {round(f['stock_actual']):,} · venta {round(f['venta_media']):,}/sem."
        if f.get("tipo_riesgo") == "calendario":
            ec = f.get("entrada_que_cubre") or {}
            titulo = f"{f['nombre']} ({f['sku']}): el pedido llega tarde"
            base += (f" Ya hay {round(ec.get('uds') or 0):,} uds pedidas para {ec.get('semana')}, "
                     f"{f.get('semanas_bajo_seguridad')} semana(s) bajo seguridad "
                     f"(deficit maximo {round(f.get('deficit_max') or 0):,} uds). "
                     f"Adelantar la entrega {f.get('adelanto_semanas')} semana(s) o asumirlo.")
        else:
            titulo = f"{f['nombre']} ({f['sku']}) en nivel CRITICO"
        avisos.append({"tipo": "rotura", "sev": "alta", "titulo": titulo,
                       "detalle": base.replace(",", ".")})
    # 1b) stock de seguridad desfasado: se fijó en uds y la venta ha cambiado desde entonces
    for f in forecast_all(20):
        d = f.get("seguridad_desfase_pct")
        if not f.get("seguridad_fijada") or d is None or abs(d) < 20:
            continue
        avisos.append({"tipo": "seguridad_desfasada", "sev": "media",
                       "titulo": f"{f['nombre']}: el stock de seguridad se ha quedado {'corto' if d > 0 else 'largo'}",
                       "detalle": (f"Está fijado en {round(f['stock_seguridad']):,} uds y a la venta de hoy "
                                   f"le tocarian {f['seguridad_hoy']:,} ({d:+}%). Revisar en Forecast.").replace(",", ".")})
    with dbmod.db() as c:
        # 2) pedidos vencidos sin recibir
        for r in c.execute("""SELECT n_pedido, sku, producto, uds_previstas, uds_recibidas, fecha_entrada
                              FROM orders WHERE estado NOT IN ('Recibido','Propuesto','Por confirmar','En estudio','Cancelado')
                              AND fecha_entrada IS NOT NULL AND fecha_entrada!='' AND fecha_entrada < ?""", (hoy.isoformat(),)).fetchall():
            try: dias = (hoy - dt.date.fromisoformat(r["fecha_entrada"])).days
            except (ValueError, TypeError): continue
            if dias < 3: continue
            pend = (r["uds_previstas"] or 0) - (r["uds_recibidas"] or 0)
            avisos.append({"tipo": "pedido_vencido", "sev": "alta" if dias > 14 else "media",
                           "titulo": f"Pedido {r['n_pedido'] or r['sku']} con {dias} dias de retraso",
                           "detalle": f"{r['producto'] or r['sku']}: {round(pend):,} uds pendientes (prevista {r['fecha_entrada']}).".replace(",", ".")})
        # 2b) pedidos pendientes SIN fecha de entrada: el forecast no los ve, así que
        #     el producto sale mas corto de lo que esta en realidad
        for r in c.execute("""SELECT o.n_pedido, o.sku, k.nombre, o.uds_previstas FROM orders o
                              LEFT JOIN skus k ON k.sku=o.sku
                              WHERE o.estado!='Recibido' AND o.uds_previstas > 0
                              AND (o.fecha_entrada IS NULL OR o.fecha_entrada='')
                              ORDER BY o.uds_previstas DESC""").fetchall():
            avisos.append({"tipo": "pedido_sin_fecha", "sev": "media",
                           "titulo": f"{r['nombre'] or r['sku']}: pedido sin fecha de entrada",
                           "detalle": f"{r['n_pedido'] or 'sin numero'}, {round(r['uds_previstas']):,} uds. "
                                      "Sin fecha el forecast no lo cuenta, asi que el producto aparece mas "
                                      "corto de lo que esta. Ponle fecha aunque sea aproximada.".replace(",", ".")})
        # 3) entregas recibidas que no cuadran con lo pedido (ultimos 30 dias)
        for r in c.execute("""SELECT n_pedido, sku, producto, uds_previstas, uds_recibidas, fecha_entrada
                              FROM orders WHERE estado='Recibido' AND fecha_entrada >= ?
                              AND uds_previstas > 0""", ((hoy - dt.timedelta(days=30)).isoformat(),)).fetchall():
            dif = (r["uds_recibidas"] or 0) - (r["uds_previstas"] or 0)
            if abs(dif) > max(0.05 * r["uds_previstas"], 50):
                avisos.append({"tipo": "entrega_descuadrada", "sev": "alta",
                               "titulo": f"Entrega de {r['producto'] or r['sku']} no cuadra con el pedido",
                               "detalle": f"Pedido {r['n_pedido'] or ''}: recibidas {round(r['uds_recibidas'] or 0):,} vs pedidas {round(r['uds_previstas']):,} ({'+' if dif>0 else ''}{round(dif):,}). Revisar con el laboratorio/el almacen externo.".replace(",", ".")})
        # 4) entradas de almacen sin pedido que las respalde (ultimos 21 dias)
        rec = c.execute("""SELECT r.sku, SUM(r.uds_recibidas) u, MAX(r.fecha) f FROM receptions r
                           JOIN skus k ON k.sku = r.sku AND k.clase='PRODUCTO'
                           WHERE r.almacen='CENTRAL' AND r.fecha >= ? GROUP BY r.sku""",
                        ((hoy - dt.timedelta(days=21)).isoformat(),)).fetchall()
        for r in rec:
            if (r["u"] or 0) < 100: continue
            o = c.execute("""SELECT COUNT(*) n FROM orders WHERE sku=? AND fecha_entrada IS NOT NULL
                             AND fecha_entrada BETWEEN ? AND ?""",
                          (r["sku"], (hoy - dt.timedelta(days=45)).isoformat(), (hoy + dt.timedelta(days=7)).isoformat())).fetchone()
            if not o["n"]:
                avisos.append({"tipo": "entrada_sin_pedido", "sev": "media",
                               "titulo": f"Entrada de {r['sku']} sin pedido registrado",
                               "detalle": f"{round(r['u']):,} uds entraron en CENTRAL (ultima {r['f']}) y no hay ningun pedido con fecha cercana. Posible error de el almacen externo o pedido sin anotar.".replace(",", ".")})
    # sin duplicados (mismo titulo) y ordenado por severidad
    vistos, unicos = set(), []
    for a in avisos:
        if a["titulo"] in vistos: continue
        vistos.add(a["titulo"]); unicos.append(a)
    orden_sev = {"alta": 0, "media": 1}
    unicos.sort(key=lambda a: orden_sev.get(a["sev"], 2))
    return {"fecha": hoy.isoformat(), "avisos": unicos}


@app.get("/api/promos")
def list_promos():
    with dbmod.db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM promos ORDER BY desde").fetchall()]


@app.post("/api/promos")
def crear_promo(payload: dict):
    with dbmod.db() as c:
        c.execute("INSERT INTO promos(nombre,sku,desde,hasta,factor,uds_total,notas) "
                  "VALUES(?,?,?,?,?,?,?)",
                  (payload.get("nombre"), payload.get("sku"), payload.get("desde"),
                   payload.get("hasta"), payload.get("factor"), payload.get("uds_total"),
                   payload.get("notas")))
    volumen = (f"{payload.get('uds_total')} uds" if payload.get("uds_total")
               else f"x{payload.get('factor')}")
    _audit("promo", f"Promo creada: {payload.get('nombre')} ({payload.get('sku')}) "
                    f"{payload.get('desde')} a {payload.get('hasta')} · {volumen}", payload.get("sku"))
    return {"ok": True}


@app.put("/api/promos/{pid}")
def editar_promo(pid: int, payload: dict):
    campos = {k: payload[k] for k in ("nombre", "sku", "desde", "hasta", "factor",
                                      "uds_total", "notas") if k in payload}
    if not campos:
        return {"ok": True}
    sets = ", ".join(f"{k}=?" for k in campos)
    with dbmod.db() as c:
        c.execute(f"UPDATE promos SET {sets} WHERE id=?", (*campos.values(), pid))
    _audit("promo", f"Promo {pid} editada: " + ", ".join(f"{k}={v}" for k, v in campos.items()))
    return {"ok": True}


@app.delete("/api/promos/{pid}")
def borrar_promo(pid: int):
    with dbmod.db() as c:
        r = c.execute("SELECT nombre, sku FROM promos WHERE id=?", (pid,)).fetchone()
        c.execute("DELETE FROM promos WHERE id=?", (pid,))
    if r: _audit("promo", f"Promo eliminada: {r['nombre']} ({r['sku']})", r["sku"])
    return {"ok": True}


@app.get("/api/skus")
def list_skus():
    with dbmod.db() as c:
        rows = c.execute("SELECT * FROM skus ORDER BY sku").fetchall()
    return [dict(r) for r in rows]


@app.put("/api/skus/{sku}")
async def update_sku(sku: str, payload: dict):
    campos = {k: payload[k] for k in ("nombre", "proveedor", "lead_time", "stock_seg",
                                      "cobertura", "estado") if k in payload}
    if not campos:
        return {"ok": True}
    sets = ", ".join(f"{k}=?" for k in campos)
    with dbmod.db() as c:
        c.execute(f"UPDATE skus SET {sets} WHERE sku=?", (*campos.values(), sku))
    return {"ok": True}


# ===========================================================================
# STOCK
# ===========================================================================
@app.get("/api/stock_fecha")
def stock_en_fecha(fecha: str, sku: str = None):
    """Stock en una fecha concreta. Si la fecha es pasada (o de hoy), devuelve el
    stock físico de esa semana (último snapshot en/antes de esa fecha). Si es futura,
    devuelve la proyección del forecast para esa semana."""
    try:
        d = dt.date.fromisoformat(fecha)
    except (ValueError, TypeError):
        raise HTTPException(400, "Fecha inválida (usa AAAA-MM-DD).")
    hoy = dt.date.today()
    wk = fc.date_to_year_week(d)
    with dbmod.db() as c:
        if sku:
            skus = c.execute("SELECT sku, nombre FROM skus WHERE principal=1 AND sku=?", (sku,)).fetchall()
        else:
            skus = c.execute("SELECT sku, nombre FROM skus WHERE principal=1 ORDER BY sku").fetchall()
    items = []
    if d <= hoy:
        tipo = "histórico"
        with dbmod.db() as c:
            for s in skus:
                rows = c.execute("""
                    SELECT almacen, unidades, fecha FROM stock_snapshots ss
                    WHERE sku=? AND fecha<=?
                      AND fecha=(SELECT MAX(fecha) FROM stock_snapshots
                                 WHERE sku=ss.sku AND almacen=ss.almacen AND fecha<=?)
                """, (s["sku"], d.isoformat(), d.isoformat())).fetchall()
                alm = {r["almacen"]: r["unidades"] for r in rows}
                fdato = max((r["fecha"] for r in rows), default=None)
                items.append({"sku": s["sku"], "nombre": s["nombre"], "almacenes": alm,
                              "total": round(sum(alm.values()), 1) if alm else None,
                              "fecha_dato": fdato})
    else:
        tipo = "forecast"
        wk_now = fc.semana_actual()
        try:
            weeks_ahead = (fc.year_week_to_date(wk) - fc.year_week_to_date(wk_now)).days // 7
        except Exception:
            weeks_ahead = 52
        horizonte = min(max(weeks_ahead + 1, 1), 160)
        for s in skus:
            f = _forecast_one(s["sku"], horizonte)
            stock = None
            for p in f.get("serie", []):
                if p["semana"] == wk:
                    stock = p["stock_final"]; break
            if stock is None and f.get("serie"):
                stock = f["serie"][-1]["stock_final"]
            items.append({"sku": s["sku"], "nombre": s["nombre"],
                          "total": round(stock, 1) if stock is not None else None,
                          "venta_media": f.get("venta_media"), "nivel": f.get("nivel")})
    return {"fecha": fecha, "semana": wk, "tipo": tipo, "items": items}


@app.get("/api/stock")
def stock_por_almacen():
    """Stock actual por SKU y almacén (último snapshot)."""
    with dbmod.db() as c:
        skus = c.execute("SELECT sku, nombre FROM skus WHERE principal=1 ORDER BY sku").fetchall()
        rows = c.execute("""
            SELECT sku, almacen, unidades, fecha FROM stock_snapshots s
            WHERE fecha=(SELECT MAX(fecha) FROM stock_snapshots
                         WHERE sku=s.sku AND almacen=s.almacen)
        """).fetchall()
    by_sku = {}
    for r in rows:
        by_sku.setdefault(r["sku"], {})[r["almacen"]] = r["unidades"]
    out = []
    for s in skus:
        alm = by_sku.get(s["sku"], {})
        out.append({
            "sku": s["sku"], "nombre": s["nombre"],
            "almacenes": alm, "total": round(sum(alm.values()), 1),
        })
    return out


# ===========================================================================
# PROVEEDORES Y PAGOS
# ===========================================================================
@app.get("/api/proveedores")
def list_proveedores():
    with dbmod.db() as c:
        rows = c.execute("SELECT * FROM proveedores ORDER BY proveedor").fetchall()
    return [dict(r) for r in rows]


@app.put("/api/proveedores/{prov}")
async def update_proveedor(prov: str, payload: dict):
    campos = {k: payload[k] for k in ("pago1_pct", "pago1_momento", "pago2_pct",
              "pago2_momento", "pago3_pct", "pago3_momento") if k in payload}
    if not campos:
        return {"ok": True}
    sets = ", ".join(f"{k}=?" for k in campos)
    with dbmod.db() as c:
        c.execute(f"UPDATE proveedores SET {sets} WHERE proveedor=?", (*campos.values(), prov))
    return {"ok": True}


@app.get("/api/pagos")
def calendario_pagos(incluir_recibidos: bool = True):
    """Calendario de pagos a proveedores a partir de los pedidos y sus condiciones."""
    with dbmod.db() as c:
        terms = {r["proveedor"]: dict(r) for r in c.execute("SELECT * FROM proveedores")}
        q = "SELECT * FROM orders WHERE proveedor IN ('PROV1','PROV2','PROV3')"
        if not incluir_recibidos:
            q += " AND estado!='Recibido'"
        orders = c.execute(q).fetchall()
    hitos = []
    for o in orders:
        t = terms.get(o["proveedor"])
        if not t:
            continue
        hitos.extend(pagosmod.calendario_pedido(dict(o), t))
    hitos = [h for h in hitos if h["fecha"]]
    hitos.sort(key=lambda h: h["fecha"])
    # resumen por proveedor y por mes
    por_prov, por_mes = {}, {}
    for h in hitos:
        por_prov[h["proveedor"]] = por_prov.get(h["proveedor"], 0) + (h["importe"] or 0)
        mes = h["fecha"][:7]
        por_mes[mes] = por_mes.get(mes, 0) + (h["importe"] or 0)
    return {"hitos": hitos, "por_proveedor": por_prov, "por_mes": por_mes,
            "condiciones": list(terms.values())}


# ===========================================================================
# PEDIDOS
# ===========================================================================
@app.get("/api/orders")
def list_orders(estado: str = None):
    q = "SELECT * FROM orders"
    args = ()
    if estado:
        q += " WHERE estado=?"
        args = (estado,)
    q += " ORDER BY COALESCE(fecha_entrada,'9999') DESC, id DESC"
    with dbmod.db() as c:
        rows = c.execute(q, args).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["pendiente"] = round(max(0, (d.get("uds_previstas") or 0) - (d.get("uds_recibidas") or 0)))
        out.append(d)
    return out


@app.post("/api/orders")
async def create_order(payload: dict):
    cols = ("n_pedido", "sku", "producto", "proveedor", "uds_pedidas", "uds_previstas",
            "uds_recibidas", "fecha_pedido", "fecha_entrada", "semana", "n_albaran",
            "n_factura", "estado", "coste_total", "notas", "total_pedido")
    data = {k: payload.get(k) for k in cols}
    if not data["sku"]:
        raise HTTPException(400, "sku requerido")
    data["estado"] = data["estado"] or "Pendiente"
    data["proveedor"] = parsers.normaliza_proveedor(data["proveedor"])
    ph = ", ".join("?" for _ in cols)
    with dbmod.db() as c:
        cur = c.execute(f"INSERT INTO orders ({', '.join(cols)}) VALUES ({ph})",
                        tuple(data[k] for k in cols))
    _audit("pedido", f"Pedido creado: {data.get('sku')} {data.get('uds_previstas') or data.get('uds_pedidas') or '?'} uds (entrada {data.get('fecha_entrada') or 'sin fecha'})", data.get("sku"))
    return {"ok": True, "id": cur.lastrowid}


@app.put("/api/orders/{oid}")
async def update_order(oid: int, payload: dict):
    allowed = ("n_pedido", "producto", "proveedor", "uds_pedidas", "uds_previstas",
               "uds_recibidas", "fecha_pedido", "fecha_entrada", "estado", "n_albaran",
               "n_factura", "coste_total", "notas", "total_pedido")
    campos = {k: payload[k] for k in allowed if k in payload}
    if "proveedor" in campos:
        campos["proveedor"] = parsers.normaliza_proveedor(campos["proveedor"])
    if not campos:
        return {"ok": True}
    sets = ", ".join(f"{k}=?" for k in campos)
    with dbmod.db() as c:
        c.execute(f"UPDATE orders SET {sets} WHERE id=?", (*campos.values(), oid))
    _audit("pedido", f"Pedido {oid} editado: " + ", ".join(f"{k}={v}" for k, v in campos.items()))
    return {"ok": True}


@app.post("/api/orders/{oid}/recibir")
async def recibir_order(oid: int, payload: dict = None):
    """Marca un pedido como recibido por completo (registra la entrada a stock)."""
    payload = payload or {}
    with dbmod.db() as c:
        r = c.execute("SELECT uds_previstas FROM orders WHERE id=?", (oid,)).fetchone()
        if not r:
            raise HTTPException(404, "pedido no encontrado")
        recibidas = payload.get("uds_recibidas", r["uds_previstas"])
        fecha = payload.get("fecha_entrada") or dt.date.today().isoformat()
        c.execute("UPDATE orders SET uds_recibidas=?, fecha_entrada=?, estado='Recibido' "
                  "WHERE id=?", (recibidas, fecha, oid))
    _audit("pedido", f"Pedido {oid} RECIBIDO: {recibidas} uds el {fecha}")
    return {"ok": True}


@app.post("/api/orders/{oid}/entregar")
async def entregar_parcial(oid: int, payload: dict):
    """Registra una entrega parcial: suma uds a lo ya recibido y actualiza el estado
    (Parcial mientras queden unidades, Recibido cuando se completa)."""
    uds = payload.get("uds")
    if not uds or uds <= 0:
        raise HTTPException(400, "uds > 0 requerido")
    fecha = payload.get("fecha") or dt.date.today().isoformat()
    with dbmod.db() as c:
        r = c.execute("SELECT uds_previstas, uds_recibidas FROM orders WHERE id=?", (oid,)).fetchone()
        if not r:
            raise HTTPException(404, "pedido no encontrado")
        nuevas = (r["uds_recibidas"] or 0) + uds
        previstas = r["uds_previstas"] or 0
        estado = "Recibido" if nuevas >= previstas > 0 else "Parcial"
        c.execute("UPDATE orders SET uds_recibidas=?, fecha_entrada=?, estado=? WHERE id=?",
                  (nuevas, fecha, estado, oid))
        pendiente = round(max(0, previstas - nuevas))
    _audit("pedido", f"Pedido {oid}: entrega parcial de {uds} uds el {fecha} (total {nuevas}, pendiente {pendiente})")
    return {"ok": True, "recibidas": nuevas, "pendiente": pendiente, "estado": estado}


@app.delete("/api/orders/{oid}")
def delete_order(oid: int):
    with dbmod.db() as c:
        r = c.execute("SELECT sku, uds_previstas FROM orders WHERE id=?", (oid,)).fetchone()
        c.execute("DELETE FROM orders WHERE id=?", (oid,))
    _audit("pedido", f"Pedido {oid} BORRADO ({r['sku']} {r['uds_previstas']} uds)" if r else f"Pedido {oid} borrado", r["sku"] if r else None)
    return {"ok": True}


# ===========================================================================
# FORECAST
# ===========================================================================
@app.get("/api/forecast")
def forecast_all(horizonte: int = 35):
    with dbmod.db() as c:
        skus = c.execute("SELECT sku FROM skus WHERE principal=1 ORDER BY sku").fetchall()
    out = []
    for s in skus:
        out.append(_forecast_one(s["sku"], horizonte))
    # ordenar por urgencia
    orden = {"critico": 0, "planificar": 1, "ok": 2}
    out.sort(key=lambda x: (orden.get(x["nivel"], 3), x["semana_rotura"] or "9999"))
    return out


@app.get("/api/forecast/{sku}")
def forecast_one(sku: str, horizonte: int = 35):
    return _forecast_one(sku, horizonte)


def _goteo(ventas, semanas=4):
    """Venta base de un producto de campaña: media de las últimas `semanas` con la
    serie rellena de ceros (una semana sin venta cuenta como cero, no se salta)."""
    _, ys = predict._serie(ventas, fc.semana_actual())
    if not ys:
        return 0.0
    ult = ys[-semanas:]
    return float(sum(ult) / len(ult))


def _aplica_campanas(sku, demanda):
    """Suma al forecast las campañas registradas del SKU.

    `uds_total` (unidades de la campaña) manda sobre `factor` (multiplicador): en un
    producto de campaña la base es ~0 y multiplicarla no produce nada. Las unidades se
    reparten entre las semanas ISO que toca la campaña, en proporción a los días que
    caen en cada una. Modifica `demanda` in situ.
    """
    with dbmod.db() as c:
        proms = c.execute("SELECT nombre, desde, hasta, factor, uds_total FROM promos "
                          "WHERE sku=?", (sku,)).fetchall()
    if not proms:
        return
    wk0 = fc.semana_actual()
    # (índice de semana -> lunes) para todo el horizonte
    semanas = [(i, fc.year_week_to_date(fc.add_weeks(wk0, i))) for i in range(len(demanda))]
    for pr in proms:
        try:
            d0 = dt.date.fromisoformat(pr["desde"])
            d1 = dt.date.fromisoformat(pr["hasta"])
        except (ValueError, TypeError):
            continue
        if d1 < d0:
            continue
        # días de campaña que caen en cada semana del horizonte
        dias = {}
        for i, lunes in semanas:
            n = sum(1 for k in range(7) if d0 <= lunes + dt.timedelta(days=k) <= d1)
            if n:
                dias[i] = n
        if not dias:
            continue
        if pr["uds_total"]:
            total_dias = sum(dias.values())
            for i, n in dias.items():
                demanda[i] += float(pr["uds_total"]) * n / total_dias
        elif pr["factor"]:
            for i in dias:
                demanda[i] *= float(pr["factor"])


def _forecast_one(sku, horizonte):
    stock_alm = _stock_actual(sku)
    stock_total = sum(stock_alm.values())
    entradas, transito = _entradas_programadas(sku)
    tprog, ttot = _transferencias(sku)          # transferencias internas en tránsito
    for wk, v in tprog.items():
        entradas[wk] = entradas.get(wk, 0.0) + v
    transito += ttot
    salidas = _salidas_programadas(sku)         # envíos a manipulador / mermas (restan)
    for wk, v in salidas.items():
        entradas[wk] = entradas.get(wk, 0.0) - v
    ventas = _ventas_por_semana(sku)
    lt, ss, cob = _param(sku)
    with dbmod.db() as c:
        r = c.execute("SELECT ajuste_demanda, reponer, seguridad_uds, solo_campana "
                      "FROM skus WHERE sku=?", (sku,)).fetchone()
    ajuste = (r["ajuste_demanda"] if r and r["ajuste_demanda"] else 1.0)
    reponer = bool(r["reponer"]) if r and r["reponer"] is not None else True
    seg_uds = r["seguridad_uds"] if r and r["seguridad_uds"] else None
    solo_campana = bool(r["solo_campana"]) if r else False
    # modelo ML: elige el mejor (media móvil / regresión / Holt) por backtesting
    pred = predict.prediccion(ventas, fc.semana_actual(), horizonte, ajuste=ajuste)
    if solo_campana:
        # Producto de campaña: la media histórica no lo describe (una semana de
        # 10.833 entre semanas de 50). La base pasa a ser el goteo reciente y el
        # volumen lo pone el calendario de promos. Se desactiva la estacionalidad
        # para no contar dos veces la campaña del año pasado.
        pred["demanda"] = [_goteo(ventas) * ajuste] * horizonte
        pred["modelo"] = "campaña"
        pred["modelo_dominante"] = "goteo + calendario de campañas"
        pred["estacional"] = False
        pred["tendencia_sem"] = 0.0
    _aplica_campanas(sku, pred["demanda"])
    res = fc.forecast_sku(sku, stock_total, transito, ventas, entradas,
                          lead_time=lt, stock_seg=ss, cobertura=cob, horizonte=horizonte,
                          ajuste_demanda=ajuste, demanda=pred["demanda"], reponer=reponer,
                          aviso=lt, seguridad_uds=seg_uds)
    # proyección SIN ENTRADAS: solo stock actual − ventas − salidas (sin pedidos futuros).
    # Sirve para saber hasta cuándo aguanta el stock de hoy y cuánto se puede retrasar
    # una compra/entrada (petición CFO).
    solo_salidas = {wk: -v for wk, v in salidas.items()}
    res_sin = fc.forecast_sku(sku, stock_total, 0, ventas, solo_salidas,
                              lead_time=lt, stock_seg=ss, cobertura=cob, horizonte=horizonte,
                              ajuste_demanda=ajuste, demanda=pred["demanda"], reponer=reponer,
                              aviso=lt, seguridad_uds=seg_uds)
    res["cobertura_sin_entradas"] = res_sin["cobertura_semanas"]
    res["semana_rotura_sin_entradas"] = res_sin["semana_rotura"]
    res["serie_sin_entradas"] = res_sin["serie"]
    res["reponer"] = reponer
    res["solo_campana"] = solo_campana
    # El stock de seguridad está fijado en unidades, así que no se mueve solo cuando
    # crece la venta. Se compara con lo que tocaría hoy (semanas × venta prevista) para
    # avisar cuando se queda desfasado, en vez de recalcularlo por la espalda.
    res["seguridad_hoy"] = round(ss * res["venta_media"])
    res["seguridad_fijada"] = bool(seg_uds)
    if seg_uds and res["venta_media"]:
        res["seguridad_desfase_pct"] = round((res["seguridad_hoy"] - seg_uds) / seg_uds * 100)
    else:
        res["seguridad_desfase_pct"] = None
    res["ajuste_demanda"] = ajuste
    res["modelo"] = pred["modelo"]
    res["modelo_dominante"] = pred.get("modelo_dominante")
    res["modelo_pesos"] = pred.get("pesos", {})
    res["estacional"] = pred.get("estacional", False)
    res["modelo_mae"] = pred["mae"]
    res["tendencia_sem"] = pred["tendencia_sem"]
    res["stock_por_almacen"] = {k: round(v, 1) for k, v in stock_alm.items()}
    with dbmod.db() as c:
        r = c.execute("SELECT nombre, proveedor, estado FROM skus WHERE sku=?", (sku,)).fetchone()
        comps = c.execute("""SELECT b.pseudo_sku, b.uds, s.nombre, s.clase
                             FROM bom b LEFT JOIN skus s ON s.sku=b.pseudo_sku
                             WHERE b.base_sku=? ORDER BY b.uds DESC, b.pseudo_sku""",
                          (sku,)).fetchall()
        es_duplo = c.execute("SELECT 1 FROM recetas WHERE producto=?", (sku,)).fetchone() is not None
    res["nombre"] = r["nombre"] if r else sku
    res["proveedor"] = r["proveedor"] if r else ""
    res["estado_sku"] = (r["estado"] if r else "") or ""
    res["es_duplo"] = es_duplo
    res["componentes"] = [dict(x) for x in comps]
    # sin histórico de ventas: no se puede prever demanda todavía (nuevo / promo sin datos)
    res["sin_historico"] = (res["venta_media"] == 0)
    if res["sin_historico"]:
        res["nivel"] = "sin_datos"
        res["semana_rotura"] = None
        res["cobertura_semanas"] = None
    with dbmod.db() as c:
        sal = c.execute("""SELECT id, uds, destino, fecha, semana, motivo, estado
                           FROM salidas WHERE sku=? ORDER BY fecha""", (sku,)).fetchall()
        prom = c.execute("""SELECT id, nombre, desde, hasta, factor, uds_total
                            FROM promos WHERE sku=? ORDER BY desde""", (sku,)).fetchall()
        # materias que consume si es un producto que se FABRICA (DUPLOs)
        mat = c.execute("SELECT materia, factor FROM recetas WHERE producto=?", (sku,)).fetchall()
    res["salidas"] = [dict(x) for x in sal]
    res["campanas"] = [dict(x) for x in prom]
    res["materias"] = [dict(x) for x in mat]
    return res


# --- salidas de stock (manipulador externo / mermas) -----------------------
@app.get("/api/salidas")
def listar_salidas(sku: str = None):
    with dbmod.db() as c:
        q = "SELECT s.*, k.nombre FROM salidas s LEFT JOIN skus k ON k.sku=s.sku"
        if sku:
            rows = c.execute(q + " WHERE s.sku=? ORDER BY s.fecha", (sku,)).fetchall()
        else:
            rows = c.execute(q + " ORDER BY s.fecha").fetchall()
    return [dict(r) for r in rows]


@app.post("/api/salidas")
def crear_salida(sku: str = Form(...), uds: float = Form(...), fecha: str = Form(...),
                 destino: str = Form("MANIPULADOR"), motivo: str = Form(""),
                 estado: str = Form("Prevista")):
    try:
        wk = fc.date_to_year_week(dt.date.fromisoformat(fecha))
    except (ValueError, TypeError):
        wk = None
    with dbmod.db() as c:
        _audit("salida", f"Salida registrada: {sku} {uds} uds -> {destino} ({motivo})", sku)
        c.execute("""INSERT OR REPLACE INTO salidas
            (sku, uds, destino, fecha, semana, motivo, estado)
            VALUES (?,?,?,?,?,?,?)""", (sku, uds, destino, fecha, wk, motivo, estado))
    return {"ok": True}


@app.delete("/api/salidas/{sid}")
def borrar_salida(sid: int):
    with dbmod.db() as c:
        r = c.execute("SELECT sku, uds FROM salidas WHERE id=?", (sid,)).fetchone()
        c.execute("DELETE FROM salidas WHERE id=?", (sid,))
        if r: _audit("salida", f"Salida {sid} borrada ({r['sku']} {r['uds']} uds)", r["sku"])
    return {"ok": True}


# --- órdenes de manipulación (fabricar DUPLOs en el manipulador externo) ---
LEAD_MANIPULADOR = 3        # semanas por defecto entre que sale la materia y vuelve el producto


@app.get("/api/manipulacion")
def listar_manipulacion(sku: str = None):
    q = """SELECT m.*, k.nombre FROM manipulacion m LEFT JOIN skus k ON k.sku = m.producto"""
    with dbmod.db() as c:
        rows = (c.execute(q + " WHERE m.producto=? ORDER BY m.fecha_salida", (sku,)).fetchall()
                if sku else c.execute(q + " ORDER BY m.fecha_salida DESC").fetchall())
        out = []
        for r in rows:
            d = dict(r)
            d["materias"] = [{"sku": x["materia"], "nombre": _nombre_sku(x["materia"]),
                              "uds": round((r["uds"] or 0) * (x["factor"] or 1))}
                             for x in c.execute("SELECT materia, factor FROM recetas WHERE producto=?",
                                                (r["producto"],))]
            d["pendiente"] = round(max(0, (d.get("uds") or 0) - (d.get("uds_recibidas") or 0)))
            out.append(d)
    return out


@app.post("/api/manipulacion")
def crear_manipulacion(payload: dict):
    """Registra una orden de fabricación: la materia sale del almacén y el producto
    terminado entra semanas después. Un solo gesto para los dos movimientos."""
    producto = (payload.get("producto") or "").strip().upper()
    uds = payload.get("uds")
    if not producto or not uds or float(uds) <= 0:
        raise HTTPException(400, "Indica el producto a fabricar y las unidades (>0).")
    with dbmod.db() as c:
        recetas = c.execute("SELECT materia, factor FROM recetas WHERE producto=?",
                            (producto,)).fetchall()
        if not recetas:
            raise HTTPException(400, f"{producto} no tiene receta de fabricación. "
                                     "Añádela primero en Operaciones → Recetas.")
        salida = payload.get("fecha_salida") or dt.date.today().isoformat()
        entrada = payload.get("fecha_entrada")
        if not entrada:
            try:
                entrada = (dt.date.fromisoformat(salida)
                           + dt.timedelta(weeks=LEAD_MANIPULADOR)).isoformat()
            except (ValueError, TypeError):
                raise HTTPException(400, "Fecha de salida inválida (usa AAAA-MM-DD).")
        cur = c.execute("""INSERT INTO manipulacion
            (producto, uds, fecha_salida, fecha_entrada, manipulador, estado, notas)
            VALUES (?,?,?,?,?,?,?)""",
            (producto, float(uds), salida, entrada, payload.get("manipulador") or "MANIPULADOR",
             payload.get("estado") or "Prevista", payload.get("notas")))
        consumo = [f"{round(float(uds) * (r['factor'] or 1)):,}".replace(",", ".")
                   + f" uds de {_nombre_sku(r['materia'])}" for r in recetas]
    _audit("manipulacion", f"Orden de fabricación: {round(float(uds))} uds de {producto} "
                           f"(sale {salida}, vuelve {entrada}) · consume " + " + ".join(consumo),
           producto)
    return {"ok": True, "id": cur.lastrowid, "fecha_salida": salida, "fecha_entrada": entrada,
            "consume": consumo}


@app.put("/api/manipulacion/{mid}")
def actualizar_manipulacion(mid: int, payload: dict):
    campos = {k: payload[k] for k in ("uds", "fecha_salida", "fecha_entrada", "manipulador",
                                      "estado", "uds_recibidas", "notas") if k in payload}
    if not campos:
        return {"ok": True}
    sets = ", ".join(f"{k}=?" for k in campos)
    with dbmod.db() as c:
        c.execute(f"UPDATE manipulacion SET {sets} WHERE id=?", (*campos.values(), mid))
    _audit("manipulacion", f"Orden de fabricación {mid}: " +
           ", ".join(f"{k}={v}" for k, v in campos.items()))
    return {"ok": True}


@app.delete("/api/manipulacion/{mid}")
def borrar_manipulacion(mid: int):
    with dbmod.db() as c:
        r = c.execute("SELECT producto, uds FROM manipulacion WHERE id=?", (mid,)).fetchone()
        c.execute("DELETE FROM manipulacion WHERE id=?", (mid,))
    if r:
        _audit("manipulacion", f"Orden de fabricación {mid} borrada ({r['producto']} {round(r['uds'])} uds)",
               r["producto"])
    return {"ok": True}


# --- caja de taras (producto que estropeó el cliente) -----------------------
@app.get("/api/taras")
def listar_taras():
    """Caja de taras: producto devuelto roto por el cliente. Va todo junto a una caja
    mezclando productos y, cuando se llena, se manda a la oficina para consumo propio.
    Por eso no se reparte por SKU: se cuenta la caja."""
    with dbmod.db() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM taras ORDER BY fecha DESC, id DESC")]
        abierta = c.execute("SELECT COUNT(*) n, COALESCE(SUM(uds),0) u, MIN(fecha) d, MAX(fecha) h "
                            "FROM taras WHERE caja='abierta'").fetchone()
        envios = [dict(r) for r in c.execute(
            "SELECT caja, COUNT(*) n, SUM(uds) u FROM taras WHERE caja!='abierta' "
            "GROUP BY caja ORDER BY caja DESC")]
    return {"taras": rows, "envios": envios,
            "caja_abierta": {"lineas": abierta["n"], "uds": round(abierta["u"] or 0),
                             "desde": abierta["d"], "hasta": abierta["h"]}}


@app.post("/api/taras/enviar")
def enviar_caja_taras(payload: dict = None):
    """Cierra la caja abierta: se ha mandado a la oficina para consumo propio."""
    payload = payload or {}
    fecha = payload.get("fecha") or dt.date.today().isoformat()
    with dbmod.db() as c:
        r = c.execute("SELECT COUNT(*) n, COALESCE(SUM(uds),0) u FROM taras "
                      "WHERE caja='abierta'").fetchone()
        if not r["n"]:
            raise HTTPException(400, "La caja de taras está vacía.")
        c.execute("UPDATE taras SET caja=? WHERE caja='abierta'", (fecha,))
    _audit("tara", f"Caja de taras enviada a oficina el {fecha}: {r['n']} líneas, "
                   f"{round(r['u'])} uds (consumo propio)")
    return {"ok": True, "fecha": fecha, "lineas": r["n"], "uds": round(r["u"])}


# --- ajustes de inventario tipados (taras, recuentos, errores) --------------
MOTIVOS_AJUSTE = ("TARA", "RECUENTO", "ERROR_ALMACEN", "DEVOLUCION", "OTRO")


@app.get("/api/ajustes")
def listar_ajustes(sku: str = None, motivo: str = None):
    q = "SELECT a.*, k.nombre FROM ajustes a LEFT JOIN skus k ON k.sku=a.sku WHERE 1=1"
    args = []
    if sku:
        q += " AND a.sku=?"
        args.append(sku)
    if motivo:
        q += " AND a.motivo=?"
        args.append(motivo)
    with dbmod.db() as c:
        rows = [dict(r) for r in c.execute(q + " ORDER BY a.fecha DESC, a.id DESC", tuple(args))]
        por_motivo = {r["motivo"]: {"n": r["n"], "uds": round(r["u"] or 0)} for r in c.execute(
            "SELECT motivo, COUNT(*) n, SUM(uds) u FROM ajustes GROUP BY motivo")}
    return {"ajustes": rows, "por_motivo": por_motivo, "motivos": list(MOTIVOS_AJUSTE)}


@app.post("/api/ajustes")
def crear_ajuste(payload: dict):
    """Registra un ajuste de inventario con su causa. `uds` va con signo:
    negativo = falta producto (tara, rotura), positivo = aparece (recuento a favor)."""
    sku = (payload.get("sku") or "").strip().upper()
    uds = payload.get("uds")
    if not sku or uds in (None, "", 0):
        raise HTTPException(400, "Indica el SKU y las unidades (con signo, distinto de 0).")
    motivo = (payload.get("motivo") or "OTRO").strip().upper()
    if motivo not in MOTIVOS_AJUSTE:
        raise HTTPException(400, f"Motivo no válido. Usa uno de: {', '.join(MOTIVOS_AJUSTE)}")
    fecha = payload.get("fecha") or dt.date.today().isoformat()
    with dbmod.db() as c:
        cur = c.execute("""INSERT INTO ajustes (sku, almacen, uds, fecha, semana, motivo, estado, notas)
                           VALUES (?,?,?,?,?,?,?,?)""",
                        (sku, payload.get("almacen") or "CENTRAL", float(uds), fecha,
                         _semana_de(None, fecha), motivo,
                         payload.get("estado") or "Confirmado", payload.get("notas")))
    _audit("ajuste", f"Ajuste de inventario {motivo}: {sku} {float(uds):+,.0f} uds el {fecha}"
                     .replace(",", ".") + (f" · {payload.get('notas')}" if payload.get("notas") else ""),
           sku)
    return {"ok": True, "id": cur.lastrowid}


@app.delete("/api/ajustes/{aid}")
def borrar_ajuste(aid: int):
    with dbmod.db() as c:
        r = c.execute("SELECT sku, uds, motivo FROM ajustes WHERE id=?", (aid,)).fetchone()
        c.execute("DELETE FROM ajustes WHERE id=?", (aid,))
    if r:
        _audit("ajuste", f"Ajuste {aid} borrado ({r['motivo']} {r['sku']} {r['uds']:+,.0f} uds)"
               .replace(",", "."), r["sku"])
    return {"ok": True}


# ===========================================================================
# ASISTENTE INTEGRADO  (responde preguntas sobre los datos de la app)
# ===========================================================================
import unicodedata


def _na(s):
    s = (s or "").lower().strip()
    return "".join(c for c in unicodedata.normalize("NFD", s)
                   if unicodedata.category(c) != "Mn")


def _asistente_producto(qn):
    """Localiza un SKU en la pregunta por nombre o código. Devuelve (sku, nombre) o None."""
    with dbmod.db() as c:
        skus = c.execute("SELECT sku, nombre FROM skus WHERE principal=1").fetchall()
    mejor, mejor_len = None, 0
    for r in skus:
        claves = [r["sku"].lower(), _na(r["nombre"])]
        prim = _na(r["nombre"]).split()[0] if r["nombre"] else ""
        if len(prim) >= 4:
            claves.append(prim)
        for k in claves:
            if len(k) >= 3 and k in qn and len(k) > mejor_len:
                mejor, mejor_len = (r["sku"], r["nombre"]), len(k)
    return mejor


def _riesgo_real(horizonte=30):
    """Productos que se agotan de verdad (stock proyectado < 0) en el horizonte."""
    out = []
    with dbmod.db() as c:
        skus = [r["sku"] for r in c.execute("SELECT sku FROM skus WHERE principal=1")]
    for sku in skus:
        f = _forecast_one(sku, horizonte)
        neg = next((row["semana"] for row in f["serie"] if row["stock_final"] < 0), None)
        if neg:
            out.append({"sku": sku, "nombre": f["nombre"], "semana": neg,
                        "stock": f["stock_actual"], "en_pedido": f["en_transito"]})
    out.sort(key=lambda x: x["semana"])
    return out


@app.post("/api/asistente")
def asistente(payload: dict):
    q = (payload.get("pregunta") or "").strip()
    qn = _na(q)
    if not qn:
        return {"respuesta": "Pregúntame lo que quieras sobre tu stock, el forecast o los envíos."}

    kw = lambda *ws: any(w in qn for w in ws)
    prod = _asistente_producto(qn)

    # 1) envíos a Regional
    if "regional" in qn:
        rec = [x for x in forecast_regional() if x["transferir_uds"] > 0]
        if not rec:
            return {"respuesta": "Ahora mismo ningún producto necesita envío a Regional."}
        top = sorted(rec, key=lambda x: -x["transferir_uds"])[:8]
        lineas = [f"• {x['nombre']}: enviar ~{_fmt(x['transferir_uds'])} (stock Regional {_fmt(x['stock_regional'])})"
                  for x in top]
        return {"respuesta": "Envío recomendado a Regional (por cobertura objetivo):\n" + "\n".join(lineas),
                "datos": top}

    # 2) riesgo / críticos / agotarse (sin producto concreto)
    if not prod and kw("riesgo", "critic", "agot", "romper", "rotura", "alerta", "preocup", "peligro"):
        r = _riesgo_real()
        if not r:
            return {"respuesta": "Buenas noticias: ningún producto se agota (baja de cero) en el horizonte previsto. "
                                 "Hay avisos que solo rozan el stock de seguridad, pero están cubiertos por pedidos."}
        lineas = [f"• {x['nombre']}: se agota hacia {x['semana']} "
                  f"(stock {_fmt(x['stock'])}, en pedido {_fmt(x['en_pedido'])})" for x in r]
        return {"respuesta": "Productos que se van a agotar de verdad (y hay que actuar):\n" + "\n".join(lineas),
                "datos": r}

    # 3) pedidos / entradas que llegan (sin producto)
    if not prod and kw("pendiente", "en camino", "en pedido", "transito", "que entra", "que llega", "recib", "proxim"):
        with dbmod.db() as c:
            rows = c.execute("""SELECT o.sku, s.nombre, o.uds_previstas, o.fecha_entrada
                FROM orders o LEFT JOIN skus s ON s.sku=o.sku
                WHERE o.estado!='Recibido' AND o.fecha_entrada IS NOT NULL
                ORDER BY o.fecha_entrada LIMIT 12""").fetchall()
        if not rows:
            return {"respuesta": "No hay pedidos pendientes de recibir."}
        lineas = [f"• {r['fecha_entrada']}: {_fmt(r['uds_previstas'])} de {r['nombre'] or r['sku']}" for r in rows]
        return {"respuesta": "Próximas entradas previstas:\n" + "\n".join(lineas)}

    # 4) qué pedir a fábrica (sin producto)
    if not prod and kw("pedir", "comprar", "reponer", "fabrica", "que pido", "que compro"):
        r = _riesgo_real()
        if not r:
            return {"respuesta": "Ahora mismo no hace falta pedir nada urgente: todo lo que baja de stock tiene pedido en camino."}
        lineas = [f"• {x['nombre']}: se agota hacia {x['semana']} (en pedido {_fmt(x['en_pedido'])})" for x in r]
        return {"respuesta": "Conviene lanzar pedido de:\n" + "\n".join(lineas)}

    # 5) pregunta sobre un producto concreto
    if prod:
        sku, nombre = prod
        f = _forecast_one(sku, 30)
        alm = f.get("stock_por_almacen", {})
        alm_txt = " · ".join(f"{k}: {_fmt(v)}" for k, v in alm.items()) or "—"
        if kw("cuando", "rompe", "rotura", "agot", "aguanta", "dura", "cobertura"):
            cob = f["cobertura_semanas"]
            cob_txt = (f"{cob:.0f} semanas" if cob is not None else "más de 6 meses")
            rot = f["semana_rotura"] or "sin rotura prevista"
            return {"respuesta": f"{nombre}: cobertura de {cob_txt}. "
                    f"Primer aviso de stock bajo: {rot}. En pedido: {_fmt(f['en_transito'])} uds."}
        if kw("vende", "venta", "demanda"):
            return {"respuesta": f"{nombre}: se venden ~{_fmt(f['venta_media'])} uds/semana (media del modelo)."}
        if kw("pendiente", "en pedido", "transito", "llega", "entra", "recib"):
            with dbmod.db() as c:
                rows = c.execute("""SELECT uds_previstas, fecha_entrada FROM orders
                    WHERE sku=? AND estado!='Recibido' AND fecha_entrada IS NOT NULL
                    ORDER BY fecha_entrada""", (sku,)).fetchall()
            if not rows:
                return {"respuesta": f"{nombre}: no tiene pedidos pendientes de recibir."}
            l = [f"• {r['fecha_entrada']}: {_fmt(r['uds_previstas'])} uds" for r in rows]
            return {"respuesta": f"{nombre} · entradas previstas:\n" + "\n".join(l)}
        # por defecto: stock + situación
        return {"respuesta": f"{nombre}: {_fmt(f['stock_actual'])} uds en stock ({alm_txt}). "
                f"En pedido {_fmt(f['en_transito'])} uds. Cobertura "
                f"{(str(int(f['cobertura_semanas']))+' semanas') if f['cobertura_semanas'] is not None else '≥35 semanas'}."}

    # 6) ayuda / fallback
    return {"respuesta": "Puedo ayudarte con tu stock y forecast. Prueba a preguntarme:\n"
            "• ¿Qué productos están en riesgo?\n"
            "• ¿Cuánto stock tengo del producto X?\n"
            "• ¿Cuándo se rompe el producto X?\n"
            "• ¿Qué envío a Regional?\n"
            "• ¿Qué entradas tengo previstas?"}


# ===========================================================================
# ASISTENTE DE OPERACIONES  (Director de Operaciones nativo)
# ===========================================================================
def _base_nombre_a_sku():
    out = {}
    with dbmod.db() as c:
        for r in c.execute("SELECT sku, nombre FROM skus WHERE es_base=1 AND nombre!=''"):
            out[parsers._norm(r["nombre"])] = r["sku"]
    return out


def _stock_latest(c, sku, almacen):
    r = c.execute("SELECT unidades, MAX(fecha) f FROM stock_snapshots "
                  "WHERE sku=? AND almacen=?", (sku, almacen)).fetchone()
    return (r["unidades"] or 0) if r and r["f"] else 0


def _set_stock(c, sku, almacen, nuevas_uds, fecha=None):
    fecha = fecha or dt.date.today().isoformat()
    c.execute("""INSERT INTO stock_snapshots (sku, almacen, fecha, unidades)
                 VALUES (?,?,?,?) ON CONFLICT(sku, almacen, fecha)
                 DO UPDATE SET unidades=excluded.unidades""",
              (sku, almacen, fecha, nuevas_uds))


def _fmt(n):
    try:
        return f"{round(n):,}".replace(",", ".")
    except (TypeError, ValueError):
        return "—"


@app.post("/api/orden")
async def procesar_orden(payload: dict):
    """Interpreta una orden operativa en lenguaje natural, la aplica y devuelve
    el informe ejecutivo (resumen, cambios, impacto, riesgos, acciones)."""
    texto = (payload.get("texto") or "").strip()
    if not texto:
        raise HTTPException(400, "texto vacío")

    orden = ops.parse_orden(texto, _base_nombre_a_sku())
    intent, sku = orden["intent"], orden["sku"]

    if intent == "DESCONOCIDO" or not sku:
        falta = []
        if not sku:
            falta.append("el SKU (código SKU… o nombre del producto)")
        if intent == "DESCONOCIDO":
            falta.append("la acción: recepción de stock, envío a Regional o cambio de ventas")
        return {
            "ok": False, "intent": intent,
            "reporte": {
                "resumen_ejecutivo": "No he podido interpretar la orden con seguridad.",
                "cambios_realizados": [],
                "impacto_stock": None,
                "riesgos": [],
                "acciones": [f"Necesito {', y '.join(falta)}."],
            },
        }

    nombre = _nombre_sku(sku)
    antes = _forecast_one(sku, 26)
    cambios, riesgos, acciones = [], [], []

    # ------------------------------------------------------------------
    if intent == "RECEPCION":
        uds = orden["uds"]
        if not uds:
            return _pide_dato(intent, sku, "las unidades recibidas")
        with dbmod.db() as c:
            prev = _stock_latest(c, sku, "CENTRAL")
            _set_stock(c, sku, "CENTRAL", prev + uds)
            cambios.append(f"Stock CENTRAL: {_fmt(prev)} → {_fmt(prev + uds)} uds (+{_fmt(uds)}).")
            # marcar pedido de fábrica pendiente como recibido si cuadra
            ped = c.execute("""SELECT id, n_pedido, uds_previstas FROM orders
                               WHERE sku=? AND estado!='Recibido'
                               ORDER BY ABS(COALESCE(uds_previstas,0)-?) ASC LIMIT 1""",
                            (sku, uds)).fetchone()
            if ped and abs((ped["uds_previstas"] or 0) - uds) <= max(50, uds * 0.1):
                c.execute("UPDATE orders SET estado='Recibido', uds_recibidas=?, "
                          "fecha_entrada=? WHERE id=?",
                          (uds, dt.date.today().isoformat(), ped["id"]))
                cambios.append(f"Pedido de fábrica {ped['n_pedido'] or ped['id']} marcado como recibido.")
        resumen = f"Recepción de {_fmt(uds)} uds de {sku} ({nombre}) en el almacen central."

    # ------------------------------------------------------------------
    elif intent == "TRANSFERENCIA_REGIONAL":
        # Los envíos a Regional se registran ahora desde la pestaña Regional.
        return {"ok": False, "intent": intent, "sku": sku, "reporte": {
            "resumen_ejecutivo": "Los envíos a Regional se registran desde la pestaña «Regional».",
            "cambios_realizados": [], "impacto_stock": None, "riesgos": [],
            "acciones": ["Ve a la pestaña Regional, elige el periodo a cubrir y pulsa «Registrar» en el producto."]}}

    # ------------------------------------------------------------------
    elif intent == "AJUSTE_DEMANDA":
        pct = orden["pct"]
        direc = orden["direccion"] or ("sube" if (pct or 0) >= 0 else "baja")
        if pct is None:
            return _pide_dato(intent, sku, "el porcentaje de variación de ventas")
        factor = 1 + (pct / 100.0) * (1 if direc == "sube" else -1)
        with dbmod.db() as c:
            c.execute("UPDATE skus SET ajuste_demanda=? WHERE sku=?", (factor, sku))
        signo = "+" if direc == "sube" else "−"
        cambios.append(f"Ajuste de demanda de {sku}: ×{factor:.2f} ({signo}{pct:g}% sobre la venta media).")
        resumen = f"Ajuste de forecast de {sku} ({nombre}): ventas {direc}n un {pct:g}%."

    despues = _forecast_one(sku, 26)

    # ------- impacto, riesgos y acciones comunes -------
    impacto = {
        "stock_antes": antes["stock_actual"], "stock_despues": despues["stock_actual"],
        "transito_antes": antes["en_transito"], "transito_despues": despues["en_transito"],
        "venta_media_antes": antes["venta_media"], "venta_media_despues": despues["venta_media"],
        "cobertura_antes": antes["cobertura_semanas"], "cobertura_despues": despues["cobertura_semanas"],
        "rotura_antes": antes["semana_rotura"], "rotura_despues": despues["semana_rotura"],
        "pedir_uds": despues["cantidad_recomendada"], "pedir_antes_de": despues["pedir_antes_de"],
        "nivel_antes": antes["nivel"], "nivel_despues": despues["nivel"],
    }
    if despues["semana_rotura"]:
        riesgos.append(f"Rotura estimada en {despues['semana_rotura']} "
                       f"(cobertura {despues['cobertura_semanas']} sem).")
        if antes["semana_rotura"] != despues["semana_rotura"]:
            riesgos.append(f"La fecha de rotura pasa de {antes['semana_rotura'] or '—'} "
                           f"a {despues['semana_rotura']}.")
    elif antes["semana_rotura"] and not despues["semana_rotura"]:
        acciones.append(f"✅ Desaparece la alerta de rotura de {sku}.")

    if despues["nivel"] == "critico":
        acciones.append(f"🔴 Lanzar/adelantar pedido de {sku}: ~{_fmt(despues['cantidad_recomendada'])} uds"
                        + (f", pedir antes de {despues['pedir_antes_de']}." if despues['pedir_antes_de'] else "."))
    elif despues["nivel"] == "planificar":
        acciones.append(f"🟠 Planificar pedido de {sku}: ~{_fmt(despues['cantidad_recomendada'])} uds"
                        + (f" antes de {despues['pedir_antes_de']}." if despues['pedir_antes_de'] else "."))
    if not acciones:
        acciones.append("Sin acciones urgentes: la cobertura queda dentro de objetivo.")

    reporte = {
        "resumen_ejecutivo": resumen,
        "cambios_realizados": cambios,
        "impacto_stock": impacto,
        "riesgos": riesgos,
        "acciones": acciones,
    }
    with dbmod.db() as c:
        c.execute("INSERT INTO ops_log (fecha, texto, intent, sku, reporte) VALUES (?,?,?,?,?)",
                  (dt.datetime.now().isoformat(timespec="seconds"), texto, intent, sku,
                   json.dumps(reporte, ensure_ascii=False)))
    return {"ok": True, "intent": intent, "sku": sku, "nombre": nombre, "reporte": reporte}


def _pide_dato(intent, sku, dato):
    return {"ok": False, "intent": intent, "sku": sku, "reporte": {
        "resumen_ejecutivo": "Falta un dato para ejecutar la orden.",
        "cambios_realizados": [], "impacto_stock": None, "riesgos": [],
        "acciones": [f"Indícame {dato} para {sku}."]}}


def _nombre_sku(sku):
    with dbmod.db() as c:
        r = c.execute("SELECT nombre FROM skus WHERE sku=?", (sku,)).fetchone()
    return (r["nombre"] if r and r["nombre"] else sku)


@app.get("/api/ops_log")
def list_ops_log():
    with dbmod.db() as c:
        rows = c.execute("SELECT * FROM ops_log ORDER BY id DESC LIMIT 50").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["reporte"] = json.loads(d["reporte"])
        except (ValueError, TypeError):
            pass
        out.append(d)
    return out


@app.get("/api/transfers")
def list_transfers():
    with dbmod.db() as c:
        rows = c.execute("SELECT * FROM transfers ORDER BY id DESC").fetchall()
    return [dict(r) for r in rows]


def _crear_transferencia(sku, uds, fecha_salida=None):
    """Registra un envío CENTRAL→Regional: resta de CENTRAL y lo deja en tránsito (ETA = salida + lead)."""
    with dbmod.db() as c:
        r = c.execute("SELECT lead_regional FROM skus WHERE sku=?", (sku,)).fetchone()
        lead = (r["lead_regional"] if r and r["lead_regional"] else 4)
        salida = dt.date.fromisoformat(fecha_salida) if fecha_salida else dt.date.today()
        llegada = salida + dt.timedelta(weeks=lead)
        prev = _stock_latest(c, sku, "CENTRAL")
        _set_stock(c, sku, "CENTRAL", prev - uds)
        c.execute("""INSERT INTO transfers (sku, uds, origen, destino, fecha_salida,
                     fecha_llegada, estado) VALUES (?,?,?,?,?,?,'En tránsito')""",
                  (sku, uds, "CENTRAL", "REGIONAL", salida.isoformat(), llegada.isoformat()))
    return {"ok": True, "salida": salida.isoformat(), "llegada": llegada.isoformat(),
            "lead": lead, "stock_central": round(prev - uds)}


@app.post("/api/transfers")
def crear_transfer(payload: dict):
    sku = (payload.get("sku") or "").strip().upper()
    uds = payload.get("uds")
    if not sku or not uds or float(uds) <= 0:
        raise HTTPException(400, "Indica el SKU y las unidades (>0).")
    return _crear_transferencia(sku, float(uds), payload.get("fecha_salida"))


# ===========================================================================
# FORECAST DE REGIONAL  (qué y cuánto transferir desde el almacen central)
# ===========================================================================
def _ventas_regional(sku):
    with dbmod.db() as c:
        rows = c.execute(
            "SELECT semana, SUM(unidades) u FROM sales_warehouse_weekly "
            "WHERE sku=? AND almacen='REGIONAL' GROUP BY semana", (sku,)).fetchall()
    return {r["semana"]: r["u"] for r in rows}


def _transito_regional(sku):
    prog, total = {}, 0.0
    with dbmod.db() as c:
        rows = c.execute("SELECT uds, fecha_llegada FROM transfers WHERE sku=? "
                         "AND destino='REGIONAL' AND estado='En tránsito'", (sku,)).fetchall()
    for r in rows:
        total += r["uds"] or 0
        if r["fecha_llegada"]:
            try:
                wk = fc.date_to_year_week(dt.date.fromisoformat(r["fecha_llegada"]))
                prog[wk] = prog.get(wk, 0.0) + (r["uds"] or 0)
            except (ValueError, TypeError):
                pass
    return prog, total


@app.get("/api/regional")
def forecast_regional(horizonte: int = 35, semanas: int = 12):
    """Forecast específico de Regional: proyecta el stock de Regional con su
    propia demanda y recomienda cuánto transferir desde el almacen central (lead 4 sem).
    `semanas` = periodo de cobertura objetivo del envío (por defecto 12)."""
    semanas = max(1, min(int(semanas or 12), horizonte))
    with dbmod.db() as c:
        skus = c.execute("SELECT sku, nombre, lead_regional, stock_seg, cobertura "
                         "FROM skus WHERE principal=1 ORDER BY sku").fetchall()
        stock_can = {r["sku"]: (r["u"] or 0) for r in c.execute("""
            SELECT sku, unidades u FROM stock_snapshots s WHERE almacen='REGIONAL'
            AND fecha=(SELECT MAX(fecha) FROM stock_snapshots WHERE sku=s.sku AND almacen='REGIONAL')
        """)}
        stock_central = {r["sku"]: (r["u"] or 0) for r in c.execute("""
            SELECT sku, unidades u FROM stock_snapshots s WHERE almacen='CENTRAL'
            AND fecha=(SELECT MAX(fecha) FROM stock_snapshots WHERE sku=s.sku AND almacen='CENTRAL')
        """)}
    out = []
    for s in skus:
        sku = s["sku"]
        ventas = _ventas_regional(sku)
        if not ventas and stock_can.get(sku, 0) == 0:
            continue      # sin actividad en Regional
        lead = s["lead_regional"] or 4
        ss = s["stock_seg"] or 2
        cob = s["cobertura"] or 12
        prog, transito = _transito_regional(sku)
        pred = predict.prediccion(ventas, fc.semana_actual(), horizonte)
        r = fc.forecast_sku(sku, stock_can.get(sku, 0), transito, ventas, prog,
                            lead_time=lead, stock_seg=ss, cobertura=cob,
                            horizonte=horizonte, demanda=pred["demanda"])
        # cuánto transferir = demanda prevista en el periodo elegido - (stock regional + en tránsito)
        dem_periodo = sum(pred["demanda"][:semanas])
        transferir = max(0, round(dem_periodo - (stock_can.get(sku, 0) + transito)))
        disponible_central = round(stock_central.get(sku, 0))
        out.append({
            "sku": sku, "nombre": s["nombre"],
            "stock_regional": round(stock_can.get(sku, 0)),
            "en_transito": round(transito),
            "venta_media": r["venta_media"], "modelo": pred["modelo"],
            "cobertura_semanas": r["cobertura_semanas"], "semana_rotura": r["semana_rotura"],
            "lead_regional": lead, "nivel": r["nivel"],
            "transferir_uds": transferir,
            "stock_central_disponible": disponible_central,
            "transferible": min(transferir, disponible_central),
        })
    orden = {"critico": 0, "planificar": 1, "ok": 2}
    out.sort(key=lambda x: (0 if x["transferir_uds"] > 0 else 1,
                            orden.get(x["nivel"], 3), x["semana_rotura"] or "9999"))
    return out


# ===========================================================================
# SIMULADOR DE PROMOCIONES  (con receta de fabricación / manipulación)
# ===========================================================================
def _explota_receta(sku, uds):
    """Explota un producto a su materia prima de fabricación (recetas).
    Ej.: 10.000 DUPLO SKU00143 -> 20.000 SKU0003. Sin receta, el producto es su propia materia."""
    with dbmod.db() as c:
        rows = c.execute("SELECT materia, factor FROM recetas WHERE producto=?", (sku,)).fetchall()
    if not rows:
        return {sku: uds}
    return {r["materia"]: uds * (r["factor"] or 1) for r in rows}


@app.get("/api/recetas")
def list_recetas():
    with dbmod.db() as c:
        rows = c.execute("""SELECT r.*, sp.nombre nombre_producto, sm.nombre nombre_materia
                            FROM recetas r
                            LEFT JOIN skus sp ON sp.sku=r.producto
                            LEFT JOIN skus sm ON sm.sku=r.materia
                            ORDER BY r.producto""").fetchall()
    return [dict(r) for r in rows]


@app.post("/api/recetas")
async def crear_receta(payload: dict):
    p, m = payload.get("producto"), payload.get("materia")
    f = payload.get("factor", 1)
    if not p or not m:
        raise HTTPException(400, "producto y materia requeridos")
    with dbmod.db() as c:
        c.execute("INSERT OR REPLACE INTO recetas (producto, materia, factor) VALUES (?,?,?)",
                  (p.strip().upper(), m.strip().upper(), f))
    return {"ok": True}


@app.delete("/api/recetas")
def borrar_receta(producto: str, materia: str):
    with dbmod.db() as c:
        c.execute("DELETE FROM recetas WHERE producto=? AND materia=?", (producto, materia))
    return {"ok": True}


@app.get("/api/simular_promo")
def simular_promo(sku: str, uds: float, semana: str, adelanto: int = 0):
    """¿Aguanta el stock una promoción? Explota el producto a su materia prima de
    fabricación y comprueba, para cada materia, si el stock proyectado absorbe la
    demanda de la promo sin romper (bajar del stock de seguridad) hasta la siguiente
    entrada programada.

    adelanto: nº de semanas antes de la promo en que la materia se envía al manipulador
    (el consumo se adelanta esas semanas).
    """
    semana_consumo = fc.add_weeks(semana, -adelanto) if adelanto else semana
    materias = _explota_receta(sku, uds)
    nombre_promo = _nombre_sku(sku)
    resultados = []
    factible = True
    for materia, dem in materias.items():
        r = _forecast_one(materia, 40)
        serie = r["serie"]
        idx = next((i for i, p in enumerate(serie) if p["semana"] == semana_consumo), None)
        seguridad = r["stock_seguridad"]
        if idx is None:
            resultados.append({"materia": materia, "nombre": r["nombre"], "demanda": round(dem),
                               "error": f"La semana {semana_consumo} está fuera del horizonte."})
            factible = False
            continue
        stock_antes = serie[idx]["stock_final"]
        # trayectoria con la promo: se resta la demanda desde la semana de consumo
        min_post, semana_min = float("inf"), None
        for i in range(idx, len(serie)):
            ajustado = serie[i]["stock_final"] - dem
            if ajustado < min_post:
                min_post, semana_min = ajustado, serie[i]["semana"]
        # próxima entrada programada tras la semana de consumo
        prox = next(({"semana": serie[i]["semana"], "uds": serie[i]["entrada"]}
                     for i in range(idx, len(serie)) if serie[i]["entrada"] > 0), None)
        aguanta = min_post >= seguridad
        if not aguanta:
            factible = False
        resultados.append({
            "materia": materia, "nombre": r["nombre"], "factor": round(dem / uds, 2) if uds else 1,
            "demanda": round(dem),
            "stock_actual": r["stock_actual"],
            "stock_proy_semana": round(stock_antes),
            "stock_tras_promo": round(stock_antes - dem),
            "stock_seguridad": round(seguridad),
            "min_tras_promo": round(min_post), "semana_min": semana_min,
            "aguanta": aguanta,
            "deficit": 0 if aguanta else round(seguridad - min_post),
            "proxima_entrada": prox,
            "venta_media": r["venta_media"],
        })
    return {"sku": sku, "nombre": nombre_promo, "uds": uds, "semana": semana,
            "semana_consumo": semana_consumo, "adelanto": adelanto,
            "factible": factible, "materias": resultados}


# ===========================================================================
# DESCUADRES DE STOCK  (bajadas no justificadas entre snapshots)
# ===========================================================================
def _semana_en(fecha_iso, f0, f1):
    return f0 < fecha_iso <= f1


def _ventas_periodo(c, sku, almacen, f0, f1):
    tot = 0.0
    for r in c.execute("SELECT semana, SUM(unidades) u FROM sales_warehouse_weekly "
                       "WHERE sku=? AND almacen=? GROUP BY semana", (sku, almacen)):
        try:
            d = fc.year_week_to_date(r["semana"]).isoformat()
        except (ValueError, TypeError):
            continue
        if _semana_en(d, f0, f1):
            tot += r["u"] or 0
    return tot


def _receptions_periodo(c, sku, almacen, f0, f1):
    r = c.execute("SELECT COALESCE(SUM(uds_recibidas),0) u FROM receptions "
                  "WHERE sku=? AND almacen=? AND fecha>? AND fecha<=?",
                  (sku, almacen, f0, f1)).fetchone()
    return r["u"] or 0


def _transfers_periodo(c, sku, almacen, f0, f1):
    ent = c.execute("SELECT COALESCE(SUM(uds),0) u FROM transfers WHERE sku=? AND destino=? "
                    "AND fecha_llegada>? AND fecha_llegada<=?", (sku, almacen, f0, f1)).fetchone()["u"]
    sal = c.execute("SELECT COALESCE(SUM(uds),0) u FROM transfers WHERE sku=? AND origen=? "
                    "AND fecha_salida>? AND fecha_salida<=?", (sku, almacen, f0, f1)).fetchone()["u"]
    return ent or 0, sal or 0


@app.get("/api/descuadres")
def descuadres(umbral_pct: float = 0.12, umbral_abs: float = 80):
    """Compara snapshots de stock consecutivos por SKU+almacén y marca las bajadas
    que NO se explican por ventas, entradas ni transferencias, para investigar el
    motivo (taras, pérdidas, salidas a marketplace, etc.)."""
    from collections import defaultdict
    with dbmod.db() as c:
        snaps = c.execute("SELECT sku, almacen, fecha, unidades FROM stock_snapshots "
                          "ORDER BY sku, almacen, fecha").fetchall()
        g = defaultdict(list)
        for r in snaps:
            g[(r["sku"], r["almacen"])].append((r["fecha"], r["unidades"]))
        principales = {r["sku"]: r["nombre"] for r in c.execute(
            "SELECT sku, nombre FROM skus WHERE principal=1")}
        nombres = principales
        alertas = []
        for (sku, alm), lst in g.items():
            if sku not in principales:      # solo productos principales
                continue
            for (f0, s0), (f1, s1) in zip(lst, lst[1:]):
                if not f0 or not f1:
                    continue
                real = s1 - s0
                ventas = _ventas_periodo(c, sku, alm, f0, f1)
                entradas = _receptions_periodo(c, sku, alm, f0, f1)
                t_in, t_out = _transfers_periodo(c, sku, alm, f0, f1)
                esperado = -ventas + entradas + t_in - t_out
                desc = real - esperado          # negativo = bajada sin justificar
                umbral = max(umbral_abs, umbral_pct * max(s0, 1))
                if desc < -umbral:
                    alertas.append({
                        "sku": sku, "nombre": nombres.get(sku, sku), "almacen": alm,
                        "desde": f0, "hasta": f1,
                        "stock_ini": round(s0), "stock_fin": round(s1),
                        "variacion_real": round(real), "esperado": round(esperado),
                        "ventas": round(ventas), "entradas": round(entradas),
                        "transf_in": round(t_in), "transf_out": round(t_out),
                        "descuadre": round(-desc),   # uds que faltan sin explicación
                    })
    alertas.sort(key=lambda x: -x["descuadre"])
    return alertas


# ===========================================================================
# VENTAS: comparativa semana vs semana anterior
# ===========================================================================
@app.get("/api/ventas_comparativa")
def ventas_comparativa(semana: str = None):
    with dbmod.db() as c:
        semanas = [r["semana"] for r in c.execute(
            "SELECT DISTINCT semana FROM sales_weekly WHERE canal='TOTAL' ORDER BY semana")]
        if not semanas:
            return {"semana": None, "anterior": None, "productos": [], "total_actual": 0, "total_anterior": 0}
        if not semana:
            # última semana con datos que no sea futura (evita las semanas de forecast del MRP)
            actual = fc.semana_actual()
            reales = [s for s in semanas if s <= actual]
            semana = reales[-1] if reales else semanas[-1]
        anterior = fc.add_weeks(semana, -1)
        nombres = {r["sku"]: r["nombre"] for r in c.execute("SELECT sku, nombre FROM skus WHERE principal=1")}
        def ventas(sem):
            return {r["sku"]: r["u"] for r in c.execute(
                "SELECT sku, SUM(unidades) u FROM sales_weekly WHERE semana=? AND canal='TOTAL' GROUP BY sku",
                (sem,))}
        va, vb = ventas(semana), ventas(anterior)
    prods = []
    for sku in set(va) | set(vb):
        if sku not in nombres:
            continue
        a, b = va.get(sku, 0), vb.get(sku, 0)
        prods.append({"sku": sku, "nombre": nombres.get(sku, sku),
                      "actual": round(a), "anterior": round(b),
                      "delta": round(a - b), "delta_pct": round((a - b) / b * 100, 1) if b else None})
    prods.sort(key=lambda x: x["delta"])
    return {"semana": semana, "anterior": anterior, "productos": prods,
            "semanas": semanas, "total_actual": round(sum(va.values())),
            "total_anterior": round(sum(vb.values()))}


def _proyeccion_central(sku, horizonte=40):
    """Proyección específica del stock de el almacen central: demanda CENTRAL = total − Regional,
    las entradas de fábrica llegan a CENTRAL, y las transferencias existentes lo reducen."""
    desde = fc.semana_actual()
    with dbmod.db() as c:
        stock_central = _stock_latest(c, sku, "CENTRAL")
        p = c.execute("SELECT stock_seg FROM skus WHERE sku=?", (sku,)).fetchone()
        stock_seg = (p["stock_seg"] if p and p["stock_seg"] else 2)
    pred_tot = predict.prediccion(_ventas_por_semana(sku), desde, horizonte)
    pred_can = predict.prediccion(_ventas_regional(sku), desde, horizonte)
    entradas, _ = _entradas_programadas(sku)              # los pedidos de fábrica entran a CENTRAL
    tprog, _ = _transferencias(sku)                        # transferencias ya programadas salen de CENTRAL
    dem = [max(0.0, pred_tot["demanda"][i] - pred_can["demanda"][i]) for i in range(horizonte)]
    vm_central = sum(dem[:min(horizonte, 12)]) / min(horizonte, 12) if dem else 0
    seguridad = vm_central * stock_seg
    serie, stock = [], stock_central
    for i in range(horizonte):
        wk = fc.add_weeks(desde, i)
        stock = stock - dem[i] + entradas.get(wk, 0.0) - tprog.get(wk, 0.0)
        serie.append({"semana": wk, "stock_final": stock})
    return serie, seguridad, stock_central


@app.get("/api/simular_regional")
def simular_regional(sku: str, semana: str, opciones: str = ""):
    """Simula enviar mercancía de CENTRAL a Regional: comprueba que el stock de CENTRAL no se
    compromete. Compara varias cantidades (opciones='1200,1000') y dice cuál es mejor."""
    try:
        cantidades = [float(x) for x in opciones.split(",") if x.strip()]
    except ValueError:
        cantidades = []
    if not cantidades:
        raise HTTPException(400, "indica cantidades a comparar, p.ej. opciones=1200,1000")
    with dbmod.db() as c:
        lead = c.execute("SELECT lead_regional FROM skus WHERE sku=?", (sku,)).fetchone()
        lead = (lead["lead_regional"] if lead and lead["lead_regional"] else 4)
        nombre = _nombre_sku(sku)
    serie, seguridad, stock_central_actual = _proyeccion_central(sku)
    idx = next((i for i, p in enumerate(serie) if p["semana"] == semana), None)
    if idx is None:
        raise HTTPException(400, f"la semana {semana} está fuera del horizonte")
    stock_central_semana = serie[idx]["stock_final"]

    resultados = []
    for q in cantidades:
        min_post, semana_min = float("inf"), None
        for i in range(idx, len(serie)):
            ajustado = serie[i]["stock_final"] - q
            if ajustado < min_post:
                min_post, semana_min = ajustado, serie[i]["semana"]
        aguanta = min_post >= seguridad
        resultados.append({
            "uds": round(q), "stock_central_tras_envio": round(stock_central_semana - q),
            "min_central_despues": round(min_post), "semana_min": semana_min,
            "aguanta": aguanta, "margen": round(min_post - seguridad),
            "llegada_regional": fc.add_weeks(semana, lead),
        })
    ok = [x for x in resultados if x["aguanta"]]
    reco = max(ok, key=lambda x: x["uds"])["uds"] if ok else 0
    return {"sku": sku, "nombre": nombre, "semana": semana,
            "stock_central_actual": round(stock_central_actual),
            "stock_central_semana": round(stock_central_semana), "stock_seguridad": round(seguridad),
            "lead_regional": lead, "opciones": resultados, "recomendado": reco}


# ===========================================================================
# DASHBOARD
# ===========================================================================
# Avisos de compra proactivos: qué pedidos hay que LANZAR ya (o pronto) según el
# reorder point de cada producto (pedir_antes_de = rotura − lead_time semanas).
# Los XL nunca disparan pedido propio (se piden junto a su base; regla usuaria).
XL_NO_PEDIR = set()
XL_ACOMPANA = {}
# lotes habituales de fabricación (para redondear la cantidad sugerida)
LOTES_HABITUALES = {}


def _recetas_map():
    """{producto: [(materia, factor), ...]} — lo que consume fabricar un DUPLO."""
    out = {}
    with dbmod.db() as c:
        for r in c.execute("SELECT producto, materia, factor FROM recetas"):
            out.setdefault(r["producto"], []).append((r["materia"], r["factor"] or 1))
    return out


def _avisos_compra(todos, recetas=None):
    """Productos que hay que REPONER: no hay nada en camino que tape la caída.

    Deja fuera los que solo tienen problema de calendario (pedido lanzado que llega
    tarde) — esos van en `_avisos_calendario`, porque no se arreglan comprando más.
    """
    recetas = _recetas_map() if recetas is None else recetas
    hoy = fc.semana_actual()
    limite = fc.add_weeks(hoy, 3)
    avisos = []
    for f in todos:
        if f["sku"] in XL_NO_PEDIR or f.get("nivel") == "descatalogando" or f.get("sin_historico"):
            continue
        if f.get("tipo_riesgo") == "calendario":
            continue
        pa = f.get("pedir_antes_de")
        if not pa:
            continue
        if pa <= hoy:
            estado = "YA"
        elif pa <= limite:
            estado = "PRONTO"
        else:
            continue
        cant = f.get("cantidad_recomendada") or 0
        if cant <= 0:
            continue
        lote = LOTES_HABITUALES.get(f["sku"])
        sugerido = max(1, round(cant / lote)) * lote if lote else round(cant)
        # los DUPLOs no se compran: se fabrican mandando materia al manipulador
        materias = [{"sku": m, "nombre": _nombre_sku(m), "uds": round(sugerido * fac)}
                    for m, fac in recetas.get(f["sku"], [])]
        avisos.append({
            "sku": f["sku"], "nombre": f["nombre"], "estado": estado,
            "pedir_antes_de": pa, "semana_rotura": f.get("semana_rotura"),
            "venta_media": f.get("venta_media"),
            "cantidad_recomendada": round(cant), "lote_sugerido": sugerido,
            "xl_acompana": XL_ACOMPANA.get(f["sku"]),
            "fabricar": bool(materias), "materias": materias,
        })
    avisos.sort(key=lambda a: (a["estado"] != "YA", a["pedir_antes_de"] or "9999"))
    return avisos


def _avisos_calendario(todos):
    """Productos con el pedido YA LANZADO que llega después de la caída.

    No se arreglan comprando más: o se adelanta la entrega, o se asume el tramo bajo
    seguridad a sabiendas. Antes desaparecían de los avisos (cantidad recomendada 0).
    """
    avisos = []
    for f in todos:
        if f.get("tipo_riesgo") != "calendario" or f.get("sin_historico"):
            continue
        ec = f.get("entrada_que_cubre") or {}
        avisos.append({
            "sku": f["sku"], "nombre": f["nombre"],
            "semana_rotura": f.get("semana_rotura"),
            "semanas_bajo_seguridad": f.get("semanas_bajo_seguridad"),
            "deficit_max": round(f.get("deficit_max") or 0),
            "adelanto_semanas": f.get("adelanto_semanas"),
            "entrada_semana": ec.get("semana"), "entrada_uds": round(ec.get("uds") or 0),
            "stock_actual": f.get("stock_actual"), "venta_media": f.get("venta_media"),
            "stock_seguridad": f.get("stock_seguridad"),
        })
    avisos.sort(key=lambda a: a["semana_rotura"] or "9999")
    return avisos


@app.get("/api/avisos_compra")
def avisos_compra():
    todos = forecast_all()
    return {"avisos": _avisos_compra(todos), "calendario": _avisos_calendario(todos)}


@app.get("/api/dashboard")
def dashboard():
    with dbmod.db() as c:
        n_skus = c.execute("SELECT COUNT(*) n FROM skus WHERE principal=1").fetchone()["n"]
        n_pend = c.execute("SELECT COUNT(*) n FROM orders WHERE estado NOT IN ('Recibido','Propuesto','Por confirmar','En estudio','Cancelado')").fetchone()["n"]
    todos = forecast_all()
    alertas = [f for f in todos if f["nivel"] in ("critico", "planificar")]
    # cobertura por producto (todas). La cobertura del Panel se calcula SIN contar
    # las entradas/pedidos futuros: cuántas semanas aguanta el STOCK ACTUAL (justo
    # antes de que llegue el siguiente pedido). Ordenada de menor a mayor.
    coberturas = sorted(
        [{"sku": f["sku"], "nombre": f["nombre"], "venta_media": f["venta_media"],
          "stock_actual": f["stock_actual"], "en_transito": f["en_transito"],
          "cobertura_semanas": f.get("cobertura_sin_entradas"),
          "semana_rotura": f.get("semana_rotura_sin_entradas"),
          "cobertura_con_entradas": f["cobertura_semanas"],
          "nivel": f["nivel"], "pedir_antes_de": f["pedir_antes_de"]} for f in todos],
        key=lambda x: (x["cobertura_semanas"] is None, x["cobertura_semanas"] or 0))
    return {
        "n_skus": n_skus,
        "pedidos_pendientes": n_pend,
        "criticos": len([a for a in alertas if a["nivel"] == "critico"]),
        "planificar": len([a for a in alertas if a["nivel"] == "planificar"]),
        "alertas": alertas[:15],
        "coberturas": coberturas,
        "avisos_compra": _avisos_compra(todos),
        "avisos_calendario": _avisos_calendario(todos),
        "plan_propuestas": _plan_propuestas(),
    }


def _plan_propuestas():
    """Pedidos del plan de compras (estado 'Propuesto') ordenados por fecha límite de
    lanzamiento (fecha_pedido). YA = ya vencida · PRONTO = en las próximas 3 semanas."""
    hoy = dt.date.today()
    out = []
    with dbmod.db() as c:
        for r in c.execute("""SELECT id, n_pedido, sku, producto, proveedor, uds_previstas, fecha_pedido,
                                     fecha_entrada, notas FROM orders WHERE estado='Propuesto'
                              ORDER BY fecha_pedido IS NULL, fecha_pedido, fecha_entrada"""):
            try:
                lanzar = dt.date.fromisoformat(r["fecha_pedido"]) if r["fecha_pedido"] else None
            except (ValueError, TypeError):
                lanzar = None
            if lanzar is None:
                estado = "SIN FECHA"
            elif lanzar <= hoy:
                estado = "YA"
            elif lanzar <= hoy + dt.timedelta(days=21):
                estado = "PRONTO"
            else:
                estado = "MAS ADELANTE"
            out.append({"id": r["id"], "n_pedido": r["n_pedido"], "sku": r["sku"], "nombre": r["producto"] or r["sku"],
                        "proveedor": r["proveedor"], "uds": r["uds_previstas"], "lanzar": r["fecha_pedido"],
                        "llega": r["fecha_entrada"], "estado": estado, "notas": r["notas"] or ""})
    return out


def _datos_informe():
    """KPIs + datos por producto que alimentan los informes (PDF y HTML)."""
    todos = forecast_all()
    alertas = [f for f in todos if f["nivel"] in ("critico", "planificar")]
    with dbmod.db() as c:
        n_pend = c.execute("SELECT COUNT(*) n FROM orders WHERE estado!='Recibido'").fetchone()["n"]
    kpis = {"n_skus": len(todos),
            "pedidos_en_curso": n_pend,
            "criticos": len([a for a in alertas if a["nivel"] == "critico"]),
            "planificar": len([a for a in alertas if a["nivel"] == "planificar"])}
    # datos por producto (serie a 35 semanas)
    with dbmod.db() as c:
        trf = {r["sku"]: r["u"] for r in c.execute(
            "SELECT sku, SUM(uds) u FROM transfers WHERE estado='En tránsito' GROUP BY sku")}
        # primera reposicion del calendario por SKU (peticion CFO): la entrada de fabrica
        # mas proxima aun no recibida, con su semana ISO y las unidades pendientes.
        repo1 = {}
        q = ("SELECT sku, fecha_entrada, semana, "
             "uds_previstas - COALESCE(uds_recibidas, 0) AS pend FROM orders "
             "WHERE estado != 'Recibido' AND fecha_entrada IS NOT NULL AND fecha_entrada != '' "
             "ORDER BY fecha_entrada")
        for r in c.execute(q):
            if r["sku"] in repo1 or (r["pend"] or 0) <= 0:
                continue
            # la semana sale SIEMPRE de fecha_entrada (la columna 'semana' se quedaba vieja al mover
            # un pedido y el informe mostraba repos "retrasadas" que no lo estaban — 6-oct-2026)
            try:
                wk = fc.date_to_year_week(dt.date.fromisoformat(r["fecha_entrada"][:10]))
            except (ValueError, TypeError):
                wk = r["semana"]
            repo1[r["sku"]] = {"semana": wk, "uds": round(r["pend"])}
    productos = []
    for f in todos:
        productos.append({
            "sku": f["sku"], "nombre": f["nombre"], "venta_media": f["venta_media"],
            "stock_actual": f["stock_actual"], "en_transito": f["en_transito"],
            "trf_regional": trf.get(f["sku"], 0),
            "repo_semana": (repo1.get(f["sku"]) or {}).get("semana"),
            "repo_uds": (repo1.get(f["sku"]) or {}).get("uds"),
            "cobertura_semanas": f["cobertura_semanas"], "semana_rotura": f["semana_rotura"],
            "semana_rotura_sin_entradas": f.get("semana_rotura_sin_entradas"),
            "nivel": f["nivel"], "pedir_antes_de": f["pedir_antes_de"],
            "cantidad_recomendada": f["cantidad_recomendada"],
            "stock_seguridad": f["stock_seguridad"],
            "modelo_dominante": f.get("modelo_dominante"), "tendencia_sem": f.get("tendencia_sem"),
            "serie": [{"semana": p["semana"], "stock_final": p["stock_final"],
                       "bajo_seguridad": p["bajo_seguridad"]} for p in f["serie"][:35]],
        })
    return kpis, productos, dt.date.today().isoformat()


@app.get("/api/informe")
def descargar_informe():
    """Informe ejecutivo del Panel en PDF (se descarga). Proyección a 35 semanas."""
    kpis, productos, fecha = _datos_informe()
    pdf = informe_pdf.generar_pdf(kpis, productos, fecha)
    return Response(content=pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="Informe_MRP_{fecha}.pdf"'})


@app.get("/api/informe_html")
def informe_html():
    """El mismo informe, pero como página interactiva y autocontenida (funciona sin
    internet y se puede enviar por correo tal cual)."""
    kpis, productos, fecha = _datos_informe()
    html = informemod.generar_html(kpis, productos, fecha)
    return Response(content=html, media_type="text/html; charset=utf-8", headers={
        "Content-Disposition": f'inline; filename="Informe_MRP_{fecha}.html"'})


# ===========================================================================
# IMPORTACIÓN DE FICHEROS
# ===========================================================================
def _save_upload(file: UploadFile) -> str:
    # copia de seguridad antes de tocar la base: importar sobrescribe datos y hasta
    # ahora la única red era acordarse de copiar el fichero a mano
    dbmod.backup(f"import_{os.path.splitext(file.filename or 'fichero')[0]}")
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = os.path.join(UPLOAD_DIR, f"{ts}_{file.filename}")
    with open(dest, "wb") as out:
        shutil.copyfileobj(file.file, out)
    return dest


def _log_import(tipo, fichero, filas, resumen):
    with dbmod.db() as c:
        c.execute("INSERT INTO imports (tipo, fichero, fecha, filas, resumen) "
                  "VALUES (?,?,?,?,?)", (tipo, os.path.basename(fichero),
                  dt.datetime.now().isoformat(timespec="seconds"), filas, resumen))


@app.post("/api/import/cronologia")
async def import_cronologia(file: UploadFile = File(...)):
    path = _save_upload(file)
    registros, fecha = parsers.parse_cronologia(path)
    with dbmod.db() as c:
        for r in registros:
            c.execute("""INSERT INTO stock_snapshots (sku, almacen, fecha, unidades)
                         VALUES (?,?,?,?)
                         ON CONFLICT(sku, almacen, fecha)
                         DO UPDATE SET unidades=excluded.unidades""",
                      (r["sku"], r["almacen"], r["fecha"], r["unidades"]))
        # reconciliar transferencias: si el stock ya reapareció en el almacén destino
        # (ETA <= fecha del snapshot), la transferencia deja de estar "en tránsito".
        reconciliadas = 0
        if fecha:
            almacenes_import = {r["almacen"] for r in registros}
            for r in c.execute("SELECT id, destino, fecha_llegada FROM transfers "
                               "WHERE estado='En tránsito'").fetchall():
                if r["destino"] in almacenes_import and r["fecha_llegada"] and \
                        r["fecha_llegada"] <= fecha:
                    c.execute("UPDATE transfers SET estado='Recibido' WHERE id=?", (r["id"],))
                    reconciliadas += 1
    resumen = f"{len(registros)} registros de stock, snapshot {fecha}"
    if reconciliadas:
        resumen += f", {reconciliadas} transferencia(s) reconciliada(s)"
    _log_import("cronologia", path, len(registros), resumen)
    return {"ok": True, "registros": len(registros), "fecha": fecha,
            "reconciliadas": reconciliadas, "resumen": resumen}


@app.post("/api/import/entradas")
async def import_entradas(file: UploadFile = File(...)):
    """Importa las recepciones físicas en almacén ('Entrada de Producto'):
    registra las entradas y marca como recibidos los pedidos de fábrica que cuadran."""
    path = _save_upload(file)
    recs = parsers.parse_entradas_producto(path)
    reconc = 0
    with dbmod.db() as c:
        for r in recs:
            c.execute("""INSERT INTO receptions
                (reception_id, sku, almacen, fecha, semana, uds, uds_recibidas, estado, albaran)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(reception_id, sku, almacen) DO UPDATE SET
                  uds=excluded.uds, uds_recibidas=excluded.uds_recibidas,
                  estado=excluded.estado, fecha=excluded.fecha, semana=excluded.semana""",
                (r["reception_id"], r["sku"], r["almacen"], r["fecha"], r["semana"],
                 r["uds"], r["uds_recibidas"], r["estado"], r["albaran"]))
            # reconciliar: cerrar un pedido de fábrica pendiente que cuadre por SKU y uds
            if r["uds_recibidas"] and r["uds_recibidas"] > 0:
                ped = c.execute("""SELECT id, uds_previstas FROM orders
                    WHERE sku=? AND estado!='Recibido'
                    ORDER BY ABS(COALESCE(uds_previstas,0)-?) ASC LIMIT 1""",
                    (r["sku"], r["uds_recibidas"])).fetchone()
                if ped and abs((ped["uds_previstas"] or 0) - r["uds_recibidas"]) <= \
                        max(50, r["uds_recibidas"] * 0.1):
                    c.execute("UPDATE orders SET estado='Recibido', uds_recibidas=?, "
                              "fecha_entrada=? WHERE id=?",
                              (r["uds_recibidas"], r["fecha"], ped["id"]))
                    reconc += 1
    tot = sum(r["uds_recibidas"] or 0 for r in recs)
    resumen = (f"{len(recs)} líneas de entrada, {round(tot)} uds recibidas, "
               f"{reconc} pedido(s) reconciliado(s)")
    _log_import("entradas", path, len(recs), resumen)
    return {"ok": True, "lineas": len(recs), "uds": round(tot),
            "reconciliadas": reconc, "resumen": resumen}


@app.get("/api/receptions")
def list_receptions(semana: str = None, almacen: str = None, limit: int = 500):
    q = ("SELECT r.*, s.nombre FROM receptions r LEFT JOIN skus s ON s.sku=r.sku "
         "WHERE 1=1")
    args = []
    if semana:
        q += " AND r.semana=?"
        args.append(semana)
    if almacen:
        q += " AND r.almacen=?"
        args.append(almacen)
    q += " ORDER BY r.fecha DESC LIMIT ?"
    args.append(limit)
    with dbmod.db() as c:
        rows = c.execute(q, tuple(args)).fetchall()
        # semanas y almacenes disponibles para los filtros
        semanas = [r["semana"] for r in c.execute(
            "SELECT DISTINCT semana FROM receptions WHERE semana IS NOT NULL ORDER BY semana DESC")]
    data = [dict(r) for r in rows]
    return {"receptions": data, "semanas": semanas,
            "total_uds": round(sum(r["uds_recibidas"] or 0 for r in data))}


def _guarda_ventas_semana(c, semana, canal, ventas_semana, bmap):
    """Explota a base, reparte Regional/CENTRAL y guarda las ventas de una semana/canal."""
    vp, vpc = {}, {}
    for v in ventas_semana:
        vp[v["sku"]] = vp.get(v["sku"], 0.0) + v["unidades"]
        vpc[v["sku"]] = vpc.get(v["sku"], 0.0) + v.get("uds_regional", 0.0)
    demanda_base, _ = parsers.explotar_a_base(vp, bmap)
    demanda_can, _ = parsers.explotar_a_base(vpc, bmap)
    for base_sku, uds in demanda_base.items():
        c.execute("""INSERT INTO sales_weekly (sku, semana, canal, unidades)
                     VALUES (?,?,?,?) ON CONFLICT(sku, semana, canal)
                     DO UPDATE SET unidades=excluded.unidades""", (base_sku, semana, canal, uds))
        can = demanda_can.get(base_sku, 0.0)
        _upsert_wh_sale(c, base_sku, "REGIONAL", semana, canal, can)
        _upsert_wh_sale(c, base_sku, "CENTRAL", semana, canal, max(0.0, uds - can))
    return len(demanda_base)


@app.post("/api/import/shopify")
async def import_shopify(file: UploadFile = File(...), semana: str = Form(None),
                         canal: str = Form("B2B")):
    path = _save_upload(file)
    # --- fichero multi-semana (con columna Week): carga todo el histórico de golpe ---
    with open(path, newline="", encoding="utf-8-sig") as fh:
        cab = next(__import__("csv").reader(fh), None)
    if cab and parsers._detecta_columnas(cab)["week"] is not None:
        ventas, sin_mapear, semanas = parsers.parse_shopify_sales_multi(
            path, _nombre_a_sku(), canal, aliases=_aliases())
        bmap = _bom_map()
        with dbmod.db() as c:
            # reemplazar este canal en las semanas presentes (evita restos)
            for wk in semanas:
                c.execute("DELETE FROM sales_weekly WHERE semana=? AND canal=?", (wk, canal))
                c.execute("DELETE FROM sales_warehouse_weekly WHERE semana=? AND canal=?", (wk, canal))
            porsem = {}
            for v in ventas:
                porsem.setdefault(v["semana"], []).append(v)
            nbase = 0
            for wk in semanas:
                nbase += _guarda_ventas_semana(c, wk, canal, porsem.get(wk, []), bmap)
                _recompute_total(c, wk)
        resumen = (f"{len(semanas)} semanas ({semanas[0]}→{semanas[-1]}), {len(ventas)} filas "
                   f"→ {nbase} registros base ({canal}); {len(sin_mapear)} títulos sin mapear")
        _log_import("shopify", path, len(semanas), resumen)
        return {"ok": True, "multi": True, "semanas": len(semanas),
                "rango": [semanas[0], semanas[-1]], "canal": canal,
                "sin_mapear": sin_mapear[:20], "resumen": resumen}

    # --- fichero de una sola semana (comportamiento anterior) ---
    if not semana:
        # detectar la semana del nombre del fichero (…_2026-06-22_to_2026-06-28.csv)
        semana = parsers.semana_de_nombre(file.filename) or fc.add_weeks(fc.semana_actual(), -1)
    # 1) mapear títulos -> pseudo-SKU
    ventas, sin_mapear = parsers.parse_shopify_sales(path, _nombre_a_sku(), semana, canal,
                                                     aliases=_aliases())
    ventas_pseudo = {v["sku"]: v["unidades"] for v in ventas}
    ventas_pseudo_can = {v["sku"]: v.get("uds_regional", 0) for v in ventas}
    bmap = _bom_map()
    # 2) explotar cada pseudo-SKU a demanda de producto base (× uds del BOM)
    demanda_base, sin_bom = parsers.explotar_a_base(ventas_pseudo, bmap)
    demanda_can, _ = parsers.explotar_a_base(ventas_pseudo_can, bmap)
    with dbmod.db() as c:
        for base_sku, uds in demanda_base.items():
            c.execute("""INSERT INTO sales_weekly (sku, semana, canal, unidades)
                         VALUES (?,?,?,?)
                         ON CONFLICT(sku, semana, canal)
                         DO UPDATE SET unidades=excluded.unidades""",
                      (base_sku, semana, canal, uds))
            # desglose por almacén: Regional vs resto (CENTRAL)
            can = demanda_can.get(base_sku, 0.0)
            _upsert_wh_sale(c, base_sku, "REGIONAL", semana, canal, can)
            _upsert_wh_sale(c, base_sku, "CENTRAL", semana, canal, max(0.0, uds - can))
        _recompute_total(c, semana)   # TOTAL = suma de todos los canales
    resumen = (f"{len(ventas)} títulos mapeados → {len(demanda_base)} productos base "
               f"({canal} {semana}); {len(sin_mapear)} sin mapear")
    _log_import("shopify", path, len(demanda_base), resumen)
    return {"ok": True, "titulos_mapeados": len(ventas), "productos_base": len(demanda_base),
            "sin_mapear": sin_mapear, "semana": semana, "canal": canal}


def _upsert_wh_sale(c, sku, almacen, semana, canal, uds):
    c.execute("""INSERT INTO sales_warehouse_weekly (sku, almacen, semana, canal, unidades)
                 VALUES (?,?,?,?,?)
                 ON CONFLICT(sku, almacen, semana, canal)
                 DO UPDATE SET unidades=excluded.unidades""",
              (sku, almacen, semana, canal, uds))


def _recompute_total(c, semana):
    """TOTAL de la semana = ventas reales (suma de canales reales) si existen;
    si aún no hay ventas reales, se usa el respaldo del MRP (forecast del Excel).
    Así no se duplica demanda (MRP + real) en semanas ya realizadas."""
    reales = c.execute("SELECT sku, SUM(unidades) u, SUM(importe) i FROM sales_weekly "
                       "WHERE semana=? AND canal NOT IN ('TOTAL','MRP') GROUP BY sku",
                       (semana,)).fetchall()
    fuente = reales
    if not fuente:
        fuente = c.execute("SELECT sku, SUM(unidades) u, SUM(importe) i FROM sales_weekly "
                           "WHERE semana=? AND canal='MRP' GROUP BY sku", (semana,)).fetchall()
    # reconstruir el TOTAL desde cero para esa semana
    c.execute("DELETE FROM sales_weekly WHERE semana=? AND canal='TOTAL'", (semana,))
    for r in fuente:
        c.execute("INSERT INTO sales_weekly (sku, semana, canal, unidades, importe) "
                  "VALUES (?,?,'TOTAL',?,?)", (r["sku"], semana, r["u"], r["i"]))


@app.post("/api/import/bom")
async def import_bom(file: UploadFile = File(...)):
    """Carga el mapeo pseudo-SKU -> producto base (SKU.xlsx) y marca los productos reales."""
    path = _save_upload(file)
    data = parsers.parse_bom(path)
    with dbmod.db() as c:
        c.execute("DELETE FROM bom")
        # alta de todos los pseudo-SKUs con su nombre y clase
        for sku, meta in data["productos"].items():
            c.execute("INSERT OR IGNORE INTO skus (sku) VALUES (?)", (sku,))
            c.execute("UPDATE skus SET nombre=COALESCE(NULLIF(?,''), nombre), clase=? WHERE sku=?",
                      (meta["nombre"], meta["clase"], sku))
        # BOM
        for b in data["bom"]:
            c.execute("INSERT OR REPLACE INTO bom (pseudo_sku, base_sku, uds) VALUES (?,?,?)",
                      (b["pseudo_sku"], b["base_sku"], b["uds"]))
        # marcar productos base (los que aparecen en la columna 'Base')
        c.execute("UPDATE skus SET es_base=0")
        for base in data["bases"]:
            c.execute("INSERT OR IGNORE INTO skus (sku) VALUES (?)", (base,))
            c.execute("UPDATE skus SET es_base=1 WHERE sku=?", (base,))
        dbmod.aplicar_overrides_nombre(c)
        dbmod.clasificar_productos(c)
    resumen = (f"{len(data['productos'])} pseudo-SKUs, {len(data['bom'])} líneas BOM, "
               f"{len(data['bases'])} productos base")
    _log_import("bom", path, len(data["bom"]), resumen)
    return {"ok": True, "resumen": resumen, "productos_base": len(data["bases"])}


@app.post("/api/import/mrp")
async def import_mrp(file: UploadFile = File(...), forzar: bool = Form(False)):
    """Carga inicial de una base vacía desde el Excel MRP v10.

    Ya NO es un botón de «recarga»: el maestro bueno es la app. El v10 se quedó con
    los parámetros antiguos (8/2/12 para todos) y los nombres largos del catálogo
    viejo, así que reimportarlo sobre una base con datos machacaba el lead time y el
    stock de seguridad de cada producto. Si la base ya tiene productos, se rechaza.
    """
    with dbmod.db() as c:
        ya_hay = c.execute("SELECT COUNT(*) n FROM skus WHERE principal=1").fetchone()["n"]
    if ya_hay and not forzar:
        raise HTTPException(400,
            f"La base ya tiene {ya_hay} productos con sus parámetros al día. El MRP v10 está "
            "congelado: sus parámetros (8/2/12 para todo) y sus nombres son los antiguos, y "
            "reimportarlo los machacaría. Esta carga solo sirve para arrancar una base vacía. "
            "Si de verdad quieres reconstruir desde el Excel, borra data/mrp.db primero.")
    path = _save_upload(file)
    data = parsers.parse_mrp(path)
    with dbmod.db() as c:
        # SKUs
        for s in data["skus"]:
            c.execute("""INSERT INTO skus (sku, nombre, tipo, estado, proveedor)
                         VALUES (?,?,?,?,?)
                         ON CONFLICT(sku) DO UPDATE SET nombre=excluded.nombre,
                           tipo=excluded.tipo, estado=excluded.estado,
                           proveedor=excluded.proveedor""",
                      (s["sku"], s["nombre"], s["tipo"], s["estado"], s["proveedor"]))
        # nombres comerciales del libro semanal (para el mapeo Shopify)
        for nombre_norm, sku in data["nombres"].items():
            c.execute("INSERT OR IGNORE INTO skus (sku, nombre) VALUES (?,?)", (sku, nombre_norm))
        # parámetros
        for sku, p in data["parametros"].items():
            c.execute("INSERT OR IGNORE INTO skus (sku) VALUES (?)", (sku,))
            c.execute("UPDATE skus SET lead_time=?, stock_seg=?, cobertura=? WHERE sku=?",
                      (p["lead_time"], p["stock_seg"], p["cobertura"], sku))
        # ventas semanales del histórico del MRP (canal 'MRP'); TOTAL se deriva luego
        semanas = set()
        for v in data["sales"]:
            c.execute("""INSERT INTO sales_weekly (sku, semana, canal, unidades)
                         VALUES (?,?,'MRP',?)
                         ON CONFLICT(sku, semana, canal)
                         DO UPDATE SET unidades=excluded.unidades""",
                      (v["sku"], v["semana"], v["unidades"]))
            semanas.add(v["semana"])
        for wk in semanas:
            _recompute_total(c, wk)
        # ventas por almacén (para el forecast de transferencias a Regional)
        for v in data.get("sales_alm", []):
            c.execute("""INSERT INTO sales_warehouse_weekly (sku, almacen, semana, canal, unidades)
                         VALUES (?,?,?,'MRP',?)
                         ON CONFLICT(sku, almacen, semana, canal)
                         DO UPDATE SET unidades=excluded.unidades""",
                      (v["sku"], v["almacen"], v["semana"], v["unidades"]))
        # stock actual por almacén (del último Stock final del libro)
        for st in data["stock"]:
            fecha = fc.year_week_to_date(st["semana"]).isoformat()
            c.execute("""INSERT INTO stock_snapshots (sku, almacen, fecha, unidades)
                         VALUES (?,?,?,?)
                         ON CONFLICT(sku, almacen, fecha)
                         DO UPDATE SET unidades=excluded.unidades""",
                      (st["sku"], st["almacen"], fecha, st["unidades"]))
        # pedidos
        for o in data["orders"]:
            c.execute("""INSERT OR IGNORE INTO orders
                (n_pedido, sku, producto, proveedor, uds_pedidas, uds_previstas,
                 uds_recibidas, fecha_entrada, n_albaran, n_factura, estado)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (o["n_pedido"], o["sku"], o["producto"], o["proveedor"], o["uds_pedidas"],
                 o["uds_previstas"], o["uds_recibidas"], o["fecha_entrada"],
                 o["n_albaran"], o["n_factura"], o["estado"]))
        dbmod.aplicar_overrides_nombre(c)
        dbmod.clasificar_productos(c)
    resumen = (f"{len(data['skus'])} SKUs, {len(data['sales'])} ventas semanales, "
               f"{len(data['stock'])} stocks, {len(data['orders'])} pedidos")
    _log_import("mrp", path, len(data["orders"]), resumen)
    return {"ok": True, "resumen": resumen}


@app.get("/api/cierre/carpetas")
def cierre_carpetas():
    """Carpetas de semana disponibles en ~/Desktop/claude, con los ficheros que tiene cada una."""
    return {"base": cierremod.BASE, "carpetas": cierremod.carpetas_disponibles()}


@app.post("/api/cierre_semanal")
def cierre_semanal(payload: dict):
    """Cierra una semana entera desde su carpeta: ventas, recepciones, snapshot y MNL.

    `dry: true` no escribe nada y devuelve el mismo informe, para revisarlo antes de
    confirmar. La ingesta es incremental, así que repetir el cierre no duplica nada.
    """
    carpeta = (payload.get("carpeta") or "").strip()
    if not carpeta:
        raise HTTPException(400, "Indica la carpeta de la semana (p. ej. w33).")
    dry = bool(payload.get("dry"))
    if not dry:
        dbmod.backup(f"cierre_{carpeta}")
    try:
        inf = cierremod.cerrar(carpeta, dry=dry)
    except FileNotFoundError as e:
        raise HTTPException(400, str(e))
    if not dry:
        resumen = (f"{inf['ventas']} filas de ventas, {inf['recepciones']} recepciones, "
                   f"{inf['snapshots']} stocks, {inf['mnl']} líneas MNL "
                   f"({', '.join(inf['semanas']) or 'sin semanas nuevas'})")
        _log_import("cierre", carpeta, inf["ventas"] + inf["recepciones"], resumen)
    return inf


@app.post("/api/import/costes")
async def import_costes(file: UploadFile = File(...), hoja: str = Form("CFO")):
    """Carga los importes € de los pedidos desde el fichero de fabricantes (hoja CFO).

    El IMPORTE del fichero es el **total del pedido**, así que se guarda en
    `total_pedido` (igual en todas sus líneas) y se reparte entre las líneas de ese
    pedido en `coste_total`, proporcional a las unidades — así el calendario de pagos
    suma exactamente el importe del pedido, aunque la app tenga el pedido partido.
    """
    path = _save_upload(file)
    try:
        costes = parsers.parse_costes_cfo(path, hoja)
    except ValueError as e:
        raise HTTPException(400, str(e))

    actualizados, pedidos_ok, sin_pedido, sin_importe = 0, [], [], []
    with dbmod.db() as c:
        rows = c.execute("SELECT id, n_pedido, sku, uds_previstas, uds_pedidas, proveedor "
                         "FROM orders WHERE n_pedido IS NOT NULL AND n_pedido != ''").fetchall()
        por_pedido = {}
        for r in rows:
            por_pedido.setdefault(parsers.norm_pedido(r["n_pedido"]), []).append(dict(r))
        for ped, lineas in por_pedido.items():
            dato = costes.get(ped)
            if not dato:
                sin_importe.append(ped)
                continue
            total = dato["importe"]
            uds = [(l["uds_previstas"] or l["uds_pedidas"] or 0) for l in lineas]
            suma = sum(uds)
            for l, u in zip(lineas, uds):
                # sin unidades en ninguna línea, se reparte a partes iguales
                parte = total * (u / suma) if suma else total / len(lineas)
                c.execute("UPDATE orders SET coste_total=?, total_pedido=? WHERE id=?",
                          (round(parte, 2), round(total, 2), l["id"]))
                actualizados += 1
            pedidos_ok.append({"n_pedido": ped, "importe": round(total, 2),
                               "lineas": len(lineas)})
        sin_pedido = sorted(set(costes) - set(por_pedido))

    tot = sum(p["importe"] for p in pedidos_ok)
    resumen = (f"{len(pedidos_ok)} pedidos con importe ({tot:,.0f} €) sobre {actualizados} líneas; "
               f"{len(sin_importe)} pedidos de la app sin importe en el fichero; "
               f"{len(sin_pedido)} importes del fichero sin pedido en la app").replace(",", ".")
    _log_import("costes", path, len(pedidos_ok), resumen)
    _audit("costes", f"Importados costes de pedidos: {resumen}")
    return {"ok": True, "resumen": resumen, "importe_total": round(tot, 2),
            "pedidos": pedidos_ok, "sin_importe_en_fichero": sin_importe,
            "sin_pedido_en_app": [{"n_pedido": p, "importe": round(costes[p]["importe"], 2),
                                   "proveedor": costes[p]["proveedor"]} for p in sin_pedido]}


@app.get("/api/imports")
def list_imports():
    with dbmod.db() as c:
        rows = c.execute("SELECT * FROM imports ORDER BY id DESC LIMIT 50").fetchall()
    return [dict(r) for r in rows]


@app.delete("/api/imports/{iid}")
def delete_import(iid: int):
    """Elimina una fila del historial de importaciones (no revierte los datos ya cargados)."""
    with dbmod.db() as c:
        c.execute("DELETE FROM imports WHERE id=?", (iid,))
    return {"ok": True}


# ===========================================================================
# FRONTEND ESTÁTICO
# ===========================================================================
if os.path.isdir(FRONTEND_DIR):
    app.mount("/app", StaticFiles(directory=FRONTEND_DIR, html=True), name="app")

    @app.get("/")
    def root():
        # el index nunca se cachea: así los ?v= de los JS siempre llegan frescos
        return FileResponse(os.path.join(FRONTEND_DIR, "index.html"),
                            headers={"Cache-Control": "no-cache, must-revalidate"})
