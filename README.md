# Duración y mano de obra por partida

App en Streamlit que lee un presupuesto de obra y calcula, para cada partida:

- **Duración en días**, y la duración promedio
- **Días-hombre y horas-hombre** de mano de obra
- **Especialidades** que participan (jornal, maestro carpintero, maestro eléctrico, concretero, etc.)

Incluye gráficos por especialidad y por capítulo, y permite descargar los resultados en Excel.

## Qué archivos acepta

Excel (.xlsx, .xlsm, .xls), LibreOffice (.ods) y CSV. La app reconoce el formato sola:

- **Presupuestos con análisis de precios unitarios** que tengan una sección de mano de obra, ya sea en una hoja por partida o todas en la misma hoja. Si existe una hoja de presupuesto con ítem, designación y cantidad, toma las cantidades de ahí.
- **Tablas simples** con una fila por partida y columnas como partida, cantidad, unidad, rendimiento, días, horas-hombre (HH), especialidad, dotación o cuadrilla.

Si no logra reconocer el archivo, muestra una vista previa y permite **elegir qué columna corresponde a cada dato**. Los archivos PDF o Word no se pueden leer: hay que exportarlos a Excel primero.

## Cómo usarla en el computador

```powershell
pip install -r requirements.txt
streamlit run app.py
```

## Cálculos

- Días de cada cuadrilla, según el dato del archivo: rendimiento en días por unidad (cantidad × rendimiento), en horas por unidad (÷ horas por jornada), en unidades por día (cantidad ÷ rendimiento), días totales, u horas-hombre totales (÷ horas por jornada ÷ trabajadores).
- Duración de la partida: la cuadrilla más lenta si trabajan en paralelo, o la suma si trabajan una después de otra. Se divide por el número de cuadrillas y se suma la holgura.
- Días-hombre = días de cada cuadrilla × trabajadores. Horas-hombre = días-hombre × horas por jornada.
- La suma de duraciones no es el plazo de obra: el plazo depende de qué partidas se hacen en paralelo.
