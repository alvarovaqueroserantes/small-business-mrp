"""Capa de acceso a datos con sqlite3 (stdlib, sin dependencias externas)."""
import sqlite3
import os
from contextlib import contextmanager

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "mrp.db")

os.makedirs(DATA_DIR, exist_ok=True)


BACKUP_DIR = os.path.join(DATA_DIR, "backups")
BACKUPS_A_GUARDAR = 20


def backup(motivo="manual"):
    """Copia la base antes de una operación que escribe mucho (importar, cerrar semana).

    Guarda las últimas `BACKUPS_A_GUARDAR` y borra las viejas, para no llenar el disco.
    Devuelve la ruta de la copia, o None si aún no hay base que copiar.
    """
    import datetime as _dt
    import shutil
    if not os.path.exists(DB_PATH):
        return None
    os.makedirs(BACKUP_DIR, exist_ok=True)
    sello = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    limpio = "".join(ch if ch.isalnum() else "_" for ch in motivo)[:30]
    destino = os.path.join(BACKUP_DIR, f"mrp_{sello}_{limpio}.db")
    shutil.copy2(DB_PATH, destino)
    copias = sorted(f for f in os.listdir(BACKUP_DIR) if f.endswith(".db"))
    for viejo in copias[:-BACKUPS_A_GUARDAR]:
        try:
            os.remove(os.path.join(BACKUP_DIR, viejo))
        except OSError:
            pass
    return destino


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db():
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS skus (
    sku          TEXT PRIMARY KEY,
    nombre       TEXT,
    proveedor    TEXT,
    tipo         TEXT,
    clase        TEXT,                  -- PRODUCTO / PACK / MERCH / MUESTRA ...
    es_base      INTEGER DEFAULT 0,     -- 1 = producto físico real (sobre el que se hace forecast)
    principal    INTEGER DEFAULT 0,     -- 1 = producto principal de venta (no sample/7u/sachet/merch)
    reponer      INTEGER DEFAULT 1,     -- 0 = se vende hasta agotar, sin nuevos pedidos
    ajuste_demanda REAL DEFAULT 1.0,    -- factor sobre la venta media (órdenes tipo "+25%")
    lead_regional INTEGER DEFAULT 4,    -- semanas de tránsito CENTRAL -> Regional
    estado       TEXT DEFAULT 'Activo',
    lead_time    INTEGER DEFAULT 8,     -- semanas
    stock_seg    INTEGER DEFAULT 2,     -- semanas de stock de seguridad
    cobertura    INTEGER DEFAULT 12,    -- semanas objetivo de cobertura
    seguridad_uds REAL,                 -- seguridad en uds absolutas (manda sobre stock_seg si está)
    solo_campana INTEGER DEFAULT 0      -- 1 = solo se vende en campañas (DUPLOs): la demanda base
                                        --     es el goteo, y el volumen lo pone el calendario de promos
);

-- lista de materiales: un pseudo-SKU vendido consume `uds` de un producto base.
-- Un pack aparece como varias filas con el mismo pseudo_sku y distinta base.
CREATE TABLE IF NOT EXISTS bom (
    pseudo_sku TEXT NOT NULL,
    base_sku   TEXT NOT NULL,
    uds        REAL NOT NULL DEFAULT 1,
    PRIMARY KEY (pseudo_sku, base_sku)
);

-- alias de nombres: mapea un título de export (Shopify) a uno o varios SKU con
-- una proporción (para productos que en la tienda van como uno solo pero en el
-- catálogo son varios, p.ej. 'Proteína Whey Aislada' -> vainilla 42% + cacao 58%)
CREATE TABLE IF NOT EXISTS aliases (
    titulo_norm TEXT NOT NULL,
    sku         TEXT NOT NULL,
    proporcion  REAL NOT NULL DEFAULT 1.0,
    PRIMARY KEY (titulo_norm, sku)
);

-- recetas de fabricación/manipulación: para producir 1 `producto` el manipulador
-- consume `factor` uds de `materia` (p.ej. 1 pack doble = 2 uds de su producto base).
CREATE TABLE IF NOT EXISTS recetas (
    producto TEXT NOT NULL,
    materia  TEXT NOT NULL,
    factor   REAL NOT NULL DEFAULT 1,
    PRIMARY KEY (producto, materia)
);

-- recepciones físicas en almacén (fichero 'Entrada de Producto')
CREATE TABLE IF NOT EXISTS receptions (
    reception_id  TEXT,
    sku           TEXT NOT NULL,
    almacen       TEXT NOT NULL,        -- CENTRAL / REGIONAL
    fecha         TEXT,
    semana        TEXT,
    uds           REAL DEFAULT 0,
    uds_recibidas REAL DEFAULT 0,
    estado        TEXT,
    albaran       TEXT,
    PRIMARY KEY (reception_id, sku, almacen)
);

-- transferencias internas entre almacenes (p.ej. CENTRAL -> Regional, lead ~4 sem)
CREATE TABLE IF NOT EXISTS transfers (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    sku           TEXT NOT NULL,
    uds           REAL NOT NULL,
    origen        TEXT NOT NULL DEFAULT 'CENTRAL',
    destino       TEXT NOT NULL DEFAULT 'REGIONAL',
    fecha_salida  TEXT,
    fecha_llegada TEXT,                 -- ETA (salida + lead)
    estado        TEXT DEFAULT 'En tránsito',   -- En tránsito / Recibido
    notas         TEXT
);

-- salidas de stock que NO son venta (envíos al manipulador externo para fabricar
-- DUPLOs, mermas, etc.). Restan del stock del SKU base en el roadmap.
CREATE TABLE IF NOT EXISTS salidas (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    sku      TEXT NOT NULL,
    uds      REAL NOT NULL,                 -- unidades que salen (positivo)
    destino  TEXT DEFAULT 'MANIPULADOR',    -- MANIPULADOR / MERMA / OTRO
    fecha    TEXT,                          -- fecha de la salida
    semana   TEXT,                          -- semana ISO de la salida
    motivo   TEXT,
    estado   TEXT DEFAULT 'Prevista',       -- Prevista / Realizada
    notas    TEXT,
    UNIQUE(sku, fecha, uds, destino)
);

-- órdenes de manipulación: lo que se manda a fabricar al manipulador externo (MANIPULADOR).
-- Un DUPLO no se compra al laboratorio, se fabrica: sale materia base del almacén y
-- vuelve producto terminado N semanas después. Esta tabla es el único registro de esa
-- pareja de movimientos; el forecast lee de aquí tanto la salida como la entrada, así
-- que no hay filas derivadas que se puedan desincronizar.
CREATE TABLE IF NOT EXISTS manipulacion (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    producto      TEXT NOT NULL,              -- SKU que se fabrica (p.ej. SKU00143)
    uds           REAL NOT NULL,              -- unidades de producto terminado
    fecha_salida  TEXT,                       -- cuándo sale la materia del almacén
    fecha_entrada TEXT,                       -- cuándo vuelve el producto terminado
    manipulador   TEXT DEFAULT 'MANIPULADOR',
    estado        TEXT DEFAULT 'Prevista',    -- Prevista / En curso / Recibida
    uds_recibidas REAL DEFAULT 0,
    ritmo_semanal REAL DEFAULT 3000,          -- MANIPULADOR no devuelve la tanda entera de golpe:
                                              -- va entregando parciales según manipula
    notas         TEXT
);

-- caja de taras: producto que el CLIENTE estropeó y devuelve. el almacen externo lo mete como
-- entrada con el producto puesto literalmente a 'tara', sin código, porque va todo
-- junto a una misma caja mezclando productos. Cuando la caja se llena la mandan a la
-- oficina para consumo propio. No es stock vendible ni se puede repartir por producto,
-- así que se registra como lo que es y no como un SKU inventado.
CREATE TABLE IF NOT EXISTS taras (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    reception_id TEXT,
    almacen      TEXT DEFAULT 'CENTRAL',
    fecha        TEXT,
    semana       TEXT,
    uds          REAL NOT NULL DEFAULT 0,
    caja         TEXT DEFAULT 'abierta',     -- 'abierta' o la fecha en que se envió a oficina
    notas        TEXT,
    UNIQUE(reception_id, almacen, fecha)
);

-- ajustes de inventario tipados: taras, recuentos, errores de el almacen externo, devoluciones.
-- Antes esto se colaba como `salidas` con el motivo escrito a mano (o como recepciones
-- con sku='tara'), así que no se podía ni filtrar ni sumar por causa.
CREATE TABLE IF NOT EXISTS ajustes (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    sku      TEXT NOT NULL,
    almacen  TEXT DEFAULT 'CENTRAL',
    uds      REAL NOT NULL,                   -- con signo: negativo = falta, positivo = aparece
    fecha    TEXT,
    semana   TEXT,
    motivo   TEXT DEFAULT 'OTRO',             -- TARA / RECUENTO / ERROR_ALMACEN / DEVOLUCION / OTRO
    estado   TEXT DEFAULT 'Confirmado',       -- Provisional / Confirmado
    notas    TEXT
);

-- bitácora de órdenes operativas procesadas por el asistente
CREATE TABLE IF NOT EXISTS ops_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha   TEXT,
    texto   TEXT,
    intent  TEXT,
    sku     TEXT,
    reporte TEXT              -- JSON con el informe ejecutivo
);

-- snapshot de stock físico por almacén (viene de la Cronología de stock)
CREATE TABLE IF NOT EXISTS stock_snapshots (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    sku        TEXT NOT NULL,
    almacen    TEXT NOT NULL,          -- CENTRAL / REGIONAL / MARKET1
    fecha      TEXT NOT NULL,          -- ISO date del snapshot
    unidades   REAL NOT NULL,
    UNIQUE(sku, almacen, fecha)
);

-- ventas semanales por SKU (agregado, viene de Shopify / MRP)
CREATE TABLE IF NOT EXISTS sales_weekly (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    sku      TEXT NOT NULL,
    semana   TEXT NOT NULL,            -- 2026-W26
    canal    TEXT DEFAULT 'TOTAL',     -- TOTAL / B2B / marketplace ...
    unidades REAL NOT NULL,
    importe  REAL DEFAULT 0,
    UNIQUE(sku, semana, canal)
);

-- ventas/consumo semanal por SKU y almacén de origen del pedido
-- (CENTRAL = almacén principal, REGIONAL = almacén regional)
CREATE TABLE IF NOT EXISTS sales_warehouse_weekly (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    sku      TEXT NOT NULL,
    almacen  TEXT NOT NULL,
    semana   TEXT NOT NULL,
    canal    TEXT DEFAULT 'TOTAL',
    unidades REAL NOT NULL,
    UNIQUE(sku, almacen, semana, canal)
);

-- pedidos a fábrica / proveedor (viene de "Entradas y compras")
CREATE TABLE IF NOT EXISTS orders (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    n_pedido       TEXT,
    sku            TEXT NOT NULL,
    producto       TEXT,
    proveedor      TEXT,
    uds_pedidas    REAL DEFAULT 0,
    uds_previstas  REAL DEFAULT 0,
    uds_recibidas  REAL DEFAULT 0,
    fecha_pedido   TEXT,
    fecha_entrada  TEXT,               -- fecha real/prevista de entrada a stock
    semana         TEXT,
    n_albaran      TEXT,
    n_factura      TEXT,
    estado         TEXT DEFAULT 'Pendiente',  -- Pendiente / En tránsito / Recibido
    coste_total    REAL DEFAULT 0,            -- coste de ESTA línea (para calcular pagos en €)
    total_pedido   REAL DEFAULT 0,            -- coste del pedido completo (igual en todas sus líneas)
    notas          TEXT,
    UNIQUE(n_pedido, sku, fecha_entrada, uds_previstas)
);

-- campañas comerciales: suman demanda en sus fechas. `uds_total` (unidades de la
-- campaña, repartidas entre sus semanas) manda sobre `factor` (multiplicador),
-- porque en productos de campaña la base es ~0 y multiplicar por cero no hace nada.
CREATE TABLE IF NOT EXISTS promos (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre   TEXT,
    sku      TEXT,
    desde    TEXT,
    hasta    TEXT,
    factor   REAL,
    uds_total REAL,
    notas    TEXT
);

-- laboratorios/proveedores y sus condiciones de pago
CREATE TABLE IF NOT EXISTS proveedores (
    proveedor     TEXT PRIMARY KEY,        -- PROV1 / PROV2 / PROV3
    pago1_pct     REAL, pago1_momento TEXT,
    pago2_pct     REAL, pago2_momento TEXT,
    pago3_pct     REAL, pago3_momento TEXT
);

-- registro de importaciones realizadas
CREATE TABLE IF NOT EXISTS imports (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo      TEXT NOT NULL,           -- cronologia / shopify / mrp / pedidos
    fichero   TEXT,
    fecha     TEXT,                    -- cuando se importó
    filas     INTEGER DEFAULT 0,
    resumen   TEXT
);
"""


def init_db():
    with db() as conn:
        conn.executescript(SCHEMA)
        # migraciones suaves si la BBDD ya existía sin estas columnas
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(skus)")}
        if "clase" not in cols:
            conn.execute("ALTER TABLE skus ADD COLUMN clase TEXT")
        if "es_base" not in cols:
            conn.execute("ALTER TABLE skus ADD COLUMN es_base INTEGER DEFAULT 0")
        if "ajuste_demanda" not in cols:
            conn.execute("ALTER TABLE skus ADD COLUMN ajuste_demanda REAL DEFAULT 1.0")
        if "lead_regional" not in cols:
            conn.execute("ALTER TABLE skus ADD COLUMN lead_regional INTEGER DEFAULT 4")
        if "principal" not in cols:
            conn.execute("ALTER TABLE skus ADD COLUMN principal INTEGER DEFAULT 0")
        if "reponer" not in cols:
            conn.execute("ALTER TABLE skus ADD COLUMN reponer INTEGER DEFAULT 1")
        if "seguridad_uds" not in cols:
            conn.execute("ALTER TABLE skus ADD COLUMN seguridad_uds REAL")
        if "solo_campana" not in cols:
            conn.execute("ALTER TABLE skus ADD COLUMN solo_campana INTEGER DEFAULT 0")
        ocols = {r["name"] for r in conn.execute("PRAGMA table_info(orders)")}
        if "coste_total" not in ocols:
            conn.execute("ALTER TABLE orders ADD COLUMN coste_total REAL DEFAULT 0")
        if "total_pedido" not in ocols:
            conn.execute("ALTER TABLE orders ADD COLUMN total_pedido REAL DEFAULT 0")
        pcols = {r["name"] for r in conn.execute("PRAGMA table_info(promos)")}
        if pcols and "uds_total" not in pcols:
            conn.execute("ALTER TABLE promos ADD COLUMN uds_total REAL")
        mcols = {r["name"] for r in conn.execute("PRAGMA table_info(manipulacion)")}
        if mcols and "ritmo_semanal" not in mcols:
            conn.execute("ALTER TABLE manipulacion ADD COLUMN ritmo_semanal REAL DEFAULT 3000")
        # condiciones de pago por proveedor (solo 3 laboratorios)
        seed_proveedores(conn)
        seed_recetas(conn)
        seed_salidas(conn)
        seed_aliases(conn)
        seed_campanas(conn)
        migrar_hairboost_duplo(conn)
        migrar_apanos_a_tablas_propias(conn)
        aplicar_overrides_nombre(conn)
        clasificar_productos(conn)


def seed_aliases(conn):
    """Sin datos de fabrica: los alias se cargan desde el fichero de mapeo."""
    return


def clasificar_productos(conn):
    """Marca los productos base como principales y reponibles por defecto."""
    conn.execute("""UPDATE skus SET principal = CASE
        WHEN es_base=1 AND COALESCE(estado,'') NOT LIKE 'No aplica%'
             AND COALESCE(estado,'') NOT LIKE '%consume base%' THEN 1 ELSE 0 END""")
    conn.execute("UPDATE skus SET reponer=1")


def seed_recetas(conn):
    return


def seed_salidas(conn):
    return


def seed_campanas(conn):
    return


def seed_proveedores(conn):
    return


def migrar_hairboost_duplo(conn):
    return


def migrar_apanos_a_tablas_propias(conn):
    return


def aplicar_overrides_nombre(conn):
    return