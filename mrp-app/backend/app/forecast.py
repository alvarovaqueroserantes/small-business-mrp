"""Motor de forecast / MRP.

Replica la lógica del Excel:
  - Venta media semanal por SKU (media de las últimas N semanas con datos).
  - Proyección de stock hacia delante: stock_t = stock_{t-1} - venta_media + entradas_programadas_t
  - Semana de rotura  = primera semana con stock < stock de seguridad.
  - Pedir antes de    = semana de rotura - lead time.
  - Cantidad a pedir   = cobertura_objetivo * venta_media - (stock actual + en tránsito).
"""
import datetime as dt

SEMANAS_HISTORIA = 8   # ventana para la venta media


def year_week_to_date(yw):
    """'2026-W26' -> date del lunes de esa semana ISO."""
    y, w = yw.split("-W")
    return dt.date.fromisocalendar(int(y), int(w), 1)


def date_to_year_week(d):
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def add_weeks(yw, n):
    return date_to_year_week(year_week_to_date(yw) + dt.timedelta(weeks=n))


def semana_actual():
    return date_to_year_week(dt.date.today())


def venta_media(ventas_por_semana, hasta_semana=None, ventana=SEMANAS_HISTORIA):
    """ventas_por_semana: dict {semana: uds}. Media de las últimas `ventana`
    semanas con dato, terminando en hasta_semana (o la última disponible)."""
    if not ventas_por_semana:
        return 0.0
    semanas = sorted(ventas_por_semana.keys())
    if hasta_semana:
        semanas = [s for s in semanas if s <= hasta_semana]
    semanas = semanas[-ventana:]
    if not semanas:
        return 0.0
    vals = [ventas_por_semana[s] for s in semanas]
    return sum(vals) / len(vals)


def forecast_sku(sku, stock_actual, en_transito, ventas_por_semana, entradas_programadas,
                 lead_time=8, stock_seg=2, cobertura=12, horizonte=26, desde=None,
                 ajuste_demanda=1.0, demanda=None, aviso=12, reponer=True,
                 seguridad_uds=None):
    """Calcula la proyección y las recomendaciones de un SKU.

    entradas_programadas: dict {semana: uds} de pedidos que entran a stock.
    ajuste_demanda: factor multiplicador sobre la venta media (p.ej. 1.25 = +25%).
    demanda: lista opcional de demanda prevista por semana (modelo ML). Si se pasa,
             sustituye a la media plana y permite proyectar con tendencia.
    Devuelve dict con serie semanal y KPIs de reposición.
    """
    desde = desde or semana_actual()
    # demanda por semana: del modelo ML si viene, si no media móvil plana
    def demanda_sem(i):
        if demanda:
            return demanda[i] if i < len(demanda) else demanda[-1]
        return venta_media(ventas_por_semana, hasta_semana=desde) * (ajuste_demanda or 1.0)
    vm = (sum(demanda[:min(len(demanda), 12)]) / min(len(demanda), 12)) if demanda \
        else venta_media(ventas_por_semana, hasta_semana=desde) * (ajuste_demanda or 1.0)
    # seguridad: uds absolutas si la usuaria las fijó; si no, semanas x venta media
    seguridad = float(seguridad_uds) if seguridad_uds else vm * stock_seg

    serie = []
    stock = stock_actual
    semana_rotura = None
    sem_rotura_idx = None
    entradas_hasta_plan = 0.0            # entradas útiles dentro del horizonte de planificación
    ventana_plan = lead_time + cobertura
    for i in range(horizonte):
        wk = add_weeks(desde, i)
        entrada = entradas_programadas.get(wk, 0.0)
        if i < ventana_plan:
            entradas_hasta_plan += entrada
        venta_i = demanda_sem(i)
        stock_ini = stock
        stock = stock_ini - venta_i + entrada
        if semana_rotura is None and stock < seguridad:
            semana_rotura = wk
            sem_rotura_idx = i
        serie.append({
            "semana": wk,
            "stock_inicial": round(stock_ini, 1),
            "venta": round(venta_i, 1),
            "entrada": round(entrada, 1),
            "stock_final": round(stock, 1),
            "bajo_seguridad": stock < seguridad,
        })

    # --- ¿falta producto o llega tarde? ------------------------------------
    # Dos problemas distintos que antes se mezclaban en un único "crítico":
    #   compra     -> nada en camino tapa la caída: hay que lanzar pedido.
    #   calendario -> ya está pedido, pero la entrega llega DESPUÉS de la caída:
    #                 no se arregla comprando más, sino adelantando la entrega
    #                 (o asumiendo N semanas bajo seguridad a sabiendas).
    tipo_riesgo, entrada_que_cubre, adelanto_semanas = None, None, None
    semanas_bajo_seguridad, deficit_max = 0, 0.0
    if sem_rotura_idx is not None and reponer:
        # la PRIMERA caída, no todas las del horizonte: es la que hay que resolver
        recupera_idx = next((i for i in range(sem_rotura_idx, horizonte)
                             if serie[i]["stock_final"] >= seguridad), None)
        fin_caida = recupera_idx if recupera_idx is not None else horizonte
        tramo = serie[sem_rotura_idx:fin_caida]
        semanas_bajo_seguridad = len(tramo)
        deficit_max = round(max(seguridad - p["stock_final"] for p in tramo), 1)
        entrada_idx = next((i for i in range(sem_rotura_idx, horizonte)
                            if serie[i]["entrada"] > 0), None)
        if recupera_idx is not None and entrada_idx is not None and entrada_idx <= recupera_idx:
            tipo_riesgo = "calendario"
            entrada_que_cubre = {"semana": serie[entrada_idx]["semana"],
                                 "uds": serie[entrada_idx]["entrada"]}
            # semanas que habría que adelantar la entrega para no bajar de seguridad
            adelanto_semanas = entrada_idx - sem_rotura_idx
        else:
            tipo_riesgo = "compra"

    # "pedir antes de" = `aviso` semanas antes de la rotura (aviso anticipado, 3 meses)
    pedir_antes = add_weeks(semana_rotura, -aviso) if semana_rotura else None
    # cobertura = semanas que aguanta la posición actual hasta la rotura (coherente con la serie).
    # Si no hay rotura en el horizonte, se reporta como '>= horizonte'.
    cobertura_actual = float(sem_rotura_idx) if sem_rotura_idx is not None else None
    # cantidad a pedir: sólo cuentan las entradas que llegan dentro de la ventana de planificación
    # (lead time + cobertura objetivo); las que llegan más tarde no cubren la rotura próxima.
    cantidad_pedir = max(0, cobertura * vm - (stock_actual + entradas_hasta_plan))
    # Suelo: nunca menos de lo que falta para no bajar de seguridad dentro de la
    # ventana de planificación. `cobertura × venta media` se queda corto cuando la
    # demanda no es plana (una campaña de 10.000 uds no cabe en una media semanal),
    # y sin esto la app avisa de la rotura pero recomienda pedir 0.
    deficit_plan = max((seguridad - p["stock_final"] for p in serie[:ventana_plan]), default=0.0)
    if tipo_riesgo == "compra" and deficit_plan > cantidad_pedir:
        cantidad_pedir = deficit_plan

    # nivel de urgencia
    if not reponer:
        # producto descatalogándose: se vende hasta agotar, sin nuevos pedidos
        nivel = "descatalogando"
        pedir_antes = None
        cantidad_pedir = 0
        tipo_riesgo = None
    elif semana_rotura is None:
        nivel = "ok"
    elif pedir_antes and pedir_antes <= desde:
        nivel = "critico"     # ya deberíamos haber avisado/pedido
    elif sem_rotura_idx is not None and sem_rotura_idx < ventana_plan:
        nivel = "planificar"
    else:
        nivel = "ok"

    return {
        "sku": sku,
        "venta_media": round(vm, 1),
        "stock_actual": round(stock_actual, 1),
        "en_transito": round(en_transito, 1),
        "stock_seguridad": round(seguridad, 1),
        "cobertura_semanas": round(cobertura_actual, 1) if cobertura_actual is not None else None,
        "semana_rotura": semana_rotura,
        "pedir_antes_de": pedir_antes,
        "cantidad_recomendada": round(cantidad_pedir),
        "nivel": nivel,
        "tipo_riesgo": tipo_riesgo,                     # compra / calendario / None
        "semanas_bajo_seguridad": semanas_bajo_seguridad,
        "deficit_max": deficit_max,
        "entrada_que_cubre": entrada_que_cubre,
        "adelanto_semanas": adelanto_semanas,
        "lead_time": lead_time,
        "cobertura_objetivo": cobertura,
        "serie": serie,
    }
