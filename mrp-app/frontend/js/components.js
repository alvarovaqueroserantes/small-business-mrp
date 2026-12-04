// Utilidades y componentes reutilizables.
window.fmt = (n) => (n === null || n === undefined || n === "") ? "—"
  : Number(n).toLocaleString("es-ES", { maximumFractionDigits: 0 });
window.fmt1 = (n) => (n === null || n === undefined || n === "") ? "—"
  : Number(n).toLocaleString("es-ES", { maximumFractionDigits: 1 });

// Envuelto en IIFE para no filtrar identificadores al scope global
// (los scripts clásicos comparten ámbito y colisionarían con app.js).
(function () {
// Proyección de stock semanal: área SVG suave + línea de seguridad + punto de rotura.
const Sparkline = {
  props: { serie: Array, seguridad: Number },
  template: `
    <svg class="sparksvg" viewBox="0 0 200 54" preserveAspectRatio="none" :title="'Proyección de stock semanal'">
      <path :d="area" fill="rgba(178,135,94,.22)"></path>
      <path :d="linea" fill="none" stroke="#b2875e" stroke-width="10.5609"
            stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"></path>
      <line v-if="ySeg !== null" x1="0" :y1="ySeg" x2="200" :y2="ySeg"
            stroke="#bb4127" stroke-width="1" stroke-dasharray="4 3" opacity=".65" vector-effect="non-scaling-stroke"></line>
      <circle v-if="rotura" :cx="rotura.x" :cy="rotura.y" r="2.6" fill="#bb4127"></circle>
    </svg>`,
  computed: {
    vals() { return (this.serie || []).map(p => Math.max(0, p.stock_final)); },
    maxv() { return Math.max(1, this.seguridad || 0, ...this.vals); },
    pts() {
      const n = this.vals.length;
      if (!n) return [];
      return this.vals.map((v, i) => [n === 1 ? 100 : (i / (n - 1)) * 200, 50 - (v / this.maxv) * 46]);
    },
    linea() {
      if (!this.pts.length) return "";
      return "M" + this.pts.map(p => p[0].toFixed(1) + "," + p[1].toFixed(1)).join(" L");
    },
    area() {
      if (!this.pts.length) return "";
      return this.linea + " L200,54 L0,54 Z";
    },
    ySeg() {
      if (!this.seguridad) return null;
      const y = 50 - (this.seguridad / this.maxv) * 46;
      return (y < 0 || y > 54) ? null : y.toFixed(1);
    },
    rotura() {
      const i = (this.serie || []).findIndex(p => p.bajo_seguridad || p.stock_final < (this.seguridad || 0));
      if (i < 0 || !this.pts[i]) return null;
      return { x: this.pts[i][0].toFixed(1), y: this.pts[i][1].toFixed(1) };
    }
  }
};

// Modal genérico.
const Modal = {
  props: { title: String },
  emits: ["close"],
  template: `
    <div class="modal-bg" @click.self="$emit('close')">
      <div class="modal">
        <h3>{{ title }}</h3>
        <slot></slot>
      </div>
    </div>`
};

window.Components = { Sparkline, Modal };
})();
