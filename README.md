# Duración y mano de obra por partida

App en Streamlit que lee el presupuesto de obra en Excel (hoja de presupuesto + una hoja de análisis de precios unitarios por partida) y calcula, para cada partida:

- **Duración en días**
- **Días-hombre y horas-hombre** de mano de obra
- **Especialidades** que participan (jornal, maestro carpintero, maestro eléctrico, concretero, etc.)

También muestra la duración promedio por partida y por capítulo, el total de mano de obra por especialidad, y permite descargar todos los resultados en Excel.

## Cómo usarla

Desde esta carpeta, en la terminal de VS Code:

```powershell
pip install -r requirements.txt
streamlit run app.py
```

Se abre en el navegador. Si hay un Excel en la carpeta (de preferencia con "Presupuesto" en el nombre), lo analiza automáticamente. También puedes subir otro archivo desde la app.

## Formato del Excel

- Una hoja de presupuesto cuyo nombre empiece con **PPTO** (por ejemplo "PPTO MODIFICADO"), con columnas ITEM, DESIGNACIÓN, U y CANT. De aquí salen los capítulos, los grupos y las cantidades.
- Una hoja por partida con el nombre del ítem (por ejemplo **2.3.3**), con la sección **"C- Mano de Obra"** y las columnas Descripción Recurso y Rendimiento (días por unidad).
- Si el nombre del recurso trae un número entre paréntesis, por ejemplo **"Jornal (2)"**, se cuentan 2 trabajadores.

## Cálculos

- Días de cada cuadrilla = cantidad × rendimiento.
- Duración de la partida = días de la cuadrilla más lenta (si trabajan en paralelo) o la suma (si trabajan una después de otra). Se divide por el número de cuadrillas y se le suma la holgura.
- Días-hombre = días de cada cuadrilla × trabajadores. Horas-hombre = días-hombre × horas por jornada.
- La suma de duraciones no es el plazo de obra: el plazo depende de qué partidas se hacen en paralelo.
