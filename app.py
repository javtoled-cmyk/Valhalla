"""Análisis de duración y mano de obra por partida.

Lee presupuestos de obra en Excel, ODS o CSV (con análisis de precios unitarios
o tablas simples por partida) y calcula para cada partida:
  * duración en días,
  * días-hombre y horas-hombre de mano de obra,
  * qué especialidades (maestros, jornales, etc.) participan.
"""

import csv
import datetime
import re
import unicodedata
from io import BytesIO, StringIO

import altair as alt
import numpy as np
import openpyxl
import pandas as pd
import streamlit as st

# Nombres de especialidad unificados (clave sin tildes ni mayúsculas).
ESPECIALIDADES = {
    "jornal": "Jornal",
    "jornalero": "Jornal",
    "peon": "Jornal",
    "ayudante": "Ayudante",
    "maestro electrico": "Maestro eléctrico",
    "electricista": "Maestro eléctrico",
    "maestro gasfiter": "Maestro gásfiter",
    "gasfiter": "Maestro gásfiter",
    "maestro carpintero": "Maestro carpintero",
    "carpintero": "Maestro carpintero",
    "maestro enfierrador": "Maestro enfierrador",
    "enfierrador": "Maestro enfierrador",
    "maestro albanil": "Maestro albañil",
    "albanil": "Maestro albañil",
    "maestro ceramista": "Maestro ceramista",
    "ceramista": "Maestro ceramista",
    "maestro concretero": "Maestro concretero",
    "concretero": "Concretero",
    "soldador": "Soldador",
    "pintor": "Pintor",
    "maestro pintor": "Pintor",
    "trazador": "Trazador",
    "capataz": "Capataz",
    "operador": "Operador",
    "jefe de obra": "Jefe de obra",
}
CORRECCIONES = {"maeastro": "maestro", "maestr ": "maestro "}

TIPOS = {
    "dia_unidad": "Días por unidad (rendimiento de análisis de precios)",
    "hora_unidad": "Horas por unidad",
    "unidad_dia": "Unidades por día (rendimiento diario)",
    "dias_total": "Días totales de la partida",
    "horas_total": "Horas-hombre totales de la partida",
}

# Palabras que identifican cada columna en una tabla. El orden importa:
# se revisan de arriba hacia abajo y gana la primera que coincide.
CAMPOS = {
    "hh": ["hh", "h h", "horas hombre", "hora hombre", "total hh", "hh totales"],
    "trabajadores": ["trabajadores", "dotacion", "n trabajadores", "nro trabajadores",
                     "cantidad trabajadores", "cant trabajadores", "personas", "cuadrilla", "n personas"],
    "rendimiento": ["rendimiento", "rend"],
    "duracion": ["duracion", "dias", "plazo", "dias totales", "duracion dias", "tiempo", "jornadas", "jornada"],
    "especialidad": ["especialidad", "cargo", "oficio", "trabajador", "recurso", "mano de obra",
                     "personal", "categoria"],
    "precio": ["precio unitario", "valor unitario", "costo unitario", "p unitario", "pu", "p u",
               "precio", "valor", "costo unitario directo"],
    "cantidad": ["cantidad", "cant", "cubicacion", "metrado", "qty"],
    "unidad": ["unidad", "unid", "u", "ud", "und", "un", "um"],
    "partida": ["designacion", "descripcion", "partida", "actividad", "detalle", "nombre",
                "glosa", "tarea", "item descripcion", "descripcion partida", "trabajo", "faena"],
    "item": ["item", "n", "no", "nro", "cod", "codigo", "numero"],
}
CAMPOS_TABLA = {
    "partida": "Partida o actividad",
    "item": "Ítem o código",
    "unidad": "Unidad",
    "cantidad": "Cantidad",
    "especialidad": "Especialidad o trabajador",
    "trabajadores": "Número de trabajadores",
    "dato": "Dato de mano de obra (rendimiento, días u horas)",
}
NO_ES_TRABAJADOR = ["leyes sociales", "ley social", "herramientas menores", "imposiciones",
                    "beneficios", "subtotal", "total", "desgaste", "seguro", "epp", "elementos de proteccion"]
SECCIONES_OTRAS = ["material", "maquina", "equipo", "herramienta", "subcontrat", "transporte",
                   "otros", "gastos", "insumo"]
RE_CODIGO = re.compile(r"^\d+(\.\d+)*\.?$")


# --------------------------------------------------------------------------
# Utilidades
# --------------------------------------------------------------------------
def sin_tildes(texto):
    texto = unicodedata.normalize("NFKD", str(texto))
    return "".join(c for c in texto if not unicodedata.combining(c))


def clave(texto):
    texto = re.sub(r"[^\w\s/]", " ", sin_tildes(texto).lower())
    return re.sub(r"\s+", " ", texto).strip()


def numero(valor):
    if valor is None or isinstance(valor, bool):
        return np.nan
    if isinstance(valor, (int, float, np.number)):
        return float(valor) if np.isfinite(valor) else np.nan
    texto = re.sub(r"[\s$]", "", str(valor))
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?", texto) or re.fullmatch(r"-?\d+,\d+", texto):
        texto = texto.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", texto):
        texto = texto.replace(",", "")
    try:
        return float(texto)
    except ValueError:
        return np.nan


def codigo(valor):
    """Devuelve el código de ítem como texto ('2.3.1') o None."""
    if isinstance(valor, (datetime.datetime, datetime.date)):
        # Excel suele convertir ítems como "2.1" en fechas (2 de enero).
        return f"{valor.day}.{valor.month}"
    if isinstance(valor, (int, float)) and not isinstance(valor, bool) and np.isfinite(valor):
        return str(int(valor)) if float(valor).is_integer() else str(valor)
    if isinstance(valor, str) and RE_CODIGO.fullmatch(valor.strip()):
        return valor.strip().rstrip(".")
    return None


def orden_codigo(item):
    partes = re.findall(r"\d+", str(item))
    return tuple(int(p) for p in partes) if partes else (10**9,)


def separar_trabajador(descripcion):
    """'Maestro carpintero (2)' -> ('Maestro carpintero', 2)."""
    texto = str(descripcion).strip()
    cantidad = re.search(r"\(\s*(\d+)\s*\)", texto) or re.match(r"^(\d+)\s+(?=\D)", texto)
    trabajadores = int(cantidad.group(1)) if cantidad else 1
    base = re.sub(r"\(.*?\)", "", texto)
    base = clave(re.sub(r"^\d+\s+", "", base))
    for malo, bueno in CORRECCIONES.items():
        base = base.replace(malo, bueno)
    singular = re.sub(r"(es|s)$", "", base) if base not in ESPECIALIDADES else base
    for candidato in (base, singular, base.rstrip("s")):
        if candidato in ESPECIALIDADES:
            return ESPECIALIDADES[candidato], trabajadores
    nombre = base[:1].upper() + base[1:] if base else "Sin especificar"
    return nombre, trabajadores


def separar_cuadrilla(texto):
    """'1 maestro + 2 jornales' -> [('Maestro …', 1), ('Jornal', 2)]."""
    partes = re.findall(r"(\d+)\s*([A-Za-zÁÉÍÓÚáéíóúÑñ][^+,;/\d]*)", str(texto))
    if len(partes) >= 2:
        return [(separar_trabajador(nombre)[0], int(n)) for n, nombre in partes]
    return [separar_trabajador(texto)]


def tipo_columna(texto):
    k = clave(texto)
    if not k or len(k) > 40:
        return None
    if "recurso" in k:
        return "especialidad"
    for campo, palabras in CAMPOS.items():
        for palabra in palabras:
            if k == palabra or (len(palabra) > 3 and re.search(rf"\b{re.escape(palabra)}\b", k)):
                return campo
    return None


def tipo_por_unidad(unidad):
    k = clave(unidad or "")
    if "/" in k and ("dia" in k.split("/")[-1] or "jor" in k.split("/")[-1]):
        return "unidad_dia"
    if "hh" in k or "hora" in k or k in ("h", "hr", "hrs"):
        return "hora_unidad"
    return "dia_unidad"


# --------------------------------------------------------------------------
# Lectura del archivo (cualquier hoja de cálculo)
# --------------------------------------------------------------------------
def limpiar(valor):
    if isinstance(valor, str):
        valor = valor.strip()
        return valor or None
    if isinstance(valor, float) and not np.isfinite(valor):
        return None
    return valor


def leer_hojas(contenido, nombre):
    extension = nombre.lower().rsplit(".", 1)[-1]
    hojas = {}
    if extension in ("csv", "txt"):
        for codificacion in ("utf-8-sig", "latin-1"):
            try:
                texto = contenido.decode(codificacion)
                break
            except UnicodeDecodeError:
                continue
        muestra = "\n".join(texto.splitlines()[:200])
        try:
            dialecto = csv.Sniffer().sniff(muestra, delimiters="\t;,|")
            separador = dialecto.delimiter
        except csv.Error:
            conteos = {s: muestra.count(s) for s in ("\t", ";", ",", "|")}
            separador = max(conteos, key=conteos.get)
        # csv.reader acepta filas de distinto largo (títulos, filas de grupo, totales…)
        hojas[nombre] = [fila for fila in csv.reader(StringIO(texto), delimiter=separador)]
    elif extension in ("xls", "ods"):
        motor = "xlrd" if extension == "xls" else "odf"
        for titulo, tabla in pd.read_excel(BytesIO(contenido), sheet_name=None, header=None,
                                           engine=motor).items():
            hojas[str(titulo)] = tabla.values.tolist()
    else:
        libro = openpyxl.load_workbook(BytesIO(contenido), read_only=True, data_only=True)
        try:
            for hoja in libro.worksheets:
                hojas[hoja.title] = [list(f) for f in hoja.iter_rows(max_row=20000, values_only=True)]
        finally:
            libro.close()
    resultado = {}
    for titulo, filas in hojas.items():
        filas = [[limpiar(c) for c in f] for f in filas]
        while filas and not any(c is not None for c in filas[-1]):
            filas.pop()
        if filas:
            ancho = max(len(f) for f in filas)
            resultado[titulo] = [f + [None] * (ancho - len(f)) for f in filas]
    return resultado


def buscar_encabezado(filas, maximo=80):
    """Fila con más nombres de columna reconocibles. Devuelve (índice, {campo: columna})."""
    mejor, mejor_mapa = None, {}
    for i, fila in enumerate(filas[:maximo]):
        mapa = {}
        for j, celda in enumerate(fila):
            if isinstance(celda, str):
                campo = tipo_columna(celda)
                if campo and campo not in mapa:
                    mapa[campo] = j
        if len(mapa) > len(mejor_mapa) and ("partida" in mapa or "item" in mapa):
            mejor, mejor_mapa = i, mapa
    return mejor, mejor_mapa


def leer_resumen(hojas):
    """Busca la hoja de presupuesto (ítem, designación, unidad, cantidad)."""
    mejor = ({}, {}, {})
    for titulo, filas in hojas.items():
        fila_enc, mapa = buscar_encabezado(filas)
        if fila_enc is None or not {"item", "partida", "cantidad"} <= set(mapa):
            continue
        if {"rendimiento", "hh", "duracion"} & set(mapa):
            continue
        if any(isinstance(c, str) and "mano de obra" in clave(c) for f in filas[:300] for c in f):
            continue
        capitulos, grupos, partidas = {}, {}, {}
        for fila in filas[fila_enc + 1:]:
            item = codigo(fila[mapa["item"]])
            texto = fila[mapa["partida"]]
            if item is None or not isinstance(texto, str):
                continue
            cantidad = numero(fila[mapa["cantidad"]])
            unidad = fila[mapa["unidad"]] if "unidad" in mapa else None
            if np.isfinite(cantidad) and (unidad or "unidad" not in mapa):
                partidas[item] = {"Partida": texto, "Unidad": str(unidad or ""), "Cantidad": cantidad}
            elif "." in item:
                grupos[item] = texto
            else:
                capitulos[item] = texto
        if len(partidas) > len(mejor[2]):
            mejor = (capitulos, grupos, partidas)
    return mejor


def analizar_apu(titulo, filas):
    """Hoja con análisis de precios unitarios: busca la sección de mano de obra."""
    texto_hoja = " ".join(clave(c) for f in filas for c in f if isinstance(c, str))
    if "mano de obra" not in texto_hoja and "mano obra" not in texto_hoja:
        return [], []
    partidas, mano_obra = [], []
    actual, seccion, columnas, encabezado_partida = None, None, None, None
    for fila in filas:
        textos = {j: clave(c) for j, c in enumerate(fila) if isinstance(c, str)}
        valores = [c for c in fila if c is not None]
        if not valores:
            continue

        # Encabezado tipo "ITEM | ACTIVIDAD | UNIDAD | CANTIDAD" seguido de la partida.
        if encabezado_partida is not None:
            m = encabezado_partida
            item = codigo(fila[m["item"]]) if "item" in m else None
            if "item" in m and isinstance(fila[m["item"]], (datetime.datetime, datetime.date)) and codigo(titulo):
                item = codigo(titulo)  # el nombre de la hoja es más confiable que una fecha
            nombre = fila[m["partida"]] if "partida" in m else None
            encabezado_partida = None
            if item or nombre:
                actual = {"Item": item or titulo, "Partida": str(nombre or titulo),
                          "Unidad": str(fila[m["unidad"]] or "") if "unidad" in m else "",
                          "Cantidad": numero(fila[m["cantidad"]]) if "cantidad" in m else np.nan}
                partidas.append(actual)
                seccion = None
                continue
        if seccion != "mo":
            mapa = {}
            for j, t in textos.items():
                campo = tipo_columna(t)
                if campo and campo not in mapa:
                    mapa[campo] = j
            if "item" in mapa and "partida" in mapa and ("cantidad" in mapa or "unidad" in mapa) \
                    and "rendimiento" not in mapa:
                encabezado_partida = mapa
                continue

        # Fin de sección: fila de subtotal o total (no un encabezado con columna "Total").
        primeros = list(textos.values())
        if primeros and len(primeros) <= 3 and any(t.startswith(("subtotal", "total", "sub total")) for t in primeros):
            seccion = None
            continue
        # Títulos de sección.
        cortos = [t for t in textos.values() if len(t) < 70]
        if any("mano de obra" in t or "mano obra" in t for t in cortos) and len(valores) <= 3:
            seccion, columnas = "mo", None
            continue
        if len(valores) <= 2 and any(any(p in t for p in SECCIONES_OTRAS) for t in cortos) \
                and not any(isinstance(v, (int, float)) for v in valores):
            seccion = "otra"
            continue

        # Partida escrita en una sola fila (código, nombre, unidad, cantidad).
        if seccion is None:
            cods = [codigo(c) for c in fila if isinstance(c, str)]
            cods = [c for c in cods if c and "." in c]
            nombres = [c for c in fila if isinstance(c, str) and len(c) > 3 and not codigo(c)]
            nums = [numero(c) for c in fila if isinstance(c, (int, float))]
            if cods and nombres and nums:
                actual = {"Item": cods[0], "Partida": nombres[0], "Unidad": "",
                          "Cantidad": nums[0]}
                cortos_u = [c for c in fila if isinstance(c, str) and len(c) <= 6 and not codigo(c)]
                actual["Unidad"] = cortos_u[0] if cortos_u else ""
                partidas.append(actual)
                continue

        if seccion != "mo":
            continue
        # Encabezado de la tabla de mano de obra.
        if any(t.startswith("rend") or t.startswith("descrip") or t in ("unidad", "unid") for t in textos.values()):
            columnas = {}
            for j, t in textos.items():
                if t.startswith("descrip") or "recurso" in t or t in ("nombre", "cargo", "designacion"):
                    columnas.setdefault("desc", j)
                elif t.startswith("rend") or t.startswith("cant"):
                    columnas.setdefault("rend", j)
                elif t.startswith("unid") or t in ("u", "un", "ud"):
                    columnas.setdefault("unidad", j)
            continue
        # Fila de un trabajador.
        if columnas and "desc" in columnas:
            descripcion, j_desc = fila[columnas["desc"]], columnas["desc"]
        else:
            descripcion, j_desc = None, -1
            for j, c in enumerate(fila):
                if isinstance(c, str) and re.search(r"[A-Za-zÁ-ú]{3}", c) \
                        and not re.fullmatch(r"[A-Za-z]{1,5}[-\s]?\d*", c):
                    descripcion, j_desc = c, j
                    break
        if not isinstance(descripcion, str) or any(p in clave(descripcion) for p in NO_ES_TRABAJADOR):
            continue
        if columnas and "rend" in columnas:
            rendimiento = numero(fila[columnas["rend"]])
        else:
            rendimiento = next((numero(c) for c in fila[j_desc + 1:]
                                if np.isfinite(numero(c)) and numero(c) > 0), np.nan)
        if not np.isfinite(rendimiento) or rendimiento <= 0:
            continue
        if columnas and "unidad" in columnas:
            unidad = fila[columnas["unidad"]]
        else:
            unidad = next((c for c in fila[j_desc + 1:] if isinstance(c, str) and len(c) <= 10), "")
        especialidad, trabajadores = separar_trabajador(descripcion)
        if actual is None:
            actual = {"Item": codigo(titulo) or titulo, "Partida": titulo, "Unidad": "", "Cantidad": np.nan}
            partidas.append(actual)
        mano_obra.append({
            "Item": actual["Item"], "Especialidad": especialidad, "Trabajadores": trabajadores,
            "Valor": rendimiento, "Tipo": tipo_por_unidad(unidad),
            "Descripción original": descripcion.strip(),
        })
    return partidas, mano_obra


def tipo_por_columna(encabezado, valores):
    k = clave(encabezado)
    if "hh" in k or "hora" in k:
        return "hora_unidad"
    if "diari" in k or "por dia" in k or re.search(r"/\s*(dia|jor|d)\b", k):
        return "unidad_dia"
    if re.search(r"\b(dia|dias|jor)\s*/", k):
        return "dia_unidad"
    validos = [v for v in valores if np.isfinite(v) and v > 0]
    return "unidad_dia" if validos and np.median(validos) > 1 else "dia_unidad"


def analizar_tabla(titulo, filas, fila_enc, mapa, tipo=None, contador=None):
    """Tabla simple: una fila por partida (o por partida y trabajador)."""
    contador = contador if contador is not None else [0]
    encabezado = filas[fila_enc]
    col_dato, tipo_dato = None, tipo
    if tipo is None:
        if "hh" in mapa:
            col_dato, tipo_dato = mapa["hh"], "horas_total"
        elif "duracion" in mapa:
            col_dato, tipo_dato = mapa["duracion"], "dias_total"
        elif "rendimiento" in mapa:
            col_dato = mapa["rendimiento"]
            tipo_dato = tipo_por_columna(encabezado[col_dato] or "",
                                         [numero(f[col_dato]) for f in filas[fila_enc + 1:]])
    else:
        col_dato = mapa.get("dato")

    def celda(fila, campo):
        return fila[mapa[campo]] if campo in mapa and mapa[campo] is not None else None

    partidas, mano_obra = {}, []
    capitulo, grupo = ("General" if titulo.lower().endswith((".csv", ".txt")) else titulo), ""
    for fila in filas[fila_enc + 1:]:
        nombre = celda(fila, "partida")
        item = codigo(celda(fila, "item"))
        dato = numero(fila[col_dato]) if col_dato is not None else np.nan
        cantidad = numero(celda(fila, "cantidad"))
        if not isinstance(nombre, str) or not re.search(r"[A-Za-zÁ-ú]", nombre):
            continue
        if any(p in clave(nombre) for p in ("subtotal", "total ")) or clave(nombre) == "total":
            continue
        if not np.isfinite(dato) and not np.isfinite(cantidad):
            # Fila de título: capítulo o grupo.
            if item and "." in item:
                grupo = nombre
            else:
                capitulo, grupo = (f"{item}. {nombre}" if item else nombre), ""
            continue
        if item is None:
            contador[0] += 1
            item = f"{contador[0]}"
        if item not in partidas:
            partidas[item] = {"Item": item, "Partida": nombre.strip(), "Unidad": str(celda(fila, "unidad") or ""),
                              "Cantidad": cantidad, "Capítulo": capitulo, "Grupo": grupo}
        if not np.isfinite(dato) or dato <= 0:
            continue
        especialidad_txt = celda(fila, "especialidad")
        n_col = numero(celda(fila, "trabajadores"))
        if not np.isfinite(n_col) and isinstance(celda(fila, "trabajadores"), str) and especialidad_txt is None:
            especialidad_txt = celda(fila, "trabajadores")  # p. ej. "1 maestro + 2 jornales"
        if isinstance(especialidad_txt, str):
            cuadrilla = separar_cuadrilla(especialidad_txt)
        else:
            cuadrilla = [("Sin especificar", 1)]
        if len(cuadrilla) == 1 and np.isfinite(n_col) and n_col > 0:
            cuadrilla = [(cuadrilla[0][0], int(round(n_col)))]
        total_n = sum(n for _, n in cuadrilla)
        for especialidad, n in cuadrilla:
            valor = dato * n / total_n if tipo_dato == "horas_total" else dato
            mano_obra.append({
                "Item": item, "Especialidad": especialidad, "Trabajadores": n, "Valor": valor,
                "Tipo": tipo_dato, "Descripción original": str(especialidad_txt or ""),
            })
    return list(partidas.values()), mano_obra


def armar(partidas, mano_obra, resumen=None):
    capitulos, grupos, items = resumen or ({}, {}, {})
    tabla = pd.DataFrame(partidas, columns=["Item", "Partida", "Unidad", "Cantidad", "Capítulo", "Grupo"])
    if items:
        faltantes = [{"Item": k, **v} for k, v in items.items() if k not in set(tabla["Item"])]
        tabla = pd.concat([tabla, pd.DataFrame(faltantes)], ignore_index=True)
        cant = tabla["Item"].map(lambda k: items.get(k, {}).get("Cantidad", np.nan))
        tabla["Cantidad"] = cant.where(cant.notna(), tabla["Cantidad"])
    tabla = tabla.drop_duplicates("Item")
    tabla["Partida"] = tabla["Partida"].fillna(tabla["Item"]).astype(str).str.strip()
    tabla["Unidad"] = tabla["Unidad"].fillna("").astype(str)
    tabla["Cantidad"] = pd.to_numeric(tabla["Cantidad"], errors="coerce").astype(float)
    if capitulos or grupos:
        def cap(item):
            partes = str(item).split(".")
            return f"{partes[0]}. {capitulos.get(partes[0], '')}".strip()
        def grp(item):
            partes = str(item).split(".")
            return grupos.get(".".join(partes[:-1]), "") if len(partes) > 2 else ""
        tabla["Capítulo"] = tabla["Item"].map(cap)
        tabla["Grupo"] = tabla["Item"].map(grp)
    tabla["Capítulo"] = tabla["Capítulo"].fillna("General").replace("", "General").astype(str)
    tabla["Grupo"] = tabla["Grupo"].fillna("").astype(str)
    tabla = tabla.assign(_o=tabla["Item"].map(orden_codigo)).sort_values("_o", kind="stable").drop(columns="_o")
    mano = pd.DataFrame(mano_obra, columns=["Item", "Especialidad", "Trabajadores", "Valor", "Tipo",
                                            "Descripción original"])
    return tabla.reset_index(drop=True), mano


@st.cache_data(show_spinner="Leyendo el archivo…")
def leer_archivo(contenido, nombre):
    hojas = leer_hojas(contenido, nombre)
    if not hojas:
        raise ValueError("El archivo está vacío.")
    try:
        resumen = leer_resumen(hojas)
    except Exception:
        resumen = ({}, {}, {})
    partidas_apu, mo_apu, hojas_apu = [], [], 0
    partidas_tab, mo_tab, hojas_tab, contador = [], [], [], [0]
    sugerencia, mejor = None, -1
    for titulo, filas in hojas.items():
        if "gastos generales" in clave(titulo):
            continue  # personal de gastos generales: no es mano de obra de partidas
        fila_enc, mapa = buscar_encabezado(filas)
        if fila_enc is not None and len(mapa) > mejor:
            sugerencia, mejor = {"hoja": titulo, "fila": fila_enc, "mapa": mapa}, len(mapa)
        if fila_enc is not None and "partida" in mapa and {"hh", "duracion", "rendimiento", "especialidad"} & set(mapa):
            try:
                p, m = analizar_tabla(titulo, filas, fila_enc, mapa, contador=contador)
            except Exception:
                p, m = [], []
            if m:
                hojas_tab.append(titulo)
                partidas_tab += p
                mo_tab += m
                continue
        try:
            p, m = analizar_apu(titulo, filas)
        except Exception:
            continue  # una hoja con un formato inesperado no detiene la lectura
        if m:
            hojas_apu += 1
            partidas_apu += p
            mo_apu += m

    partes = []
    if mo_apu:
        partes.append(f"encontré la sección de mano de obra de los análisis de precios unitarios en {hojas_apu} hoja(s)")
    if mo_tab:
        partes.append(f"leí la tabla de partidas de la(s) hoja(s) {', '.join(hojas_tab[:5])}"
                      + ("…" if len(hojas_tab) > 5 else ""))
    if partes:
        partidas, mano = armar(partidas_apu + partidas_tab, mo_apu + mo_tab, resumen if resumen[2] else None)
        texto = "; ".join(partes)
        metodo = texto[:1].upper() + texto[1:] + (". Las cantidades salen de la hoja de presupuesto." if resumen[2] else ".")
    else:
        partidas, mano, metodo = None, None, None
    return {"hojas": hojas, "partidas": partidas, "mano_obra": mano, "metodo": metodo, "sugerencia": sugerencia}


@st.cache_data(show_spinner="Leyendo las columnas elegidas…")
def leer_manual(contenido, nombre, hoja, fila_enc, mapa, tipo):
    hojas = leer_hojas(contenido, nombre)
    filas = hojas[hoja]
    partidas, mano = analizar_tabla(hoja, filas, fila_enc, dict(mapa), tipo=tipo)
    resumen = leer_resumen(hojas)
    return armar(partidas, mano, resumen if resumen[2] else None)


# --------------------------------------------------------------------------
# Cálculos
# --------------------------------------------------------------------------
def calcular(partidas, mano_obra, modo, holgura, horas_jornada):
    mo = mano_obra.merge(partidas[["Item", "Cantidad"]], on="Item")
    total = mo["Tipo"].isin(["dias_total", "horas_total"])
    cantidad = mo["Cantidad"].where(mo["Cantidad"].notna() & (mo["Cantidad"] > 0), 1.0)
    v, n = mo["Valor"], mo["Trabajadores"].clip(lower=1)
    dias = np.select(
        [mo["Tipo"] == "dia_unidad", mo["Tipo"] == "hora_unidad", mo["Tipo"] == "unidad_dia",
         mo["Tipo"] == "dias_total", mo["Tipo"] == "horas_total"],
        [cantidad * v, cantidad * v / horas_jornada, cantidad / v, v, v / horas_jornada / n],
        default=np.nan,
    )
    mo["Días cuadrilla"] = dias
    mo["Días-hombre"] = mo["Días cuadrilla"] * n
    mo["Tipo de dato"] = mo["Tipo"].map(TIPOS)
    del total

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
    resultado["Especialidades"] = resultado["especialidades"].fillna("Sin mano de obra")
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


def seleccion_manual(contenido, nombre, lectura):
    hojas = lectura["hojas"]
    sugerencia = lectura["sugerencia"] or {"hoja": next(iter(hojas)), "fila": 0, "mapa": {}}
    with st.container(border=True):
        st.markdown("**Indica dónde están los datos**")
        titulos = list(hojas)
        hoja = st.selectbox("Hoja", titulos, index=titulos.index(sugerencia["hoja"]))
        filas = hojas[hoja]
        propia = sugerencia["hoja"] == hoja
        fila_enc = st.number_input(
            "Fila donde están los nombres de las columnas", 1, len(filas),
            (sugerencia["fila"] + 1) if propia else 1,
        ) - 1
        vista = pd.DataFrame(filas[fila_enc:fila_enc + 12]).astype(str).replace({"None": ""})
        st.dataframe(vista, hide_index=True, height=250)

        encabezado = filas[fila_enc]
        opciones = ["—"] + [f"{j + 1}: {c if c is not None else '(sin nombre)'}" for j, c in enumerate(encabezado)]
        auto = sugerencia["mapa"] if propia and sugerencia["fila"] == fila_enc else {}
        auto = dict(auto)
        for campo in ("hh", "duracion", "rendimiento"):
            if campo in auto:
                auto.setdefault("dato", auto[campo])
        mapa = {}
        columnas = st.columns(2)
        for i, (campo, etiqueta) in enumerate(CAMPOS_TABLA.items()):
            indice = auto[campo] + 1 if campo in auto and auto[campo] < len(encabezado) else 0
            eleccion = columnas[i % 2].selectbox(etiqueta, opciones, index=indice, key=f"campo-{campo}")
            mapa[campo] = None if eleccion == "—" else int(eleccion.split(":")[0]) - 1
        tipo_inicial = "horas_total" if "hh" in auto else "dias_total" if "duracion" in auto else "dia_unidad"
        claves = list(TIPOS)
        tipo = st.selectbox("¿Qué significa el dato de mano de obra?", claves,
                            index=claves.index(tipo_inicial), format_func=TIPOS.get)
    if mapa["partida"] is None or mapa["dato"] is None:
        st.info("Elige al menos la columna de **partida** y la del **dato de mano de obra**.")
        return None
    elegido = tuple(sorted((k, v) for k, v in mapa.items() if v is not None))
    return leer_manual(contenido, nombre, hoja, fila_enc, elegido, tipo)


def principal():
    st.title("Duración y mano de obra por partida")

    subido = st.file_uploader(
        "Sube el presupuesto de la obra",
        type=["xlsx", "xlsm", "xls", "ods", "csv"],
        help="Excel (.xlsx, .xlsm, .xls), LibreOffice (.ods) o CSV.",
    )
    if subido is None:
        st.info(
            "**Sube un presupuesto para comenzar.** La app calcula la duración de cada partida, "
            "la mano de obra que necesita y qué especialidades participan."
        )
        st.markdown(
            """
La app intenta reconocer el formato sola. Funciona, por ejemplo, con:
- Presupuestos con **análisis de precios unitarios** que tengan una sección de **mano de obra**, en una hoja por partida o todas en la misma hoja.
- **Tablas simples** con una fila por partida y columnas como partida, cantidad, rendimiento, días, horas-hombre, especialidad o cuadrilla.

Si no logra reconocerlo, te deja **elegir qué columna es cada dato**.
"""
        )
        return
    contenido, nombre = subido.getvalue(), subido.name
    st.caption(f"Archivo analizado: **{nombre}**")

    try:
        lectura = leer_archivo(contenido, nombre)
    except ValueError as error:
        st.error(str(error))
        return
    except Exception:
        st.error("No se pudo abrir el archivo. Comprueba que sea una planilla válida (Excel, ODS o CSV).")
        return

    automatico = lectura["partidas"] is not None
    if automatico:
        st.success(f"Formato reconocido. {lectura['metodo']}")
    else:
        st.warning(
            "No pude reconocer solo dónde está la mano de obra en este archivo. "
            "Indica abajo qué columna corresponde a cada dato."
        )
    manual = st.toggle("Elegir las columnas manualmente", value=not automatico, disabled=not automatico)
    if manual:
        resultado_manual = seleccion_manual(contenido, nombre, lectura)
        if resultado_manual is None:
            return
        partidas, mano_obra = resultado_manual
    else:
        partidas, mano_obra = lectura["partidas"], lectura["mano_obra"]
    if mano_obra.empty:
        st.warning("Leí las partidas, pero ninguna tiene datos de mano de obra. Revisa las columnas elegidas.")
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
        st.write("Cada fila es una cuadrilla dentro de una partida, con el dato tal como venía en el archivo.")
        st.dataframe(
            detalle.merge(resultado[["Item", "Partida"]], on="Item")[
                ["Item", "Partida", "Descripción original", "Especialidad", "Trabajadores",
                 "Valor", "Tipo de dato", "Cantidad", "Días cuadrilla", "Días-hombre", "Horas-hombre"]
            ],
            hide_index=True, width="stretch",
            column_config={"Valor": st.column_config.NumberColumn("Dato original", format="%.4f"),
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
- **Días de cada cuadrilla** según el dato que traiga el archivo:
  - rendimiento en días por unidad → cantidad × rendimiento;
  - rendimiento en horas por unidad → cantidad × rendimiento ÷ horas por jornada;
  - rendimiento en unidades por día → cantidad ÷ rendimiento;
  - días totales → se usan tal cual;
  - horas-hombre totales → horas ÷ horas por jornada ÷ trabajadores.
- **Trabajadores**: el número entre paréntesis («Jornal (2)»), el número delante («2 jornales»), la columna de dotación o cuadrilla, o 1 si no hay dato. Una cuadrilla escrita como «1 maestro + 2 jornales» se separa por especialidad.
- **Duración de la partida**: con cuadrillas en paralelo, los días de la cuadrilla más lenta; una después de otra, la suma. Se divide por el número de cuadrillas y se suma la holgura.
- **Días-hombre** = días de cada cuadrilla × trabajadores, sumado en la partida. **Horas-hombre** = días-hombre × horas por jornada.
- Las partidas sin mano de obra propia (subcontratos, suministros) aparecen con duración 0.
"""
        )


def navegacion():
    st.set_page_config(page_title="Control de obra", page_icon="🏗️", layout="wide")
    paginas = st.navigation([
        st.Page(principal, title="Duración y mano de obra", icon="⏱️", url_path="duracion", default=True),
        st.Page("bim.py", title="BIM Control 5D", icon="🧱", url_path="bim"),
    ])
    paginas.run()


if __name__ == "__main__":
    navegacion()
