"""Modelo predictivo de demanda (numpy).

Con ~25-40 semanas de histórico real por SKU, muchas ventas con picos de promo
(picos de campaña, packs) y un crecimiento de fondo (~45%/año), un único modelo
falla. Este módulo combina varios modelos pequeños en un **ensemble** ponderado por
validación cruzada de origen móvil (rolling-origin), con:

  1. Limpieza robusta de outliers (promos) por MAD para estimar nivel/tendencia.
  2. Estacionalidad mensual con contracción (shrinkage) — sólo si hay dato suficiente.
  3. Modelos base: media reciente, EWMA, tendencia robusta Theil-Sen amortiguada,
     y Holt amortiguado (nivel + tendencia con damping).
  4. Amortiguación del crecimiento y forecast no negativo, con tope anti-explosión.

El ensemble pondera cada modelo por su error de validación (inverso), de modo que
si un SKU es plano gana la media/EWMA y si crece ganan Theil-Sen/Holt, sin saltos.
"""
import datetime as dt
import numpy as np

MIN_HISTORIA = 5
VENTANA = 40          # nº de semanas recientes que se usan
CV_FOLDS = 6          # orígenes de validación
CV_HMAX = 4           # horizonte de validación (semanas)
PHI = 0.90            # factor de amortiguación de la tendencia
CRECIMIENTO_ANUAL = 0.30   # 2026: crecimiento de negocio a incorporar al forecast (plan CFO 4-ago-2026: +30%/año)
CRECIMIENTO_2027 = 0.30    # 2027: +30%/año sobre el cierre de 2026 (plan CFO 4-ago-2026; antes era +100%)

# ---------------------------------------------------------------------------
# MODO DE CRECIMIENTO  (la usuaria, 3-sep-2026)
#   "tendencia"  -> crecimiento compuesto del plan CFO (+30%/año). Modo anterior.
#   "objetivos"  -> la demanda se escala para cumplir los objetivos de facturación
#                   (20 M€ en 2026 y 40 M€ en 2027 con reparto 40% H1 / 60% H2),
#                   suponiendo que TODOS los productos crecen al mismo ritmo.
# Para volver al modo anterior basta con poner MODO_CRECIMIENTO = "tendencia".
# ---------------------------------------------------------------------------
MODO_CRECIMIENTO = "objetivos"

# Objetivos en uds/semana (facturacion objetivo / precio medio 21,28 EUR/ud):
#   sep-dic 2026 : faltan 8.579.675 EUR en 17,4 semanas -> 493.085 EUR/sem -> 23.173 uds/sem
#   H1 2027      : 16 M EUR en 26 semanas               -> 615.385 EUR/sem -> 28.921 uds/sem
#   H2 2027      : 24 M EUR en 26 semanas               -> 923.077 EUR/sem -> 43.378 uds/sem
#
# Los FACTORES estan CALIBRADOS (3-sep-2026) contra la demanda base que predice el
# propio modelo para cada periodo (16.354 / 17.565 / 16.734 uds/sem), no contra el
# ritmo de julio-agosto: asi la SUMA del forecast de todos los productos cuadra con
# el objetivo de facturacion de cada tramo.
# Recalibrar con tools/calibra_objetivos.py cuando cambien los objetivos o pase
# suficiente tiempo (la base del modelo se mueve con las ventas reales).
OBJETIVOS = [
    ((2026, 9, 1),  (2026, 12, 31), 23173.0, 1.417),   # resto de 2026 -> 20 M EUR
    ((2027, 1, 1),  (2027, 6, 30),  28921.0, 1.647),   # H1-27 = 40% de 40 M EUR
    ((2027, 7, 1),  (2027, 12, 31), 43378.0, 2.592),   # H2-27 = 60% de 40 M EUR
]


def factor_objetivo(d):
    """Multiplicador sobre la demanda base para cumplir el objetivo de facturacion
    de la fecha `d`. Antes del primer tramo no escala (1.0); despues del ultimo se
    mantiene el factor final (no se sigue extrapolando al alza)."""
    ultimo = 1.0
    for (y1, m1, d1), (y2, m2, d2), _uds, f in OBJETIVOS:
        ini, fin = dt.date(y1, m1, d1), dt.date(y2, m2, d2)
        if ini <= d <= fin:
            return f
        if d > fin:
            ultimo = f
    return ultimo


# ---------------------------------------------------------------------------
# serie temporal continua
# ---------------------------------------------------------------------------
def _serie(ventas_por_semana, hasta_semana, n=VENTANA):
    """Lista (semana, uds) continua semana a semana hasta `hasta_semana`."""
    from .forecast import year_week_to_date, date_to_year_week
    if not ventas_por_semana:
        return [], []
    dispo = {s: float(v) for s, v in ventas_por_semana.items() if s <= hasta_semana}
    if not dispo:
        return [], []
    semanas = sorted(dispo.keys(), key=year_week_to_date)
    d = year_week_to_date(semanas[0])
    fin = year_week_to_date(semanas[-1])
    wks, ys = [], []
    while d <= fin:
        wk = date_to_year_week(d)
        wks.append(wk)
        ys.append(dispo.get(wk, 0.0))
        d += dt.timedelta(weeks=1)
    return wks[-n:], ys[-n:]


def _robust_clean(y):
    """Recorta hacia arriba los picos (promos) usando la MAD, para no distorsionar
    la estimación de nivel/tendencia. No toca valores normales."""
    if len(y) < 4:
        return y.copy()
    med = np.median(y)
    mad = np.median(np.abs(y - med))
    if mad <= 0:
        return y.copy()
    hi = med + 5.0 * 1.4826 * mad
    return np.minimum(y, hi)


# ---------------------------------------------------------------------------
# estacionalidad mensual (con contracción)
# ---------------------------------------------------------------------------
def _factores_mensuales(wks, ys):
    """Factor multiplicativo por mes = media_mes / media_global, contraído hacia 1
    según el nº de observaciones (evita sobreajuste con poco dato)."""
    from .forecast import year_week_to_date
    if len(ys) < 16:
        return {}
    ys = np.asarray(ys, float)
    glob = ys.mean()
    if glob <= 0:
        return {}
    meses = np.array([year_week_to_date(w).month for w in wks])
    factores = {}
    for m in range(1, 13):
        vals = ys[meses == m]
        if len(vals) == 0:
            continue
        raw = vals.mean() / glob
        # contracción: con pocas muestras, acercar el factor a 1
        k = len(vals) / (len(vals) + 3.0)
        factores[m] = 1.0 + k * (raw - 1.0)
    return factores


# ---------------------------------------------------------------------------
# modelos base -> cada uno devuelve f(h) con h>=1 (semanas hacia el futuro)
# ---------------------------------------------------------------------------
def _ewma_nivel(y, span):
    """Nivel EWMA (recencia según span)."""
    a = 2.0 / (span + 1.0)
    lvl = float(y[0])
    for v in y[1:]:
        lvl = a * float(v) + (1 - a) * lvl
    return lvl


def m_naive(y):
    """Paseo aleatorio: nivel = últimas 1-2 semanas (denoise ligero)."""
    lvl = float(np.mean(y[-2:])) if len(y) >= 2 else float(y[-1])
    return lambda h: lvl


def m_media(y, w=8):
    lvl = float(y[-w:].mean()) if len(y) else 0.0
    return lambda h: lvl


def m_ewma(y, span=4):
    lvl = _ewma_nivel(y, span)
    return lambda h: lvl


def _theilsen_slope(y):
    """Pendiente robusta = mediana de pendientes por pares (Theil-Sen)."""
    n = len(y)
    if n < 3:
        return 0.0
    idx = np.arange(n)
    pend = []
    for i in range(n - 1):
        dj = y[i + 1:] - y[i]
        di = idx[i + 1:] - idx[i]
        pend.append(dj / di)
    return float(np.median(np.concatenate(pend))) if pend else 0.0


def m_drift(y):
    """Nivel reciente (EWMA corto, ancla al último valor) + tendencia robusta
    amortiguada. Combina la fuerza del naïve con la captura de crecimiento."""
    lvl = _ewma_nivel(y, span=3)
    slope = _theilsen_slope(y)

    def f(h):
        damp = sum(PHI ** k for k in range(1, h + 1))
        return lvl + slope * damp
    return f


def m_holt(y, alpha, beta, phi=PHI):
    """Holt amortiguado con parámetros dados; predictor desde el estado final."""
    n = len(y)
    if n < 3:
        return m_ewma(y)
    lvl = float(y[0])
    trend = float(y[1] - y[0])
    for t in range(1, n):
        prev = lvl
        lvl = alpha * float(y[t]) + (1 - alpha) * (lvl + phi * trend)
        trend = beta * (lvl - prev) + (1 - beta) * phi * trend

    def f(h):
        damp = sum(phi ** k for k in range(1, h + 1))
        return lvl + damp * trend
    return f


def _holt_ajustado(y):
    """Elige (alpha,beta) de Holt minimizando el error a un paso."""
    if len(y) < 4:
        return m_ewma(y)
    mejor, best_err = None, np.inf
    for alpha in (0.3, 0.5, 0.7):
        for beta in (0.05, 0.1, 0.2):
            err = 0.0
            lvl = float(y[0]); trend = float(y[1] - y[0])
            for t in range(1, len(y)):
                pred = lvl + PHI * trend
                err += (float(y[t]) - pred) ** 2
                prev = lvl
                lvl = alpha * float(y[t]) + (1 - alpha) * (lvl + PHI * trend)
                trend = beta * (lvl - prev) + (1 - beta) * PHI * trend
            if err < best_err:
                best_err, mejor = err, (alpha, beta)
    return m_holt(y, mejor[0], mejor[1])


MODELOS = {
    "naive": lambda y: m_naive(y),
    "ewma": lambda y: m_ewma(y),
    "media": lambda y: m_media(y),
    "drift": lambda y: m_drift(y),
    "holt": lambda y: _holt_ajustado(y),
}


# ---------------------------------------------------------------------------
# validación cruzada de origen móvil
# ---------------------------------------------------------------------------
def _cv_error(fabrica, y, folds=CV_FOLDS, hmax=CV_HMAX):
    n = len(y)
    ini = max(MIN_HISTORIA - 1, n - folds)
    errs, pesos = [], []
    for origin in range(ini, n):
        train = y[:origin]
        if len(train) < 3:
            continue
        try:
            f = fabrica(train)
        except Exception:
            return np.inf
        for h in range(1, hmax + 1):
            j = origin - 1 + h
            if j >= n:
                break
            errs.append(abs(f(h) - y[j]))
            pesos.append(1.0 / h)        # más peso a horizontes cortos
    if not errs:
        return np.inf
    return float(np.average(errs, weights=pesos))


# ---------------------------------------------------------------------------
# API principal
# ---------------------------------------------------------------------------
def prediccion(ventas_por_semana, hasta_semana, horizonte, ajuste=1.0):
    from .forecast import year_week_to_date, add_weeks
    wks, ys = _serie(ventas_por_semana, hasta_semana)
    if not ys or len(ys) < MIN_HISTORIA:
        media = float(np.mean(ys)) if ys else 0.0
        # Aun con poco histórico aplicamos el crecimiento de negocio por año
        # (+30% en 2026 y +30% en 2027, plan CFO 4-ago) — igual que el camino principal. Esto es
        # clave para Regional/lanzamientos, que suelen tener series cortas.
        demanda, crec_acum = [], 1.0
        for i in range(horizonte):
            d_sem = year_week_to_date(add_weeks(hasta_semana, i + 1))
            if MODO_CRECIMIENTO == "objetivos":
                demanda.append(max(0.0, media * ajuste * factor_objetivo(d_sem)))
                continue
            r_anual = CRECIMIENTO_ANUAL if d_sem.year <= 2026 else CRECIMIENTO_2027
            crec_acum *= (1.0 + r_anual) ** (1.0 / 52.0)
            demanda.append(max(0.0, media * ajuste * crec_acum))
        media_out = float(np.mean(demanda[:min(horizonte, 12)])) if demanda else 0.0
        return {"modelo": "media" if ys else "sin_datos", "mae": None,
                "demanda": demanda,
                "media": round(media_out, 1), "tendencia_sem": 0.0,
                "n_semanas": len(ys), "pesos": {}, "estacional": False}

    y_raw = np.asarray(ys, float)
    y = _robust_clean(y_raw)

    # --- desestacionalizar (si procede) ---
    factores = _factores_mensuales(wks, ys)
    if factores:
        meses = np.array([year_week_to_date(w).month for w in wks])
        s = np.array([factores.get(m, 1.0) for m in meses])
        s[s <= 0] = 1.0
        y_fit = y / s
    else:
        y_fit = y

    # --- error CV por modelo y pesos del ensemble ---
    errores = {k: _cv_error(fab, y_fit) for k, fab in MODELOS.items()}
    finitos = {k: e for k, e in errores.items() if np.isfinite(e)}
    if not finitos:
        finitos = {"ewma": 1.0}
    emin = min(finitos.values())
    # peso = (mejor_error / error)^3  -> el mejor modelo domina, los malos casi 0
    ref = emin + 1e-6
    pesos = {k: (ref / (e + 1e-6)) ** 3 for k, e in finitos.items()}
    # descartar modelos con peso ínfimo para no diluir
    pesos = {k: v for k, v in pesos.items() if v >= 0.05}
    tot = sum(pesos.values())
    pesos = {k: v / tot for k, v in pesos.items()}

    # --- predictores entrenados con toda la serie (solo los del ensemble) ---
    preds = {}
    for k in list(pesos):
        try:
            preds[k] = MODELOS[k](y_fit)
        except Exception:
            del pesos[k]
    tot = sum(pesos.values()) or 1.0
    pesos = {k: v / tot for k, v in pesos.items()}

    # tope anti-explosión: no más de 2.5x el máximo reciente limpio
    cap = float(np.max(y)) * 2.5 if len(y) else np.inf
    recientes = float(np.mean(y[-4:]))
    # suelo anti-colapso: la demanda no cae por debajo del 70% del ritmo reciente.
    # Evita que un producto recién lanzado (pico de lanzamiento cayendo) se prevea
    # decayendo a 0 e infle la cobertura a años. Se aplica al nivel base, antes de
    # la estacionalidad, así que los descensos estacionales siguen funcionando.
    piso = 0.7 * recientes

    demanda = []
    crec_acum = 1.0
    for i in range(horizonte):
        base = sum(pesos[k] * preds[k](i + 1) for k in preds)
        base = max(base, piso)
        d_sem = year_week_to_date(add_weeks(hasta_semana, i + 1))
        if factores:
            base *= factores.get(d_sem.month, 1.0)
        base = min(max(0.0, float(base)), float(cap))
        # crecimiento de negocio compuesto, dependiente del año (plan CFO):
        # 2026 +30%/año · 2027 +30%/año (plan CFO 4-ago-2026). Se aplica FUERA
        # del cap anti-explosión (el cap limita el modelo, no el plan de negocio).
        if MODO_CRECIMIENTO == "objetivos":
            base *= factor_objetivo(d_sem)
        else:
            r_anual = CRECIMIENTO_ANUAL if d_sem.year <= 2026 else CRECIMIENTO_2027
            crec_acum *= (1.0 + r_anual) ** (1.0 / 52.0)
            base *= crec_acum
        demanda.append(float(base * ajuste))

    media = float(np.mean(demanda[:min(horizonte, 12)]))
    tendencia = float(demanda[1] - demanda[0]) if horizonte > 1 else 0.0
    mae = round(float(emin), 1)
    dominante = max(pesos, key=pesos.get)
    return {
        "modelo": "ensemble", "modelo_dominante": str(dominante), "mae": mae,
        "demanda": demanda, "media": round(media, 1),
        "tendencia_sem": round(tendencia, 2), "n_semanas": int(len(ys)),
        "estacional": bool(factores),
        "pesos": {str(k): round(float(v), 2) for k, v in sorted(pesos.items(), key=lambda x: -x[1])},
    }
