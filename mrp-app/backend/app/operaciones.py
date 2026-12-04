"""Intérprete de órdenes operativas en lenguaje natural.

Convierte frases como las que daría un Director de Operaciones en una intención
estructurada que el backend aplica sobre la base de datos:

  "Han llegado 2.000 unidades del SKU SKU0003."        -> RECEPCION
  "Acabamos de enviar 500 uds de SKU0003 a Regional."  -> TRANSFERENCIA_REGIONAL
  "Las ventas de SKU0003 han subido un 25%."           -> AJUSTE_DEMANDA
  "Marca como recibido el pedido de SKU0007."          -> RECEPCION (pedido)

El parser es determinista (sin depender de servicios externos): extrae SKU,
cantidad, porcentaje y dirección, y clasifica la intención por palabras clave.
"""
import re
import unicodedata


def _strip(s):
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    return s.lower()


def _num(token):
    """'2.000' / '2,000' / '1.234,5' -> float."""
    t = token.strip()
    if "." in t and "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif "," in t:
        t = t.replace(",", ".") if re.match(r"^\d+,\d{1,2}$", t) else t.replace(",", "")
    else:
        # solo puntos: si parece separador de miles (grupos de 3) quitarlos
        if re.match(r"^\d{1,3}(\.\d{3})+$", t):
            t = t.replace(".", "")
    try:
        return float(t)
    except ValueError:
        return None


# palabras clave por intención
KW_RECEPCION = ["llega", "lleg", "recib", "entrar", "entrad", "entro", "ha entrado",
                "han entrado", "recepcion", "descarga"]
KW_TRANSFER = ["regional", "transferencia", "transfer", "traslad"]
KW_ENVIO = ["envi", "enviad", "manda", "mand", "traslad", "sali", "salid"]
KW_DEMANDA = ["venta", "ventas", "demanda", "aument", "subi", "sub ", "crec", "increment",
              "baj", "redu", "dismin", "cae", "caid", "%"]
KW_SUBE = ["aument", "subi", "sub", "crec", "increment", "mas ", "+"]
KW_BAJA = ["baj", "redu", "dismin", "cae", "caid", "menos", "-"]


def parse_orden(texto, nombre_a_sku=None):
    """Devuelve un dict con la intención estructurada.

    nombre_a_sku: {nombre_normalizado: sku} para resolver por nombre de producto.
    """
    raw = texto.strip()
    t = _strip(raw)

    # --- SKU explícito ---
    skus = re.findall(r"sku\d+d?", t)
    sku = skus[0].upper() if skus else None

    # --- SKU por nombre (si no hay código) ---
    if not sku and nombre_a_sku:
        for nombre, code in sorted(nombre_a_sku.items(), key=lambda x: -len(x[0])):
            if nombre and len(nombre) >= 4 and nombre in t:
                sku = code
                break

    # --- porcentaje y dirección ---
    pct = None
    mp = re.search(r"(\d+(?:[.,]\d+)?)\s*%", t)
    if mp:
        pct = _num(mp.group(1))
    direccion = None
    if any(k in t for k in KW_BAJA):
        direccion = "baja"
    if any(k in t for k in KW_SUBE):
        direccion = "sube"

    # --- cantidad de unidades ---
    uds = None
    m = re.search(r"([\d][\d.,]*)\s*(uds|unidad|unidades|u\b)", t)
    if not m:
        # primer número "grande" que no sea el porcentaje ni el propio código
        for cand in re.findall(r"\b\d[\d.,]*\b", t):
            if mp and cand == mp.group(1):
                continue
            v = _num(cand)
            if v and v >= 1:
                uds = v
                break
    else:
        uds = _num(m.group(1))

    # --- clasificación de intención ---
    is_regional = any(k in t for k in KW_TRANSFER)
    is_envio = any(k in t for k in KW_ENVIO)
    is_recep = any(k in t for k in KW_RECEPCION)
    is_demanda = pct is not None or (any(k in t for k in ["venta", "demanda"]) and direccion)

    if is_regional and (is_envio or uds):
        intent = "TRANSFERENCIA_REGIONAL"
    elif is_demanda:
        intent = "AJUSTE_DEMANDA"
    elif is_recep:
        intent = "RECEPCION"
    else:
        intent = "DESCONOCIDO"

    return {
        "intent": intent,
        "sku": sku,
        "uds": uds,
        "pct": pct,
        "direccion": direccion,
        "raw": raw,
    }
