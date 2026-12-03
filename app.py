"""Análisis de duración y mano de obra por partida.

Lee un presupuesto de obra en Excel con una hoja de resumen ("PPTO ...") y una
hoja de Análisis de Precios Unitarios (APU) por partida, y calcula para cada
partida:
  * duración en días,
  * días-hombre y horas-hombre de mano de obra,
  * qué especialidades (maestros, jornales, etc.) participan.
"""

import re
import unicodedata
from io import BytesIO

import altair as alt
import numpy as np
import openpyxl
import pandas as pd
import streamlit as st

# Nombres de especialidad unificados (clave sin tildes ni mayúsculas).
ESPECIALIDADES = {
    "jornal": "Jornal",
    "maestro electrico": "Maestro eléctrico",
    "maestro gasfiter": "Maestro gásfiter",
    "maestro carpintero": "Maestro carpintero",
    "maestro enfierrador": "Maestro enfierrador",
    "maestro albanil": "Maestro albañil",
    "maestro ceramista": "Maestro ceramista",
    "maestro concretero": "Maestro concretero",
    "concretero": "Concretero",
    "soldador": "Soldador",
    "pintor": "Pintor",
    "trazador": "Trazador",
}
CORRECCIONES = {"maeastro": "maestro", "maestr ": "maestro "}


# --------------------------------------------------------------------------
# Lectura del Excel
# --------------------------------------------------------------------------
def sin_tildes(texto):
    texto = unicodedata.normalize("NFKD", str(texto))
    return "".join(c for c in texto if not unicodedata.combining(c))


def clave(texto):
    return re.sub(r"\s+", " ", sin_tildes(texto).lower()).strip()


def separar_trabajador(descripcion):
    """'Maestro carpintero (2)' -> ('Maestro carpintero', 2)."""
    texto = str(descripcion).strip()
    cantidad = re.search(r"\(\s*(\d+)\s*\)", texto)
    trabajadores = int(cantidad.group(1)) if cantidad else 1
    base = clave(re.sub(r"\(.*?\)", "", texto))
    for malo, bueno in CORRECCIONES.items():
        base = base.replace(malo, bueno)
    nombre = ESPECIALIDADES.get(base, base[:1].upper() + base[1:])
    return nombre, trabajadores


def numero(valor):
    try:
        return float(valor)
    except (TypeError, ValueError):
        return np.nan


def leer_resumen(hoja):
    """Lee la hoja de presupuesto: capítulos, grupos y partidas."""
    capitulos, grupos, partidas = {}, {}, {}
    col = None
    for fila in hoja.iter_rows(values_only=True):
        celdas = list(fila) + [None] * 6
        if col is None:
            textos = [clave(c) if isinstance(c, str) else "" for c in celdas]
            if "item" in textos:
                col = {t: j for j, t in enumerate(textos) if t}
            continue
        def tomar(*nombres):
            for n in nombres:
                if n in col:
                    return celdas[col[n]]
            return None
        item = tomar("item")
        nombre = tomar("designacion", "partida", "actividad")
        unidad = tomar("u", "unidad", "un")
        cantidad = tomar("cant", "cantidad")
        if item is None or nombre is None:
            continue
        if isinstance(item, (int, float)):
            capitulos[str(int(item))] = str(nombre).strip()
            continue
        item = str(item).strip()
        if not re.fullmatch(r"\d+(\.\d+)+", item):
            continue
        if unidad is None:
            grupos[item] = str(nombre).strip()
        else:
            partidas[item] = {"Unidad": str(unidad).strip(), "Cantidad": numero(cantidad)}
    return capitulos, grupos, partidas


def leer_apu(hoja):
    """Lee una hoja de APU: datos de la partida y filas de mano de obra."""
    filas = [list(f) for f in hoja.iter_rows(max_row=120, values_only=True)]
    partida, mano_obra = None, []
    en_mano_obra, columnas = False, None
    for i, fila in enumerate(filas):
        textos = [clave(c) if isinstance(c, str) else "" for c in fila]
        if partida is None and "item" in textos and i + 1 < len(filas):
            col = {t: j for j, t in enumerate(textos) if t}
            datos = filas[i + 1]
            def tomar(nombre):
                j = col.get(nombre)
                return datos[j] if j is not None and j < len(datos) else None
            if tomar("item") is not None:
                partida = {
                    "Item": str(tomar("item")).strip(),
                    "Partida": str(tomar("actividad") or "").strip(),
                    "Unidad": str(tomar("unidad") or "").strip(),
                    "Cantidad": numero(tomar("cantidad")),
                }
            continue
        if any(t.startswith("c- mano de obra") or t.startswith("c-mano de obra") for t in textos):
            en_mano_obra = True
            continue
        if not en_mano_obra:
            continue
        if any("subtotal c" in t for t in textos):
            break
        if "codigo" in textos:
            columnas = {t: j for j, t in enumerate(textos) if t}
            continue
        if columnas is None:
            continue
        descripcion = fila[columnas.get("descripcion recurso", 0)]
        rendimiento = numero(fila[columnas.get("rendimiento", 0)])
        if not descripcion or "leyes sociales" in clave(descripcion):
            continue
        if not np.isfinite(rendimiento) or rendimiento <= 0:
            continue
        especialidad, trabajadores = separar_trabajador(descripcion)
        mano_obra.append({
            "Especialidad": especialidad,
            "Trabajadores": trabajadores,
            "Rendimiento (día/unidad)": rendimiento,
            "Descripción original": str(descripcion).strip(),
        })
    return partida, mano_obra


@st.cache_data(show_spinner="Leyendo el presupuesto…")
def leer_presupuesto(contenido):
    libro = openpyxl.load_workbook(BytesIO(contenido), read_only=True, data_only=True)
    try:
        hoja_resumen = next(
            (h for h in libro.worksheets if clave(h.title).startswith("ppto")), None
        )
        capitulos, grupos, resumen = leer_resumen(hoja_resumen) if hoja_resumen else ({}, {}, {})

        partidas, mano_obra = [], []
        for hoja in libro.worksheets:
            if not re.fullmatch(r"\d+(\.\d+)*", hoja.title.strip()):
                continue
            partida, filas = leer_apu(hoja)
            if partida is None:
                continue
            item = partida["Item"]
            # La cantidad del presupuesto manda si existe.
            if item in resumen and np.isfinite(resumen[item]["Cantidad"]):
                partida["Cantidad"] = resumen[item]["Cantidad"]
            partes = item.split(".")
            partida["Capítulo"] = f"{partes[0]}. {capitulos.get(partes[0], '')}".strip()
            grupo = ".".join(partes[:-1])
            partida["Grupo"] = grupos.get(grupo, "") if len(partes) > 2 else ""
            partidas.append(partida)
            for fila in filas:
                mano_obra.append({"Item": item, **fila})
    finally:
        libro.close()

    if not partidas:
        raise ValueError(
            "No encontré hojas de análisis de precios unitarios. Cada partida debe "
            "tener su propia hoja (por ejemplo «2.3.3») con la sección «C- Mano de Obra»."
        )
    partidas = pd.DataFrame(partidas).drop_duplicates("Item")
    orden = partidas["Item"].map(lambda x: tuple(int(p) for p in x.split(".")))
    partidas = partidas.assign(_o=orden).sort_values("_o").drop(columns="_o")
    mano_obra = pd.DataFrame(
        mano_obra,
        columns=["Item", "Especialidad", "Trabajadores", "Rendimiento (día/unidad)", "Descripción original"],
    )
    return partidas.reset_index(drop=True), mano_obra


# --------------------------------------------------------------------------
# Cálculos
# --------------------------------------------------------------------------
def calcular(partidas, mano_obra, modo, holgura, horas_jornada):
    mo = mano_obra.merge(partidas[["Item", "Cantidad"]], on="Item")
    mo["Días cuadrilla"] = mo["Cantidad"] * mo["Rendimiento (día/unidad)"]
    mo["Días-hombre"] = mo["Días cuadrilla"] * mo["Trabajadores"]

    agregados = mo.groupby("Item").agg(
        dias_max=("Días cuadrilla", "max"),
        dias_suma=("Días cuadrilla", "sum"),
        dias_hombre=("Días-hombre", "sum"),
        trabajadores=("Trabajadores", "sum"),
        especialidades=("Especialidad", lambda s: ", ".join(dict.fromkeys(s))),
    )
    resultado = partidas.merge(agregados, left_on="Item", right_index=True, how="left")
    base = resultado["dias_max"] if modo == "paralelo" else resultado["dias_suma"]
    cuadrillas = resultado["Cuadrillas"].clip(lower=1)
    resultado["Duración (días)"] = (base.fillna(0) / cuadrillas) * (1 + holgura / 100)
    resultado["Días-hombre"] = resultado["dias_hombre"].fillna(0) * (1 + holgura / 100)
    resultado["Horas-hombre"] = resultado["Días-hombre"] * horas_jornada
    resultado["Trabajadores por cuadrilla"] = resultado["trabajadores"].fillna(0).astype(int)
    resultado["Especialidades"] = resultado["especialidades"].fillna("Sin mano de obra (subcontrato)")
    resultado = resultado.drop(columns=["dias_max", "dias_suma", "dias_hombre", "trabajadores", "especialidades"])

    mo = mo.merge(resultado[["Item", "Cuadrillas"]], on="Item")
    mo["Días-hombre"] = mo["Días-hombre"] * (1 + holgura / 100)
    mo["Horas-hombre"] = mo["Días-hombre"] * horas_jornada
    return resultado, mo


@st.cache_data
def generar_excel(hojas):
    archivo = BytesIO()
    with pd.ExcelWriter(archivo, engine="openpyxl") as escritor:
        for nombre, datos in hojas.items():
            datos.to_excel(escritor, sheet_name=nombre[:31], index=False)
            hoja = escritor.sheets[nombre[:31]]
            for columna in hoja.columns:
                ancho = max(len(str(c.value or "")) for c in columna[:200])
                hoja.column_dimensions[columna[0].column_letter].width = min(max(10, ancho + 2), 60)
    return archivo.getvalue()


# --------------------------------------------------------------------------
# Gráficos
# --------------------------------------------------------------------------
def nombre_corto(capitulo, largo=28):
    numero, _, texto = capitulo.partition(". ")
    texto = texto.capitalize()
    return f"{numero}. {texto[:largo]}{'…' if len(texto) > largo else ''}"


def mostrar_graficos(resultado, detalle):
    if detalle.empty:
        st.info("No hay mano de obra en los capítulos elegidos.")
        return
    datos = detalle.merge(resultado[["Item", "Partida", "Capítulo"]], on="Item")
    datos["Capitulo_corto"] = datos["Capítulo"].map(nombre_corto)
    orden_cap = list(dict.fromkeys(datos.sort_values("Item", key=lambda s: s.map(
        lambda x: tuple(int(p) for p in x.split("."))))["Capitulo_corto"]))
    orden_esp = list(datos.groupby("Especialidad")["Días-hombre"].sum().sort_values(ascending=False).index)
    color = alt.Color("Especialidad:N", sort=orden_esp, scale=alt.Scale(scheme="tableau20"),
                      legend=alt.Legend(orient="bottom", columns=4, title=None))

    izquierda, derecha = st.columns(2)
    with izquierda:
        st.markdown("**¿Qué especialidades concentran la mano de obra?**")
        por_esp = datos.groupby("Especialidad", as_index=False)["Días-hombre"].sum()
        por_esp["%"] = por_esp["Días-hombre"] / por_esp["Días-hombre"].sum()
        dona = alt.Chart(por_esp).mark_arc(innerRadius=70, stroke="white").encode(
            theta="Días-hombre:Q",
            color=color,
            order=alt.Order("Días-hombre:Q", sort="descending"),
            tooltip=["Especialidad", alt.Tooltip("Días-hombre:Q", format=",.1f"), alt.Tooltip("%:Q", format=".1%")],
        ).properties(height=340)
        st.altair_chart(dona, width="stretch")
    with derecha:
        st.markdown("**¿Cuánto duran las partidas?**")
        duraciones = resultado.loc[resultado["Duración (días)"] > 0, ["Item", "Partida", "Duración (días)"]]
        histograma = alt.Chart(duraciones).mark_bar(color="#2563a6").encode(
            x=alt.X("Duración (días):Q", bin=alt.Bin(maxbins=25), title="Duración (días)"),
            y=alt.Y("count():Q", title="Número de partidas"),
            tooltip=[alt.Tooltip("count():Q", title="Partidas")],
        ).properties(height=340)
        promedio = alt.Chart(pd.DataFrame({"x": [duraciones["Duración (días)"].mean()]})).mark_rule(
            color="#b75537", strokeDash=[6, 4], size=2).encode(x="x:Q", tooltip=[alt.Tooltip("x:Q", title="Promedio", format=".1f")])
        st.altair_chart(histograma + promedio, width="stretch")
        st.caption("La línea roja punteada marca la duración promedio.")

    st.markdown("**Días-hombre por capítulo y especialidad**")
    apilado = alt.Chart(datos).mark_bar().encode(
        y=alt.Y("Capitulo_corto:N", sort=orden_cap, title=None),
        x=alt.X("sum(Días-hombre):Q", title="Días-hombre"),
        color=color,
        order=alt.Order("Especialidad:N"),
        tooltip=["Capitulo_corto", "Especialidad", alt.Tooltip("sum(Días-hombre):Q", title="Días-hombre", format=",.1f")],
    ).properties(height=max(260, 34 * len(orden_cap)))
    st.altair_chart(apilado, width="stretch")

    st.markdown("**Mapa de calor: dónde trabaja cada especialidad**")
    calor = datos.groupby(["Capitulo_corto", "Especialidad"], as_index=False)["Días-hombre"].sum()
    base = alt.Chart(calor).encode(
        x=alt.X("Especialidad:N", sort=orden_esp, title=None, axis=alt.Axis(labelAngle=-35)),
        y=alt.Y("Capitulo_corto:N", sort=orden_cap, title=None),
    )
    mapa = base.mark_rect().encode(
        color=alt.Color("Días-hombre:Q", scale=alt.Scale(scheme="blues"), legend=alt.Legend(title="Días-hombre")),
        tooltip=["Capitulo_corto", "Especialidad", alt.Tooltip("Días-hombre:Q", format=",.1f")],
    )
    texto = base.mark_text(fontSize=11).encode(
        text=alt.Text("Días-hombre:Q", format=".0f"),
        color=alt.condition(alt.datum["Días-hombre"] > calor["Días-hombre"].max() * 0.5,
                            alt.value("white"), alt.value("#333")),
    )
    st.altair_chart((mapa + texto).properties(height=max(260, 34 * len(orden_cap))), width="stretch")

    st.markdown("**Las 15 partidas que más mano de obra necesitan**")
    top = resultado.nlargest(15, "Días-hombre").copy()
    top["Etiqueta"] = top["Item"] + " " + top["Partida"].str.slice(0, 40)
    top["Capitulo_corto"] = top["Capítulo"].map(nombre_corto)
    barras = alt.Chart(top).mark_bar().encode(
        y=alt.Y("Etiqueta:N", sort="-x", title=None),
        x=alt.X("Días-hombre:Q"),
        color=alt.Color("Capitulo_corto:N", legend=alt.Legend(orient="bottom", title=None, columns=3)),
        tooltip=["Item", "Partida", "Especialidades", alt.Tooltip("Días-hombre:Q", format=",.1f"),
                 alt.Tooltip("Duración (días):Q", format=".1f")],
    ).properties(height=34 * len(top))
    st.altair_chart(barras, width="stretch")


# --------------------------------------------------------------------------
# Interfaz
# --------------------------------------------------------------------------
def formato(columnas, decimales=1):
    return {c: st.column_config.NumberColumn(format=f"%.{decimales}f") for c in columnas}


def principal():
    st.set_page_config(page_title="Duración y mano de obra por partida", layout="wide")
    st.title("Duración y mano de obra por partida")

    subido = st.file_uploader("Sube el presupuesto de la obra (.xlsx)", type=["xlsx"])
    if subido is None:
        st.info(
            "**Sube un presupuesto en Excel para comenzar.** La app calcula la duración de cada "
            "partida, la mano de obra que necesita y qué especialidades participan."
        )
        st.markdown(
            """
**El Excel debe tener:**
- Una hoja de presupuesto cuyo nombre empiece con **PPTO** (por ejemplo «PPTO MODIFICADO»), con las columnas ITEM, DESIGNACIÓN, U y CANT.
- Una hoja por partida con el número del ítem como nombre (por ejemplo **2.3.3**), con su análisis de precios unitarios.
- En cada hoja de partida, la sección **«C- Mano de Obra»** con las columnas *Descripción Recurso* y *Rendimiento* (días por unidad).
"""
        )
        return
    contenido, nombre = subido.getvalue(), subido.name
    st.caption(f"Archivo analizado: **{nombre}**")

    try:
        partidas, mano_obra = leer_presupuesto(contenido)
    except ValueError as error:
        st.error(str(error))
        return
    except Exception:
        st.error("No se pudo leer el archivo. Comprueba que sea un Excel .xlsx válido.")
        return

    with st.sidebar:
        st.header("Supuestos")
        modo_texto = st.radio(
            "Cuando una partida tiene varias cuadrillas",
            ["Trabajan en paralelo", "Trabajan una después de otra"],
            help="En paralelo, la duración la fija la cuadrilla más lenta. "
                 "Una después de otra, se suman los días de cada cuadrilla.",
        )
        modo = "paralelo" if modo_texto.startswith("Trabajan en") else "secuencia"
        holgura = st.slider("Holgura o imprevistos (%)", 0, 50, 0)
        horas_jornada = st.number_input("Horas por jornada", 1.0, 12.0, 9.0, 0.5)
        st.divider()
        capitulos = list(dict.fromkeys(partidas["Capítulo"]))
        elegidos = st.multiselect("Capítulos", capitulos, default=capitulos)

    # Cuadrillas editables por partida (se guardan mientras dure la sesión).
    clave_estado = f"cuadrillas-{hash(contenido)}"
    if clave_estado not in st.session_state:
        st.session_state[clave_estado] = {}
    cuadrillas = st.session_state[clave_estado]
    partidas = partidas.assign(Cuadrillas=partidas["Item"].map(cuadrillas).fillna(1).astype(int))

    resultado, detalle = calcular(partidas, mano_obra, modo, holgura, horas_jornada)
    resultado = resultado[resultado["Capítulo"].isin(elegidos)]
    detalle = detalle[detalle["Item"].isin(resultado["Item"])]
    con_mo = resultado[resultado["Días-hombre"] > 0]

    # ---- Indicadores
    c = st.columns(5)
    c[0].metric("Partidas", len(resultado))
    c[1].metric("Con mano de obra", len(con_mo))
    c[2].metric("Duración promedio por partida", f"{con_mo['Duración (días)'].mean():.1f} días" if len(con_mo) else "—")
    c[3].metric("Días-hombre totales", f"{resultado['Días-hombre'].sum():,.0f}".replace(",", "."))
    c[4].metric("Especialidades", detalle["Especialidad"].nunique())
    st.caption(
        "La duración promedio considera solo las partidas con mano de obra propia. "
        "Sumar las duraciones no da el plazo de obra: para eso hay que considerar "
        "qué partidas se hacen en paralelo y cuáles dependen de otras."
    )

    pestanas = st.tabs(["Gráficos", "Por partida", "Por especialidad", "Por capítulo", "Detalle de mano de obra"])

    with pestanas[0]:
        mostrar_graficos(resultado, detalle)

    with pestanas[1]:
        st.write("Puedes cambiar el número de **cuadrillas** de una partida para ver cómo baja su duración.")
        columnas = ["Item", "Capítulo", "Grupo", "Partida", "Unidad", "Cantidad", "Cuadrillas",
                    "Trabajadores por cuadrilla", "Especialidades", "Duración (días)", "Días-hombre", "Horas-hombre"]
        editado = st.data_editor(
            resultado[columnas],
            hide_index=True,
            width="stretch",
            disabled=[c for c in columnas if c != "Cuadrillas"],
            column_config={
                "Cuadrillas": st.column_config.NumberColumn(min_value=1, max_value=50, step=1),
                "Cantidad": st.column_config.NumberColumn(format="%.2f"),
                **formato(["Duración (días)", "Días-hombre", "Horas-hombre"]),
            },
            key=f"editor-{clave_estado}",
        )
        cambios = dict(zip(editado["Item"], editado["Cuadrillas"].fillna(1).astype(int)))
        if any(cambios[i] != cuadrillas.get(i, 1) for i in cambios):
            cuadrillas.update(cambios)
            st.rerun()

        st.subheader("Partidas más largas")
        top = con_mo.nlargest(20, "Duración (días)")
        grafico = pd.DataFrame(
            {"Duración (días)": top["Duración (días)"].to_numpy()},
            index=(top["Item"] + " " + top["Partida"].str.slice(0, 45)).to_numpy(),
        )
        st.bar_chart(grafico, horizontal=True, height=max(300, 26 * len(grafico)))

    with pestanas[2]:
        por_especialidad = (
            detalle.groupby("Especialidad")
            .agg(**{
                "Días-hombre": ("Días-hombre", "sum"),
                "Horas-hombre": ("Horas-hombre", "sum"),
                "Partidas": ("Item", "nunique"),
            })
            .sort_values("Días-hombre", ascending=False)
            .reset_index()
        )
        izquierda, derecha = st.columns([2, 3])
        izquierda.dataframe(por_especialidad, hide_index=True, width="stretch",
                            column_config=formato(["Días-hombre", "Horas-hombre"]))
        derecha.bar_chart(por_especialidad.set_index("Especialidad")["Días-hombre"], horizontal=True)

        elegida = st.selectbox("Ver en qué partidas trabaja", por_especialidad["Especialidad"])
        filas = detalle[detalle["Especialidad"] == elegida].merge(
            resultado[["Item", "Partida"]], on="Item"
        )[["Item", "Partida", "Trabajadores", "Días cuadrilla", "Días-hombre", "Horas-hombre"]]
        st.dataframe(filas, hide_index=True, width="stretch",
                     column_config=formato(["Días cuadrilla", "Días-hombre", "Horas-hombre"]))

    with pestanas[3]:
        por_capitulo = (
            resultado.groupby("Capítulo", sort=False)
            .agg(**{
                "Partidas": ("Item", "count"),
                "Duración promedio (días)": ("Duración (días)", lambda s: s[s > 0].mean() if (s > 0).any() else 0),
                "Suma de duraciones (días)": ("Duración (días)", "sum"),
                "Días-hombre": ("Días-hombre", "sum"),
                "Horas-hombre": ("Horas-hombre", "sum"),
            })
            .reset_index()
        )
        st.dataframe(por_capitulo, hide_index=True, width="stretch",
                     column_config=formato(["Duración promedio (días)", "Suma de duraciones (días)", "Días-hombre", "Horas-hombre"]))
        st.bar_chart(por_capitulo.set_index("Capítulo")["Días-hombre"], horizontal=True)

    with pestanas[4]:
        st.write("Cada fila es una cuadrilla dentro de una partida, tal como aparece en el análisis de precios unitarios.")
        st.dataframe(
            detalle.merge(resultado[["Item", "Partida"]], on="Item")[
                ["Item", "Partida", "Descripción original", "Especialidad", "Trabajadores",
                 "Rendimiento (día/unidad)", "Cantidad", "Días cuadrilla", "Días-hombre", "Horas-hombre"]
            ],
            hide_index=True, width="stretch",
            column_config={"Rendimiento (día/unidad)": st.column_config.NumberColumn(format="%.4f"),
                           **formato(["Días cuadrilla", "Días-hombre", "Horas-hombre"])},
        )

    st.download_button(
        "Descargar resultados en Excel",
        generar_excel({
            "Partidas": resultado,
            "Por especialidad": por_especialidad,
            "Por capítulo": por_capitulo,
            "Detalle mano de obra": detalle,
        }),
        "resultados_mano_de_obra.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    with st.expander("¿Cómo se calcula?"):
        st.markdown(
            """
- **Días de cada cuadrilla** = cantidad de la partida × rendimiento (días por unidad) del análisis de precios unitarios.
- **Trabajadores**: el número entre paréntesis en el nombre (por ejemplo «Jornal (2)» son 2 jornales). Si no hay número, se cuenta 1.
- **Duración de la partida**: con cuadrillas en paralelo, los días de la cuadrilla más lenta; una después de otra, la suma. Se divide por el número de cuadrillas y se suma la holgura.
- **Días-hombre** = días de cada cuadrilla × trabajadores, sumado en la partida. **Horas-hombre** = días-hombre × horas por jornada.
- Las partidas sin mano de obra propia (subcontratos, suministros) aparecen con duración 0.
"""
        )


if __name__ == "__main__":
    principal()
