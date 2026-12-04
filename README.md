# Control de obra

App en Streamlit con dos secciones:

1. **Duración y mano de obra**: analiza un presupuesto.
2. **BIM Control 5D**: compara un modelo BIM (IFC) con el presupuesto.

## 1. Duración y mano de obra

Lee un presupuesto de obra y calcula, para cada partida:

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

## 2. BIM Control 5D – Análisis de cubicaciones y presupuestos mediante IFC

Se cargan el **modelo o cubicación** y el **presupuesto**. Como modelo se acepta:

- **IFC** (.ifc), exportado desde Revit, ArchiCAD, Tekla u otro programa.
- **Planillas de cantidades** (.txt, .csv, .xlsx) exportadas desde Revit (tablas de cuantificación), Navisworks (Quantification) o AutoCAD (EXTRACCDATOS).
- **Planos DXF** de AutoCAD: suma longitudes por capa, calcula áreas de polilíneas cerradas y sombreados, y cuenta bloques.

Los formatos cerrados (.rvt, .nwd, .dwg) no se pueden leer directamente; la app explica cómo exportarlos.

Con eso, la app:

- **Lee el IFC**: muros, pilares, vigas, losas, fundaciones y otros elementos (pilotes, techumbres, escaleras, puertas, ventanas…), con su tipo, material y nivel.
- **Extrae las cubicaciones**: volumen (m³), superficie (m²) y longitud (m). Las toma de las cantidades base del IFC y, si faltan, puede calcularlas desde la geometría.
- **Lee el presupuesto**: partidas, unidades, cantidades y precios unitarios.
- **Relaciona** cada tipo de elemento con una partida (lo propone sola y se puede corregir) y elige la medida según la unidad de la partida. La columna **Multiplicador** permite convertir medidas (por ejemplo, metros de muro × altura = m²).
- **Compara** cantidades del modelo y del presupuesto: diferencia, %, impacto económico (diferencia × precio unitario) y alertas por color según las tolerancias. Si el presupuesto trae análisis de mano de obra, también recalcula los días-hombre con las cantidades del modelo.
- **Genera un informe Excel** con resumen, comparación, alertas, asignación y elementos del IFC. Usa los mismos códigos de ítem que el informe de la sección 1, para cruzar ambos.

**Nota:** para que el IFC traiga volúmenes, superficies y longitudes, al exportarlo desde Revit, ArchiCAD u otro programa hay que activar la opción «Exportar cantidades base» (*Export base quantities*).

## Archivos

- `app.py`: navegación y sección 1.
- `bim.py`: sección 2 (BIM Control 5D).
- `requirements.txt`: librerías necesarias.
