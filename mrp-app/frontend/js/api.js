// Cliente HTTP hacia la API FastAPI.
const API = "/api";

async function req(path, opts = {}) {
  const res = await fetch(API + path, opts);
  if (!res.ok) {
    let msg = res.status + " " + res.statusText;
    try { const j = await res.json(); msg = j.detail || JSON.stringify(j); } catch (e) {}
    throw new Error(msg);
  }
  const ct = res.headers.get("content-type") || "";
  return ct.includes("application/json") ? res.json() : res.text();
}

window.api = {
  dashboard: () => req("/dashboard"),
  notificaciones: () => req("/notificaciones"),
  promos: () => req("/promos"),
  addPromo: (body) => req("/promos", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  updatePromo: (id, body) => req(`/promos/${id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  delPromo: (id) => req(`/promos/${id}`, { method: "DELETE" }),
  skus: () => req("/skus"),
  updateSku: (sku, body) => req(`/skus/${sku}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  stock: () => req("/stock"),
  stockFecha: (fecha, sku) => req(`/stock_fecha?fecha=${encodeURIComponent(fecha)}` + (sku ? `&sku=${encodeURIComponent(sku)}` : "")),
  orders: (estado) => req("/orders" + (estado ? `?estado=${encodeURIComponent(estado)}` : "")),
  createOrder: (body) => req("/orders", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  updateOrder: (id, body) => req(`/orders/${id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  recibirOrder: (id, body) => req(`/orders/${id}/recibir`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) }),
  deleteOrder: (id) => req(`/orders/${id}`, { method: "DELETE" }),
  forecast: (h) => req("/forecast" + (h ? `?horizonte=${h}` : "")),
  forecastOne: (sku, h) => req(`/forecast/${sku}` + (h ? `?horizonte=${h}` : "")),
  regional: (semanas) => req("/regional" + (semanas ? `?semanas=${semanas}` : "")),
  crearTransfer: (sku, uds) => req("/transfers", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ sku, uds }) }),
  pagos: () => req("/pagos"),
  proveedores: () => req("/proveedores"),
  receptions: (semana, almacen) => { const p = new URLSearchParams(); if (semana) p.set("semana", semana); if (almacen) p.set("almacen", almacen); const s = p.toString(); return req("/receptions" + (s ? `?${s}` : "")); },
  imports: () => req("/imports"),
  deleteImport: (id) => req(`/imports/${id}`, { method: "DELETE" }),
  importFile: (tipo, formData) => req(`/import/${tipo}`, { method: "POST", body: formData }),
  cierreCarpetas: () => req("/cierre/carpetas"),
  cierreSemanal: (carpeta, dry) => req("/cierre_semanal", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ carpeta, dry }) }),
  manipulacion: (sku) => req("/manipulacion" + (sku ? `?sku=${sku}` : "")),
  addManipulacion: (body) => req("/manipulacion", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  updateManipulacion: (id, body) => req(`/manipulacion/${id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  delManipulacion: (id) => req(`/manipulacion/${id}`, { method: "DELETE" }),
  taras: () => req("/taras"),
  enviarCajaTaras: () => req("/taras/enviar", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }),
  ajustes: (sku) => req("/ajustes" + (sku ? `?sku=${sku}` : "")),
  addAjuste: (body) => req("/ajustes", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  delAjuste: (id) => req(`/ajustes/${id}`, { method: "DELETE" }),
  orden: (texto) => req("/orden", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ texto }) }),
  opsLog: () => req("/ops_log"),
  transfers: () => req("/transfers"),
  entregarParcial: (id, uds) => req(`/orders/${id}/entregar`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ uds }) }),
  simularPromo: (sku, uds, semana, adelanto) => req(`/simular_promo?sku=${sku}&uds=${uds}&semana=${semana}&adelanto=${adelanto || 0}`),
  simularRegional: (sku, semana, opciones) => req(`/simular_regional?sku=${sku}&semana=${semana}&opciones=${encodeURIComponent(opciones)}`),
  recetas: () => req("/recetas"),
  descuadres: () => req("/descuadres"),
  ventasComparativa: (semana) => req("/ventas_comparativa" + (semana ? `?semana=${semana}` : "")),
  asistente: (pregunta) => req("/asistente", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pregunta }) }),
};
