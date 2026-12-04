"""Parsers para los 3 formatos de fichero que maneja el negocio:

  1. Cronología de stock (.xlsx)  -> stock físico por almacén (alm 9=Regional, 20=CENTRAL, 10=otro)
  2. Ventas Shopify por provincia (.csv) -> ventas semanales por SKU
  3. MRP maestro (.xlsx v10)       -> SKUs, parámetros, pedidos, ventas históricas, stock

Todos devuelven estructuras normalizadas que los routers persisten en la BBDD.
"""
import csv
import io
import re
import datetime as dt
import openpyxl

# ---- almacenes de la Cronología -> nombre de negocio ----------------------
# Solo almacenes reales: 9 = Regional, 20 = el almacen central. El 10 existe en el CSV
# pero no es un almacén real, se ignora.
CRONO_ALMACEN = {
    "9": "REGIONAL",
    "20": "CENTRAL",
}

# zonas de envío que se sirven desde el almacén regional
PROV_REGIONAL = ("zona_regional_1", "zona_regional_2")

# proveedores de fabricación
PROVEEDORES = ("PROV1", "PROV2", "PROV3")


def normaliza_proveedor(s):
    """Nombre canónico del proveedor."""
    if not s:
        return ""
    return s.strip().upper()

# almacenes válidos dentro del MRP "Stock por almacén"
MRP_ALMACENES = {"CENTRAL", "REGIONAL", "MARKET1", "MARKET2"}


def _num(v):
    """Convierte a float admitiendo formato ES (1.234,56) y US (1,234.56)."""
    if v is None or v == "" or v == "—":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(" ", "").replace("€", "").replace("%", "")
    if not s:
        return None
    has_dot, has_comma = "." in s, "," in s
    if has_dot and has_comma:
        # el separador que aparece más a la derecha es el decimal
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")      # ES: 1.234,56
        else:
            s = s.replace(",", "")                          # US: 1,234.56
    elif has_comma:
        # sólo coma -> decimal si hay 1-2 dígitos tras ella, si no miles
        if re.match(r"^-?\d+,\d{1,2}$", s):
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    # sólo punto -> se asume decimal (US), float() lo maneja
    try:
        return float(s)
    except ValueError:
        return None


def iso_week(date):
    """datetime/date -> '2026-W26'."""
    if isinstance(date, dt.datetime):
        date = date.date()
    y, w, _ = date.isocalendar()
    return f"{y}-W{w:02d}"


def semana_de_nombre(nombre):
    """Extrae la semana ISO del nombre de un fichero de ventas.

    Ej.: 'sales..._2026-06-22_to_2026-06-28.csv' -> '2026-W26' (semana de la fecha inicial).
    Devuelve None si no encuentra ninguna fecha.
    """
    if not nombre:
        return None
    fechas = re.findall(r"(\d{4})-(\d{2})-(\d{2})", str(nombre))
    for y, m, d in fechas:
        try:
            return iso_week(dt.date(int(y), int(m), int(d)))
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------------------
# 1) CRONOLOGÍA DE STOCK
# ---------------------------------------------------------------------------
def parse_cronologia(path):
    """Devuelve lista de dicts {sku, almacen, fecha, unidades}.

    Cada hoja 'Stock en almacén N' lista lotes; sumamos por SKU.
    La fecha del snapshot está en la cabecera de la última columna.
    """
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    out = []
    fecha_iso = None
    for ws in wb.worksheets:
        m = re.search(r"almac[eé]n\s+(\d+)", ws.title, re.IGNORECASE)
        if not m:
            continue
        almacen = CRONO_ALMACEN.get(m.group(1))
        if not almacen:          # almacén no real (p.ej. 10) -> se ignora
            continue
        rows = ws.iter_rows(values_only=True)
        header = next(rows, None)
        if header:
            datecell = header[-1]
            if isinstance(datecell, dt.datetime):
                fecha_iso = datecell.date().isoformat()
            else:
                # formato "07/06/2026"
                try:
                    fecha_iso = dt.datetime.strptime(str(datecell), "%d/%m/%Y").date().isoformat()
                except (ValueError, TypeError):
                    fecha_iso = fecha_iso or dt.date.today().isoformat()
        agg = {}
        for row in rows:
            sku = row[1]
            qty = row[-1]
            if not sku or not str(sku).upper().startswith("SKU"):
                continue
            q = _num(qty)
            if q is None:
                continue
            agg[str(sku).strip()] = agg.get(str(sku).strip(), 0.0) + q
        for sku, q in agg.items():
            out.append({"sku": sku, "almacen": almacen, "fecha": fecha_iso, "unidades": q})
    wb.close()
    return out, fecha_iso


# ---------------------------------------------------------------------------
# 1b) BOM / MAPEO DE PRODUCTOS (SKU.xlsx)
# ---------------------------------------------------------------------------
def parse_bom(path):
    """Lee el mapeo pseudo-SKU -> producto(s) base.

    Columnas: SKU | Título | Clase | Base (componente) | Uds | Comp.
    Un pack ocupa varias filas con el mismo SKU (una por componente base).

    Devuelve dict con:
      productos: {sku: {nombre, clase}}      (todos los pseudo-SKUs vendibles)
      bom:       [{pseudo_sku, base_sku, uds}]
      bases:     set(base_sku)               (los productos físicos reales)
      nombres:   {nombre_norm: pseudo_sku}   (para mapear títulos de venta)
    """
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb.worksheets[0]
    productos, bom, bases, nombres = {}, [], set(), {}
    for row in ws.iter_rows(min_row=4, values_only=True):
        sku = row[0]
        if not sku or not str(sku).upper().startswith("SKU"):
            continue
        sku = str(sku).strip()
        nombre = (str(row[1]).strip() if len(row) > 1 and row[1] else "")
        clase = (str(row[2]).strip() if len(row) > 2 and row[2] else "")
        base = (str(row[3]).strip() if len(row) > 3 and row[3] else None)
        uds = _num(row[4]) if len(row) > 4 else None
        uds = uds if uds and uds > 0 else 1.0

        if sku not in productos:
            productos[sku] = {"nombre": nombre, "clase": clase}
            if nombre:
                nombres[_norm(nombre)] = sku
        if base and str(base).upper().startswith("SKU"):
            bom.append({"pseudo_sku": sku, "base_sku": base, "uds": uds})
            bases.add(base)
    wb.close()
    return {"productos": productos, "bom": bom, "bases": bases, "nombres": nombres}


def explotar_a_base(ventas_pseudo, bom_map):
    """Convierte ventas a nivel pseudo-SKU en demanda de producto base.

    ventas_pseudo: dict {pseudo_sku: uds_vendidas}
    bom_map:       dict {pseudo_sku: [(base_sku, uds), ...]}
    Devuelve (demanda_base {base_sku: uds}, sin_bom [pseudo_sku]).
    """
    demanda, sin_bom = {}, []
    for psku, q in ventas_pseudo.items():
        comps = bom_map.get(psku)
        if not comps:
            # sin BOM: se asume que el propio SKU es el producto base
            demanda[psku] = demanda.get(psku, 0.0) + q
            sin_bom.append(psku)
            continue
        for base, uds in comps:
            demanda[base] = demanda.get(base, 0.0) + q * uds
    return demanda, sin_bom


# ---------------------------------------------------------------------------
# 1c) ENTRADAS DE PRODUCTO (recepciones físicas en almacén)
# ---------------------------------------------------------------------------
# hojas 'Almacén N' (eventos) + 'Detalles N' (líneas por SKU). N: 9=Regional, 20=CENTRAL
ENTRADA_ALMACEN = {"9": "REGIONAL", "20": "CENTRAL"}


def parse_entradas_producto(path):
    """Recepciones físicas en almacén. Une las líneas por SKU ('Detalles N') con la
    fecha de llegada del evento ('Almacén N', por Reception ID).

    Robusto a dos cosas que el almacen externo cambia sin avisar:
      - el ORDEN de las columnas (se buscan por cabecera, no por posición);
      - filas de detalle REPETIDAS N veces (una por caja del palet). Se deduplica
        cuando la suma de filas únicas cuadra con "Productos recibidos" del evento
        y la suma de todas NO — así no se pierde una línea legítimamente repetida.

    Devuelve lista de {reception_id, sku, almacen, fecha, semana, uds, uds_recibidas,
    estado, albaran}.
    """
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    out = []

    def col(hdr, *claves):
        for i, h in enumerate(hdr):
            if not h:
                continue
            hs = str(h).strip().lower()
            for k in claves:
                if k in hs:
                    return i
        return None

    for num, almacen in ENTRADA_ALMACEN.items():
        hoja_ev = f"Almacén {num}"
        hoja_det = f"Detalles {num}"
        if hoja_ev not in wb.sheetnames or hoja_det not in wb.sheetnames:
            continue
        # ---- eventos: Reception ID -> (fecha, estado, albaran, total recibido) ----
        ev = {}
        ws = wb[hoja_ev]
        rows = ws.iter_rows(values_only=True)
        hdr = next(rows, None) or ()
        i_rid = col(hdr, "reception id")
        i_fec = col(hdr, "fecha de llegada")
        i_est = col(hdr, "estado del evento")
        i_alb = col(hdr, "albaran", "albarán")
        i_tot = col(hdr, "productos recibidos")
        for row in rows:
            recid = row[i_rid] if i_rid is not None and len(row) > i_rid else None
            if not recid:
                continue
            fecha = _fecha_iso(row[i_fec] if i_fec is not None and len(row) > i_fec else None)
            estado = str(row[i_est]).strip() if i_est is not None and len(row) > i_est and row[i_est] else ""
            albaran = row[i_alb] if i_alb is not None and len(row) > i_alb else None
            total = _num(row[i_tot]) if i_tot is not None and len(row) > i_tot else None
            ev[str(recid).strip()] = (fecha, estado, albaran, total)

        # ---- detalles: filas crudas por recepción ----
        ws = wb[hoja_det]
        rows = ws.iter_rows(values_only=True)
        hdr = next(rows, None) or ()
        d_rid = col(hdr, "reception id") or 0
        d_prod = col(hdr, "productos")
        d_sku = col(hdr, "sku")
        d_cant = col(hdr, "cantidad")
        d_recib = col(hdr, "cantidad recibida")
        if d_recib == d_cant:
            d_recib = None
        crudas = {}
        for row in rows:
            recid = str(row[d_rid]).strip() if len(row) > d_rid and row[d_rid] else None
            sku = row[d_sku] if d_sku is not None and len(row) > d_sku else None
            if not recid or not sku or not str(sku).upper().startswith("SKU"):
                continue
            cant = _num(row[d_cant]) if d_cant is not None and len(row) > d_cant else None
            recib = _num(row[d_recib]) if d_recib is not None and len(row) > d_recib else None
            prod = row[d_prod] if d_prod is not None and len(row) > d_prod else None
            crudas.setdefault(recid, []).append(
                (str(sku).strip(), str(prod or ""), cant or 0.0,
                 recib if recib is not None else (cant or 0.0)))

        for recid, filas in crudas.items():
            fecha, estado, albaran, total_ev = ev.get(recid, (None, "", None, None))
            unicas = list(dict.fromkeys(filas))          # preserva orden, quita repetidas exactas
            suma_todas = sum(f[3] for f in filas)
            suma_unicas = sum(f[3] for f in unicas)
            usar = filas
            if (len(unicas) < len(filas) and total_ev
                    and abs(suma_unicas - total_ev) < 1 <= abs(suma_todas - total_ev)):
                usar = unicas                            # duplicación confirmada por el total
            agg = {}
            for sku, _prod, cant, recib in usar:
                a = agg.setdefault(sku, [0.0, 0.0])
                a[0] += cant
                a[1] += recib
            for sku, (cant, recib) in agg.items():
                out.append({
                    "reception_id": recid, "sku": sku, "almacen": almacen,
                    "fecha": fecha, "semana": _semana_de(fecha),
                    "uds": cant, "uds_recibidas": recib,
                    "estado": estado, "albaran": str(albaran).strip() if albaran else None,
                })
    wb.close()
    return out


def _fecha_iso(v):
    if isinstance(v, dt.datetime):
        return v.date().isoformat()
    if isinstance(v, dt.date):
        return v.isoformat()
    if v:
        s = str(v)[:10]
        try:
            return dt.date.fromisoformat(s).isoformat()
        except (ValueError, TypeError):
            pass
    return None


def _semana_de(fecha_iso):
    if not fecha_iso:
        return None
    try:
        return iso_week(dt.date.fromisoformat(fecha_iso))
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------------------
# 2) VENTAS SHOPIFY (CSV por producto/provincia)  -> ventas por SKU
# ---------------------------------------------------------------------------
def _detecta_columnas(header):
    """Localiza las columnas por nombre de cabecera (ES/EN, en cualquier orden).
    Devuelve dict con índices de titulo, region, uds (unidades), importe (€) y week."""
    idx = {"titulo": None, "region": None, "uds": None, "eur": None, "week": None, "sku": None}
    for i, h in enumerate(header or []):
        hn = _norm(h)
        if idx["sku"] is None and "sku" in hn:
            idx["sku"] = i
        elif idx["week"] is None and ("week" in hn or "semana" in hn or hn == "fecha"):
            idx["week"] = i
        elif idx["titulo"] is None and ("titulo" in hn or "title" in hn) \
                and "variant" not in hn and "variante" not in hn:
            idx["titulo"] = i
        elif idx["region"] is None and ("region" in hn or "envio" in hn
                                        or "shipping" in hn or "provincia" in hn):
            idx["region"] = i
        elif idx["uds"] is None and ("cantidad" in hn or "quantity" in hn
                                     or "items sold" in hn or "unidades" in hn
                                     # formatos ES nuevos de Shopify (sep-2026):
                                     # "Artículos netos vendidos", "Articulos vendidos"
                                     or "articulos" in hn or "articulo" in hn):
            idx["uds"] = i
        elif idx["eur"] is None and ("ventas" in hn or "net sales" in hn
                                     or "sales" in hn or "importe" in hn):
            idx["eur"] = i
    # valores por defecto (formato antiguo: titulo, region, uds, importe) — solo si
    # NO es un fichero por SKU
    if idx["sku"] is None:
        if idx["titulo"] is None:
            idx["titulo"] = 0
        if idx["region"] is None:
            idx["region"] = 1
        if idx["uds"] is None:
            idx["uds"] = 2
        if idx["eur"] is None:
            idx["eur"] = 3
    return idx


def _semana_de_valor(v):
    """'2026-01-05' (lunes) -> '2026-W02'; '2026-W02' -> igual; None si no se reconoce."""
    if not v:
        return None
    s = str(v).strip()
    m = re.match(r"(\d{4})-W(\d{1,2})$", s)
    if m:
        return f"{m.group(1)}-W{int(m.group(2)):02d}"
    try:
        return iso_week(dt.date.fromisoformat(s[:10]))
    except (ValueError, TypeError):
        return None


def parse_shopify_sales_multi(path, nombre_a_sku, canal="B2B", aliases=None):
    """Igual que parse_shopify_sales pero para ficheros con columna de semana (todas
    las semanas del histórico). Devuelve (ventas, sin_mapear, semanas)."""
    agg = {}          # (semana, clave) -> [uds, importe, uds_regional]
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        col = _detecta_columnas(header)
        wi = col["week"]
        por_sku = col["sku"] is not None
        clave_col = col["sku"] if por_sku else col["titulo"]
        idxs = [v for v in col.values() if v is not None]
        ncols = 1 + max(idxs)
        for row in reader:
            if len(row) < ncols or wi is None:
                continue
            semana = _semana_de_valor(row[wi])
            clave = (row[clave_col] or "").strip()
            if not semana or not clave:
                continue
            region = _norm(row[col["region"]]) if col["region"] is not None and col["region"] < len(row) else ""
            uds = _num(row[col["uds"]]) or 0
            imp = (_num(row[col["eur"]]) or 0) if col["eur"] is not None else 0
            k = (semana, clave)
            if k not in agg:
                agg[k] = [0.0, 0.0, 0.0]
            agg[k][0] += uds
            agg[k][1] += imp
            if any(p in region for p in PROV_REGIONAL):
                agg[k][2] += uds

    ventas, sin_mapear = [], {}
    for (semana, clave), (uds, imp, uds_can) in agg.items():
        if uds <= 0:
            continue
        if por_sku:
            # el fichero ya trae el SKU (pseudo-SKU): sin emparejado por nombre
            ventas.append({"semana": semana, "sku": clave.upper(), "unidades": uds,
                           "importe": imp, "uds_regional": uds_can})
            continue
        resueltos, ok = _resolver_titulo(clave, uds, imp, uds_can, nombre_a_sku, aliases)
        if ok:
            for sku, u, i, uc in resueltos:
                ventas.append({"semana": semana, "sku": sku, "unidades": u,
                               "importe": i, "uds_regional": uc})
        else:
            sin_mapear[clave] = sin_mapear.get(clave, 0) + uds
    semanas = sorted(set(v["semana"] for v in ventas))
    sin_list = [{"titulo": t, "unidades": u} for t, u in
                sorted(sin_mapear.items(), key=lambda x: -x[1])]
    return ventas, sin_list, semanas


def _resolver_titulo(titulo, uds, imp, uds_can, nombre_a_sku, aliases):
    """Resuelve un título a uno o varios SKU. Usa la tabla de alias (con proporción)
    y, si no hay alias, el emparejado difuso. Devuelve (lista (sku,uds,imp,can), ok)."""
    key = _norm(titulo)
    if aliases and key in aliases:
        return [(sku, uds * prop, imp * prop, uds_can * prop)
                for sku, prop in aliases[key]], True
    sku = match_sku(titulo, nombre_a_sku)
    if sku:
        return [(sku, uds, imp, uds_can)], True
    return [], False


def parse_shopify_sales(path, nombre_a_sku, semana, canal="B2B", aliases=None):
    """CSV de ventas por producto (y opcionalmente provincia y variante).

    Detecta las columnas por su cabecera, así que admite formato español o inglés y
    cualquier orden de columnas: 'Cantidad pedida'/'Quantity ordered'/'Net items sold'
    = unidades; 'Ventas totales'/'Net sales' = importe €. Agrega por producto y mapea
    nombre comercial -> SKU. Devuelve (ventas, sin_mapear).
    """
    agg = {}          # titulo -> [uds_total, importe, uds_regional]
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        col = _detecta_columnas(header)
        ncols = 1 + max(col.values())
        for row in reader:
            if len(row) < ncols:
                continue
            titulo = (row[col["titulo"]] or "").strip()
            if not titulo:
                continue
            region = _norm(row[col["region"]]) if col["region"] < len(row) else ""
            uds = _num(row[col["uds"]]) or 0
            imp = _num(row[col["eur"]]) or 0
            es_regional = any(p in region for p in PROV_REGIONAL)
            if titulo not in agg:
                agg[titulo] = [0.0, 0.0, 0.0]
            agg[titulo][0] += uds
            agg[titulo][1] += imp
            if es_regional:
                agg[titulo][2] += uds

    ventas, sin_mapear = [], []
    for titulo, (uds, imp, uds_can) in agg.items():
        if uds <= 0:
            continue          # filas sin unidades (merch/muestras a 0) no aportan demanda
        resueltos, ok = _resolver_titulo(titulo, uds, imp, uds_can, nombre_a_sku, aliases)
        if ok:
            for sku, u, i, uc in resueltos:
                ventas.append({"sku": sku, "semana": semana, "canal": canal,
                               "unidades": u, "importe": i,
                               "uds_regional": uc, "titulo": titulo})
        else:
            sin_mapear.append({"titulo": titulo, "unidades": uds, "importe": imp})
    return ventas, sin_mapear


def match_sku(titulo, nombre_a_sku):
    """Empareja un título comercial con un SKU.
    Prioridad: (1) exacto, (2) exacto sin espacios, (3) el nombre de SKU MÁS LARGO
    que esté CONTENIDO en el título (el más específico gana). NO se empareja al revés
    (título contenido en el nombre del SKU), porque eso hacía que un producto
    cayera en su pack ×3 e inflara la demanda."""
    t = _norm(titulo)
    if t in nombre_a_sku:
        return nombre_a_sku[t]
    ts = t.replace(" ", "")
    for nombre, sku in nombre_a_sku.items():
        if nombre and nombre.replace(" ", "") == ts:
            return sku
    # el nombre de un SKU contenido en el título -> el MÁS LARGO (más específico)
    mejor, mejor_len = None, 0
    for nombre, sku in nombre_a_sku.items():
        if not nombre or len(nombre) < 4:
            continue
        ns = nombre.replace(" ", "")
        if (nombre in t or ns in ts) and len(nombre) > mejor_len:
            mejor, mejor_len = sku, len(nombre)
    return mejor


def _norm(s):
    s = str(s).lower().strip()
    s = re.sub(r"[áàä]", "a", s)
    s = re.sub(r"[éèë]", "e", s)
    s = re.sub(r"[íìï]", "i", s)
    s = re.sub(r"[óòö]", "o", s)
    s = re.sub(r"[úùü]", "u", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


# ---------------------------------------------------------------------------
# 3) MRP MAESTRO (v10) — seed inicial de toda la base
# ---------------------------------------------------------------------------
def parse_mrp(path):
    """Extrae del MRP: skus, parámetros, pedidos, ventas semanales y stock actual."""
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    result = {
        "skus": _parse_maestro(wb),
        "parametros": _parse_parametros(wb),
        "orders": _parse_entradas(wb),
    }
    ventas, stock, nombres, ventas_alm = _parse_stock_por_almacen(wb)
    result["sales"] = ventas
    result["stock"] = stock
    result["nombres"] = nombres
    result["sales_alm"] = ventas_alm
    wb.close()
    return result


def _parse_maestro(wb):
    if "Maestro de SKUs" not in wb.sheetnames:
        return []
    ws = wb["Maestro de SKUs"]
    out = []
    for row in ws.iter_rows(min_row=4, values_only=True):
        sku = row[0]
        if not sku or not str(sku).upper().startswith("SKU"):
            continue
        out.append({
            "sku": str(sku).strip(),
            "nombre": (row[1] or "").strip() if len(row) > 1 else "",
            "tipo": (row[2] or "").strip() if len(row) > 2 else "",
            "estado": (row[3] or "Activo").strip() if len(row) > 3 else "Activo",
            "proveedor": normaliza_proveedor(row[4]) if len(row) > 4 else "",
        })
    return out


def _parse_parametros(wb):
    if "Parámetros" not in wb.sheetnames:
        return {}
    ws = wb["Parámetros"]
    out = {}
    for row in ws.iter_rows(min_row=4, values_only=True):
        sku = row[0]
        if not sku or not str(sku).upper().startswith("SKU"):
            continue
        out[str(sku).strip()] = {
            "lead_time": int(_num(row[2]) or 8),
            "stock_seg": int(_num(row[3]) or 2),
            "cobertura": int(_num(row[4]) or 12),
        }
    return out


def _parse_entradas(wb):
    """Registro de pedidos dentro de 'Entradas y compras' (bloque tras 'REGISTRO DE PEDI')."""
    if "Entradas y compras" not in wb.sheetnames:
        return []
    ws = wb["Entradas y compras"]
    rows = list(ws.iter_rows(values_only=True))
    # localizar fila de cabeceras del registro (contiene 'Nº pedido')
    start = None
    for i, row in enumerate(rows):
        if row and any(str(c).strip() == "Nº pedido" for c in row if c):
            start = i + 1
            break
    if start is None:
        return []
    out = []
    for row in rows[start:]:
        if not row or not row[1]:
            continue
        sku = row[3] if len(row) > 3 else None
        if not sku or not str(sku).upper().startswith("SKU"):
            continue
        fecha_entrada = row[11] if len(row) > 11 else None
        if isinstance(fecha_entrada, dt.datetime):
            fecha_entrada = fecha_entrada.date().isoformat()
        recibidas = _num(row[12]) if len(row) > 12 else None
        previstas = _num(row[10]) if len(row) > 10 else None
        estado = _clasifica_estado(recibidas, previstas, fecha_entrada)
        n_ped = str(row[0]).strip() if row[0] and str(row[0]).strip() != "—" else None
        out.append({
            "n_pedido": n_ped,
            "uds_pedidas": _num(row[1]) or 0,
            "producto": (row[2] or "").strip() if len(row) > 2 else "",
            "sku": str(sku).strip(),
            "proveedor": normaliza_proveedor(row[4]) if len(row) > 4 else "",
            "n_albaran": (row[8] or "").strip() if len(row) > 8 and row[8] else None,
            "n_factura": (row[9] or "").strip() if len(row) > 9 and row[9] else None,
            "uds_previstas": previstas or 0,
            "fecha_entrada": fecha_entrada,
            "uds_recibidas": recibidas or 0,
            "estado": estado,
        })
    return out


def _clasifica_estado(recibidas, previstas, fecha_entrada):
    if recibidas and recibidas > 0:
        return "Recibido"
    if fecha_entrada:
        try:
            f = dt.date.fromisoformat(fecha_entrada)
            if f <= dt.date.today():
                return "Recibido"
            return "En tránsito"
        except (ValueError, TypeError):
            pass
    return "Pendiente"


def _parse_stock_por_almacen(wb):
    """Recorre el gran libro semanal y extrae ventas (consumo) y stock final por
    SKU y almacén. Devuelve (ventas, stock_actual, nombres_comerciales)."""
    ws = wb["Stock por almacén"]
    rows = list(ws.iter_rows(values_only=True))
    # cabecera de semanas en fila 4 (índice 3)
    header = rows[3]
    week_cols = {}   # col_index -> '2026-W26'
    for ci, val in enumerate(header):
        if isinstance(val, str) and re.match(r"\d{4}-W\d{2}", val):
            week_cols[ci] = val

    ventas = []      # {sku, semana, unidades}  (suma de almacenes)
    ventas_alm = []  # {sku, almacen, semana, unidades}  (por almacén)
    stock = []       # {sku, almacen, semana, unidades}
    nombres = {}     # nombre_norm -> sku (para mapear Shopify)

    cur_sku = None
    cur_alm = None
    ventas_sku = {}  # semana -> uds acumuladas para el sku actual

    def flush():
        if cur_sku and ventas_sku:
            for wk, uds in ventas_sku.items():
                ventas.append({"sku": cur_sku, "semana": wk, "unidades": uds})

    for row in rows[6:]:
        a = row[0]
        concepto = row[3] if len(row) > 3 else None
        # nueva cabecera de SKU (fila con desplegable)
        if concepto and isinstance(concepto, str) and concepto.strip().startswith("▼"):
            flush()
            m = re.search(r"(SKU\d+)\s+—\s+([^(|]+)", concepto)
            if m:
                cur_sku = m.group(1).strip()
                nombre = m.group(2).strip()
                nombres[_norm(nombre)] = cur_sku
            ventas_sku = {}
            cur_alm = None
            continue

        # detectar SKU por la col A "SKU0001 ASTAX..."
        if isinstance(a, str) and re.match(r"SKU\d+", a.strip()):
            sku_a = a.strip().split()[0]
            if sku_a != cur_sku:
                flush()
                cur_sku = sku_a
                ventas_sku = {}

        alm_cell = row[2] if len(row) > 2 else None
        if alm_cell and str(alm_cell).strip() in MRP_ALMACENES:
            cur_alm = str(alm_cell).strip()

        if not concepto or not cur_sku:
            continue
        concepto = str(concepto).strip()

        if concepto == "Ventas (consumo)" and cur_alm in MRP_ALMACENES:
            for ci, wk in week_cols.items():
                v = _num(row[ci]) if ci < len(row) else None
                if v:
                    ventas_sku[wk] = ventas_sku.get(wk, 0.0) + abs(v)
                    ventas_alm.append({"sku": cur_sku, "almacen": cur_alm,
                                       "semana": wk, "unidades": abs(v)})

        elif concepto == "Stock final" and cur_alm in MRP_ALMACENES:
            # último valor semanal no nulo = stock más reciente
            last_wk, last_val = None, None
            for ci, wk in sorted(week_cols.items()):
                v = _num(row[ci]) if ci < len(row) else None
                if v is not None:
                    last_wk, last_val = wk, v
            if last_val is not None:
                stock.append({"sku": cur_sku, "almacen": cur_alm,
                              "semana": last_wk, "unidades": last_val})

    flush()
    return ventas, stock, nombres, ventas_alm


# ---------------------------------------------------------------------------
# 4) COSTES DE PEDIDOS — hoja "CFO" de "Reposiciones y pedidos_Fabricantes.xlsx"
# ---------------------------------------------------------------------------
def norm_pedido(p):
    """Normaliza un nº de pedido para poder cruzarlo entre ficheros.

    En la app algunos llevan sufijo de referencia del laboratorio
    ('PEDV2600239_0632.09') y en el fichero del CFO no ('PEDV2600239')."""
    t = str(p or "").strip().upper()
    if not t or t == "NONE":
        return ""
    return re.sub(r"\s+", "", t.split("_")[0])


def parse_costes_cfo(path, hoja="CFO"):
    """Lee los importes de los pedidos del fichero de fabricantes.

    Columnas usadas (cabecera en la fila 2): PROVEEDOR (A), Pedido Ventas (B),
    UDS (E), IMPORTE (F). Devuelve {n_pedido_normalizado: {importe, uds, proveedor}}.
    Si un pedido aparece en varias filas (una por producto) se queda el mayor
    importe: en este fichero el IMPORTE es el total del pedido, repetido.
    """
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    if hoja not in wb.sheetnames:
        wb.close()
        raise ValueError(f"El fichero no tiene la hoja '{hoja}'. Hojas: {', '.join(wb.sheetnames)}")
    ws = wb[hoja]
    out = {}
    for row in ws.iter_rows(min_row=3, values_only=True):
        if row is None or len(row) < 6:
            continue
        ped = norm_pedido(row[1])
        imp = _num(row[5])
        if not ped or not imp or imp <= 0:
            continue
        prev = out.get(ped)
        if prev and prev["importe"] >= imp:
            continue
        out[ped] = {"importe": float(imp), "uds": _num(row[4]),
                    "proveedor": normaliza_proveedor(row[0])}
    wb.close()
    return out
