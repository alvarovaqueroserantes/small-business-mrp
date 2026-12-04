"""Genera un informe HTML autocontenido e interactivo del estado de cada producto.

El HTML no depende de nada externo (funciona offline): estilos, datos y lógica van
embebidos. Muestra, de forma muy visual: ranking de semanas de cobertura por producto,
y una tarjeta por producto con su proyección de stock (SVG), cobertura, rotura y modelo.
"""
import json
import datetime as dt


CSS = """
:root{--bg:#f4efe9;--panel:#fff;--panel2:#f5efe8;--border:#e6ddd1;--text:#4d2d1e;
--dark:#170c07;--muted:#9c8a7c;--accent:#b2875e;--accent2:#936130;--sand:#caaa8d;
--ok:#5f8a4f;--warn:#c68a2e;--crit:#c0492f;--side:#3a2418;}
*{box-sizing:border-box}
body{margin:0;font-family:"Montserrat",-apple-system,"Segoe UI",Roboto,Arial,sans-serif;
background:var(--bg);color:var(--text);font-size:14px}
.wrap{max-width:1200px;margin:0 auto;padding:28px 22px 60px}
header{display:flex;align-items:flex-end;justify-content:space-between;gap:20px;
border-bottom:3px solid var(--accent);padding-bottom:16px;margin-bottom:22px;flex-wrap:wrap}
h1{margin:0;font-size:26px;color:var(--dark)}
header .sub{color:var(--muted);font-size:13px;margin-top:4px}
.kpis{display:flex;gap:14px;flex-wrap:wrap}
.kpi{background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:12px 18px;
box-shadow:0 4px 16px rgba(77,45,30,.06);min-width:120px}
.kpi .l{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.5px}
.kpi .v{font-size:26px;font-weight:700;color:var(--dark);margin-top:3px}
.kpi.crit .v{color:var(--crit)} .kpi.warn .v{color:var(--warn)}
h2{font-size:17px;color:var(--dark);margin:26px 0 12px}
.card{background:var(--panel);border:1px solid var(--border);border-radius:14px;padding:18px 20px;
box-shadow:0 4px 16px rgba(77,45,30,.06);margin-bottom:20px}
.toolbar{display:flex;gap:10px;align-items:center;margin:8px 0 18px;flex-wrap:wrap}
input,select{background:#fff;border:1px solid var(--border);color:var(--text);padding:9px 12px;
border-radius:9px;font-size:13px;font-family:inherit}
input:focus,select:focus{outline:none;border-color:var(--accent)}
button{background:var(--panel);border:1px solid var(--border);color:var(--text);padding:8px 13px;
border-radius:9px;cursor:pointer;font-weight:600;font-size:12px;font-family:inherit}
button.on{background:var(--accent);color:#fff;border-color:var(--accent)}
/* ranking */
.rank .row{display:grid;grid-template-columns:200px 1fr 78px;align-items:center;gap:12px;
padding:5px 0;border-bottom:1px solid var(--border)}
.rank .nm{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rank .nm small{color:var(--muted);font-weight:400}
.bar{height:16px;border-radius:8px;background:var(--panel2);overflow:hidden}
.bar>span{display:block;height:100%;border-radius:8px}
.rank .val{text-align:right;font-weight:700;font-variant-numeric:tabular-nums}
/* grid tarjetas */
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:16px}
.pc{background:var(--panel);border:1px solid var(--border);border-radius:14px;padding:16px 18px;
box-shadow:0 4px 16px rgba(77,45,30,.06)}
.pc h3{margin:0 0 2px;font-size:15px;color:var(--dark)}
.pc .sku{color:var(--muted);font-size:12px}
.pc .cov{font-size:34px;font-weight:800;line-height:1;margin:8px 0 2px}
.pc .covl{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.5px}
.badge{display:inline-block;padding:3px 10px;border-radius:20px;font-size:11px;font-weight:700;float:right}
.badge.critico{background:rgba(192,73,47,.13);color:var(--crit)}
.badge.planificar{background:rgba(198,138,46,.15);color:var(--warn)}
.badge.ok{background:rgba(95,138,79,.15);color:var(--ok)}
.badge.descatalogando{background:rgba(156,138,124,.16);color:var(--muted)}
.stats{display:grid;grid-template-columns:1fr 1fr;gap:6px 14px;margin:12px 0;font-size:12px}
.stats .s{display:flex;justify-content:space-between;border-bottom:1px dotted var(--border);padding:3px 0}
.stats .s b{font-variant-numeric:tabular-nums}
.stats .s span{color:var(--muted)}
.mdl{color:var(--muted);font-size:11px;margin-top:8px}
svg{display:block;width:100%;height:80px;margin-top:6px}
.foot{color:var(--muted);font-size:11px;text-align:center;margin-top:30px}
.empty{color:var(--muted);padding:20px;text-align:center}
"""

JS = """
const fmt=n=>(n==null||n==='')?'—':Number(n).toLocaleString('es-ES',{maximumFractionDigits:0});
const covTxt=v=>v==null?'≥26 sem':v.toFixed(0)+' sem';
const nivelTxt=n=>({critico:'Crítico',planificar:'Planificar',ok:'OK',descatalogando:'Descatalogando'}[n]||n);
const colFor=v=>v==null?'var(--ok)':(v<12?'var(--crit)':v<20?'var(--warn)':'var(--ok)');
let orden='cobertura';
function chart(p){
  const s=p.serie||[];if(!s.length)return '';
  const W=300,H=80,pad=6;
  const vals=s.map(x=>x.stock_final);
  const mx=Math.max(1,...vals),mn=Math.min(0,...vals);
  const X=i=>pad+i*(W-2*pad)/Math.max(1,s.length-1);
  const Y=v=>{const t=(v-mn)/(mx-mn||1);return H-pad-t*(H-2*pad);};
  let area='M'+X(0)+' '+Y(vals[0]);
  s.forEach((x,i)=>area+=' L'+X(i).toFixed(1)+' '+Y(x.stock_final).toFixed(1));
  const areaClose=area+' L'+X(s.length-1)+' '+(H-pad)+' L'+X(0)+' '+(H-pad)+' Z';
  const seg=p.stock_seguridad||0;const ys=Y(seg);
  // punto de rotura
  let rot='';const ri=s.findIndex(x=>x.bajo_seguridad);
  if(ri>=0)rot='<circle cx="'+X(ri).toFixed(1)+'" cy="'+Y(s[ri].stock_final).toFixed(1)+'" r="4" fill="var(--crit)"/>';
  return '<svg viewBox="0 0 '+W+' '+H+'" preserveAspectRatio="none">'+
    '<path d="'+areaClose+'" fill="rgba(178,135,94,.18)"/>'+
    '<path d="'+area+'" fill="none" stroke="var(--accent)" stroke-width="2"/>'+
    (seg>mn?'<line x1="'+pad+'" y1="'+ys.toFixed(1)+'" x2="'+(W-pad)+'" y2="'+ys.toFixed(1)+'" stroke="var(--crit)" stroke-width="1" stroke-dasharray="4 3" opacity=".7"/>':'')+
    rot+'</svg>';
}
function render(){
  const q=(document.getElementById('q').value||'').toLowerCase().trim();
  let d=DATA.filter(p=>!q||p.sku.toLowerCase().includes(q)||(p.nombre||'').toLowerCase().includes(q));
  const key=orden;
  d=[...d].sort((a,b)=>{
    if(key==='nombre')return (a.nombre||'').localeCompare(b.nombre||'');
    const av=a.cobertura_semanas==null?9999:a.cobertura_semanas;
    const bv=b.cobertura_semanas==null?9999:b.cobertura_semanas;
    return av-bv;
  });
  // tarjetas
  document.getElementById('grid').innerHTML=d.map(p=>{
    const rot=p.semana_rotura||'—';
    return '<div class="pc"><span class="badge '+p.nivel+'">'+nivelTxt(p.nivel)+'</span>'+
      '<h3>'+p.nombre+'</h3><div class="sku">'+p.sku+'</div>'+
      '<div class="cov" style="color:'+colFor(p.cobertura_semanas)+'">'+covTxt(p.cobertura_semanas)+'</div>'+
      '<div class="covl">Semanas de cobertura</div>'+
      chart(p)+
      '<div class="stats">'+
        '<div class="s"><span>Stock</span><b>'+fmt(p.stock_actual)+'</b></div>'+
        '<div class="s"><span>Venta/sem</span><b>'+fmt(p.venta_media)+'</b></div>'+
        '<div class="s"><span>En pedido</span><b>'+fmt(p.en_transito)+'</b></div>'+
        '<div class="s"><span>Rotura</span><b>'+rot+'</b></div>'+
        '<div class="s"><span>Pedir antes</span><b>'+(p.pedir_antes_de||'—')+'</b></div>'+
        '<div class="s"><span>Pedir uds</span><b>'+fmt(p.cantidad_recomendada)+'</b></div>'+
      '</div>'+
      '<div class="mdl">Modelo: '+(p.modelo_dominante||'—')+(p.tendencia_sem?' · tendencia '+(p.tendencia_sem>0?'+':'')+p.tendencia_sem.toFixed(1)+' uds/sem':'')+'</div>'+
      '</div>';
  }).join('')||'<div class="empty">Sin productos.</div>';
}
function setOrden(o,btn){orden=o;document.querySelectorAll('.sortbtn').forEach(b=>b.classList.remove('on'));btn.classList.add('on');render();}
document.getElementById('q').addEventListener('input',render);
render();
"""


def generar_html(kpis, productos, fecha=None):
    fecha = fecha or dt.date.today().isoformat()
    data_json = json.dumps(productos, ensure_ascii=False)
    html = """<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Informe MRP — %(fecha)s</title><style>%(css)s</style></head><body>
<div class="wrap">
<header>
  <div><h1>Informe de stock y cobertura</h1><div class="sub">MRP · generado el %(fecha)s</div></div>
  <div class="kpis">
    <div class="kpi"><div class="l">Productos</div><div class="v">%(n)s</div></div>
    <div class="kpi crit"><div class="l">Críticos</div><div class="v">%(crit)s</div></div>
    <div class="kpi warn"><div class="l">A planificar</div><div class="v">%(plan)s</div></div>
  </div>
</header>

<div class="toolbar">
  <input id="q" placeholder="Buscar producto…" style="min-width:240px">
  <span style="color:var(--muted);font-size:12px">Ordenar:</span>
  <button class="sortbtn on" onclick="setOrden('cobertura',this)">Por cobertura</button>
  <button class="sortbtn" onclick="setOrden('nombre',this)">Por nombre</button>
</div>

<h2 style="margin-top:0">Análisis por producto</h2>
<div class="grid" id="grid"></div>

<div class="foot">Informe generado por la app MRP · datos locales · %(fecha)s</div>
</div>
<script>const DATA=%(data)s;</script>
<script>%(js)s</script>
</body></html>""" % {
        "fecha": fecha, "css": CSS, "js": JS, "data": data_json,
        "n": kpis.get("n_skus", 0), "crit": kpis.get("criticos", 0),
        "plan": kpis.get("planificar", 0),
    }
    return html
