"""BIM Control 5D: compara las cubicaciones de un modelo IFC con el presupuesto.

Lee los elementos constructivos del modelo (muros, pilares, vigas, losas,
fundaciones y otros), obtiene sus volúmenes, superficies y longitudes, los
asigna a partidas del presupuesto y calcula las diferencias de cantidad, su
impacto económico y su efecto en la mano de obra.
"""

import os
import re
import tempfile
from io import BytesIO

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st

import app as base

# --------------------------------------------------------------------------
# Lectura del IFC
# --------------------------------------------------------------------------
CLASES = {
    "IfcWall": "Muro",
    "IfcColumn": "Pilar",
    "IfcBeam": "Viga",
    "IfcSlab": "Losa",
    "IfcFooting": "Fundación",
    "IfcPile": "Pilote",
    "IfcRoof": "Techumbre",
    "IfcStair": "Escalera",
    "IfcRamp": "Rampa",
    "IfcCovering": "Revestimiento",
    "IfcCurtainWall": "Muro cortina",
    "IfcMember": "Elemento estructural",
    "IfcPlate": "Placa",
    "IfcRailing": "Baranda",
    "IfcDoor": "Puerta",
    "IfcWindow": "Ventana",
}
LOSAS = {"BASESLAB": "Losa (radier)", "ROOF": "Losa de techo", "FLOOR": "Losa", "LANDING": "Descanso"}
NOMBRES_VOLUMEN = ["NetVolume", "GrossVolume", "Volume", "Volumen"]
NOMBRES_LONGITUD = ["Length", "NetLength", "GrossLength", "Longitud", "Largo"]
NOMBRES_AREA = {
    "Muro": ["NetSideArea", "GrossSideArea", "NetArea", "GrossArea", "Area", "Área"],
    "Losa": ["NetArea", "GrossArea", "NetFootprintArea", "GrossFootprintArea", "Area", "Área"],
    "Puerta": ["Area", "Área"],
    "Ventana": ["Area", "Área"],
}
NOMBRES_AREA_OTROS = ["NetSurfaceArea", "OuterSurfaceArea", "NetArea", "GrossArea", "NetFootprintArea",
                      "GrossFootprintArea", "CrossSectionArea", "Area", "Área"]
MEDIDAS = {"Volumen (m³)": "Volumen", "Área (m²)": "Área", "Longitud (m)": "Longitud", "Cantidad (u)": "Cantidad"}


def nombre_material(material):
    if material is None:
        return ""
    for atributo in ("Name", "LayerSetName", "MaterialProfileSetName"):
        valor = getattr(material, atributo, None) if material.is_a() != "IfcMaterialLayerSetUsage" else None
        if valor:
            return str(valor)
    if material.is_a("IfcMaterialLayerSetUsage"):
        return nombre_material(material.ForLayerSet)
    if material.is_a("IfcMaterialLayerSet"):
        return " / ".join(nombre_material(c.Material) for c in material.MaterialLayers if c.Material)
    if material.is_a("IfcMaterialList"):
        return " / ".join(nombre_material(m) for m in material.Materials)
    if material.is_a("IfcMaterialConstituentSet"):
        return " / ".join(nombre_material(c.Material) for c in material.MaterialConstituents or [] if c.Material)
    return ""


def buscar_cantidad(conjuntos, nombres):
    for nombre in nombres:
        for valores in conjuntos:
            valor = valores.get(nombre)
            if isinstance(valor, (int, float)) and not isinstance(valor, bool) and valor > 0:
                return float(valor)
    return np.nan


@st.cache_data(show_spinner="Leyendo el modelo IFC…", max_entries=3)
def leer_ifc(contenido, usar_geometria):
    import ifcopenshell
    import ifcopenshell.util.element as ue
    import ifcopenshell.util.unit as uu

    with tempfile.NamedTemporaryFile(suffix=".ifc", delete=False) as tmp:
        tmp.write(contenido)
        ruta = tmp.name
    try:
        modelo = ifcopenshell.open(ruta)
    finally:
        os.unlink(ruta)

    escalas = {}
    for tipo in ("LENGTHUNIT", "AREAUNIT", "VOLUMEUNIT"):
        try:
            escalas[tipo] = uu.calculate_unit_scale(modelo, tipo)
        except Exception:
            escalas[tipo] = 1.0

    geometria = None
    if usar_geometria:
        try:
            import ifcopenshell.geom as geom
            import ifcopenshell.util.shape as us
            ajustes = geom.settings()
            geometria = (geom, us, ajustes)
        except Exception:
            geometria = None

    filas = []
    for clase_ifc, clase in CLASES.items():
        try:
            elementos = modelo.by_type(clase_ifc)
        except RuntimeError:
            continue  # la clase no existe en este esquema IFC
        for el in elementos:
            if clase_ifc == "IfcWall" and el.is_a("IfcCurtainWall"):
                continue
            etiqueta = clase
            if clase == "Losa":
                etiqueta = LOSAS.get(str(getattr(el, "PredefinedType", "") or ""), "Losa")
            tipo = ue.get_type(el)
            nombre_tipo = (tipo.Name if tipo is not None and tipo.Name else None) or getattr(el, "ObjectType", None) or ""
            contenedor = ue.get_container(el)
            if contenedor is None:
                padre = ue.get_aggregate(el)
                contenedor = ue.get_container(padre) if padre is not None else None
            try:
                material = nombre_material(ue.get_material(el, should_skip_usage=True))
            except Exception:
                material = ""
            try:
                conjuntos = list(ue.get_psets(el, qtos_only=True).values())
                propiedades = list(ue.get_psets(el, psets_only=True).values())
            except Exception:
                conjuntos, propiedades = [], []
            todos = conjuntos + propiedades
            nombres_area = NOMBRES_AREA.get(clase, NOMBRES_AREA_OTROS)
            volumen = buscar_cantidad(todos, NOMBRES_VOLUMEN) * escalas["VOLUMEUNIT"]
            area = buscar_cantidad(todos, nombres_area) * escalas["AREAUNIT"]
            longitud = buscar_cantidad(todos, NOMBRES_LONGITUD + (["Height"] if clase == "Pilar" else [])) \
                * escalas["LENGTHUNIT"]
            origen = "IFC" if any(np.isfinite([volumen, area, longitud])) else ""

            faltan = [not np.isfinite(volumen), not np.isfinite(area), not np.isfinite(longitud)]
            if geometria and any(faltan) and getattr(el, "Representation", None) is not None \
                    and clase not in ("Puerta", "Ventana"):
                geom, us, ajustes = geometria
                try:
                    forma = geom.create_shape(ajustes, el).geometry
                    minimo, maximo = us.get_bbox(us.get_vertices(forma))
                    dx, dy, dz = (maximo - minimo)
                    if faltan[0]:
                        volumen = us.get_volume(forma)
                    if faltan[1]:
                        area = us.get_max_side_area(forma) if clase == "Muro" else us.get_footprint_area(forma)
                    if faltan[2]:
                        longitud = dz if clase in ("Pilar", "Pilote") else max(dx, dy)
                    origen = "IFC + geometría" if origen else "Geometría"
                except Exception:
                    pass
            filas.append({
                "GlobalId": el.GlobalId,
                "Clase": etiqueta,
                "Clase IFC": el.is_a(),
                "Tipo": str(nombre_tipo),
                "Nombre": str(el.Name or ""),
                "Nivel": str(contenedor.Name) if contenedor is not None and contenedor.Name else "Sin nivel",
                "Material": material,
                "Volumen": volumen,
                "Área": area,
                "Longitud": longitud,
                "Cantidad": 1.0,
                "Origen de la cantidad": origen or "Sin cantidades",
            })

    proyecto = modelo.by_type("IfcProject")
    info = {
        "Proyecto": (proyecto[0].Name or proyecto[0].LongName or "") if proyecto else "",
        "Esquema": modelo.schema,
    }
    columnas = ["GlobalId", "Clase", "Clase IFC", "Tipo", "Nombre", "Nivel", "Material", "Volumen", "Área",
                "Longitud", "Cantidad", "Origen de la cantidad"]
    return info, pd.DataFrame(filas, columns=columnas)


# --------------------------------------------------------------------------
# Lectura del presupuesto (partidas, unidades, cantidades y precios)
# --------------------------------------------------------------------------
@st.cache_data(show_spinner="Leyendo el presupuesto…", max_entries=3)
def leer_presupuesto(contenido, nombre):
    hojas = base.leer_hojas(contenido, nombre)
    encontrados = []
    for titulo, filas in hojas.items():
        fila_enc, mapa = base.buscar_encabezado(filas)
        if fila_enc is None or "partida" not in mapa or "cantidad" not in mapa:
            continue
        partidas, capitulos, grupos, contador = {}, {}, {}, 0
        capitulo = ""
        for fila in filas[fila_enc + 1:]:
            texto = fila[mapa["partida"]]
            if not isinstance(texto, str) or not re.search(r"[A-Za-zÁ-ú]", texto):
                continue
            item = base.codigo(fila[mapa["item"]]) if "item" in mapa else None
            cantidad = base.numero(fila[mapa["cantidad"]])
            unidad = fila[mapa["unidad"]] if "unidad" in mapa else None
            precio = base.numero(fila[mapa["precio"]]) if "precio" in mapa else np.nan
            if not np.isfinite(cantidad):
                if item and "." in item:
                    grupos[item] = texto.strip()
                elif item:
                    capitulos[item] = texto.strip()
                else:
                    capitulo = texto.strip()
                continue
            if item is None:
                if "item" in mapa:
                    continue  # recursos de un análisis de precios (materiales, mano de obra…), no partidas
                contador += 1
                item = f"{titulo}-{contador}"
            partidas[item] = {"Item": item, "Partida": texto.strip(), "Unidad": str(unidad or "").strip(),
                              "Cantidad presupuesto": cantidad, "Precio unitario": precio,
                              "_capitulo": capitulo}
        if partidas:
            encontrados.append((len(partidas), partidas, capitulos, grupos))
    if not encontrados:
        raise ValueError("No encontré partidas con cantidades en el presupuesto. Revisa que tenga columnas "
                         "de partida (o descripción) y cantidad.")
    # La hoja con más partidas manda; las demás completan lo que falte (precios, partidas sueltas).
    encontrados.sort(key=lambda x: -x[0])
    partidas, capitulos, grupos = {}, {}, {}
    for _, p, c, g in encontrados:
        for item, datos in p.items():
            if item not in partidas:
                partidas[item] = datos
            elif not np.isfinite(partidas[item]["Precio unitario"]) and np.isfinite(datos["Precio unitario"]):
                partidas[item]["Precio unitario"] = datos["Precio unitario"]
        for k, v in c.items():
            capitulos.setdefault(k, v)
        for k, v in g.items():
            grupos.setdefault(k, v)
    tabla = pd.DataFrame(partidas.values())

    def capitulo(fila):
        partes = str(fila["Item"]).split(".")
        if partes[0] in capitulos:
            return f"{partes[0]}. {capitulos[partes[0]]}"
        return fila["_capitulo"] or "General"

    tabla["Capítulo"] = tabla.apply(capitulo, axis=1)
    tabla["Grupo"] = tabla["Item"].map(
        lambda i: grupos.get(".".join(str(i).split(".")[:-1]), "") if len(str(i).split(".")) > 2 else "")
    tabla = tabla.drop(columns="_capitulo")
    tabla = tabla.assign(_o=tabla["Item"].map(base.orden_codigo)).sort_values("_o").drop(columns="_o")
    return tabla.reset_index(drop=True)


# --------------------------------------------------------------------------
# Asignación de elementos del modelo a partidas
# --------------------------------------------------------------------------
PALABRAS = {
    "Muro": ["muro", "albanileria", "tabique", "ladrillo", "bloque", "tabiqueria"],
    "Muro cortina": ["muro cortina", "fachada", "vidrio"],
    "Pilar": ["pilar", "columna"],
    "Viga": ["viga", "cadena"],
    "Losa": ["losa", "radier", "contrapiso"],
    "Losa (radier)": ["radier", "losa", "contrapiso"],
    "Losa de techo": ["losa", "cubierta", "techo"],
    "Descanso": ["escalera", "descanso"],
    "Fundación": ["fundacion", "cimiento", "zapata", "poyo", "dado"],
    "Pilote": ["pilote"],
    "Techumbre": ["cubierta", "techumbre", "techo"],
    "Escalera": ["escalera"],
    "Rampa": ["rampa"],
    "Revestimiento": ["revestimiento", "cielo", "ceramica", "estuco"],
    "Elemento estructural": ["perfil", "costanera", "cercha", "estructura"],
    "Placa": ["placa", "plancha"],
    "Baranda": ["baranda", "pasamanos"],
    "Puerta": ["puerta"],
    "Ventana": ["ventana"],
}
NO_CUBICABLE = ["moldaje", "enfierr", "excavac", "emplantillado", "pintura", "relleno", "compactac",
                "retiro", "transporte", "fierro"]
ESTRUCTURALES = {"Muro", "Pilar", "Viga", "Losa", "Losa (radier)", "Losa de techo", "Fundación", "Pilote"}
MATERIALES = {
    "hormigon": ["hormigon", "h a", "ha", "concreto"],
    "madera": ["madera", "pino", "roble", "osb", "terciado"],
    "metal": ["acero", "metal", "perfil", "fierro"],
    "albanileria": ["albanileria", "ladrillo", "bloque"],
}


def medida_por_unidad(unidad):
    k = base.clave(unidad).replace(" ", "")
    if k in ("m3", "m³", "mt3", "mts3", "m^3") or k.endswith("3"):
        return "Volumen"
    if k in ("m2", "m²", "mt2", "mts2", "m^2") or k.endswith("2"):
        return "Área"
    if k in ("ml", "m", "mt", "mts", "mlineal", "metrolineal", "metro"):
        return "Longitud"
    if k in ("u", "un", "und", "uni", "unidad", "unidades", "n", "no", "c/u", "cu", "pza", "pieza"):
        return "Cantidad"
    return None


def etiqueta_partida(fila):
    return f"{fila['Item']} · {fila['Partida'][:60]} ({fila['Unidad']})"


def familia(texto):
    return {f for f, palabras in MATERIALES.items() if any(re.search(rf"\b{p}\b", texto) for p in palabras)}


def sugerir(grupos, presupuesto):
    """Propone una partida para cada grupo del modelo (clase + tipo)."""
    nombres = presupuesto["Partida"].fillna("").map(base.clave)
    contexto = (presupuesto["Capítulo"].fillna("") + " " + presupuesto["Grupo"].fillna("")).map(base.clave)
    medidas = presupuesto["Unidad"].map(medida_por_unidad)
    etiquetas = presupuesto.apply(etiqueta_partida, axis=1)
    asignadas, medidas_elegidas = [], []
    for _, g in grupos.iterrows():
        palabras = PALABRAS.get(g["Clase"], [])
        material_elemento = familia(base.clave(f"{g['Material']} {g['Tipo']}"))
        mejor, mejor_puntaje, mejor_medida = "—", 0, None
        for nombre, ctx, medida, etiqueta in zip(nombres, contexto, medidas, etiquetas):
            if not isinstance(medida, str) or not np.isfinite(g[medida]) or g[medida] <= 0:
                continue
            texto = f"{ctx} {nombre}"
            if any(p in nombre for p in NO_CUBICABLE):
                continue
            if any(re.search(rf"\b{p}", nombre) for p in palabras):
                puntaje = 3   # la partida nombra el elemento ("Radier…", "Albañilería…")
            elif any(re.search(rf"\b{p}", ctx) for p in palabras):
                puntaje = 1   # el grupo o capítulo lo nombra ("Cimientos › Hormigón G-20")
            else:
                continue
            material_partida = familia(texto)
            puntaje += len(material_elemento & material_partida)
            if material_elemento and material_partida and not (material_elemento & material_partida):
                puntaje -= 2  # p. ej. pilar de hormigón vs. pilar de madera
            if medida == "Volumen" and "hormigon" in material_partida:
                puntaje += 2
            if g["Clase"] in ESTRUCTURALES and "obra gruesa" in ctx:
                puntaje += 1
            if puntaje > mejor_puntaje:
                mejor, mejor_puntaje, mejor_medida = etiqueta, puntaje, medida
        asignadas.append(mejor)
        medidas_elegidas.append(mejor_medida or ("Volumen" if np.isfinite(g["Volumen"]) and g["Volumen"] > 0
                                                 else "Cantidad"))
    inverso = {v: k for k, v in MEDIDAS.items()}
    return asignadas, [inverso[m] for m in medidas_elegidas]


def agrupar(elementos):
    elementos = elementos.copy()
    elementos["Tipo / material"] = np.where(elementos["Tipo"].str.len() > 0, elementos["Tipo"],
                                            np.where(elementos["Material"].str.len() > 0, elementos["Material"],
                                                     "Sin tipo"))
    grupos = (elementos.groupby(["Clase", "Tipo / material"], sort=False)
              .agg(Elementos=("GlobalId", "count"), Material=("Material", "first"),
                   Volumen=("Volumen", lambda s: s.sum(min_count=1)),
                   **{"Área": ("Área", lambda s: s.sum(min_count=1))},
                   Longitud=("Longitud", lambda s: s.sum(min_count=1)),
                   Cantidad=("Cantidad", "sum"))
              .reset_index())
    grupos = grupos.rename(columns={"Tipo / material": "Tipo"})
    return grupos


# --------------------------------------------------------------------------
# Comparación
# --------------------------------------------------------------------------
def comparar(asignacion, presupuesto, amarillo, rojo):
    etiquetas = presupuesto.apply(etiqueta_partida, axis=1)
    por_etiqueta = dict(zip(etiquetas, presupuesto["Item"]))
    filas = asignacion[asignacion["Partida asignada"].isin(por_etiqueta)].copy()
    if filas.empty:
        return pd.DataFrame()
    filas["Item"] = filas["Partida asignada"].map(por_etiqueta)
    filas["Medida"] = filas["Medida"].map(MEDIDAS)
    filas["Cantidad modelo"] = [f[m] if np.isfinite(f[m]) else 0.0 for (_, f), m in zip(filas.iterrows(), filas["Medida"])]
    modelo = filas.groupby("Item").agg(**{
        "Cantidad modelo": ("Cantidad modelo", "sum"),
        "Elementos del modelo": ("Elementos", "sum"),
        "Grupos del modelo": ("Clase", lambda s: ", ".join(
            f"{c} – {t}" for c, t in zip(s, filas.loc[s.index, "Tipo"]))),
    })
    tabla = presupuesto.merge(modelo, left_on="Item", right_index=True)
    tabla["Diferencia"] = tabla["Cantidad modelo"] - tabla["Cantidad presupuesto"]
    tabla["Diferencia %"] = np.where(tabla["Cantidad presupuesto"] > 0,
                                     tabla["Diferencia"] / tabla["Cantidad presupuesto"] * 100, np.nan)
    tabla["Impacto económico ($)"] = tabla["Diferencia"] * tabla["Precio unitario"]

    def estado(p):
        if not np.isfinite(p):
            return "🔴 Sin cantidad en presupuesto"
        if abs(p) <= amarillo:
            return "🟢 Coincide"
        if abs(p) <= rojo:
            return "🟡 Revisar"
        return "🔴 Diferencia importante"

    tabla["Estado"] = tabla["Diferencia %"].map(estado)

    def lectura(f):
        if f["Estado"].startswith("🟢"):
            return "Las cantidades coinciden dentro de la tolerancia."
        signo = "más" if f["Diferencia"] > 0 else "menos"
        texto = f"El modelo tiene {abs(f['Diferencia']):,.2f} {f['Unidad']} {signo} que el presupuesto"
        if np.isfinite(f["Impacto económico ($)"]):
            efecto = "costo no presupuestado" if f["Diferencia"] > 0 else "posible sobrestimación"
            texto += f" ({efecto} de ${abs(f['Impacto económico ($)']):,.0f})"
        return texto.replace(",", "X").replace(".", ",").replace("X", ".") + "."

    tabla["Alerta"] = tabla.apply(lectura, axis=1)
    return tabla


def efecto_mano_obra(contenido, nombre, comparacion, horas_jornada):
    """Recalcula días-hombre y duración con las cantidades del modelo (si el presupuesto trae mano de obra)."""
    try:
        lectura = base.leer_archivo(contenido, nombre)
    except Exception:
        return None
    if lectura["partidas"] is None:
        return None
    partidas = lectura["partidas"].assign(Cuadrillas=1)
    mano = lectura["mano_obra"]
    original, _ = base.calcular(partidas, mano, "paralelo", 0, horas_jornada)
    cantidades = dict(zip(comparacion["Item"], comparacion["Cantidad modelo"]))
    modificadas = partidas.copy()
    modificadas["Cantidad"] = [cantidades.get(i, c) for i, c in zip(modificadas["Item"], modificadas["Cantidad"])]
    nuevo, _ = base.calcular(modificadas, mano, "paralelo", 0, horas_jornada)
    efecto = original[["Item", "Duración (días)", "Días-hombre"]].merge(
        nuevo[["Item", "Duración (días)", "Días-hombre"]], on="Item", suffixes=(" presupuesto", " modelo"))
    efecto["Diferencia días-hombre"] = efecto["Días-hombre modelo"] - efecto["Días-hombre presupuesto"]
    return efecto[efecto["Item"].isin(comparacion["Item"])]


@st.cache_data
def generar_informe(hojas):
    return base.generar_excel(hojas)


def pesos(valor):
    if not np.isfinite(valor):
        return "—"
    signo = "-" if valor < 0 else ""
    return f"{signo}$ {abs(valor):,.0f}".replace(",", ".")


# --------------------------------------------------------------------------
# Página
# --------------------------------------------------------------------------
def pagina():
    st.title("BIM Control 5D")
    st.caption("Análisis de cubicaciones y presupuestos mediante IFC: compara las cantidades del modelo BIM "
               "con las del presupuesto y calcula el impacto económico de las diferencias.")

    izquierda, derecha = st.columns(2)
    with izquierda:
        ifc = st.file_uploader("1. Modelo BIM (.ifc)", type=["ifc"])
        st.info(
            "**Nota:** para que el IFC traiga volúmenes, superficies y longitudes, al exportarlo desde "
            "Revit, ArchiCAD u otro programa hay que activar la opción **«Exportar cantidades base»** "
            "(*Export base quantities*). Si el archivo no las trae, la app puede calcularlas desde la "
            "geometría, pero es más lento y menos exacto.",
            icon="ℹ️",
        )
        usar_geometria = st.checkbox("Calcular desde la geometría las cantidades que falten", value=True)
    with derecha:
        excel = st.file_uploader("2. Presupuesto", type=["xlsx", "xlsm", "xls", "ods", "csv"],
                                 help="El mismo tipo de archivo que en «Duración y mano de obra».")
        st.caption("Debe tener partidas con unidad y cantidad. Si trae precios unitarios, la app calcula el "
                   "impacto económico; si trae análisis de mano de obra, también el efecto en días-hombre.")

    if ifc is None:
        st.markdown("Sube el **modelo IFC** para comenzar. El presupuesto es necesario para la comparación.")
        return

    try:
        info, elementos = leer_ifc(ifc.getvalue(), usar_geometria)
    except Exception:
        st.error("No se pudo leer el archivo IFC. Comprueba que sea un modelo IFC válido (IFC2x3 o IFC4).")
        return
    if elementos.empty:
        st.warning("El modelo no tiene muros, pilares, vigas, losas, fundaciones ni otros elementos constructivos.")
        return

    con_cantidades = (elementos["Origen de la cantidad"] != "Sin cantidades").mean()
    desde_ifc = elementos["Origen de la cantidad"].str.startswith("IFC").mean()
    c = st.columns(4)
    c[0].metric("Elementos leídos", f"{len(elementos):,}".replace(",", "."))
    c[1].metric("Con cantidades", f"{con_cantidades:.0%}")
    c[2].metric("Cantidades del IFC", f"{desde_ifc:.0%}",
                help="Porcentaje de elementos cuyas cantidades venían en el archivo (el resto se calculó "
                     "desde la geometría o no tiene).")
    c[3].metric("Niveles", elementos["Nivel"].nunique())
    st.caption(f"Proyecto: **{info['Proyecto'] or 'sin nombre'}** · Esquema {info['Esquema']} · Archivo {ifc.name}")
    if desde_ifc < 0.5:
        st.warning("La mayoría de los elementos no traía cantidades en el IFC. Revisa la nota sobre "
                   "«Exportar cantidades base».")

    grupos = agrupar(elementos)
    pestanas = st.tabs(["Comparación", "Cubicaciones del modelo", "Elementos"])

    with pestanas[1]:
        st.subheader("Cubicaciones por tipo de elemento")
        st.dataframe(grupos, hide_index=True, width="stretch",
                     column_config=base.formato(["Volumen", "Área", "Longitud"], 2))
        por_clase = elementos.groupby(["Clase", "Nivel"], as_index=False)["Volumen"].sum()
        if por_clase["Volumen"].sum() > 0:
            st.markdown("**Volumen por tipo de elemento y nivel (m³)**")
            grafico = alt.Chart(por_clase).mark_bar().encode(
                y=alt.Y("Clase:N", sort="-x", title=None),
                x=alt.X("Volumen:Q", title="m³"),
                color=alt.Color("Nivel:N", legend=alt.Legend(orient="bottom", title=None)),
                tooltip=["Clase", "Nivel", alt.Tooltip("Volumen:Q", format=",.2f")],
            ).properties(height=max(200, 36 * por_clase["Clase"].nunique()))
            st.altair_chart(grafico, width="stretch")

    with pestanas[2]:
        clases = st.multiselect("Filtrar por tipo", sorted(elementos["Clase"].unique()))
        vista = elementos[elementos["Clase"].isin(clases)] if clases else elementos
        st.dataframe(vista, hide_index=True, width="stretch",
                     column_config=base.formato(["Volumen", "Área", "Longitud"], 3))

    with pestanas[0]:
        if excel is None:
            st.info("Sube el **presupuesto** para comparar las cantidades del modelo con las presupuestadas.")
            return
        try:
            presupuesto = leer_presupuesto(excel.getvalue(), excel.name)
        except ValueError as error:
            st.error(str(error))
            return
        except Exception:
            st.error("No se pudo leer el presupuesto.")
            return

        with st.sidebar:
            st.header("Tolerancias")
            amarillo = st.slider("Diferencia aceptable (%)", 0, 50, 5,
                                 help="Hasta este porcentaje se considera que las cantidades coinciden.")
            rojo = st.slider("Diferencia importante desde (%)", amarillo, 100, max(15, amarillo))
            horas_jornada = st.number_input("Horas por jornada", 1.0, 12.0, 9.0, 0.5, key="bim-horas")

        st.subheader("1. Relación entre el modelo y las partidas")
        st.write("La app propone qué partida corresponde a cada tipo de elemento del modelo. "
                 "Revisa la columna **Partida asignada** y corrígela si hace falta; deja «—» para no comparar ese grupo.")
        etiquetas = ["—"] + list(presupuesto.apply(etiqueta_partida, axis=1))
        clave_estado = f"asignacion-{hash(ifc.getvalue())}-{hash(excel.getvalue())}"
        if clave_estado not in st.session_state:
            sugeridas, medidas = sugerir(grupos, presupuesto)
            st.session_state[clave_estado] = grupos.assign(**{"Partida asignada": sugeridas, "Medida": medidas})
        asignacion = st.data_editor(
            st.session_state[clave_estado][["Clase", "Tipo", "Elementos", "Volumen", "Área", "Longitud",
                                            "Cantidad", "Material", "Partida asignada", "Medida"]],
            hide_index=True, width="stretch",
            disabled=["Clase", "Tipo", "Elementos", "Volumen", "Área", "Longitud", "Cantidad", "Material"],
            column_config={
                "Partida asignada": st.column_config.SelectboxColumn(options=etiquetas, width="large", required=True),
                "Medida": st.column_config.SelectboxColumn(options=list(MEDIDAS), required=True),
                **base.formato(["Volumen", "Área", "Longitud"], 2),
            },
            key=f"editor-{clave_estado}",
        )

        comparacion = comparar(asignacion, presupuesto, amarillo, rojo)
        if comparacion.empty:
            st.warning("Ningún grupo del modelo tiene una partida asignada. Elige al menos una en la tabla.")
            return
        efecto = efecto_mano_obra(excel.getvalue(), excel.name, comparacion, horas_jornada)
        if efecto is not None:
            comparacion = comparacion.merge(efecto, on="Item", how="left")

        st.subheader("2. Resultados")
        rojas = comparacion["Estado"].str.startswith("🔴").sum()
        amarillas = comparacion["Estado"].str.startswith("🟡").sum()
        neto = comparacion["Impacto económico ($)"].sum(min_count=1)
        absoluto = comparacion["Impacto económico ($)"].abs().sum(min_count=1)
        m = st.columns(5 if efecto is not None else 4)
        m[0].metric("Partidas comparadas", len(comparacion))
        m[1].metric("Alertas", f"🔴 {rojas}  ·  🟡 {amarillas}")
        m[2].metric("Impacto neto", pesos(neto),
                    help="Suma de diferencias × precio unitario. Positivo: el modelo indica más obra que la presupuestada.")
        m[3].metric("Impacto absoluto", pesos(absoluto),
                    help="Suma de todas las diferencias sin considerar el signo: el monto total en discrepancia.")
        if efecto is not None:
            dh = comparacion["Diferencia días-hombre"].sum()
            m[4].metric("Diferencia de mano de obra", f"{dh:+,.1f} días-hombre".replace(",", "X").replace(".", ",").replace("X", "."))

        columnas = ["Estado", "Item", "Capítulo", "Partida", "Unidad", "Cantidad presupuesto", "Cantidad modelo",
                    "Diferencia", "Diferencia %", "Precio unitario", "Impacto económico ($)"]
        if efecto is not None:
            columnas += ["Días-hombre presupuesto", "Días-hombre modelo", "Diferencia días-hombre"]
        columnas += ["Grupos del modelo", "Alerta"]
        st.dataframe(
            comparacion[columnas], hide_index=True, width="stretch",
            column_config={
                **base.formato(["Cantidad presupuesto", "Cantidad modelo", "Diferencia",
                                "Días-hombre presupuesto", "Días-hombre modelo", "Diferencia días-hombre"], 2),
                "Diferencia %": st.column_config.NumberColumn(format="%.1f %%"),
                "Precio unitario": st.column_config.NumberColumn(format="localized"),
                "Impacto económico ($)": st.column_config.NumberColumn(format="localized"),
            },
        )

        graf = comparacion.dropna(subset=["Impacto económico ($)"]).copy()
        if not graf.empty:
            st.markdown("**Impacto económico por partida**  ·  rojo: costo no presupuestado · azul: posible sobrestimación")
            graf["Etiqueta"] = graf["Item"] + " " + graf["Partida"].str.slice(0, 40)
            graf["Sentido"] = np.where(graf["Impacto económico ($)"] > 0, "Falta en presupuesto", "Sobra en presupuesto")
            barras = alt.Chart(graf).mark_bar().encode(
                y=alt.Y("Etiqueta:N", sort="-x", title=None),
                x=alt.X("Impacto económico ($):Q", title="$"),
                color=alt.Color("Sentido:N", scale=alt.Scale(domain=["Falta en presupuesto", "Sobra en presupuesto"],
                                                             range=["#c0392b", "#2563a6"]), legend=None),
                tooltip=["Item", "Partida", alt.Tooltip("Diferencia:Q", format=",.2f"),
                         alt.Tooltip("Diferencia %:Q", format=".1f"),
                         alt.Tooltip("Impacto económico ($):Q", format="$,.0f")],
            ).properties(height=max(160, 32 * len(graf)))
            st.altair_chart(barras, width="stretch")

        st.markdown("**Cantidad presupuestada vs. cantidad del modelo**")
        largo = comparacion.melt(id_vars=["Item", "Partida", "Unidad"],
                                 value_vars=["Cantidad presupuesto", "Cantidad modelo"],
                                 var_name="Fuente", value_name="Valor")
        largo["Etiqueta"] = largo["Item"] + " " + largo["Partida"].str.slice(0, 32) + " (" + largo["Unidad"] + ")"
        pares = alt.Chart(largo).mark_bar().encode(
            y=alt.Y("Etiqueta:N", title=None),
            yOffset="Fuente:N",
            x=alt.X("Valor:Q", title="Cantidad"),
            color=alt.Color("Fuente:N", scale=alt.Scale(domain=["Cantidad presupuesto", "Cantidad modelo"],
                                                         range=["#9aa5b1", "#25866a"]),
                            legend=alt.Legend(orient="bottom", title=None)),
            tooltip=["Item", "Partida", "Fuente", alt.Tooltip("Valor:Q", format=",.2f"), "Unidad"],
        ).properties(height=max(160, 44 * len(comparacion)))
        st.altair_chart(pares, width="stretch")

        alertas = comparacion[~comparacion["Estado"].str.startswith("🟢")]
        if not alertas.empty:
            st.markdown("**Alertas**")
            for _, f in alertas.iterrows():
                (st.error if f["Estado"].startswith("🔴") else st.warning)(
                    f"**{f['Item']} {f['Partida']}** — {f['Alerta']}")

        sin_asignar = asignacion[asignacion["Partida asignada"] == "—"]
        if not sin_asignar.empty:
            with st.expander(f"Grupos del modelo sin partida asignada ({len(sin_asignar)})"):
                st.dataframe(sin_asignar.drop(columns=["Partida asignada"]), hide_index=True, width="stretch")

        resumen = pd.DataFrame({
            "Dato": ["Proyecto (IFC)", "Archivo IFC", "Presupuesto", "Elementos leídos", "Partidas comparadas",
                     "Alertas rojas", "Alertas amarillas", "Impacto neto ($)", "Impacto absoluto ($)",
                     "Tolerancia aceptable (%)", "Diferencia importante desde (%)"],
            "Valor": [info["Proyecto"], ifc.name, excel.name, len(elementos), len(comparacion), rojas, amarillas,
                      round(neto, 0) if np.isfinite(neto) else "", round(absoluto, 0) if np.isfinite(absoluto) else "",
                      amarillo, rojo],
        })
        # Las primeras columnas (Item, Capítulo, Partida, Unidad) son las mismas del informe de
        # «Duración y mano de obra», para poder cruzar ambos informes por el código de ítem.
        orden = ["Item", "Capítulo", "Grupo", "Partida", "Unidad"] + [c for c in columnas if c not in
                                                                    ("Item", "Capítulo", "Partida", "Unidad")]
        st.download_button(
            "Descargar informe en Excel",
            generar_informe({
                "Resumen": resumen,
                "Comparación": comparacion[[c for c in orden if c in comparacion.columns]],
                "Alertas": alertas[["Item", "Partida", "Estado", "Alerta"]],
                "Asignación": asignacion,
                "Elementos IFC": elementos,
            }),
            "informe_bim_5d.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        st.caption("El informe usa los mismos códigos de ítem que el de «Duración y mano de obra», "
                   "así ambos se pueden cruzar por partida.")


pagina()
