const { createApp, ref, reactive, computed, onMounted, watch, nextTick } = Vue;
const { Sparkline, Modal } = window.Components;

// ---------------------------------------------------------------------------
// Bus de notificaciones simple
// ---------------------------------------------------------------------------
const toast = reactive({ msg: "", err: false, show: false });
function notify(msg, err = false) {
  toast.msg = msg; toast.err = err; toast.show = true;
  setTimeout(() => (toast.show = false), 4000);
}

// ===========================================================================
// DASHBOARD
// ===========================================================================
const Dashboard = {
  template: `
  <div>
    <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:16px;flex-wrap:wrap">
      <div><h1 class="page-title">Panel general</h1>
        <p class="page-sub">Resumen de stock, pedidos y alertas de reposición.</p></div>
      <div class="row" style="gap:8px;flex-wrap:nowrap">
        <a class="btn" href="/api/informe_html" target="_blank" rel="noopener"
           style="text-decoration:none;white-space:nowrap">👁 Ver informe</a>
        <a class="btn" href="/api/informe" style="text-decoration:none;white-space:nowrap">⬇ PDF</a>
      </div>
    </div>
    <div v-if="loading" class="loading">Cargando…</div>
    <div v-else>
      <div class="kpis">
        <div class="kpi"><div class="label">Productos activos</div><div class="value">{{ fmt(d.n_skus) }}</div></div>
        <div class="kpi"><div class="label">Pedidos en curso</div><div class="value">{{ fmt(d.pedidos_pendientes) }}</div></div>
        <div class="kpi crit"><div class="label">Críticos</div><div class="value">{{ fmt(d.criticos) }}</div></div>
        <div class="kpi warn"><div class="label">A planificar</div><div class="value">{{ fmt(d.planificar) }}</div></div>
      </div>

      <div class="card" v-if="(d.avisos_compra||[]).length">
        <h3>🛒 Pedidos a lanzar</h3>
        <p class="muted" style="margin-top:-6px">Falta producto y no hay nada en camino que lo tape. Según el punto de pedido (rotura − plazo de aviso). Los XL no aparecen: se añaden al pedido de su producto base.</p>
        <div class="buy-list">
          <div v-for="a in d.avisos_compra" :key="a.sku" class="buy-row" :class="a.estado" @click="goForecast(a.sku)">
            <span class="badge" :class="a.estado==='YA' ? 'critico' : 'planificar'">{{ a.estado==='YA' ? (a.fabricar ? 'FABRICAR YA' : 'PEDIR YA') : 'PRONTO' }}</span>
            <div class="buy-name"><b>{{ a.nombre }}</b><span class="rk-sku">{{ a.sku }} · {{ fmt(a.venta_media) }}/sem</span></div>
            <div class="buy-info">
              <span class="pill">{{ a.fabricar ? 'fabricar' : 'pedir' }} antes de <b>{{ a.pedir_antes_de }}</b></span>
              <span class="pill">rotura {{ a.semana_rotura || '—' }}</span>
              <span class="pill" v-if="a.lote_sugerido">sugerido <b>{{ fmt(a.lote_sugerido) }}</b> uds</span>
              <span class="pill" v-for="m in (a.materias||[])" :key="m.sku" style="background:#F2E8DC">
                🏭 al manipulador: <b>{{ fmt(m.uds) }}</b> uds de {{ m.nombre }}</span>
              <span class="pill" v-if="a.xl_acompana" style="background:#F2E8DC">＋ valorar {{ a.xl_acompana }} (XL) en el mismo pedido</span>
            </div>
          </div>
        </div>
      </div>

      <div class="card" v-if="(d.plan_propuestas||[]).length">
        <h3>📋 Plan de compras · pedidos propuestos</h3>
        <p class="muted" style="margin-top:-6px">Pedidos del plan (14-sep-2026) pendientes de que los confirmes. No cuentan en el forecast hasta que los pases a Pendiente / En tránsito en la pestaña Pedidos.
          Se muestran los que hay que lanzar ya o en las próximas 3 semanas ({{ (d.plan_propuestas||[]).length }} en total en el plan).</p>
        <div class="buy-list">
          <div v-for="a in d.plan_propuestas.filter(x => x.estado==='YA' || x.estado==='PRONTO')" :key="a.id" class="buy-row" :class="a.estado" @click="goForecast(a.sku)">
            <span class="badge" :class="a.estado==='YA' ? 'critico' : 'planificar'">{{ a.estado==='YA' ? 'LANZAR YA' : 'PRONTO' }}</span>
            <div class="buy-name"><b>{{ a.nombre }}</b><span class="rk-sku">{{ a.sku }} · {{ a.n_pedido }} · {{ a.proveedor || '—' }}</span></div>
            <div class="buy-info">
              <span class="pill"><b>{{ fmt(a.uds) }}</b> uds</span>
              <span class="pill">lanzar antes del <b>{{ a.lanzar }}</b></span>
              <span class="pill">llega {{ a.llega || '—' }}</span>
            </div>
          </div>
        </div>
      </div>

      <div class="card" v-if="(d.avisos_calendario||[]).length">
        <h3>⏱ Entregas que llegan tarde</h3>
        <p class="muted" style="margin-top:-6px">El pedido <b>ya está lanzado</b>, pero llega después de que el stock baje del mínimo.
          Esto no se arregla comprando más: o se adelanta la entrega, o se asume el tramo bajo seguridad a sabiendas.</p>
        <div class="buy-list">
          <div v-for="a in d.avisos_calendario" :key="a.sku" class="buy-row late" @click="goForecast(a.sku)">
            <span class="badge transito">LLEGA TARDE</span>
            <div class="buy-name"><b>{{ a.nombre }}</b><span class="rk-sku">{{ a.sku }} · {{ fmt(a.stock_actual) }} uds · {{ fmt(a.venta_media) }}/sem</span></div>
            <div class="buy-info">
              <span class="pill">baja del mínimo en <b>{{ a.semana_rotura }}</b></span>
              <span class="pill">{{ a.semanas_bajo_seguridad }} sem bajo seguridad</span>
              <span class="pill">faltan hasta <b>{{ fmt(a.deficit_max) }}</b> uds</span>
              <span class="pill" style="background:#F2E8DC">llegan <b>{{ fmt(a.entrada_uds) }}</b> en {{ a.entrada_semana }} · adelantar {{ a.adelanto_semanas }} sem</span>
            </div>
          </div>
        </div>
      </div>

      <div class="card">
        <h3>⚠ Alertas de reposición</h3>
        <div class="alert-grid">
          <div v-for="a in d.alertas" :key="a.sku" class="acard" :class="a.nivel" @click="goForecast(a.sku)">
            <div class="acard-top">
              <div>
                <div class="acard-name">{{ a.nombre }}</div>
                <div class="acard-sku">{{ a.sku }}</div>
              </div>
              <span class="badge" :class="a.nivel">{{ nivelTxt(a.nivel) }}</span>
            </div>
            <div class="acard-big" :class="a.nivel">
              {{ semanasHasta(a.semana_rotura) !== null ? semanasHasta(a.semana_rotura) : '—' }}<small> sem hasta tocar mínimo</small>
            </div>
            <div class="abar"><i :class="a.nivel" :style="{width: abarPct(a.semana_rotura)}"></i></div>
            <div class="acard-stats">
              <span><b>{{ fmt(a.stock_actual) }}</b> stock</span>
              <span><b>{{ fmt(a.venta_media) }}</b>/sem</span>
              <span v-if="a.en_transito"><b>{{ fmt(a.en_transito) }}</b> en pedido</span>
            </div>
            <div class="acard-foot">
              <span class="pill">rotura {{ a.semana_rotura || '—' }}</span>
              <span class="pill" v-if="a.pedir_antes_de">pedir antes de {{ a.pedir_antes_de }}</span>
            </div>
          </div>
          <div v-if="!d.alertas.length" class="muted">Sin alertas de reposición 🎉</div>
        </div>
      </div>

      <div v-if="avisos.length && showAvisos" class="modal-bg" @click.self="cerrarAvisos">
        <div class="card" style="max-width:640px;width:92%;max-height:80vh;overflow:auto">
          <h3 style="margin-top:0">🔔 Avisos importantes</h3>
          <div v-for="(a,i) in avisos" :key="i" style="padding:10px 12px;margin-bottom:8px;border-radius:10px"
               :style="a.sev==='alta' ? 'background:#F7E7E2;border:1px solid #d9a79a' : 'background:#FBF3E7;border:1px solid #e0cfae'">
            <div style="font-weight:700">{{ a.sev==='alta' ? '🔴' : '🟠' }} {{ a.titulo }}</div>
            <div class="muted" style="font-size:13px;margin-top:2px">{{ a.detalle }}</div>
          </div>
          <div style="display:flex;justify-content:flex-end;margin-top:10px">
            <button @click="cerrarAvisos">Entendido</button>
          </div>
        </div>
      </div>

      <div class="card">
        <h3>📅 Semanas de cobertura por producto</h3>
        <p class="muted" style="margin-top:-6px">Cuántas semanas aguanta el <b>stock actual</b> (sin contar los pedidos en camino) antes de romper. Ordenado de menor a mayor. Clic en un producto para ver su forecast.</p>
        <div class="toolbar"><input v-model="qCob" placeholder="Buscar producto…" style="max-width:260px"><div class="spacer"></div>
          <span class="pill">escala: 35 semanas</span></div>
        <div class="rk">
          <div v-for="c in coberturasFiltradas" :key="c.sku" class="rk-row" @click="goForecast(c.sku)">
            <div class="rk-name"><b>{{ c.nombre }}</b><span class="rk-sku">{{ c.sku }} · {{ fmt(c.stock_actual) }} uds · {{ fmt(c.venta_media) }}/sem</span></div>
            <div class="rk-track">
              <i :class="covCls(c.cobertura_semanas)" :style="{width: covPct(c.cobertura_semanas)}"></i>
            </div>
            <div class="rk-val" :style="coberturaColor(c.cobertura_semanas)">{{ covTxt(c.cobertura_semanas) }}</div>
            <span class="badge rk-badge" :class="c.nivel">{{ nivelTxt(c.nivel) }}</span>
          </div>
        </div>
      </div>
    </div>
  </div>`,
  setup() {
    const d = ref({ alertas: [], coberturas: [] });
    const avisos = ref([]);
    const showAvisos = ref(false);
    const cerrarAvisos = () => { showAvisos.value = false; sessionStorage.setItem("avisosVistos", "1"); };
    const loading = ref(true);
    const qCob = ref("");
    onMounted(async () => {
      try { d.value = await api.dashboard(); }
      catch (e) { notify(e.message, true); }
      loading.value = false;
    });
    onMounted(async () => {
      if (sessionStorage.getItem("avisosVistos")) return;
      try {
        const n = await api.notificaciones();
        avisos.value = n.avisos || [];
        if (avisos.value.length) showAvisos.value = true;
      } catch (e) {}
    });
    const coberturasFiltradas = computed(() => {
      const s = qCob.value.toLowerCase().trim();
      const r = d.value.coberturas || [];
      return s ? r.filter(c => c.sku.toLowerCase().includes(s) || (c.nombre || "").toLowerCase().includes(s)) : r;
    });
    const coberturaColor = (v) => (v === null || v === undefined) ? "color:var(--ok)" :
      (v < 12 ? "color:var(--crit)" : v < 20 ? "color:var(--warn)" : "color:var(--ok)");
    const goForecast = (sku) => (location.hash = `#/forecast/${sku}`);
    const nivelTxt = (n) => ({ critico: "Crítico", planificar: "Planificar", ok: "OK", descatalogando: "Descatalogando", sin_datos: "Sin histórico" }[n] || n);
    const covPct = (v) => (v === null || v === undefined) ? "100%" : Math.max(2, Math.min(100, Math.round(v / 35 * 100))) + "%";
    const covCls = (v) => (v === null || v === undefined) ? "" : (v < 12 ? "crit" : v < 20 ? "warn" : "");
    // conteo por nivel para la tira de salud
    const niv = computed(() => {
      const r = d.value.coberturas || [];
      const n = { critico: 0, planificar: 0, ok: 0, otros: 0 };
      for (const c of r) {
        if (c.nivel === "critico") n.critico++;
        else if (c.nivel === "planificar") n.planificar++;
        else if (c.nivel === "ok") n.ok++;
        else n.otros++;
      }
      return n;
    });
    // semanas desde hoy hasta una semana ISO tipo "2026-W36"
    const lunesISO = (yw) => {
      const [y, w] = yw.split("-W").map(Number);
      const ene4 = new Date(y, 0, 4);
      const lunesW1 = new Date(ene4); lunesW1.setDate(ene4.getDate() - ((ene4.getDay() + 6) % 7));
      const d2 = new Date(lunesW1); d2.setDate(lunesW1.getDate() + (w - 1) * 7);
      return d2;
    };
    const semanasHasta = (yw) => {
      if (!yw) return null;
      const dif = Math.floor((lunesISO(yw) - new Date()) / (7 * 24 * 3600 * 1000));
      return Math.max(0, dif);
    };
    const abarPct = (yw) => {
      const s = semanasHasta(yw);
      if (s === null) return "0%";
      return Math.max(4, Math.min(100, Math.round(s / 26 * 100))) + "%";
    };
    return { d, loading, qCob, coberturasFiltradas, coberturaColor, fmt, covTxt, goForecast, nivelTxt,
             avisos, showAvisos, cerrarAvisos, covPct, covCls, niv, semanasHasta, abarPct };
  }
};

// ===========================================================================
// FORECAST
// ===========================================================================
const Forecast = {
  components: { Sparkline },
  template: `
  <div>
    <h1 class="page-title">Forecast de reposición</h1>
    <p class="page-sub">Proyección semanal de stock y recomendación de pedido por SKU (lógica del Excel MRP).</p>
    <div class="toolbar">
      <input v-model="q" placeholder="Buscar SKU o producto…" style="min-width:240px">
      <select v-model="filtroNivel">
        <option value="">Todos los niveles</option>
        <option value="critico">Crítico</option>
        <option value="planificar">Planificar</option>
        <option value="ok">OK</option>
      </select>
      <select v-model="sortKey">
        <option value="nivel">Ordenar: urgencia</option>
        <option value="cobertura_semanas">Ordenar: cobertura</option>
        <option value="venta_media">Ordenar: venta/sem</option>
        <option value="stock_actual">Ordenar: stock</option>
        <option value="nombre">Ordenar: nombre</option>
      </select>
      <div class="spacer"></div>
      <span class="muted">{{ filtered.length }} SKUs</span>
    </div>
    <div v-if="loading" class="loading">Calculando forecast…</div>
    <div v-else class="fc-grid">
      <div v-for="f in filtered" :key="f.sku" class="acard" :class="f.nivel" @click="open(f.sku)">
        <div class="acard-top">
          <div>
            <div class="acard-name">{{ f.nombre }}</div>
            <div class="acard-sku">{{ f.sku }}</div>
          </div>
          <span class="badge" :class="f.nivel">{{ nivelTxt(f.nivel) }}</span>
        </div>
        <div class="acard-big" :class="f.nivel" style="margin:8px 0 4px">
          <span :style="coberturaColor(f.cobertura_semanas)">{{ covTxt(f.cobertura_semanas) }}</span><small> de cobertura</small>
        </div>
        <sparkline :serie="f.serie.slice(0,22)" :seguridad="f.stock_seguridad"></sparkline>
        <div class="fc-stats">
          <span>Stock <b>{{ fmt(f.stock_actual) }}</b></span>
          <span>Venta/sem <b>{{ fmt(f.venta_media) }}</b></span>
          <span>En pedido <b>{{ f.en_transito ? fmt(f.en_transito) : '—' }}</b></span>
          <span>Rotura <b>{{ (f.semana_rotura || '—').replace('2026-','').replace('2027-','') }}<i v-if="f.semana_rotura"> {{ f.semana_rotura.slice(2,4) }}</i></b></span>
          <span>Sin entradas <b>{{ (f.semana_rotura_sin_entradas || '—').replace('2026-','').replace('2027-','') }}<i v-if="f.semana_rotura_sin_entradas"> {{ f.semana_rotura_sin_entradas.slice(2,4) }}</i></b></span>
          <span>Pedir antes <b>{{ (f.pedir_antes_de || '—').replace('2026-','').replace('2027-','') }}<i v-if="f.pedir_antes_de"> {{ f.pedir_antes_de.slice(2,4) }}</i></b></span>
        </div>
      </div>
    </div>

    <div v-if="detalle" class="modal-bg" @click.self="detalle=null">
      <div class="modal" style="width:640px">
        <h3>{{ detalle.sku }} · {{ detalle.nombre }}</h3>
        <div class="detail-grid">
          <div class="b"><div class="l">Venta media/sem</div><div class="v">{{ fmt(detalle.venta_media) }}</div></div>
          <div class="b"><div class="l">Stock actual</div><div class="v">{{ fmt(detalle.stock_actual) }}</div></div>
          <div class="b"><div class="l">En pedido</div><div class="v">{{ fmt(detalle.en_transito) }}</div></div>
          <div class="b"><div class="l">Rotura</div><div class="v">{{ detalle.semana_rotura || '—' }}</div></div>
          <div class="b"><div class="l">Pedir antes de</div><div class="v">{{ detalle.pedir_antes_de || '—' }}</div></div>
          <div class="b"><div class="l">Pedir uds</div><div class="v">{{ fmt(detalle.cantidad_recomendada) }}</div></div>
        </div>
        <p class="muted" style="margin:4px 0 6px">Stock por almacén: <span v-for="(v,k) in detalle.stock_por_almacen" :key="k" class="pill" style="margin-right:6px">{{k}}: {{fmt(v)}}</span></p>
        <p class="muted" style="margin:0 0 4px">Lead time {{detalle.lead_time}} sem · cobertura objetivo {{detalle.cobertura_objetivo}} sem</p>
        <p class="muted" style="margin:0 0 4px">Modelo: <span class="pill">{{ modeloTxt(detalle.modelo) }}</span>
          <span v-if="detalle.modelo_dominante"> (dominante: {{ modeloTxt(detalle.modelo_dominante) }})</span>
          <span v-if="detalle.estacional"> · 📅 estacional</span>
          <span v-if="detalle.tendencia_sem"> · tendencia {{ detalle.tendencia_sem>0?'+':'' }}{{ fmt1(detalle.tendencia_sem) }} uds/sem</span>
          <span v-if="detalle.modelo_mae"> · error CV ±{{ fmt(detalle.modelo_mae) }}</span></p>
        <p v-if="detalle.modelo_pesos && Object.keys(detalle.modelo_pesos).length" class="muted" style="margin:0 0 8px;font-size:11px">
          Mezcla: <span v-for="(w,k) in detalle.modelo_pesos" :key="k" class="pill" style="margin-right:4px">{{ modeloTxt(k) }} {{ Math.round(w*100) }}%</span></p>
        <p v-if="detalle.salidas && detalle.salidas.length" class="muted" style="margin:0 0 4px">
          Salidas a manipulador (no venta):
          <span v-for="s in detalle.salidas" :key="s.id" class="pill" style="margin-right:6px;color:var(--crit)">
            −{{ fmt(s.uds) }} · {{ s.fecha }}<span v-if="s.motivo"> · {{ s.motivo }}</span>
          </span></p>
        <p v-if="detalle.sin_historico" class="muted" style="margin:0 0 4px;color:var(--muted)">
          ⚠️ Producto sin histórico de ventas ({{ detalle.estado_sku || 'sin estado' }}<span v-if="detalle.es_duplo"> · DUPLO promo</span>) — aún no se puede prever demanda.</p>
        <details v-if="detalle.componentes && detalle.componentes.length" style="margin:8px 0">
          <summary class="muted" style="cursor:pointer">Consumido por {{detalle.componentes.length}} pseudo-SKU(s) →</summary>
          <div style="margin-top:6px">
            <span v-for="c in detalle.componentes" :key="c.pseudo_sku" class="pill" style="margin:2px">
              {{ c.pseudo_sku }} ×{{ fmt1(c.uds) }}<span v-if="c.nombre"> · {{ c.nombre }}</span>
            </span>
          </div>
        </details>
        <div class="table-wrap" style="max-height:260px;overflow:auto;margin-top:10px">
          <table><thead><tr><th>Semana</th><th class="num">Inicial</th><th class="num">Venta</th><th class="num">Entrada</th><th class="num">Final</th></tr></thead>
          <tbody><tr v-for="p in detalle.serie" :key="p.semana" :style="p.bajo_seguridad ? 'color:var(--crit)' : ''">
            <td>{{ p.semana }}</td><td class="num">{{ fmt(p.stock_inicial) }}</td><td class="num">{{ fmt(p.venta) }}</td>
            <td class="num">{{ fmt(p.entrada) }}</td><td class="num">{{ fmt(p.stock_final) }}</td>
          </tr></tbody></table>
        </div>
        <div style="text-align:right;margin-top:16px"><button class="ghost" @click="detalle=null">Cerrar</button></div>
      </div>
    </div>
  </div>`,
  props: { sku: String },
  setup(props) {
    const rows = ref([]);
    const loading = ref(true);
    const q = ref("");
    const filtroNivel = ref("");
    const sortKey = ref("nivel");
    const sortDir = ref(1);
    const detalle = ref(null);

    const load = async () => {
      loading.value = true;
      try { rows.value = await api.forecast(); }
      catch (e) { notify(e.message, true); }
      loading.value = false;
      if (props.sku) open(props.sku);
    };
    onMounted(load);

    const open = async (sku) => {
      try { detalle.value = await api.forecastOne(sku); }
      catch (e) { notify(e.message, true); }
    };
    const sortBy = (k) => { if (sortKey.value === k) sortDir.value *= -1; else { sortKey.value = k; sortDir.value = 1; } };

    const filtered = computed(() => {
      let r = rows.value;
      const s = q.value.toLowerCase().trim();
      if (s) r = r.filter(x => x.sku.toLowerCase().includes(s) || (x.nombre || "").toLowerCase().includes(s));
      if (filtroNivel.value) r = r.filter(x => x.nivel === filtroNivel.value);
      const k = sortKey.value;
      return [...r].sort((a, b) => {
        let va = a[k], vb = b[k];
        if (va === null || va === undefined) va = -Infinity;
        if (vb === null || vb === undefined) vb = -Infinity;
        return (va > vb ? 1 : va < vb ? -1 : 0) * sortDir.value;
      });
    });
    const nivelTxt = (n) => ({ critico: "Crítico", planificar: "Planificar", ok: "OK", descatalogando: "Descatalogando", sin_datos: "Sin histórico" }[n] || n);
    const modeloTxt = (m) => ({ ensemble: "Ensemble", media: "Media reciente", ewma: "EWMA",
      naive: "Naïve", drift: "Deriva robusta", holt: "Holt amortiguado",
      theilsen: "Theil-Sen", sin_datos: "Sin datos" }[m] || m);
    return { rows, loading, q, filtroNivel, filtered, sortBy, sortKey, detalle, open, fmt, fmt1, nivelTxt, modeloTxt, covTxt, coberturaColor };
  }
};

// ===========================================================================
// PEDIDOS
// ===========================================================================
const Pedidos = {
  template: `
  <div>
    <h1 class="page-title">Seguimiento de pedidos</h1>
    <p class="page-sub">Pedidos a fábrica pendientes de llegar o entregados solo en parte (los completados se ocultan).</p>
    <div class="toolbar">
      <input v-model="q" placeholder="Buscar SKU, producto, proveedor…" style="min-width:240px">
      <select v-model="filtroEstado">
        <option value="">Todos (por llegar)</option><option>Pendiente</option><option>En tránsito</option><option>Parcial</option>
      </select>
      <div class="spacer"></div>
      <button @click="nuevo()">+ Nuevo pedido</button>
    </div>
    <div v-if="loading" class="loading">Cargando…</div>
    <div v-else class="card">
      <div class="table-wrap">
      <table>
        <thead><tr>
          <th>Nº pedido</th><th>SKU</th><th>Producto</th><th>Proveedor</th>
          <th class="num">Pedidas</th><th class="num">Previstas</th><th class="num">Recibidas</th>
          <th class="num">Pendiente</th><th>Entrada</th><th>Estado</th><th></th>
        </tr></thead>
        <tbody>
          <template v-for="l in lineas" :key="l.tipo==='grupo' ? 'g'+l.n_pedido : 'o'+l.o.id">
          <tr v-if="l.tipo==='grupo'" class="group-row">
            <td colspan="11">
              📦 <b>{{ l.n_pedido }}</b> · {{ l.n }} entregas · suman <b>{{ fmt(l.suma) }}</b><span v-if="l.total"> de <b>{{ fmt(l.total) }}</b> pedidas</span>
              <span v-if="l.cuadra===true" class="pill" style="background:#E7F0E7;color:#2F6B3A;font-weight:700">✓ cuadra</span>
              <span v-else-if="l.cuadra===false" class="pill" style="background:#F7E7E2;color:#B3402F;font-weight:700">⚠ los tramos no suman el total</span>
            </td>
          </tr>
          <tr v-else :class="{'in-group': l.enGrupo}">
            <td>{{ l.enGrupo ? '↳' : (l.o.n_pedido || '—') }}</td><td>{{ l.o.sku }}</td><td>{{ l.o.producto }}</td>
            <td>{{ l.o.proveedor }}</td>
            <td class="num">{{ fmt(l.o.uds_pedidas) }}</td>
            <td class="num">{{ fmt(l.o.uds_previstas) }}</td>
            <td class="num">{{ fmt(l.o.uds_recibidas) }}</td>
            <td class="num"><b :style="l.o.pendiente>0 ? 'color:var(--accent-hover)' : 'color:var(--muted)'">{{ fmt(l.o.pendiente) }}</b></td>
            <td>
              {{ l.o.fecha_entrada || '—' }}
              <span v-if="l.o.estado==='Propuesto' && l.o.fecha_pedido" class="pill" :style="l.o.fecha_pedido <= hoyIso ? 'background:#F7E7E2;color:#B3402F;font-weight:700' : 'background:#F2E8DC'">lanzar antes del {{ l.o.fecha_pedido }}</span>
              <span v-if="retrasoDias(l.o) > 0 && l.o.estado!=='Propuesto'" class="pill" style="background:#F7E7E2;color:#B3402F;font-weight:700">⚠︎ +{{ retrasoDias(l.o) }}d</span>
              <span v-else-if="descuadrada(l.o)" class="pill" style="background:#F7E7E2;color:#B3402F;font-weight:700" title="Recibido ≠ pedido">≠ pedido</span>
            </td>
            <td><span class="badge" :class="badgeClass(l.o.estado)">{{ l.o.estado }}</span></td>
            <td style="text-align:right;white-space:nowrap">
              <button class="sm ghost" v-if="l.o.pendiente>0" @click="entregar(l.o)" title="Registrar entrega parcial">＋ Entrega</button>
              <button class="sm ghost" v-if="l.o.estado!=='Recibido'" @click="recibir(l.o)">Recibir</button>
              <button class="sm ghost" @click="editar(l.o)">✎</button>
            </td>
          </tr>
          </template>
          <tr v-if="!filtered.length"><td colspan="11" class="muted">Sin pedidos.</td></tr>
        </tbody>
      </table>
      </div>
    </div>

    <div v-if="edit" class="modal-bg" @click.self="edit=null">
      <div class="modal">
        <h3>{{ edit.id ? 'Editar pedido' : 'Nuevo pedido' }}</h3>
        <div class="row"><div class="field"><label>Nº pedido</label><input v-model="edit.n_pedido"></div>
          <div class="field"><label>SKU</label><input v-model="edit.sku"></div></div>
        <div class="field"><label>Producto</label><input v-model="edit.producto"></div>
        <div class="row"><div class="field"><label>Proveedor</label><input v-model="edit.proveedor"></div>
          <div class="field"><label>Estado</label><select v-model="edit.estado">
            <option>Propuesto</option><option>Por confirmar</option><option>En estudio</option><option>Pendiente</option><option>En tránsito</option><option>Recibido</option></select></div></div>
        <p class="muted" v-if="edit.estado==='Propuesto'" style="margin-top:-4px">Pedido del plan de compras: no cuenta en el forecast hasta que lo pases a <b>Pendiente</b> o <b>En tránsito</b> (con su nº de pedido).</p>
        <div class="row">
          <div class="field"><label>Uds pedidas</label><input type="number" v-model.number="edit.uds_pedidas"></div>
          <div class="field"><label>Uds previstas</label><input type="number" v-model.number="edit.uds_previstas"></div>
          <div class="field"><label>Uds recibidas</label><input type="number" v-model.number="edit.uds_recibidas"></div>
        </div>
        <div class="row"><div class="field"><label>Fecha entrada</label><input type="date" v-model="edit.fecha_entrada"></div>
          <div class="field"><label>Coste total (€)</label><input type="number" v-model.number="edit.coste_total"></div>
          <div class="field"><label>Nº albarán</label><input v-model="edit.n_albaran"></div></div>
        <div class="field"><label>Total del pedido completo (solo si va en varias entregas con el mismo nº — la app avisa si los tramos no suman esto)</label>
          <input type="number" v-model.number="edit.total_pedido" placeholder="p.ej. 40000"></div>
        <div style="text-align:right;margin-top:10px">
          <button class="ghost" @click="edit=null">Cancelar</button>
          <button style="margin-left:8px" @click="guardar()">Guardar</button>
        </div>
      </div>
    </div>
  </div>`,
  setup() {
    const rows = ref([]);
    const loading = ref(true);
    const q = ref("");
    const filtroEstado = ref("");
    const edit = ref(null);

    const load = async () => {
      loading.value = true;
      try { rows.value = await api.orders(); } catch (e) { notify(e.message, true); }
      loading.value = false;
    };
    onMounted(load);

    const filtered = computed(() => {
      // solo pedidos que van a llegar o no entregados del todo (se ocultan los completados)
      let r = rows.value.filter(o => o.estado !== "Recibido");
      if (filtroEstado.value) r = r.filter(o => o.estado === filtroEstado.value);
      const s = q.value.toLowerCase().trim();
      if (s) r = r.filter(o => [o.sku, o.producto, o.proveedor, o.n_pedido].some(v => (v || "").toLowerCase().includes(s)));
      return r;
    });
    // agrupa por nº de pedido: cabecera con la suma de tramos vs total (si está definido)
    const lineas = computed(() => {
      const vis = filtered.value;
      const porPedido = {};
      const esPlaceholder = (n) => !n || ["nuevo", "-", "—", "?"].includes(String(n).trim().toLowerCase());
      for (const o of rows.value) {
        if (esPlaceholder(o.n_pedido)) continue;
        (porPedido[o.n_pedido] = porPedido[o.n_pedido] || []).push(o);
      }
      const out = []; const vistos = new Set();
      for (const o of vis) {
        const grupo = o.n_pedido ? porPedido[o.n_pedido] : null;
        const esGrupo = grupo && (grupo.length > 1 || grupo.some(x => x.total_pedido));
        if (esGrupo) {
          if (vistos.has(o.n_pedido)) continue;
          vistos.add(o.n_pedido);
          // la suma cuenta TODOS los tramos (también los ya recibidos)
          const total = Math.max(...grupo.map(x => x.total_pedido || 0)) || null;
          const suma = grupo.reduce((s, x) => s + (x.uds_previstas || x.uds_pedidas || 0), 0);
          out.push({ tipo: "grupo", n_pedido: o.n_pedido, n: grupo.length, suma, total,
                     cuadra: total ? (Math.abs(suma - total) < 1) : null });
          for (const t of vis.filter(x => x.n_pedido === o.n_pedido)) out.push({ tipo: "orden", o: t, enGrupo: true });
        } else {
          out.push({ tipo: "orden", o, enGrupo: false });
        }
      }
      return out;
    });
    const badgeClass = (e) => (e === "En tránsito" || e === "Parcial") ? "transito" : (e === "Propuesto" ? "propuesto" : (e === "Por confirmar" || e === "En estudio") ? "estudio" : e);
    const hoyIso = new Date().toISOString().slice(0, 10);
    const retrasoDias = (o) => {
      if (o.estado === "Recibido" || o.estado === "Propuesto" || !o.fecha_entrada) return 0;
      const d = Math.floor((Date.now() - new Date(o.fecha_entrada)) / 86400000);
      return d > 2 ? d : 0;
    };
    const descuadrada = (o) => o.estado === "Recibido" && o.uds_previstas > 0 &&
      Math.abs((o.uds_recibidas || 0) - o.uds_previstas) > Math.max(0.05 * o.uds_previstas, 50);
    const entregar = async (o) => {
      const txt = prompt(`¿Cuántas uds han entregado de ${o.sku}? (pendiente: ${o.pendiente})`, o.pendiente);
      if (txt === null) return;
      const u = Number(txt);
      if (!u || u <= 0) return;
      try { await api.entregarParcial(o.id, u); notify("Entrega parcial registrada"); await load(); }
      catch (e) { notify(e.message, true); }
    };
    const nuevo = () => (edit.value = { estado: "Pendiente", uds_pedidas: 0, uds_previstas: 0, uds_recibidas: 0 });
    const editar = (o) => (edit.value = { ...o });
    const guardar = async () => {
      try {
        if (edit.value.id) await api.updateOrder(edit.value.id, edit.value);
        else await api.createOrder(edit.value);
        notify("Pedido guardado");
        edit.value = null; await load();
      } catch (e) { notify(e.message, true); }
    };
    const recibir = async (o) => {
      try { await api.recibirOrder(o.id, {}); notify("Pedido marcado como recibido"); await load(); }
      catch (e) { notify(e.message, true); }
    };
    return { rows, loading, q, filtroEstado, filtered, lineas, edit, nuevo, editar, guardar, recibir, entregar, badgeClass, hoyIso, fmt , retrasoDias, descuadrada};
  }
};

// ===========================================================================
// STOCK
// ===========================================================================
const Stock = {
  template: `
  <div>
    <h1 class="page-title">Stock por almacén</h1>
    <p class="page-sub">Existencias actuales según el último snapshot importado.</p>

    <div class="card">
      <h3>🔎 Stock en una fecha</h3>
      <p class="muted" style="margin-top:-6px">Elige una fecha: si es <b>pasada</b> te doy el stock físico de esa semana; si es <b>futura</b>, la proyección del forecast.</p>
      <div class="toolbar">
        <input type="date" v-model="fFecha" style="max-width:180px">
        <input v-model="fSku" placeholder="SKU (opcional, vacío = todos)" style="max-width:220px" @keyup.enter="buscarFecha">
        <button :disabled="!fFecha || fBusy" @click="buscarFecha">{{ fBusy ? 'Buscando…' : 'Ver stock' }}</button>
        <div class="spacer"></div>
        <span v-if="fRes" class="badge" :class="fRes.tipo==='forecast' ? 'planificar' : 'ok'">
          {{ fRes.tipo==='forecast' ? '🔮 Forecast' : '📅 Histórico' }} · {{ fRes.semana }}
        </span>
      </div>
      <p v-if="fRes && fSinDatos" class="muted" style="color:var(--crit)">No hay snapshot de stock para esa fecha. El histórico de la app empieza el <b>7-jun-2026</b> (fechas anteriores aún no cargadas — puedo importarlas si las necesitas).</p>
      <div v-if="fRes && !fSinDatos" class="table-wrap">
      <table>
        <thead><tr><th>SKU</th><th>Producto</th>
          <th class="num" v-for="a in fAlmacenes" :key="a">{{ a }}</th>
          <th class="num">Total</th>
          <th v-if="fRes.tipo==='histórico'" class="muted">Dato de</th></tr></thead>
        <tbody>
          <tr v-for="r in fRes.items" :key="r.sku">
            <td>{{ r.sku }}</td><td>{{ r.nombre }}</td>
            <td class="num" v-for="a in fAlmacenes" :key="a">{{ r.almacenes && r.almacenes[a] !== undefined ? fmt(r.almacenes[a]) : '—' }}</td>
            <td class="num"><b>{{ r.total !== null && r.total !== undefined ? fmt(r.total) : '—' }}</b></td>
            <td v-if="fRes.tipo==='histórico'" class="muted" style="font-size:12px">{{ r.fecha_dato || '—' }}</td>
          </tr>
        </tbody>
      </table>
      </div>
    </div>

    <div class="toolbar">
      <input v-model="q" placeholder="Buscar SKU o producto…" style="min-width:240px">
      <div class="spacer"></div>
      <span class="muted">{{ filtered.length }} SKUs</span>
    </div>
    <div v-if="loading" class="loading">Cargando…</div>
    <div v-else class="card">
      <div class="table-wrap">
      <table>
        <thead><tr><th>SKU</th><th>Producto</th>
          <th class="num" v-for="a in almacenes" :key="a">{{ a }}</th>
          <th class="num">Total</th></tr></thead>
        <tbody>
          <tr v-for="r in filtered" :key="r.sku">
            <td>{{ r.sku }}</td><td>{{ r.nombre }}</td>
            <td class="num" v-for="a in almacenes" :key="a">{{ r.almacenes[a] !== undefined ? fmt(r.almacenes[a]) : '—' }}</td>
            <td class="num"><b>{{ fmt(r.total) }}</b></td>
          </tr>
        </tbody>
      </table>
      </div>
    </div>

    <div class="card">
      <h3>⚠️ Bajadas de stock sin justificar</h3>
      <p class="muted" style="margin-top:-6px">Caídas entre snapshots que no explican las ventas, entradas ni transferencias.
        Revisa el motivo: taras, pérdidas, salidas a marketplace, etc.</p>
      <div class="table-wrap"><table>
        <thead><tr><th>SKU</th><th>Producto</th><th>Almacén</th><th>Periodo</th>
          <th class="num">Stock</th><th class="num">Variación real</th><th class="num">Explicado</th>
          <th class="num">Sin justificar</th></tr></thead>
        <tbody>
          <tr v-for="(a,i) in descuadres" :key="i">
            <td>{{ a.sku }}</td><td>{{ a.nombre }}</td><td><span class="pill">{{ a.almacen }}</span></td>
            <td class="muted">{{ a.desde }} → {{ a.hasta }}</td>
            <td class="num">{{ fmt(a.stock_ini) }}→{{ fmt(a.stock_fin) }}</td>
            <td class="num" style="color:var(--crit)">{{ a.variacion_real }}</td>
            <td class="num muted">{{ a.esperado>=0?'+':'' }}{{ a.esperado }} <span style="font-size:11px">(v{{a.ventas}}/e{{a.entradas}})</span></td>
            <td class="num"><b style="color:var(--crit)">{{ fmt(a.descuadre) }}</b></td>
          </tr>
          <tr v-if="!descuadres.length"><td colspan="8" class="muted">Sin descuadres sin justificar. 👍</td></tr>
        </tbody>
      </table></div>
    </div>
  </div>`,
  setup() {
    const rows = ref([]);
    const loading = ref(true);
    const q = ref("");
    const descuadres = ref([]);
    onMounted(async () => {
      try { rows.value = await api.stock(); } catch (e) { notify(e.message, true); }
      loading.value = false;
      try { descuadres.value = await api.descuadres(); } catch (e) {}
    });
    const almacenes = computed(() => {
      const s = new Set();
      rows.value.forEach(r => Object.keys(r.almacenes).forEach(a => s.add(a)));
      return [...s].sort();
    });
    const filtered = computed(() => {
      const s = q.value.toLowerCase().trim();
      const r = s ? rows.value.filter(x => x.sku.toLowerCase().includes(s) || (x.nombre || "").toLowerCase().includes(s)) : rows.value;
      return [...r].sort((a, b) => b.total - a.total);
    });
    // --- Stock en una fecha ---
    const fFecha = ref(""), fSku = ref(""), fRes = ref(null), fBusy = ref(false);
    const buscarFecha = async () => {
      if (!fFecha.value) return;
      fBusy.value = true;
      try { fRes.value = await api.stockFecha(fFecha.value, fSku.value.trim().toUpperCase()); }
      catch (e) { notify(e.message, true); fRes.value = null; }
      fBusy.value = false;
    };
    const fAlmacenes = computed(() => {
      if (!fRes.value || fRes.value.tipo !== "histórico") return [];
      const s = new Set();
      (fRes.value.items || []).forEach(r => Object.keys(r.almacenes || {}).forEach(a => s.add(a)));
      return [...s].sort();
    });
    const fSinDatos = computed(() => fRes.value && (fRes.value.items || []).every(r => r.total === null || r.total === undefined));
    return { rows, loading, q, almacenes, filtered, descuadres, fmt,
             fFecha, fSku, fRes, fBusy, buscarFecha, fAlmacenes, fSinDatos };
  }
};

// ===========================================================================
// REGIONAL  (forecast de transferencias CENTRAL -> Regional)
// ===========================================================================
const Regional = {
  template: `
  <div>
    <h1 class="page-title">Transferencias a Regional</h1>
    <p class="page-sub">Qué productos y cuántas unidades reponer en Regional desde el almacen central
      (lead ~4 semanas). Elige el <b>periodo a cubrir</b> y el envío se recalcula.</p>
    <div class="toolbar">
      <input v-model="q" placeholder="Buscar SKU o producto…" style="min-width:220px">
      <label style="display:flex;align-items:center;gap:6px;margin:0">
        <span style="color:var(--text)">Cubrir:</span>
        <select v-model.number="semanas" @change="recargar" style="width:auto">
          <option :value="4">1 mes (4 sem)</option>
          <option :value="6">Mes y medio (6 sem)</option>
          <option :value="8">2 meses (8 sem)</option>
          <option :value="10">2 meses y medio (10 sem)</option>
          <option :value="12">3 meses (12 sem) · estándar</option>
        </select>
      </label>
      <label style="display:flex;align-items:center;gap:6px;margin:0"><input type="checkbox" v-model="soloTransferir" style="width:auto">
        <span style="color:var(--text)">Solo los que hay que enviar</span></label>
      <div class="spacer"></div>
      <span class="muted">hasta ~{{ hastaTexto }} · {{ filtered.length }} prod. · {{ fmt(totalTransferir) }} uds</span>
    </div>
    <div v-if="loading" class="loading">Calculando…</div>
    <div v-else class="card">
      <div class="table-wrap">
      <table>
        <thead><tr>
          <th>SKU</th><th>Producto</th>
          <th class="num">Stock Regional</th>
          <th class="num">Venta/sem</th><th class="num">Cobertura</th>
          <th class="num">Recomendado</th><th class="num">Disp. CENTRAL</th><th>Registrar envío</th>
        </tr></thead>
        <tbody>
          <tr v-for="r in filtered" :key="r.sku">
            <td>{{ r.sku }}</td><td>{{ r.nombre }}</td>
            <td class="num">{{ fmt(r.stock_regional) }}</td>
            <td class="num">{{ fmt1(r.venta_media) }}</td>
            <td class="num">{{ covTxt(r.cobertura_semanas) }}</td>
            <td class="num"><b :style="r.transferir_uds>0 ? 'color:var(--accent)' : ''">{{ r.transferir_uds ? fmt(r.transferir_uds) : '—' }}</b></td>
            <td class="num" :style="r.transferir_uds > r.stock_central_disponible ? 'color:var(--crit)' : ''">{{ fmt(r.stock_central_disponible) }}</td>
            <td>
              <span v-if="r.transferir_uds>0" style="display:flex;gap:6px;align-items:center">
                <input v-model.number="r._env" type="number" min="0" style="width:80px;padding:5px 7px">
                <button class="sm" :disabled="r._busy || !(r._env>0)" @click="registrar(r)">
                  {{ r._busy ? '…' : 'Registrar' }}</button>
              </span>
              <span v-else class="muted">—</span>
            </td>
          </tr>
          <tr v-if="!filtered.length"><td colspan="8" class="muted">Sin datos.</td></tr>
        </tbody>
      </table>
      </div>
      <p class="muted" style="margin-top:10px;font-size:12px">
        Ajusta las unidades si quieres y pulsa <b>Registrar</b>: el envío sale de CENTRAL y queda en tránsito
        (ETA = salida + ~4 semanas) hasta que reaparezca en la cronología de Regional.</p>
    </div>
  </div>`,
  setup() {
    const rows = ref([]);
    const loading = ref(true);
    const q = ref("");
    const soloTransferir = ref(true);
    const semanas = ref(12);
    const recargar = async () => {
      loading.value = true;
      try { rows.value = (await api.regional(semanas.value)).map(r => ({ ...r, _env: r.transferir_uds, _busy: false })); }
      catch (e) { notify(e.message, true); }
      loading.value = false;
    };
    const registrar = async (r) => {
      const uds = Number(r._env || r.transferir_uds);
      if (!uds || uds <= 0) return;
      if (uds > r.stock_central_disponible && !confirm(`CENTRAL solo tiene ${fmt(r.stock_central_disponible)} uds de ${r.nombre}. ¿Registrar igualmente ${fmt(uds)}?`)) return;
      r._busy = true;
      try {
        const res = await api.crearTransfer(r.sku, uds);
        notify(`Envío registrado: ${fmt(uds)} uds de ${r.nombre} → Regional · ETA ${res.llegada}`);
        await recargar();
      } catch (e) { notify(e.message, true); r._busy = false; }
    };
    onMounted(recargar);
    const filtered = computed(() => {
      let r = rows.value;
      if (soloTransferir.value) r = r.filter(x => x.transferir_uds > 0);
      const s = q.value.toLowerCase().trim();
      if (s) r = r.filter(x => x.sku.toLowerCase().includes(s) || (x.nombre || "").toLowerCase().includes(s));
      return r;
    });
    const totalTransferir = computed(() => filtered.value.reduce((a, x) => a + (x.transferir_uds || 0), 0));
    const hastaTexto = computed(() => {
      const d = new Date(); d.setDate(d.getDate() + semanas.value * 7);
      return d.toLocaleDateString("es-ES", { day: "numeric", month: "short" });
    });
    const nivelTxt = (n) => ({ critico: "Crítico", planificar: "Planificar", ok: "OK", sin_datos: "Sin histórico" }[n] || n);
    return { rows, loading, q, soloTransferir, semanas, recargar, registrar, filtered, totalTransferir, hastaTexto, fmt, fmt1, covTxt, nivelTxt };
  }
};

// ===========================================================================
// ENTRADAS  (histórico de recepciones físicas en almacén)
// ===========================================================================
const Entradas = {
  template: `
  <div>
    <h1 class="page-title">Entradas de producto</h1>
    <p class="page-sub">Histórico de recepciones físicas en almacén (fichero "Entrada de Producto").</p>
    <div class="toolbar">
      <input v-model="q" placeholder="Buscar SKU o producto…" style="min-width:220px">
      <select v-model="almacen"><option value="">Todos los almacenes</option><option>CENTRAL</option><option>REGIONAL</option></select>
      <select v-model="semana"><option value="">Todas las semanas</option>
        <option v-for="w in semanas" :key="w" :value="w">{{ w }}</option></select>
      <div class="spacer"></div>
      <span class="muted">{{ filtered.length }} líneas · {{ fmt(totalFiltrado) }} uds</span>
    </div>
    <div v-if="loading" class="loading">Cargando…</div>
    <div v-else class="card">
      <div class="table-wrap"><table>
        <thead><tr><th>Fecha</th><th>Semana</th><th>Almacén</th><th>SKU</th><th>Producto</th>
          <th class="num">Uds recibidas</th><th>Estado</th><th>Recepción</th></tr></thead>
        <tbody>
          <tr v-for="(r,i) in filtered" :key="i">
            <td>{{ r.fecha || '—' }}</td><td class="muted">{{ r.semana || '—' }}</td>
            <td><span class="pill">{{ r.almacen }}</span></td>
            <td>{{ r.sku }}</td><td>{{ r.nombre || '' }}</td>
            <td class="num">{{ fmt(r.uds_recibidas) }}</td>
            <td><span class="badge" :class="r.estado==='completed'?'ok':'transito'">{{ estadoTxt(r.estado) }}</span></td>
            <td class="muted">{{ r.reception_id }}</td>
          </tr>
          <tr v-if="!filtered.length"><td colspan="8" class="muted">Sin entradas.</td></tr>
        </tbody>
      </table></div>
    </div>
  </div>`,
  setup() {
    const rows = ref([]);
    const semanas = ref([]);
    const loading = ref(true);
    const q = ref("");
    const almacen = ref("");
    const semana = ref("");
    const cargar = async () => {
      loading.value = true;
      try {
        const d = await api.receptions(semana.value, almacen.value);
        rows.value = d.receptions; semanas.value = d.semanas;
      } catch (e) { notify(e.message, true); }
      loading.value = false;
    };
    onMounted(cargar);
    watch([almacen, semana], cargar);
    const filtered = computed(() => {
      const s = q.value.toLowerCase().trim();
      if (!s) return rows.value;
      return rows.value.filter(r => r.sku.toLowerCase().includes(s) || (r.nombre || "").toLowerCase().includes(s));
    });
    const totalFiltrado = computed(() => filtered.value.reduce((a, r) => a + (r.uds_recibidas || 0), 0));
    const estadoTxt = (e) => ({ completed: "Completada", unloading: "Descargando" }[e] || e || "—");
    return { rows, semanas, loading, q, almacen, semana, filtered, totalFiltrado, fmt, estadoTxt };
  }
};

// ===========================================================================
// IMPORTAR
// ===========================================================================
const Importar = {
  template: `
  <div>
    <h1 class="page-title">Importar datos</h1>
    <p class="page-sub">Adjunta los ficheros semanales y pulsa importar para actualizar la base.</p>

    <div class="card" style="border-color:var(--accent)">
      <h3>🗓️ Cerrar la semana</h3>
      <p class="muted" style="margin-top:-6px">Elige la carpeta de la semana en <code>{{ base }}</code> y pulsa
        <b>Previsualizar</b>: procesa ventas, recepciones, stock del domingo y MNL de una vez, y te enseña el informe
        <b>sin escribir nada</b>. Si cuadra, pulsa Ejecutar. Se puede repetir sin miedo: no duplica lo ya cargado.</p>
      <div class="toolbar" style="flex-wrap:wrap">
        <select v-model="carpeta" style="max-width:230px">
          <option value="">— elige la semana —</option>
          <option v-for="c in carpetas" :key="c.carpeta" :value="c.carpeta">
            {{ c.carpeta }}{{ c.completa ? '' : '  (faltan ficheros)' }}
          </option>
        </select>
        <button class="sm" :disabled="!carpeta || cierreBusy" @click="cerrar(true)">👁 Previsualizar</button>
        <button class="sm" :disabled="!carpeta || cierreBusy || !cierre" @click="cerrar(false)">▶ Ejecutar cierre</button>
        <span v-if="cierreBusy" class="muted">Procesando…</span>
      </div>
      <div v-if="detalleCarpeta" class="muted" style="font-size:12px;margin-top:-4px">
        Ficheros: ventas {{ detalleCarpeta.ventas.join(', ') || '—' }} ·
        cronología {{ detalleCarpeta.cronologia ? '✓' : '✗' }} ·
        entradas {{ detalleCarpeta.entradas ? '✓' : '✗' }} ·
        MNL {{ detalleCarpeta.mnl ? '✓' : '✗' }}
      </div>

      <div v-if="cierre" class="card" style="margin:14px 0 0;background:var(--panel-2)">
        <h3 style="margin-top:0">{{ cierre.dry ? 'Previsualización' : '✓ Cierre ejecutado' }} · {{ cierre.carpeta }}</h3>
        <div class="row" style="gap:18px;flex-wrap:wrap;margin-bottom:8px">
          <span class="pill">ventas <b>{{ fmt(cierre.ventas) }}</b></span>
          <span class="pill">recepciones <b>{{ fmt(cierre.recepciones) }}</b></span>
          <span class="pill">stock <b>{{ fmt(cierre.snapshots) }}</b></span>
          <span class="pill">MNL <b>{{ fmt(cierre.mnl) }}</b></span>
          <span class="pill">semanas <b>{{ cierre.semanas.join(', ') || '—' }}</b></span>
        </div>
        <ul style="margin:6px 0 0;padding-left:18px">
          <li v-for="(a,i) in cierre.avisos" :key="'a'+i">{{ a }}</li>
          <li v-for="(c,i) in cierre.cuarentena" :key="'c'+i" style="color:var(--warn)">🟡 Cuarentena: {{ c }}</li>
          <li v-if="cierre.sin_incidencias" style="color:var(--ok)">Sin incidencias.</li>
        </ul>
      </div>
    </div>

    <div class="card">
      <h3>📎 O fichero a fichero</h3>
      <p class="muted" style="margin:0">Si prefieres subirlos sueltos, o solo quieres recargar uno.
        El MRP y el BOM solo se recargan si cambian.</p>
    </div>

    <div class="row" style="align-items:stretch">
      <import-box tipo="cronologia" titulo="① Stock (Cronología)"
        desc="Existencias por almacén del domingo (alm. 9=Regional, 20=CENTRAL)." acepta=".xlsx"
        @done="refrescar"></import-box>
      <import-box tipo="shopify" titulo="② Ventas Shopify (por tienda)"
        desc="Sube el CSV de cada tienda (WEB1, B2B, WEB2, WEB3) eligiendo la tienda. El TOTAL suma las 4. Regional = solo las zonas servidas desde el almacen regional; el resto sale de CENTRAL." acepta=".csv"
        :con-semana="true" @done="refrescar"></import-box>
      <import-box tipo="entradas" titulo="③ Entradas de producto"
        desc="Recepciones físicas en almacén (hojas Almacén/Detalles 9 y 20). Reconcilia pedidos." acepta=".xlsx"
        @done="refrescar"></import-box>
    </div>
    <div class="row" style="align-items:stretch">
      <import-box tipo="mrp" titulo="MRP v10 — solo base vacía"
        desc="⚠️ Congelado. El maestro bueno es la app: el v10 se quedó con los parámetros antiguos (8/2/12 para todo) y los nombres viejos. Solo sirve para arrancar una base desde cero; sobre una base con datos se rechaza."
        acepta=".xlsx" @done="refrescar"></import-box>
      <import-box tipo="bom" titulo="Mapeo de productos (BOM)"
        desc="SKU.xlsx: define qué producto base y cuántas uds consume cada pseudo-SKU." acepta=".xlsx"
        @done="refrescar"></import-box>
      <import-box tipo="costes" titulo="Importes de los pedidos (€)"
        desc="Hoja CFO de «Reposiciones y pedidos_Fabricantes.xlsx». Carga el importe de cada pedido y activa la previsión de caja de la pestaña Pagos."
        acepta=".xlsx" @done="refrescar"></import-box>
    </div>

    <div class="card">
      <h3>Historial de importaciones</h3>
      <div class="table-wrap">
      <table class="hist">
        <thead><tr><th>Fecha</th><th>Tipo</th><th>Fichero</th><th class="num">Filas</th><th>Resumen</th><th></th></tr></thead>
        <tbody>
          <tr v-for="i in historial" :key="i.id">
            <td class="muted" style="white-space:nowrap">{{ fechaCorta(i.fecha) }}</td>
            <td><span class="pill">{{ i.tipo }}</span></td>
            <td class="fichero">{{ i.fichero }}</td>
            <td class="num">{{ fmt(i.filas) }}</td>
            <td class="muted resumen">{{ i.resumen }}</td>
            <td style="text-align:right"><button class="sm ghost xbtn" title="Eliminar del historial" @click="eliminar(i)">✕</button></td>
          </tr>
          <tr v-if="!historial.length"><td colspan="6" class="muted">Sin importaciones aún.</td></tr>
        </tbody>
      </table>
      </div>
    </div>
  </div>`,
  setup() {
    const historial = ref([]);
    const cargar = async () => { try { historial.value = await api.imports(); } catch (e) {} };
    onMounted(cargar);
    const eliminar = async (i) => {
      try { await api.deleteImport(i.id); notify("Importación eliminada del historial"); await cargar(); }
      catch (e) { notify(e.message, true); }
    };
    const fechaCorta = (f) => (f || "").replace("T", " ").slice(0, 16);

    // --- cierre semanal de una carpeta entera ---
    const carpetas = ref([]);
    const base = ref("");
    const carpeta = ref("");
    const cierre = ref(null);
    const cierreBusy = ref(false);
    const detalleCarpeta = computed(() => carpetas.value.find(c => c.carpeta === carpeta.value));
    onMounted(async () => {
      try { const r = await api.cierreCarpetas(); carpetas.value = r.carpetas; base.value = r.base; }
      catch (e) {}
    });
    watch(carpeta, () => { cierre.value = null; });
    const cerrar = async (dry) => {
      cierreBusy.value = true;
      try {
        cierre.value = await api.cierreSemanal(carpeta.value, dry);
        notify(dry ? "Previsualización lista — revísala antes de ejecutar" : "Cierre ejecutado");
        if (!dry) await cargar();
      } catch (e) { notify(e.message, true); }
      cierreBusy.value = false;
    };

    return { historial, refrescar: cargar, eliminar, fechaCorta, fmt,
             carpetas, base, carpeta, cierre, cierreBusy, detalleCarpeta, cerrar };
  }
};

// caja de subida individual (drag & drop + importar)
const ImportBox = {
  props: { tipo: String, titulo: String, desc: String, acepta: String, conSemana: Boolean },
  emits: ["done"],
  template: `
  <div class="card" style="flex:1;min-width:280px">
    <h3>{{ titulo }}</h3>
    <p class="muted" style="margin-top:-6px">{{ desc }}</p>
    <div class="dropzone" :class="{drag}" @click="$refs.inp.click()"
         @dragover.prevent="drag=true" @dragleave="drag=false" @drop.prevent="onDrop">
      <div class="big">📎</div>
      <div v-if="!file">Arrastra el fichero o haz clic</div>
      <div v-else><b>{{ file.name }}</b><br><span class="muted">{{ (file.size/1024).toFixed(0) }} KB</span></div>
      <input ref="inp" type="file" :accept="acepta" style="display:none" @change="onPick">
    </div>
    <div v-if="conSemana" class="row" style="margin-top:12px">
      <div class="field" style="margin:0"><label>Semana ISO</label><input v-model="semana" placeholder="2026-W26"></div>
      <div class="field" style="margin:0"><label>Tienda</label><select v-model="canal"><option>WEB1</option><option>B2B</option><option>WEB2</option><option>WEB3</option></select></div>
    </div>
    <button style="margin-top:14px;width:100%" :disabled="!file || busy" @click="subir">
      {{ busy ? 'Importando…' : 'Importar' }}
    </button>
    <p v-if="resultado" class="muted" style="margin-top:10px">{{ resultado }}</p>
    <div v-if="sinMapear && sinMapear.length" class="muted" style="margin-top:8px;font-size:12px">
      ⚠ {{ sinMapear.length }} productos sin mapear a SKU:
      <span v-for="s in sinMapear.slice(0,6)" :key="s.titulo" class="pill" style="margin:2px">{{ s.titulo }}</span>
    </div>
  </div>`,
  setup(props, { emit }) {
    const file = ref(null);
    const drag = ref(false);
    const busy = ref(false);
    const resultado = ref("");
    const sinMapear = ref(null);
    const semana = ref("");
    const canal = ref("WEB1");

    // detecta la semana ISO del nombre del fichero (…_2026-06-22_to_2026-06-28.csv)
    const detectaSemana = (f) => {
      if (!props.conSemana || !f) return;
      const m = String(f.name).match(/(\d{4})-(\d{2})-(\d{2})/);
      if (m) {
        const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
        const day = (d.getUTCDay() + 6) % 7;               // 0=lunes
        d.setUTCDate(d.getUTCDate() - day + 3);            // jueves de esa semana ISO
        const y = d.getUTCFullYear();
        const w = Math.ceil(((d - Date.UTC(y, 0, 1)) / 86400000 + 1) / 7);
        semana.value = `${y}-W${String(w).padStart(2, "0")}`;
      }
    };
    const onPick = (e) => { file.value = e.target.files[0]; detectaSemana(file.value); };
    const onDrop = (e) => { drag.value = false; file.value = e.dataTransfer.files[0]; detectaSemana(file.value); };
    const subir = async () => {
      if (!file.value) return;
      busy.value = true; resultado.value = ""; sinMapear.value = null;
      try {
        const fd = new FormData();
        fd.append("file", file.value);
        if (props.conSemana) { if (semana.value) fd.append("semana", semana.value); fd.append("canal", canal.value); }
        const r = await api.importFile(props.tipo, fd);
        resultado.value = "✓ " + (r.resumen || `Importado (${r.registros || r.mapeadas || ''})`);
        if (r.sin_mapear) sinMapear.value = r.sin_mapear;
        notify("Importación completada: " + props.titulo);
        file.value = null;
        emit("done");
      } catch (e) { resultado.value = "✗ " + e.message; notify(e.message, true); }
      busy.value = false;
    };
    return { file, drag, busy, resultado, sinMapear, semana, canal, onPick, onDrop, subir };
  }
};

// ===========================================================================
// SIMULADOR DE PROMOCIONES
// ===========================================================================
const Simulador = {
  template: `
  <div>
    <h1 class="page-title">Simulador de promociones</h1>
    <p class="page-sub">Comprueba si tienes stock para una promoción. Explota el producto a su
      materia prima de fabricación (ej. 1 pack doble = 2 uds de su producto base) y verifica que no
      rompes stock hasta la siguiente entrada.</p>

    <div class="card">
      <div class="row">
        <div class="field"><label>Producto de la promo (SKU)</label>
          <input v-model="sku" placeholder="SKU00143" list="skus-promo">
          <datalist id="skus-promo"><option v-for="s in skus" :key="s.sku" :value="s.sku">{{ s.nombre }}</option></datalist>
        </div>
        <div class="field"><label>Unidades a vender</label><input type="number" v-model.number="uds" placeholder="10000"></div>
        <div class="field"><label>Semana de la promo</label><input v-model="semana" placeholder="2026-W40"></div>
        <div class="field"><label>Adelanto al manipulador (sem)</label><input type="number" v-model.number="adelanto" placeholder="0"></div>
      </div>
      <button :disabled="!puede || busy" @click="simular">{{ busy ? 'Calculando…' : 'Simular' }}</button>
    </div>

    <div v-if="res" class="card" :style="'border-color:' + (res.factible ? 'var(--ok)' : 'var(--crit)')">
      <h3>{{ res.factible ? '✓ Sí puedes hacer la promo' : '✕ No hay stock suficiente' }}
        <span class="muted" style="font-weight:400"> — {{ fmt(res.uds) }} uds de {{ res.nombre }} en {{ res.semana }}</span></h3>
      <p class="muted" v-if="res.adelanto">Materia enviada al manipulador en {{ res.semana_consumo }} ({{ res.adelanto }} sem antes).</p>
      <div class="table-wrap"><table>
        <thead><tr><th>Materia prima</th><th class="num">Necesita</th><th class="num">Stock proy. esa semana</th>
          <th class="num">Tras la promo</th><th class="num">Mínimo después</th><th class="num">Stock seguridad</th>
          <th>Próxima entrada</th><th>¿Aguanta?</th></tr></thead>
        <tbody>
          <tr v-for="m in res.materias" :key="m.materia">
            <td>{{ m.materia }} · {{ m.nombre }} <span class="pill" v-if="m.factor>1">×{{ m.factor }}</span></td>
            <td class="num">{{ fmt(m.demanda) }}</td>
            <td class="num">{{ fmt(m.stock_proy_semana) }}</td>
            <td class="num">{{ fmt(m.stock_tras_promo) }}</td>
            <td class="num" :style="m.aguanta ? '' : 'color:var(--crit);font-weight:700'">{{ fmt(m.min_tras_promo) }}<span v-if="m.semana_min" class="muted" style="font-size:11px"> ({{m.semana_min}})</span></td>
            <td class="num">{{ fmt(m.stock_seguridad) }}</td>
            <td>{{ m.proxima_entrada ? m.proxima_entrada.semana + ' (+' + fmt(m.proxima_entrada.uds) + ')' : '—' }}</td>
            <td><span class="badge" :class="m.aguanta ? 'ok' : 'critico'">{{ m.aguanta ? 'Sí' : 'Faltan ' + fmt(m.deficit) }}</span></td>
          </tr>
        </tbody>
      </table></div>
      <p v-if="peorPromo" :style="{marginTop:'12px', fontWeight:600, color: peorPromo.aguanta ? 'var(--ok)' : 'var(--crit)'}">
        {{ peorPromo.aguanta ? '🟢' : '🔴' }} Peor momento de stock: semana <b>{{ peorPromo.semana_min }}</b> —
        {{ peorPromo.nombre }} bajaría a <b>{{ fmt(peorPromo.min_tras_promo) }}</b> uds
        (nivel de seguridad {{ fmt(peorPromo.stock_seguridad) }}<span v-if="!peorPromo.aguanta"> · ROMPE por {{ fmt(peorPromo.deficit) }}</span>).
      </p>
      <p v-if="!res.factible" class="muted" style="margin-top:10px">💡 Adelanta o amplía el pedido de la materia que rompe, o reduce/mueve la promo, para cubrir el déficit antes de la semana crítica.</p>
    </div>

    <h1 class="page-title" style="margin-top:34px">Simulador de envío a Regional</h1>
    <p class="page-sub">Comprueba que tu stock de el almacen central no se compromete al enviar a Regional.
      Compara varias cantidades y te dice cuál es la mejor.</p>
    <div class="card">
      <div class="row">
        <div class="field"><label>Producto (SKU)</label>
          <input v-model="cSku" placeholder="SKU0003" list="skus-promo"></div>
        <div class="field"><label>Semana del envío</label><input v-model="cSemana" placeholder="2026-W31"></div>
        <div class="field"><label>Cantidades a comparar</label><input v-model="cOpciones" placeholder="1200, 1000"></div>
      </div>
      <button :disabled="!cPuede || cBusy" @click="simularCan">{{ cBusy ? 'Calculando…' : 'Simular envío' }}</button>
    </div>
    <div v-if="cRes" class="card">
      <h3>{{ cRes.nombre }} · envío en {{ cRes.semana }}</h3>
      <p class="muted" style="margin-top:-6px">Stock CENTRAL proyectado esa semana: <b>{{ fmt(cRes.stock_central_semana) }}</b> ·
        seguridad {{ fmt(cRes.stock_seguridad) }} · llegada a Regional en {{ cRes.lead_regional }} sem.
        <span v-if="cRes.recomendado"> Recomendado enviar: <b style="color:var(--ok)">{{ fmt(cRes.recomendado) }}</b> uds.</span></p>
      <div class="table-wrap"><table>
        <thead><tr><th class="num">Enviar</th><th class="num">Stock CENTRAL tras envío</th><th class="num">Mínimo CENTRAL después</th>
          <th class="num">Margen sobre seguridad</th><th>Llega a Regional</th><th>¿CENTRAL a salvo?</th></tr></thead>
        <tbody>
          <tr v-for="o in cRes.opciones" :key="o.uds">
            <td class="num"><b>{{ fmt(o.uds) }}</b></td>
            <td class="num">{{ fmt(o.stock_central_tras_envio) }}</td>
            <td class="num" :style="o.aguanta ? '' : 'color:var(--crit);font-weight:700'">{{ fmt(o.min_central_despues) }}<span v-if="o.semana_min" class="muted" style="font-size:11px"> ({{o.semana_min}})</span></td>
            <td class="num" :style="o.margen>=0 ? 'color:var(--ok)' : 'color:var(--crit)'">{{ o.margen>=0?'+':'' }}{{ fmt(o.margen) }}</td>
            <td>{{ o.llegada_regional }}</td>
            <td><span class="badge" :class="o.aguanta ? 'ok' : 'critico'">{{ o.aguanta ? 'Sí' : 'No — rompe' }}</span></td>
          </tr>
        </tbody>
      </table></div>
      <p v-if="peorRegional" :style="{marginTop:'12px', fontWeight:600, color: peorRegional.aguanta ? 'var(--ok)' : 'var(--crit)'}">
        {{ peorRegional.aguanta ? '🟢' : '🔴' }} Enviando <b>{{ fmt(peorRegional.uds) }}</b> uds, el peor momento de CENTRAL sería la semana
        <b>{{ peorRegional.semana_min }}</b>: bajaría a <b>{{ fmt(peorRegional.min_central_despues) }}</b> uds
        (seguridad {{ fmt(cRes.stock_seguridad) }}<span v-if="!peorRegional.aguanta"> · ROMPE</span>).
      </p>
    </div>

    <div class="card" v-if="recetas.length">
      <h3>Recetas de fabricación</h3>
      <p class="muted" style="margin-top:-6px">Cuántas uds de materia consume el manipulador para fabricar 1 ud del producto.</p>
      <table><thead><tr><th>Producto</th><th>Materia</th><th class="num">Factor</th></tr></thead>
        <tbody><tr v-for="r in recetas" :key="r.producto+r.materia">
          <td>{{ r.producto }} · {{ r.nombre_producto }}</td><td>{{ r.materia }} · {{ r.nombre_materia }}</td>
          <td class="num">×{{ r.factor }}</td></tr></tbody></table>
    </div>
  </div>`,
  setup() {
    const sku = ref("SKU00143"); const uds = ref(10000); const semana = ref("2026-W40"); const adelanto = ref(0);
    const res = ref(null); const busy = ref(false); const skus = ref([]); const recetas = ref([]);
    onMounted(async () => {
      try { skus.value = await api.skus(); recetas.value = await api.recetas(); } catch (e) {}
    });
    const puede = computed(() => sku.value && uds.value > 0 && /\d{4}-W\d{1,2}/.test(semana.value));
    const simular = async () => {
      busy.value = true;
      try { res.value = await api.simularPromo(sku.value.trim().toUpperCase(), uds.value, semana.value.trim(), adelanto.value); }
      catch (e) { notify(e.message, true); }
      busy.value = false;
    };
    // simulador de envío a Regional
    const cSku = ref("SKU0003"); const cSemana = ref("2026-W31"); const cOpciones = ref("1200, 1000");
    const cRes = ref(null); const cBusy = ref(false);
    const cPuede = computed(() => cSku.value && /\d{4}-W\d{1,2}/.test(cSemana.value) && /\d/.test(cOpciones.value));
    const simularCan = async () => {
      cBusy.value = true;
      try { cRes.value = await api.simularRegional(cSku.value.trim().toUpperCase(), cSemana.value.trim(), cOpciones.value); }
      catch (e) { notify(e.message, true); }
      cBusy.value = false;
    };
    // peor momento de stock resultante de la acción simulada (petición CFO)
    const peorPromo = computed(() => {
      const ms = (res.value?.materias || []).filter(m => m.min_tras_promo !== undefined);
      if (!ms.length) return null;
      return ms.reduce((a, b) => (b.min_tras_promo - b.stock_seguridad) < (a.min_tras_promo - a.stock_seguridad) ? b : a);
    });
    const peorRegional = computed(() => {
      const os = cRes.value?.opciones || [];
      if (!os.length) return null;
      const rec = os.find(o => o.uds === cRes.value.recomendado);
      return rec || os.reduce((a, b) => b.margen < a.margen ? b : a);
    });
    return { sku, uds, semana, adelanto, res, busy, skus, recetas, puede, simular, fmt,
             cSku, cSemana, cOpciones, cRes, cBusy, cPuede, simularCan, peorPromo, peorRegional };
  }
};

// ===========================================================================
// PAGOS  (calendario de pagos a proveedores)
// ===========================================================================
const Pagos = {
  template: `
  <div>
    <h1 class="page-title">Pagos a proveedores</h1>
    <p class="page-sub">Calendario de pagos según las condiciones de cada laboratorio y las fechas
      de entrega de los pedidos. Los importes en € aparecen si el pedido tiene coste asignado.</p>

    <div class="card">
      <h3>Condiciones de pago</h3>
      <div class="table-wrap"><table>
        <thead><tr><th>Laboratorio</th><th>Pago 1</th><th>Momento</th><th>Pago 2</th><th>Momento</th><th>Pago 3</th><th>Momento</th></tr></thead>
        <tbody>
          <tr v-for="c in condiciones" :key="c.proveedor">
            <td><b>{{ c.proveedor }}</b></td>
            <td class="num">{{ c.pago1_pct ? c.pago1_pct+'%' : '—' }}</td><td class="muted">{{ c.pago1_momento || '—' }}</td>
            <td class="num">{{ c.pago2_pct ? c.pago2_pct+'%' : '—' }}</td><td class="muted">{{ c.pago2_momento || '—' }}</td>
            <td class="num">{{ c.pago3_pct ? c.pago3_pct+'%' : '—' }}</td><td class="muted">{{ c.pago3_momento || '—' }}</td>
          </tr>
        </tbody>
      </table></div>
    </div>

    <div class="kpis">
      <div class="kpi" v-for="(v,k) in porProveedor" :key="k">
        <div class="label">{{ k }}</div><div class="value">{{ v ? eur(v) : '—' }}</div></div>
    </div>

    <div class="card">
      <h3>Próximos pagos</h3>
      <div v-if="loading" class="loading">Cargando…</div>
      <div v-else class="table-wrap"><table>
        <thead><tr><th>Fecha</th><th>Laboratorio</th><th>Pedido</th><th>SKU</th><th class="num">Uds</th><th class="num">%</th><th class="num">Importe</th><th>Momento</th><th>Estado</th></tr></thead>
        <tbody>
          <tr v-for="(h,i) in hitos" :key="i" :style="esPasado(h.fecha) ? 'opacity:.5' : ''">
            <td>{{ h.fecha }}</td><td><b>{{ h.proveedor }}</b></td>
            <td>{{ h.n_pedido || '—' }}</td><td>{{ h.sku }}</td>
            <td class="num">{{ fmt(h.uds) }}</td><td class="num">{{ h.pct }}%</td>
            <td class="num">{{ h.importe != null ? eur(h.importe) : '—' }}</td>
            <td class="muted">{{ h.momento }}</td>
            <td><span class="badge" :class="badgeClass(h.estado_pedido)">{{ h.estado_pedido }}</span></td>
          </tr>
          <tr v-if="!hitos.length"><td colspan="9" class="muted">Sin pagos calculables (faltan fechas de entrega).</td></tr>
        </tbody>
      </table></div>
    </div>
  </div>`,
  setup() {
    const hitos = ref([]);
    const condiciones = ref([]);
    const porProveedor = ref({});
    const loading = ref(true);
    onMounted(async () => {
      try {
        const d = await api.pagos();
        hitos.value = d.hitos; condiciones.value = d.condiciones; porProveedor.value = d.por_proveedor;
      } catch (e) { notify(e.message, true); }
      loading.value = false;
    });
    const eur = (n) => Number(n).toLocaleString("es-ES", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
    const hoy = new Date().toISOString().slice(0, 10);
    const esPasado = (f) => f && f < hoy;
    const badgeClass = (e) => e === "En tránsito" ? "transito" : e;
    return { hitos, condiciones, porProveedor, loading, fmt, eur, esPasado, badgeClass };
  }
};

// ===========================================================================
// OPERACIONES  (Director de Operaciones nativo)
// ===========================================================================
const covTxt = (v) => (v === null || v === undefined) ? "≥35 s" : fmt1(v) + " s";
const coberturaColor = (v) => (v === null || v === undefined) ? "color:var(--ok)" :
  (v < 12 ? "color:var(--crit)" : v < 20 ? "color:var(--warn)" : "color:var(--ok)");

const Operaciones = {
  template: `
  <div>
    <h1 class="page-title">Operaciones</h1>
    <p class="page-sub">Escribe una orden y el sistema la interpreta, actualiza las tablas y recalcula el forecast.</p>

    <div class="card">
      <label>Orden operativa</label>
      <textarea v-model="texto" rows="2" style="width:100%;resize:vertical"
        placeholder="Ej.: Han llegado 2.000 unidades del SKU SKU0003."
        @keydown.ctrl.enter="enviar" @keydown.meta.enter="enviar"></textarea>
      <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap">
        <span v-for="ej in ejemplos" :key="ej" class="pill" style="cursor:pointer"
              @click="texto=ej">{{ ej }}</span>
      </div>
      <div style="margin-top:12px;display:flex;gap:10px;align-items:center">
        <button :disabled="busy || !texto.trim()" @click="enviar">
          {{ busy ? 'Procesando…' : 'Procesar orden' }}</button>
        <span class="muted" style="font-size:12px">⌘/Ctrl + Enter</span>
      </div>
    </div>

    <div v-if="rep" class="card" :style="rep.ok===false ? 'border-color:var(--warn)' : 'border-color:var(--accent)'">
      <div style="display:flex;align-items:center;gap:10px;margin-bottom:6px">
        <h3 style="margin:0">Informe ejecutivo</h3>
        <span v-if="rep.sku" class="pill">{{ rep.sku }} · {{ rep.nombre }}</span>
        <span class="pill" :style="rep.ok===false ? 'color:var(--warn)':''">{{ intentTxt(rep.intent) }}</span>
      </div>

      <div class="ops-sec"><div class="ops-h">📋 Resumen ejecutivo</div>
        <div>{{ r.resumen_ejecutivo }}</div></div>

      <div class="ops-sec" v-if="r.cambios_realizados.length"><div class="ops-h">✏️ Cambios realizados</div>
        <ul><li v-for="(c,i) in r.cambios_realizados" :key="i">{{ c }}</li></ul></div>

      <div class="ops-sec" v-if="im"><div class="ops-h">📊 Impacto en stock</div>
        <div class="table-wrap"><table>
          <thead><tr><th></th><th class="num">Antes</th><th class="num">Después</th></tr></thead>
          <tbody>
            <tr><td>Stock (uds)</td><td class="num">{{ fmt(im.stock_antes) }}</td><td class="num">{{ fmt(im.stock_despues) }}</td></tr>
            <tr><td>En pedido</td><td class="num">{{ fmt(im.transito_antes) }}</td><td class="num">{{ fmt(im.transito_despues) }}</td></tr>
            <tr><td>Venta media/sem</td><td class="num">{{ fmt(im.venta_media_antes) }}</td><td class="num">{{ fmt(im.venta_media_despues) }}</td></tr>
            <tr><td>Cobertura</td><td class="num">{{ covTxt(im.cobertura_antes) }}</td><td class="num">{{ covTxt(im.cobertura_despues) }}</td></tr>
            <tr><td>Semana de rotura</td><td class="num">{{ im.rotura_antes || '—' }}</td><td class="num">{{ im.rotura_despues || '—' }}</td></tr>
          </tbody>
        </table></div>
      </div>

      <div class="ops-sec" v-if="r.riesgos.length"><div class="ops-h">⚠️ Riesgos detectados</div>
        <ul><li v-for="(x,i) in r.riesgos" :key="i">{{ x }}</li></ul></div>

      <div class="ops-sec"><div class="ops-h">✅ Acciones recomendadas</div>
        <ul><li v-for="(x,i) in r.acciones" :key="i">{{ x }}</li></ul></div>
    </div>

    <div class="card">
      <h3>📆 Calendario de campañas</h3>
      <p class="muted" style="margin-top:-6px">Campañas que suman demanda en sus fechas. Pon las <b>unidades</b> de la campaña
        (se reparten entre las semanas que ocupa): es lo que funciona en productos que solo se venden en campaña, donde la venta
        normal es casi cero y multiplicar por un factor no produce nada. El factor sirve para campañas sobre productos de venta continua.</p>
      <div class="table-wrap"><table>
        <thead><tr><th>Campaña</th><th>SKU</th><th>Desde</th><th>Hasta</th><th class="num">Unidades</th><th class="num">Factor</th><th>Notas</th><th></th></tr></thead>
        <tbody>
          <tr v-for="p in promos" :key="p.id">
            <td>{{ p.nombre }}</td><td>{{ p.sku }}</td><td>{{ p.desde }}</td><td>{{ p.hasta }}</td>
            <td class="num"><input class="cell-num" type="number" step="500" :value="p.uds_total"
                 @change="guardarUds(p, $event.target.value)" placeholder="—"></td>
            <td class="num">{{ p.factor ? 'x'+p.factor : '—' }}</td>
            <td class="muted" style="font-size:12px">{{ p.notas }}</td>
            <td><button class="sm ghost" @click="delPromo(p.id)">🗑</button></td>
          </tr>
          <tr v-if="!promos.length"><td colspan="8" class="muted">Sin campañas.</td></tr>
        </tbody>
      </table></div>
      <div class="toolbar" style="margin-top:10px;flex-wrap:wrap">
        <input v-model="np.nombre" placeholder="Nombre campaña" style="max-width:170px">
        <input v-model="np.sku" placeholder="SKU" style="max-width:100px">
        <input type="date" v-model="np.desde" style="max-width:145px">
        <input type="date" v-model="np.hasta" style="max-width:145px">
        <input v-model.number="np.uds_total" type="number" step="500" placeholder="Unidades" style="max-width:110px">
        <input v-model.number="np.factor" type="number" step="0.1" placeholder="o factor" style="max-width:100px">
        <button class="sm" :disabled="!np.nombre || !np.sku || !np.desde || !np.hasta" @click="addPromo">＋ Añadir</button>
      </div>
    </div>

    <div class="card">
      <h3>🏭 Órdenes de fabricación (manipulador)</h3>
      <p class="muted" style="margin-top:-6px">Un DUPLO no se compra al laboratorio: se fabrica. Al registrar la orden,
        la <b>materia sale</b> del almacén en la fecha de salida y el <b>producto terminado entra</b> en la de vuelta —
        los dos movimientos de una vez, y el forecast cuenta con ambos.</p>
      <div class="table-wrap"><table>
        <thead><tr><th>Producto</th><th class="num">Uds</th><th>Consume</th><th>Sale</th><th>Vuelve</th><th>Estado</th><th></th></tr></thead>
        <tbody>
          <tr v-for="o in manip" :key="o.id">
            <td><b>{{ o.nombre || o.producto }}</b><span class="rk-sku"> {{ o.producto }}</span></td>
            <td class="num">{{ fmt(o.uds) }}</td>
            <td class="muted" style="font-size:12px">{{ (o.materias||[]).map(x => fmt(x.uds)+' de '+x.nombre).join(' + ') }}</td>
            <td>{{ o.fecha_salida }}</td><td>{{ o.fecha_entrada }}</td>
            <td><span class="badge" :class="o.estado==='Recibida' ? 'ok' : 'transito'">{{ o.estado }}</span></td>
            <td><button class="sm ghost" @click="delManip(o.id)">🗑</button></td>
          </tr>
          <tr v-if="!manip.length"><td colspan="7" class="muted">Sin órdenes de fabricación.</td></tr>
        </tbody>
      </table></div>
      <div class="toolbar" style="margin-top:10px;flex-wrap:wrap">
        <select v-model="nm.producto" style="max-width:210px">
          <option value="">— producto a fabricar —</option>
          <option v-for="r in recetas" :key="r.producto" :value="r.producto">{{ r.nombre_producto || r.producto }}</option>
        </select>
        <input v-model.number="nm.uds" type="number" step="100" placeholder="Unidades" style="max-width:110px">
        <label class="muted" style="font-size:12px">sale <input type="date" v-model="nm.fecha_salida" style="max-width:145px"></label>
        <label class="muted" style="font-size:12px">vuelve <input type="date" v-model="nm.fecha_entrada" style="max-width:145px"></label>
        <button class="sm" :disabled="!nm.producto || !nm.uds" @click="addManip">＋ Registrar</button>
      </div>
      <p class="muted" style="font-size:12px;margin-bottom:0">Si dejas la fecha de vuelta vacía se calcula con 3 semanas de manipulador.</p>
    </div>

    <div class="card">
      <h3>📦 Caja de taras</h3>
      <p class="muted" style="margin-top:-6px">Producto que <b>estropeó el cliente</b> y devuelve. el almacen externo lo mete sin código,
        porque va todo junto a una misma caja mezclando productos; cuando se llena os la mandan a la oficina para consumo propio.
        Por eso no se reparte por producto: se cuenta la caja.</p>
      <div class="row" style="gap:14px;flex-wrap:wrap;align-items:center">
        <div class="kpi" style="min-width:150px"><div class="label">En la caja abierta</div>
          <div class="value">{{ fmt(taras.caja_abierta.uds) }}</div></div>
        <div class="muted" style="font-size:13px">
          {{ taras.caja_abierta.lineas }} entradas
          <span v-if="taras.caja_abierta.desde">· desde {{ taras.caja_abierta.desde }} hasta {{ taras.caja_abierta.hasta }}</span>
        </div>
        <div class="spacer"></div>
        <button class="sm" :disabled="!taras.caja_abierta.lineas" @click="enviarCaja">📮 Enviada a la oficina</button>
      </div>
      <div v-if="(taras.envios||[]).length" class="muted" style="font-size:12px;margin-top:10px">
        Cajas enviadas: <span v-for="e in taras.envios" :key="e.caja" class="pill" style="margin:2px">{{ e.caja }}: {{ fmt(e.u) }} uds</span>
      </div>
    </div>

    <div class="card">
      <h3>🧾 Ajustes de inventario</h3>
      <p class="muted" style="margin-top:-6px">Todo lo que cambia el stock y <b>no es ni venta ni entrada</b>: taras, recuentos,
        errores de el almacen externo, devoluciones. Con su causa, para poder sumarlos y reclamarlos. En negativo lo que falta, en positivo lo que aparece.</p>
      <div class="row" style="gap:10px;flex-wrap:wrap;margin-bottom:8px">
        <span class="pill" v-for="(v,k) in porMotivo" :key="k">{{ k }}: <b>{{ fmt(v.uds) }}</b> uds ({{ v.n }})</span>
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th>Fecha</th><th>Producto</th><th>Almacén</th><th class="num">Uds</th><th>Motivo</th><th>Estado</th><th>Nota</th><th></th></tr></thead>
        <tbody>
          <tr v-for="a in ajustes" :key="a.id">
            <td>{{ a.fecha }}</td>
            <td><b>{{ a.nombre || a.sku }}</b><span class="rk-sku"> {{ a.sku }}</span></td>
            <td>{{ a.almacen }}</td>
            <td class="num" :style="a.uds < 0 ? 'color:var(--crit);font-weight:700' : 'color:var(--ok);font-weight:700'">{{ a.uds > 0 ? '+' : '' }}{{ fmt(a.uds) }}</td>
            <td><span class="pill">{{ a.motivo }}</span></td>
            <td><span class="badge" :class="a.estado==='Provisional' ? 'transito' : 'ok'">{{ a.estado }}</span></td>
            <td class="muted" style="font-size:12px">{{ a.notas }}</td>
            <td><button class="sm ghost" @click="delAjuste(a.id)">🗑</button></td>
          </tr>
          <tr v-if="!ajustes.length"><td colspan="8" class="muted">Sin ajustes registrados.</td></tr>
        </tbody>
      </table></div>
      <div class="toolbar" style="margin-top:10px;flex-wrap:wrap">
        <input v-model="na.sku" placeholder="SKU" style="max-width:100px">
        <input v-model.number="na.uds" type="number" step="1" placeholder="Uds (± )" style="max-width:110px">
        <select v-model="na.motivo" style="max-width:150px"><option v-for="m in motivos" :key="m" :value="m">{{ m }}</option></select>
        <select v-model="na.almacen" style="max-width:110px"><option>CENTRAL</option><option>REGIONAL</option></select>
        <input type="date" v-model="na.fecha" style="max-width:145px">
        <input v-model="na.notas" placeholder="Nota (opcional)" style="max-width:200px">
        <button class="sm" :disabled="!na.sku || !na.uds" @click="addAjuste">＋ Registrar</button>
      </div>
    </div>

    <div class="card" v-if="historial.length">
      <h3>Historial de órdenes y cambios</h3>
      <table>
        <thead><tr><th>Fecha</th><th>Acción</th><th>SKU</th><th>Orden</th></tr></thead>
        <tbody>
          <tr v-for="h in historial" :key="h.id" @click="rep={ok:true,...h,reporte:h.reporte}" style="cursor:pointer">
            <td class="muted">{{ h.fecha }}</td><td><span class="pill">{{ intentTxt(h.intent) }}</span></td>
            <td>{{ h.sku }}</td><td class="muted">{{ h.texto }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>`,
  setup() {
    const texto = ref("");
    const busy = ref(false);
    const rep = ref(null);
    const historial = ref([]);
    const ejemplos = [
      "Han llegado 2.000 unidades del SKU SKU0003.",
      "Las ventas de SKU0003 han aumentado un 25%.",
    ];
    const cargarHist = async () => { try { historial.value = await api.opsLog(); } catch (e) {} };
    onMounted(cargarHist);

    const enviar = async () => {
      if (!texto.value.trim()) return;
      busy.value = true;
      try {
        rep.value = await api.orden(texto.value.trim());
        if (rep.value.ok !== false) { notify("Orden procesada"); texto.value = ""; await cargarHist(); }
      } catch (e) { notify(e.message, true); }
      busy.value = false;
    };
    const r = computed(() => rep.value?.reporte || {});
    const im = computed(() => r.value.impacto_stock);
    const intentTxt = (i) => ({ RECEPCION: "Recepción", TRANSFERENCIA_REGIONAL: "Transferencia Regional",
      AJUSTE_DEMANDA: "Ajuste demanda", DESCONOCIDO: "No reconocida",
      pedido: "Pedido", salida: "Salida", promo: "Promo", transfer: "Transferencia",
      sku: "Maestro SKU", cierre: "Cierre semanal", ajuste: "Ajuste stock" }[i] || i);
    const promos = ref([]);
    const np = ref({ nombre: "", sku: "", desde: "", hasta: "", factor: null, uds_total: null });
    const cargarPromos = async () => { try { promos.value = await api.promos(); } catch (e) {} };
    const addPromo = async () => {
      try {
        await api.addPromo({ ...np.value, sku: np.value.sku.trim().toUpperCase() });
        np.value = { nombre: "", sku: "", desde: "", hasta: "", factor: null, uds_total: null };
        cargarPromos(); notify("Campaña añadida");
      } catch (e) { notify(e.message, true); }
    };
    const guardarUds = async (p, valor) => {
      const uds = valor === "" ? null : Number(valor);
      try {
        await api.updatePromo(p.id, { uds_total: uds });
        notify(uds ? `${p.nombre}: ${fmt(uds)} uds` : `${p.nombre}: unidades borradas`);
        cargarPromos();
      } catch (e) { notify(e.message, true); }
    };
    const delPromo = async (id) => { try { await api.delPromo(id); cargarPromos(); } catch (e) { notify(e.message, true); } };
    onMounted(cargarPromos);

    // --- órdenes de fabricación al manipulador ---
    const manip = ref([]);
    const recetas = ref([]);
    const nm = ref({ producto: "", uds: null, fecha_salida: "", fecha_entrada: "" });
    const cargarManip = async () => {
      try { manip.value = await api.manipulacion(); recetas.value = await api.recetas(); } catch (e) {}
    };
    const addManip = async () => {
      try {
        const r = await api.addManipulacion({ ...nm.value });
        notify(`Orden registrada · consume ${r.consume.join(" + ")}`);
        nm.value = { producto: "", uds: null, fecha_salida: "", fecha_entrada: "" };
        cargarManip();
      } catch (e) { notify(e.message, true); }
    };
    const delManip = async (id) => { try { await api.delManipulacion(id); cargarManip(); } catch (e) { notify(e.message, true); } };
    onMounted(cargarManip);

    // --- ajustes de inventario ---
    const ajustes = ref([]);
    const porMotivo = ref({});
    const motivos = ref(["TARA", "RECUENTO", "ERROR_ALMACEN", "DEVOLUCION", "OTRO"]);
    const na = ref({ sku: "", uds: null, motivo: "TARA", almacen: "CENTRAL", fecha: "", notas: "" });
    const cargarAjustes = async () => {
      try {
        const r = await api.ajustes();
        ajustes.value = r.ajustes; porMotivo.value = r.por_motivo; motivos.value = r.motivos;
      } catch (e) {}
    };
    const addAjuste = async () => {
      try {
        await api.addAjuste({ ...na.value, sku: na.value.sku.trim().toUpperCase() });
        notify("Ajuste registrado");
        na.value = { sku: "", uds: null, motivo: "TARA", almacen: "CENTRAL", fecha: "", notas: "" };
        cargarAjustes();
      } catch (e) { notify(e.message, true); }
    };
    const delAjuste = async (id) => { try { await api.delAjuste(id); cargarAjustes(); } catch (e) { notify(e.message, true); } };
    onMounted(cargarAjustes);

    // --- caja de taras ---
    const taras = ref({ caja_abierta: { uds: 0, lineas: 0 }, envios: [], taras: [] });
    const cargarTaras = async () => { try { taras.value = await api.taras(); } catch (e) {} };
    const enviarCaja = async () => {
      try {
        const r = await api.enviarCajaTaras();
        notify(`Caja enviada: ${r.lineas} entradas, ${fmt(r.uds)} uds`);
        cargarTaras();
      } catch (e) { notify(e.message, true); }
    };
    onMounted(cargarTaras);

    return { texto, busy, rep, r, im, historial, ejemplos, enviar, intentTxt, fmt, fmt1, covTxt,
             promos, np, addPromo, delPromo, guardarUds,
             manip, recetas, nm, addManip, delManip,
             ajustes, porMotivo, motivos, na, addAjuste, delAjuste,
             taras, enviarCaja };
  }
};

// ===========================================================================
// ASISTENTE  (IA integrada: pregunta y responde sobre los datos de la app)
// ===========================================================================
const Asistente = {
  template: `
  <div>
    <h1 class="page-title">Asistente</h1>
    <p class="page-sub">Pregúntame sobre tu stock, forecast, riesgos o envíos. Consulto tus datos en tiempo real.</p>

    <div class="card">
      <div class="chat" ref="chatEl">
        <div v-if="!mensajes.length" class="muted" style="padding:6px 2px">
          Escribe una pregunta o toca uno de los ejemplos de abajo 👇
        </div>
        <div v-for="(m,i) in mensajes" :key="i" :class="['chat-row', m.rol]">
          <div class="chat-bubble">{{ m.texto }}</div>
        </div>
        <div v-if="busy" class="chat-row bot"><div class="chat-bubble muted">Pensando…</div></div>
      </div>

      <div style="margin:12px 0 10px;display:flex;gap:8px;flex-wrap:wrap">
        <span v-for="ej in ejemplos" :key="ej" class="pill" style="cursor:pointer" @click="preguntar(ej)">{{ ej }}</span>
      </div>

      <div style="display:flex;gap:10px">
        <input v-model="pregunta" @keydown.enter="preguntar()" placeholder="Escribe tu pregunta…"
               style="flex:1;padding:10px 12px" />
        <button :disabled="busy || !pregunta.trim()" @click="preguntar()">Preguntar</button>
      </div>
    </div>
  </div>`,
  setup() {
    const pregunta = ref("");
    const mensajes = ref([]);
    const busy = ref(false);
    const chatEl = ref(null);
    const ejemplos = [
      "¿Qué productos están en riesgo?",
      "¿Cuánto stock tengo del producto X?",
      "¿Cuándo se rompe el producto X?",
      "¿Qué envío a Regional?",
      "¿Qué entradas tengo previstas?",
    ];
    const scroll = () => nextTick(() => { if (chatEl.value) chatEl.value.scrollTop = chatEl.value.scrollHeight; });
    const preguntar = async (txt) => {
      const q = (txt || pregunta.value).trim();
      if (!q || busy.value) return;
      mensajes.value.push({ rol: "user", texto: q });
      pregunta.value = ""; busy.value = true; scroll();
      try {
        const r = await api.asistente(q);
        mensajes.value.push({ rol: "bot", texto: r.respuesta });
      } catch (e) {
        mensajes.value.push({ rol: "bot", texto: "Ups, algo falló: " + (e.message || e) });
      }
      busy.value = false; scroll();
    };
    return { pregunta, mensajes, busy, chatEl, ejemplos, preguntar };
  }
};

// ===========================================================================
// ROOT + ROUTER (hash)
// ===========================================================================
const routes = {
  "": Dashboard, "dashboard": Dashboard, "forecast": Forecast,
  "pedidos": Pedidos, "stock": Stock, "regional": Regional,
  "simulador": Simulador, "pagos": Pagos,
  "operaciones": Operaciones, "importar": Importar,
};

const App = {
  components: { Dashboard, Forecast, Pedidos, Stock, Regional, Simulador, Pagos, Operaciones, Importar },
  template: `
  <div class="sidebar">
    <div class="brand">MRP<small>Stock · Forecast · Compras</small></div>
    <nav class="nav">
      <div class="nav-sec">Visión</div>
      <a :class="{active:view==='dashboard'||view===''}" href="#/dashboard"><span class="ico">▦</span> Panel</a>
      <a :class="{active:view==='forecast'}" href="#/forecast"><span class="ico">📈</span> Forecast</a>
      <a :class="{active:view==='simulador'}" href="#/simulador"><span class="ico">🧮</span> Simulador</a>
      <div class="nav-sec">Operativa</div>
      <a :class="{active:view==='pedidos'}" href="#/pedidos"><span class="ico">📦</span> Pedidos</a>
      <a :class="{active:view==='stock'}" href="#/stock"><span class="ico">🗄️</span> Stock</a>
      <a :class="{active:view==='regional'}" href="#/regional"><span class="ico">🏝️</span> Regional</a>
      <a :class="{active:view==='pagos'}" href="#/pagos"><span class="ico">💶</span> Pagos</a>
      <div class="nav-sec">Gestión</div>
      <a :class="{active:view==='operaciones'}" href="#/operaciones"><span class="ico">⚙️</span> Operaciones</a>
      <a :class="{active:view==='importar'}" href="#/importar"><span class="ico">⬆️</span> Importar</a>
    </nav>
    <div class="sidebar-foot">MRP · datos locales<br>{{ hoy }}</div>
  </div>
  <div class="main">
    <component :is="current" :sku="param" :key="route"></component>
  </div>
  <transition name="fade"><div v-if="toast.show" class="toast" :class="{err:toast.err}">{{ toast.msg }}</div></transition>
  `,
  setup() {
    const route = ref(location.hash);
    const parse = () => {
      const h = (location.hash || "#/dashboard").replace(/^#\/?/, "");
      const parts = h.split("/");
      return { view: parts[0] || "dashboard", param: parts[1] || null };
    };
    const view = ref(parse().view);
    const param = ref(parse().param);
    const current = computed(() => routes[view.value] || Dashboard);
    window.addEventListener("hashchange", () => {
      const p = parse(); view.value = p.view; param.value = p.param; route.value = location.hash;
    });
    const hoy = new Date().toLocaleDateString("es-ES", { weekday: "long", day: "numeric", month: "long" });
    return { view, param, current, route, toast, hoy };
  }
};

createApp(App).component("ImportBox", ImportBox).mount("#app");
