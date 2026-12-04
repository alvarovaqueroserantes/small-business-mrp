# -*- coding: utf-8 -*-
"""Prueba de arranque en frío: ¿funciona la app con una base de datos NUEVA?

Uso:  .venv/bin/python tools/test_arranque.py

El README dice que se puede borrar `data/mrp.db` para empezar de cero. Este test
comprueba que eso es verdad: crea una base temporal desde el esquema, la puebla con
lo mínimo y llama a los endpoints principales. Si alguien añade una columna a mano
sobre la base viva y se olvida de meterla en SCHEMA (pasó con `seguridad_uds` y
`total_pedido`), este test falla aquí en vez de fallar el día que haya que reconstruir.

NO toca la base real: usa un fichero temporal.
"""
import os
import sys
import tempfile
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import database as dbmod                                  # noqa: E402

# redirigir a una base temporal ANTES de importar main (que abre la BBDD al arrancar)
_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
dbmod.DB_PATH = _tmp.name

from app import main as m                                          # noqa: E402

ok, fallos = 0, []


def prueba(nombre, fn):
    global ok
    try:
        fn()
        print(f"  ✓ {nombre}")
        ok += 1
    except Exception as e:
        print(f"  ✗ {nombre}\n      {type(e).__name__}: {e}")
        fallos.append((nombre, traceback.format_exc()))


def main():
    print(f"Base temporal: {dbmod.DB_PATH}\n")

    print("1) Esquema")
    prueba("init_db() crea la base desde cero", dbmod.init_db)
    prueba("init_db() es idempotente (se puede repetir)", dbmod.init_db)

    # datos mínimos: un producto base con ventas, stock y un pedido pendiente
    def semilla():
        with dbmod.db() as c:
            c.execute("INSERT INTO skus (sku, nombre, es_base, principal, clase, proveedor) "
                      "VALUES ('SKU0003','Producto A',1,1,'PRODUCTO','PROV1')")
            c.execute("INSERT INTO bom (pseudo_sku, base_sku, uds) VALUES ('SKU0003','SKU0003',1)")
            for i, wk in enumerate(["2026-W28", "2026-W29", "2026-W30", "2026-W31",
                                    "2026-W32", "2026-W33"]):
                for canal in ("WEB1", "TOTAL"):
                    c.execute("INSERT INTO sales_weekly (sku, semana, canal, unidades) "
                              "VALUES ('SKU0003',?,?,?)", (wk, canal, 100 + i))
            c.execute("INSERT INTO stock_snapshots (sku, almacen, fecha, unidades) "
                      "VALUES ('SKU0003','CENTRAL','2026-08-09',5000)")
            c.execute("INSERT INTO orders (n_pedido, sku, proveedor, uds_previstas, "
                      "fecha_entrada, estado, coste_total, total_pedido) "
                      "VALUES ('PEDV1','SKU0003','PROV1',10000,'2026-10-05','En tránsito',50000,50000)")
            c.execute("INSERT INTO promos (nombre, sku, desde, hasta, uds_total) "
                      "VALUES ('Promo','SKU0003','2026-11-23','2026-11-29',3000)")
            c.execute("INSERT INTO proveedores (proveedor, pago1_pct, pago1_momento, "
                      "pago2_pct, pago2_momento) "
                      "VALUES ('PROV1', 50, 'Con la entrega', 50, '30 días desde entrega')")
    prueba("se pueden insertar datos en todas las tablas", semilla)

    print("\n2) Endpoints principales")
    prueba("/api/skus", lambda: m.list_skus())
    prueba("/api/stock", lambda: m.stock_por_almacen())
    prueba("/api/orders", lambda: m.list_orders())
    prueba("/api/forecast", lambda: m.forecast_all(20))
    prueba("/api/forecast/{sku}", lambda: m.forecast_one("SKU0003", 20))
    prueba("/api/dashboard", lambda: m.dashboard())
    prueba("/api/avisos_compra", lambda: m.avisos_compra())
    prueba("/api/notificaciones", lambda: m.notificaciones())
    prueba("/api/pagos", lambda: m.calendario_pagos())
    prueba("/api/promos", lambda: m.list_promos())
    prueba("/api/regional", lambda: m.forecast_regional(20))
    prueba("/api/descuadres", lambda: m.descuadres())
    prueba("/api/ventas_comparativa", lambda: m.ventas_comparativa())
    prueba("/api/receptions", lambda: m.list_receptions())
    prueba("/api/imports", lambda: m.list_imports())
    prueba("/api/salidas", lambda: m.listar_salidas())
    prueba("/api/transfers", lambda: m.list_transfers())
    prueba("/api/recetas", lambda: m.list_recetas())
    prueba("/api/proveedores", lambda: m.list_proveedores())
    prueba("/api/asistente", lambda: m.asistente({"pregunta": "¿qué productos están en riesgo?"}))

    print("\n3) El forecast responde con sentido")

    def coherente():
        f = m.forecast_one("SKU0003", 30)
        assert f["venta_media"] > 0, "venta media 0 con ventas cargadas"
        assert len(f["serie"]) == 30, f"serie de {len(f['serie'])} semanas, esperaba 30"
        assert f["tipo_riesgo"] in (None, "compra", "calendario"), f"tipo_riesgo raro: {f['tipo_riesgo']}"
        # la campaña de 3.000 uds tiene que aparecer en su semana
        pico = max(f["serie"], key=lambda p: p["venta"])
        assert pico["semana"] == "2026-W48", f"la campaña cayó en {pico['semana']}, esperaba 2026-W48"
        assert pico["venta"] > 2500, f"la campaña solo sumó {pico['venta']} uds"
    prueba("venta media, serie, riesgo y campaña", coherente)

    def pagos_con_importe():
        p = m.calendario_pagos()
        hitos = [h for h in p["hitos"] if h["importe"]]
        assert hitos, "ningún hito de pago con importe pese a tener coste_total"
        assert abs(sum(h["importe"] for h in hitos) - 50000) < 1, \
            f"los hitos suman {sum(h['importe'] for h in hitos)}, esperaba 50.000"
    prueba("el calendario de pagos reparte el importe del pedido", pagos_con_importe)

    print()
    if fallos:
        print(f"❌ {len(fallos)} fallo(s) de {ok + len(fallos)} pruebas\n")
        for nombre, tb in fallos:
            print(f"--- {nombre} ---\n{tb}")
        return 1
    print(f"✅ {ok}/{ok} pruebas OK — la app arranca bien desde una base vacía")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        try:
            os.unlink(dbmod.DB_PATH)
        except OSError:
            pass
    sys.exit(code)
