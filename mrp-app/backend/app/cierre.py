# -*- coding: utf-8 -*-
"""Cierre semanal: ingesta de la carpeta de la semana (wNN) en un solo paso.

Antes esto solo existía como script de terminal (`tools/cierre_semanal.py`), así que
cerrar una semana exigía lanzar comandos. Aquí está la lógica, que usan tanto la app
(botón «Cerrar semana» en Importar) como el script.

Espera dentro de la carpeta (avisa de lo que falte):
  - Cronología de stock *.xlsx        -> snapshot del domingo por almacén
  - B2B.csv, WEB1.csv, WEB2.csv, WEB3.csv (+ WEB4.csv si existe) -> ventas de la semana
  - Entrada de Producto*.xlsx         -> recepciones (join Almacén<->Detalles)
  - MNLs*.xlsx (opcional)             -> pedidos manuales de el almacen externo

La ingesta es incremental: no duplica nada de lo ya cargado, así que se puede
repetir sin miedo. Con `dry=True` no escribe: devuelve el mismo informe para
previsualizar antes de confirmar.
"""
import re, csv
import unicodedata
import glob
import os
from collections import defaultdict
from datetime import datetime, date

import openpyxl

from .database import DB_PATH, get_conn

# carpeta donde se dejan las carpetas de cada semana
BASE = os.path.expanduser("~/Desktop/semanas")
CANREG = {"zona_regional_1", "zona_regional_2"}

# recepciones conocidas que no son entradas reales y hay que excluir
FAKE = set()

# productos que se fabrican (agrupaciones que no se compran, se manipulan)
DUPLOS = []
def _sin_acentos(t):
    return "".join(c for c in unicodedata.normalize("NFD", str(t or ""))
                   if unicodedata.category(c) != "Mn")


CANALES = [("B2B", "B2B"), ("WEB1", "WEB1"), ("WEB2", "WEB2"), ("WEB3", "WEB3"), ("WEB4", "WEB4")]


def _fecha_semana(txt):
    """Primera fecha reconocible en un texto ('2026-09-14 a 2026-09-20' → 2026-09-14)."""
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", txt)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", txt)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    return None


def wk_str(d):
    y, w, _ = d.isocalendar()
    return "%d-W%02d" % (y, w)


def carpetas_disponibles():
    """Carpetas de semana en ~/Desktop/claude, con qué ficheros tiene cada una."""
    if not os.path.isdir(BASE):
        return []
    out = []
    for nombre in sorted(os.listdir(BASE), reverse=True):
        d = os.path.join(BASE, nombre)
        if not os.path.isdir(d):
            continue
        ficheros = {
            "cronologia": bool(glob.glob(os.path.join(d, "Cronolog*a de stock*.xlsx"))),
            "entradas": bool(glob.glob(os.path.join(d, "Entrada de Producto*.xlsx"))),
            "mnl": bool([f for f in glob.glob(os.path.join(d, "*.xlsx"))
                         if "MNL" in os.path.basename(f).upper()
                         or "REPORTE PEDIDOS" in os.path.basename(f).upper()]),
        }
        ventas = [c for f, c in CANALES if os.path.exists(os.path.join(d, f + ".csv"))]
        ficheros["ventas"] = ventas
        # solo carpetas que parezcan un cierre (tienen al menos uno de los ficheros)
        if ventas or ficheros["cronologia"] or ficheros["entradas"]:
            out.append({"carpeta": nombre, "ruta": d, **ficheros,
                        "completa": bool(ficheros["cronologia"] and ficheros["entradas"] and ventas)})
    return out


def cerrar(carpeta, dry=False):
    """Procesa una carpeta de semana. Devuelve el informe del cierre.

    dry=True -> no escribe nada en la base; sirve para previsualizar.
    """
    D = os.path.join(BASE, carpeta)
    if not os.path.isdir(D):
        raise FileNotFoundError(f"No existe la carpeta {D}")

    con = get_conn()
    cur = con.cursor()
    informe = {"carpeta": carpeta, "dry": dry, "avisos": [], "cuarentena": [], "pasos": [],
               "semanas": [], "ventas": 0, "recepciones": 0, "snapshots": 0, "mnl": 0}

    def paso(txt, n=None):
        informe["pasos"].append({"texto": txt, "n": n})

    try:
        scols = [d[1] for d in cur.execute("PRAGMA table_info(skus)").fetchall()]
        sk = {r["sku"]: dict(zip(scols, r)) for r in cur.execute("select * from skus").fetchall()}
        bom = defaultdict(list)
        for r in cur.execute("SELECT pseudo_sku, base_sku, uds FROM bom").fetchall():
            bom[r["pseudo_sku"]].append((r["base_sku"], r["uds"] or 1))

        def okprod(s):
            return s in sk and (sk[s].get("clase") == "PRODUCTO" or s in DUPLOS)

        def targets_de(raw):
            if raw in DUPLOS:
                return [(raw, 1)]
            m = bom.get(raw, [])
            if m and not (len(m) == 1 and m[0][0] == raw):
                return m
            if okprod(raw):
                return [(raw, 1)]
            return []

        nuevas_semanas = set()

        # ---------- 1) ventas ----------
        for f, canal in CANALES:
            path = os.path.join(D, f + ".csv")
            if not os.path.exists(path):
                if f != "IT":
                    informe["avisos"].append(f"FALTA {f}.csv — ventas de {canal} no cargadas")
                continue
            agg = defaultdict(float)
            wh = defaultdict(float)
            cuarentena = defaultdict(float)
            with open(path, encoding="utf-8-sig") as fh:
                # el export puede venir separado por ';' (visto EN.csv W40, 5-oct-2026)
                _cab = fh.readline(); fh.seek(0)
                rd = csv.DictReader(fh, delimiter=';' if _cab.count(';') > _cab.count(',') else ',')
                # Shopify cambia los nombres de las cabeceras (ES/EN y variantes:
                # "Net items sold", "Artículos netos vendidos", "Articulos vendidos"...)
                # -> se localizan por palabra clave en vez de por nombre exacto.
                cols = {"sku": None, "uds": None, "week": None, "region": None}
                for h in (rd.fieldnames or []):
                    # guiones bajos -> espacios ("items_sold", "sales_province"...)
                    hn = _sin_acentos(h).lower().replace("_", " ")
                    if cols["sku"] is None and "sku" in hn:
                        cols["sku"] = h
                    elif cols["week"] is None and ("week" in hn or "semana" in hn):
                        cols["week"] = h
                    elif cols["region"] is None and ("region" in hn or "shipping" in hn
                                                     or "envio" in hn or "provinc" in hn):
                        cols["region"] = h
                    elif cols["uds"] is None and ("items sold" in hn or "quantity" in hn
                                                  or "cantidad" in hn or "unidades" in hn
                                                  or "articulo" in hn or "vendid" in hn):
                        cols["uds"] = h
                if not cols["sku"] or not cols["uds"]:
                    informe["avisos"].append(
                        f"{f}.csv: no reconozco las columnas ({', '.join(rd.fieldnames or [])}) "
                        "— ventas NO cargadas, revisar el formato del export")
                    continue
                for row in rd:
                    raw = (row.get(cols["sku"]) or "").strip()
                    try:
                        u = float(row.get(cols["uds"]) or 0)
                    except (ValueError, TypeError):
                        continue
                    if not u or not raw:
                        continue
                    wk_raw = (row.get(cols["week"]) or "").strip() if cols["week"] else ""
                    # export sin columna Week: todas las filas son de la semana de la carpeta
                    # Shopify cambia el formato de la semana: '2026-09-14', '2026-09-14 a 2026-09-20',
                    # '14/09/2026'… → nos quedamos con la PRIMERA fecha que aparezca (lunes de la semana)
                    fd = _fecha_semana(wk_raw) if wk_raw else None
                    semana = (wk_str(fd) if fd
                              else f"2026-W{int(''.join(c for c in carpeta if c.isdigit())):02d}")
                    reg = (row.get(cols["region"]) or "").strip().lower() if cols["region"] else ""
                    alm = "REGIONAL" if reg in CANREG else "CENTRAL"
                    t = targets_de(raw)
                    if not t:
                        if raw not in sk:
                            cuarentena[raw] += u
                        continue
                    for base, fac in t:
                        if not okprod(base):
                            continue
                        agg[(base, semana)] += u * fac
                        wh[(base, alm, semana)] += u * fac
            for (b, w) in list(agg):
                if cur.execute("SELECT 1 FROM sales_weekly WHERE sku=? AND semana=? AND canal=?",
                               (b, w, canal)).fetchone():
                    del agg[(b, w)]
                    for a in ("CENTRAL", "REGIONAL"):
                        wh.pop((b, a, w), None)
            if not dry:
                for (b, w), u in agg.items():
                    cur.execute("INSERT INTO sales_weekly(sku,semana,canal,unidades,importe) "
                                "VALUES(?,?,?,?,0)", (b, w, canal, u))
                for (b, a, w), u in wh.items():
                    cur.execute("INSERT INTO sales_warehouse_weekly(sku,almacen,semana,canal,unidades) "
                                "VALUES(?,?,?,?,?)", (b, a, w, canal, u))
            nuevas_semanas |= {w for (_, w) in agg}
            informe["ventas"] += len(agg)
            for s2, u in cuarentena.items():
                informe["cuarentena"].append(
                    f"{s2} ({round(u)} uds en {canal}) — SKU desconocido, PREGUNTAR a la usuaria")
            paso(f"Ventas {canal}", len(agg))

        # ---------- 2) recepciones ----------
        ent_files = glob.glob(os.path.join(D, "Entrada de Producto*.xlsx"))
        ent_sem = defaultdict(float)
        if ent_files:
            went = openpyxl.load_workbook(ent_files[0], read_only=True, data_only=True)

            def totales_evento(hoja):
                """{reception_id: total de productos recibidos} de la hoja de evento."""
                out = {}
                if hoja not in went.sheetnames:
                    return out
                rr = went[hoja].iter_rows(values_only=True)
                hdr = next(rr, None) or ()
                def idx(*claves):
                    for i, h in enumerate(hdr):
                        hn = _sin_acentos(h).strip().lower()
                        if any(k in hn for k in claves):
                            return i
                    return None
                i_rid, i_tot = idx("reception id"), idx("productos recibidos")
                if i_rid is None or i_tot is None:
                    return out
                for row in rr:
                    if len(row) > max(i_rid, i_tot) and row[i_rid]:
                        try:
                            out[str(row[i_rid]).strip()] = float(row[i_tot] or 0)
                        except (ValueError, TypeError):
                            pass
                return out

            def fmap(sheet):
                if sheet not in went.sheetnames:
                    return {}
                ws = went[sheet]
                hdr = [str(c) for c in list(ws.iter_rows(min_row=1, max_row=1, values_only=True))[0]]
                # una hoja con SOLO eventos pendientes no trae la columna de llegada (visto W40, 5-oct-2026)
                iF = hdr.index("Fecha de llegada (CEST)") if "Fecha de llegada (CEST)" in hdr else None
                iR = hdr.index("Reception ID")
                iE = hdr.index("Estado del evento")
                # anomalía + tipo de envío: una 'unexpected_arrival' en 'box' NO es una entrada
                # de laboratorio (son devoluciones B2B que vuelven a stock — la usuaria 21-sep-2026)
                iA = hdr.index("Anomalía") if "Anomalía" in hdr else None
                iT = hdr.index("Tipo de envío") if "Tipo de envío" in hdr else None
                m = {}
                for r in ws.iter_rows(min_row=2, values_only=True):
                    if len(r) <= max(iR, iE) or r[iR] is None:
                        continue
                    fch = r[iF] if iF is not None and len(r) > iF else None
                    if isinstance(fch, str):
                        try:
                            fch = datetime.fromisoformat(fch[:19])
                        except ValueError:
                            fch = None
                    anom = str(r[iA] or "").strip().lower() if iA is not None and len(r) > iA else ""
                    tipo = str(r[iT] or "").strip().lower() if iT is not None and len(r) > iT else ""
                    m[str(r[iR]).strip()] = (fch.date() if fch else None, r[iE], anom, tipo)
                return m

            agg = defaultdict(float)
            meta = {}
            taras = defaultdict(float)
            for sh, alm in (("Detalles 20", "CENTRAL"), ("Detalles 9", "REGIONAL")):
                if sh not in went.sheetnames:
                    continue
                mm = fmap(sh.replace("Detalles", "Almacén"))
                tot_ev = totales_evento(sh.replace("Detalles", "Almacén"))
                # el almacen externo repite a veces la MISMA línea de detalle N veces (una por
                # caja del palet) con la cantidad TOTAL en cada una: sumarlas
                # multiplicaría la entrada (visto x18 en el TRF020, 7-sep-2026).
                # Se recogen crudas y se deduplican solo si el total del evento lo
                # confirma, para no perder una línea legítimamente repetida.
                crudas = defaultdict(list)
                for r in went[sh].iter_rows(min_row=2, values_only=True):
                    if not r or r[0] is None:
                        continue
                    rid = str(r[0]).strip()
                    if rid in FAKE:
                        continue
                    try:
                        u = float(r[4] or 0)
                    except (ValueError, TypeError):
                        u = 0.0
                    if not u or not r[2]:
                        continue
                    lote = str(r[1] or "")
                    crudas[rid].append((str(r[2]).strip(), lote, u))
                for rid, filas in crudas.items():
                    unicas = list(dict.fromkeys(filas))
                    total = tot_ev.get(rid)
                    usar = filas
                    if (len(unicas) < len(filas) and total
                            and abs(sum(f[2] for f in unicas) - total) < 1
                            <= abs(sum(f[2] for f in filas) - total)):
                        usar = unicas
                        informe["avisos"].append(
                            f"Recepción {rid}: el fichero repetía las líneas "
                            f"{len(filas)}/{len(unicas)} veces — deduplicado "
                            "(si no, la entrada se habría multiplicado)")
                    for sku, _lote, u in usar:
                        # 'tara' no es un producto: es la caja de taras (producto que
                        # estropeó el cliente, va todo mezclado y acaba en la oficina)
                        if sku.lower() == "tara":
                            taras[(rid, alm)] += u
                        else:
                            agg[(rid, sku, alm)] += u
                        meta[(rid, alm)] = mm.get(rid, (None, None, "", ""))
            ntara, udstara = 0, 0.0
            for (rid, alm), u in taras.items():
                fch = meta.get((rid, alm), (None, None, "", ""))[0]
                if cur.execute("SELECT 1 FROM taras WHERE reception_id=? AND almacen=? AND fecha IS ?",
                               (rid, alm, fch.isoformat() if fch else None)).fetchone():
                    continue
                if not dry:
                    cur.execute("""INSERT OR IGNORE INTO taras
                                   (reception_id, almacen, fecha, semana, uds) VALUES (?,?,?,?,?)""",
                                (rid, alm, fch.isoformat() if fch else None,
                                 wk_str(fch) if fch else None, u))
                ntara += 1
                udstara += u
            if ntara:
                informe["taras"] = {"lineas": ntara, "uds": round(udstara)}
                paso(f"Taras a la caja ({round(udstara)} uds)", ntara)
            nrec = 0
            cur.execute("""CREATE TABLE IF NOT EXISTS devoluciones (
                return_id TEXT NOT NULL, sku TEXT NOT NULL, uds REAL NOT NULL,
                fecha_declarada TEXT, fecha_procesada TEXT, estado TEXT,
                semana_decl TEXT, semana_proc TEXT, UNIQUE(return_id, sku))""")
            reingresos = []
            for (rid, s2, alm), u in agg.items():
                fch, est, anom, tipo = meta.get((rid, alm), (None, None, "", ""))
                if anom == "unexpected_arrival" and tipo == "box" and okprod(s2) and alm == "CENTRAL":   # solo producto MRP y solo en CENTRAL: en Regional las cajas "inesperadas" son los TRF desde CENTRAL
                    # devolución B2B que vuelve a stock: suma stock pero NO es entrada de laboratorio
                    # → va a `devoluciones` (reingresada), nunca a `receptions` (la usuaria 21-sep-2026)
                    if not cur.execute("SELECT 1 FROM devoluciones WHERE return_id=? AND sku=?",
                                       (rid, s2)).fetchone():
                        if not dry:
                            cur.execute("""INSERT INTO devoluciones(return_id, sku, uds, fecha_declarada,
                                           fecha_procesada, estado, semana_decl, semana_proc)
                                           VALUES (?,?,?,?,?,?,?,?)""",
                                        (rid, s2, u, fch.isoformat() if fch else None,
                                         fch.isoformat() if fch else None, "RECEIVED",
                                         wk_str(fch) if fch else None, wk_str(fch) if fch else None))
                        reingresos.append(f"{rid} {s2} {round(u)} uds")
                    continue
                if cur.execute("SELECT 1 FROM receptions WHERE reception_id=? AND sku=? AND almacen=?",
                               (rid, s2, alm)).fetchone():
                    continue
                if not dry:
                    cur.execute("""INSERT INTO receptions(reception_id,sku,almacen,fecha,semana,
                                   uds,uds_recibidas,estado,albaran) VALUES(?,?,?,?,?,?,?,?,?)""",
                                (rid, s2, alm, fch.isoformat() if fch else None,
                                 wk_str(fch) if fch else None, u, u, est or "", ""))
                nrec += 1
                if fch and okprod(s2):
                    ent_sem[s2] += u
            informe["recepciones"] = nrec
            paso("Recepciones nuevas", nrec)
            if reingresos:
                informe["avisos"].append(
                    "Llegadas inesperadas en caja registradas como DEVOLUCIONES reingresadas "
                    "(suman stock, no son entradas de laboratorio): " + " · ".join(reingresos))
        else:
            informe["avisos"].append("FALTA Entrada de Producto*.xlsx — recepciones no cargadas")

        # ---------- 3) entradas vs pedidos ----------
        for s2, u in sorted(ent_sem.items(), key=lambda x: -x[1]):
            if u < 100:
                continue
            o = cur.execute("""SELECT COALESCE(SUM(uds_previstas-COALESCE(uds_recibidas,0)),0) p
                               FROM orders WHERE sku=? AND estado!='Recibido'""", (s2,)).fetchone()["p"]
            if u > o * 1.10 + 100:
                informe["avisos"].append(
                    f"⚠️ ENTRADA > PEDIDO: {s2} entraron {round(u)} uds esta semana pero solo hay "
                    f"{round(o)} pendientes de pedido. Revisar (¿error el almacen externo / pedido sin anotar?)")

        # ---------- 4) snapshot de stock ----------
        cro = glob.glob(os.path.join(D, "Cronolog*a de stock*.xlsx"))
        if cro:
            wb = openpyxl.load_workbook(cro[0], read_only=True, data_only=True)
            fecha_col, hdr_txt = None, None
            ws0 = wb["Stock por producto"]
            hdr = [str(c) for c in list(ws0.iter_rows(min_row=1, max_row=1, values_only=True))[0]]
            for h in hdr:
                try:
                    fecha_col = datetime.strptime(h, "%d/%m/%Y").date()
                    hdr_txt = h
                except ValueError:
                    continue
            for sheet, alm in (("Stock en almacén 20", "CENTRAL"), ("Stock en almacén 9", "REGIONAL")):
                if sheet not in wb.sheetnames or not hdr_txt:
                    continue
                ws = wb[sheet]
                hh = [str(c) for c in list(ws.iter_rows(min_row=1, max_row=1, values_only=True))[0]]
                ci = hh.index(hdr_txt)
                tot = defaultdict(float)
                for r in ws.iter_rows(min_row=2, values_only=True):
                    if r[1]:
                        try:
                            tot[r[1]] += float(r[ci])
                        except (ValueError, TypeError):
                            pass
                n = 0
                for s2, v in tot.items():
                    if s2 not in sk:
                        continue
                    if cur.execute("SELECT 1 FROM stock_snapshots WHERE sku=? AND almacen=? AND fecha=?",
                                   (s2, alm, fecha_col.isoformat())).fetchone():
                        continue
                    if not dry:
                        cur.execute("INSERT INTO stock_snapshots(sku,almacen,fecha,unidades) "
                                    "VALUES(?,?,?,?)", (s2, alm, fecha_col.isoformat(), v))
                    n += 1
                informe["snapshots"] += n
                paso(f"Snapshot {alm} ({fecha_col})", n)
        else:
            informe["avisos"].append("FALTA Cronología de stock — snapshot no cargado")

        # ---------- 5) MNL + reconstrucción del TOTAL ----------
        # MNL + CHN: antes venían juntos en un solo fichero; desde ago-2026 el almacen externo
        # los separa en dos informes con el mismo formato. Los CHN (cambios por error
        # de picking/comercial) son salidas físicas de la semana → cuentan en el canal
        # MNL del cuadre, igual que cuando venían en el fichero único.
        # el almacen externo cambia el nombre del informe ("MNL.xlsx", "MNL y CHN.xlsx",
        # "Reporte pedidos Labs.xlsx"...): se reconoce por el nombre O por el
        # contenido (hoja "Productos pedidos" con IDs MNL/CHN).
        def _es_mnl(f):
            n = os.path.basename(f).upper()
            if "MNL" in n or "CHN" in n or "REPORTE PEDIDOS" in n:
                return True
            if "DEVOLUCION" in _sin_acentos(n) or "CRONOLOG" in n or "ENTRADA" in n:
                return False
            try:
                return "Productos pedidos" in openpyxl.load_workbook(
                    f, read_only=True).sheetnames
            except Exception:
                return False
        mnl_files = [f for f in glob.glob(os.path.join(D, "*.xlsx")) if _es_mnl(f)]
        if mnl_files:
            INTERNAL = ("MANIPULAC", "FABRICAC", "DUPLO", "MERMA", "DEVOLUC", "ROTURA",
                        "DESTRU", "GRANEL")
            dem = defaultdict(float)
            maxd = None
            for fpath in mnl_files:
                wbm = openpyxl.load_workbook(fpath, read_only=True, data_only=True)
                # formato NUEVO (ago-2026): hoja "Productos pedidos" con columnas
                # ID pedido/Nombre/Fecha/Almacén/Estado/Transportista/ID prod/SKU/Producto/
                # Variante/Tipo/Cantidad. El antiguo era una sola hoja con Nombre en col 0,
                # fecha col 2, SKU col 5 y cantidad col 7.
                nuevo = "Productos pedidos" in wbm.sheetnames
                wsm = wbm["Productos pedidos"] if nuevo else wbm.active
                iN, iF, iS, iQ = (1, 2, 7, 11) if nuevo else (0, 2, 5, 7)
                for r in wsm.iter_rows(min_row=2, values_only=True):
                    if not r or len(r) <= max(iN, iF, iS, iQ):
                        continue
                    if r[iN] is None and r[iS] is None:
                        continue
                    if nuevo and (str(r[4] or "").strip().upper() == "CANCELLED"
                                  or str(r[10] or "").strip().upper() == "PACKAGING"):
                        continue
                    nU = (str(r[iN]).strip().upper() if r[iN] else "")
                    s2 = r[iS]
                    try:
                        q = float(r[iQ] or 0)
                    except (ValueError, TypeError):
                        q = 0.0
                    if "-DIV" in nU or not q or not okprod(s2):
                        continue
                    if nU.startswith("TRF") or "REGIONAL" in nU:
                        continue
                    if any(k in nU for k in INTERNAL):
                        continue
                    if "MANIPULADOR" in nU and "BEAUTY" not in nU:
                        continue
                    fch = r[iF]
                    if isinstance(fch, str):
                        try:
                            fch = datetime.strptime(fch.strip()[:16], "%Y-%m-%d %H:%M")
                        except ValueError:
                            continue
                    if not fch:
                        continue
                    d0 = fch.date() if isinstance(fch, datetime) else fch
                    maxd = max(maxd, d0) if maxd else d0
                    dem[(s2, wk_str(d0))] += q
            semanas_mnl = {w for (_, w) in dem}
            if not dry:
                for w in semanas_mnl:
                    cur.execute("DELETE FROM sales_weekly WHERE canal='MNL' AND semana=?", (w,))
                for (s2, w), u in dem.items():
                    cur.execute("INSERT INTO sales_weekly(sku,semana,canal,unidades,importe) "
                                "VALUES(?,?,'MNL',?,0)", (s2, w, u))
            nuevas_semanas |= semanas_mnl
            informe["mnl"] = len(dem)
            paso(f"MNL (hasta {maxd})", len(dem))
            if maxd and maxd.isoweekday() != 7:
                informe["avisos"].append(
                    f"MNL solo llega hasta el {maxd} — pedir el informe hasta el domingo "
                    "para completar la semana")
        else:
            informe["avisos"].append(
                "Sin fichero MNL con líneas (SKU+cantidad) — fila MNL de la semana pendiente")

        # ---------- 5b) Reporte de devoluciones (opcional, desde ago-2026) ----------
        # Hojas: "Cronología de devoluciones" (ID→estado y fechas) y
        # "Razón de devolución de productos" (ID→SKU+cantidad). Se guarda en la tabla
        # `devoluciones` (upsert por return_id+sku) para: (a) explicar descuadres
        # POSITIVOS del cuadre (reingresos) y (b) vigilar declaradas-vs-procesadas.
        dev_files = [f for f in glob.glob(os.path.join(D, "*.xlsx"))
                     if "DEVOLUCION" in os.path.basename(f).upper().replace("Ó", "O")]
        if dev_files:
            cur.execute("""CREATE TABLE IF NOT EXISTS devoluciones (
                return_id TEXT NOT NULL, sku TEXT NOT NULL, uds REAL NOT NULL,
                fecha_declarada TEXT, fecha_procesada TEXT, estado TEXT,
                semana_decl TEXT, semana_proc TEXT, UNIQUE(return_id, sku))""")
            n_dev, u_proc, u_pend = 0, 0.0, 0.0
            for fpath in dev_files:
                wbd = openpyxl.load_workbook(fpath, read_only=True, data_only=True)
                if "Cronología de devoluciones" not in wbd.sheetnames:
                    continue
                cronx = {}
                rows = wbd["Cronología de devoluciones"].iter_rows(values_only=True)
                next(rows, None)
                for r in rows:
                    if r and r[0]:
                        cronx[r[0]] = (str(r[4])[:10] if r[4] else None,
                                       str(r[9])[:10] if len(r) > 9 and r[9] else None,
                                       r[3])
                rows = wbd["Razón de devolución de productos"].iter_rows(values_only=True)
                next(rows, None)
                for r in rows:
                    if not r or not r[0] or not r[2]:
                        continue
                    fd, fp, est = cronx.get(r[0], (None, None, None))
                    try:
                        q = float(r[5] or 0)
                    except (ValueError, TypeError):
                        continue
                    if not q:
                        continue
                    wd = wk_str(datetime.strptime(fd, "%Y-%m-%d").date()) if fd else None
                    wp = wk_str(datetime.strptime(fp, "%Y-%m-%d").date()) if fp else None
                    if not dry:
                        cur.execute("""INSERT INTO devoluciones
                            (return_id, sku, uds, fecha_declarada, fecha_procesada, estado,
                             semana_decl, semana_proc) VALUES (?,?,?,?,?,?,?,?)
                            ON CONFLICT(return_id, sku) DO UPDATE SET
                              uds=excluded.uds, fecha_procesada=excluded.fecha_procesada,
                              estado=excluded.estado, semana_proc=excluded.semana_proc""",
                            (r[0], r[2], q, fd, fp, est, wd, wp))
                    n_dev += 1
                    if fp or est == "RECEIVED":
                        u_proc += q
                    else:
                        u_pend += q
            paso("Devoluciones (líneas)", n_dev)
            if u_pend:
                informe["avisos"].append(
                    f"Devoluciones: {round(u_proc)} uds reingresadas y {round(u_pend)} "
                    "declaradas AÚN sin procesar (vigilar que no se queden en el limbo)")

        informe["semanas"] = sorted(nuevas_semanas)
        if not dry:
            for w in informe["semanas"]:
                cur.execute("DELETE FROM sales_weekly WHERE canal='TOTAL' AND semana=?", (w,))
                cur.execute("""INSERT INTO sales_weekly(sku,semana,canal,unidades,importe)
                               SELECT sku,?, 'TOTAL', SUM(unidades), 0 FROM sales_weekly
                               WHERE semana=? AND canal IN
                                 ('B2B','WEB1','WEB2','WEB3','WEB4','MNL')
                               GROUP BY sku""", (w, w))
            cur.execute("INSERT INTO ops_log(fecha, texto, intent, sku, reporte) VALUES(?,?,?,?,NULL)",
                        (datetime.now().strftime("%Y-%m-%d %H:%M"),
                         f"Cierre {carpeta} importado "
                         f"({', '.join(informe['semanas']) or 'sin semanas nuevas'})", "cierre", None))
            con.commit()
    finally:
        con.close()

    informe["sin_incidencias"] = not informe["avisos"] and not informe["cuarentena"]
    return informe
