#!/bin/bash
# Lanzador de la app MRP (doble clic en Finder o ejecutar en Terminal).
cd "$(dirname "$0")/backend" || exit 1

# crear el entorno virtual e instalar dependencias la primera vez
if [ ! -d ".venv" ]; then
  echo "Creando entorno virtual e instalando dependencias (solo la 1ª vez)…"
  python3 -m venv .venv
  ./.venv/bin/pip install --quiet --upgrade pip
  ./.venv/bin/pip install --quiet fastapi "uvicorn[standard]" python-multipart openpyxl numpy reportlab
fi

PORT=8000
echo ""
echo "  MRP Suplementos — abriendo http://127.0.0.1:$PORT"
echo "  (deja esta ventana abierta mientras uses la app; Ctrl+C para cerrar)"
echo ""

# abrir el navegador tras un par de segundos
( sleep 2 && open "http://127.0.0.1:$PORT/" ) &

exec ./.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port $PORT
