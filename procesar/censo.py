"""Prepara los datos del INE por sección censal para toda España, en un archivo por provincia.

Uso:
    python procesar/censo.py CARPETA_SALIDA

Fuentes (INE):
- Atlas de Distribución de Renta de los Hogares (ADRH): población, estructura de edad,
  hogares y renta por sección censal (último año publicado).
- Contornos de las secciones censales (OGC API Features del INE), del mismo año de
  padrón que los datos de renta, para que los códigos de sección coincidan.

Salida, en CARPETA_SALIDA:
- censo_{PP}.parquet: GeoParquet (EPSG:4326) con una fila por sección de la provincia PP.
- censo_indice.json: año de los datos, capa de secciones usada y, por provincia,
  rectángulo (bbox), nº de secciones y población.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import time
from pathlib import Path

import geopandas as gpd
import pandas as pd

import ine

COLUMNAS = ["seccion", "poblacion", "renta_persona", "renta_hogar", "edad_media", "pct_menor_18",
            "pct_65_mas", "tamano_hogar", "pct_unipersonal"]

# --- Padrón por sección, sexo y edad (grupos quinquenales) ----------------------------------
# El INE dejó de publicar esta serie por sección después del padrón a 1-1-2022. Se usa solo
# para los PORCENTAJES de cada sección (sexo y edad), que se aplican a la población del ADRH.
PADRON_URL = "https://www.ine.es/jaxi/files/_px/es/csv_bd/t20/e245/p07/a{ano}/l0/{prov}01.csv_bd"
PROVINCIAS = [f"{i:02d}" for i in range(1, 53)]
GRUPOS = {"15_24": ["15-19", "20-24"], "25_34": ["25-29", "30-34"], "35_44": ["35-39", "40-44"],
          "45_54": ["45-49", "50-54"],
          "55_mas": ["55-59", "60-64", "65-69", "70-74", "75-79", "80-84", "85-89", "90-94", "95-99", "100 y más"]}
MAYORES_15 = [e for g in GRUPOS.values() for e in g]
COLUMNAS_EDAD = (["pct_hombres", "pct_15_mas_hombres", "pct_15_mas_mujeres"]
                 + [f"pct_{s}_{g}" for s in ("hombres", "mujeres") for g in GRUPOS])


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def leer_padron(texto: str) -> pd.DataFrame:
    """Fichero csv_bd del padrón (Sexo, Sección, Edad, Total) → recuentos por sección: columnas
    (sexo, grupo) con 'total' y cada grupo quinquenal."""
    import io
    df = pd.read_csv(io.StringIO(texto), sep="\t", dtype=str)
    df.columns = ["sexo", "seccion", "edad", "valor"]
    df = df[df["seccion"].str.fullmatch(r"\d{10}") & df["sexo"].isin(["Hombres", "Mujeres"])]
    df["valor"] = pd.to_numeric(df["valor"].str.replace(".", "", regex=False), errors="coerce").fillna(0)
    return df.pivot_table(index="seccion", columns=["sexo", "edad"], values="valor", aggfunc="sum", fill_value=0)


def porcentajes_padron(recuentos: pd.DataFrame) -> pd.DataFrame:
    """% de hombres, % de mayores de 15 de cada sexo y % de la población total en cada grupo de edad y sexo."""
    def col(sexo, edades):
        presentes = [(sexo, e) for e in edades if (sexo, e) in recuentos.columns]
        return recuentos[presentes].sum(axis=1) if presentes else 0
    h, m = col("Hombres", ["Total"]), col("Mujeres", ["Total"])
    total = (h + m).replace(0, float("nan"))
    out = pd.DataFrame(index=recuentos.index)
    out["pct_hombres"] = 100 * h / total
    out["pct_15_mas_hombres"] = 100 * col("Hombres", MAYORES_15) / h.replace(0, float("nan"))
    out["pct_15_mas_mujeres"] = 100 * col("Mujeres", MAYORES_15) / m.replace(0, float("nan"))
    for sexo, nombre in (("Hombres", "hombres"), ("Mujeres", "mujeres")):
        for g, edades in GRUPOS.items():
            out[f"pct_{nombre}_{g}"] = 100 * col(sexo, edades) / total
    out["poblacion_padron"] = h + m
    return out


def descargar_padron_espana() -> tuple[pd.DataFrame, pd.DataFrame, int]:
    """Recuentos del padrón por sección (todas las provincias) del último año publicado."""
    import red
    ano = None
    for a in range(dt.date.today().year, 2020, -1):
        r = red.get(PADRON_URL.format(ano=a, prov="28"), headers=ine.HEADERS, timeout=300)
        if r.status_code == 200 and len(r.content) > 1000:
            ano = a
            break
    if ano is None:
        raise RuntimeError("No se encuentra ningún año del padrón por sección, sexo y edad")
    partes = []
    for prov in PROVINCIAS:
        r = red.get(PADRON_URL.format(ano=ano, prov=prov), headers=ine.HEADERS, timeout=300)
        if r.status_code != 200 or len(r.content) < 1000:
            log(f"  padrón {ano} provincia {prov}: sin datos (HTTP {r.status_code})")
            continue
        partes.append(leer_padron(r.content.decode("utf-8-sig", "replace")))
    recuentos = pd.concat(partes).fillna(0)
    log(f"Padrón {ano}: {len(recuentos):,} secciones con sexo y edad")
    return recuentos, ano


def anadir_sexo_edad(gdf: pd.DataFrame, recuentos: pd.DataFrame) -> pd.DataFrame:
    """Añade los % de sexo y edad. Secciones nuevas (sin padrón con ese código): % de su municipio
    y, si tampoco, de su provincia. La columna 'origen_edad' indica de dónde sale cada fila."""
    por_seccion = porcentajes_padron(recuentos)
    municipios = porcentajes_padron(recuentos.groupby(recuentos.index.str[:5]).sum())
    provincias = porcentajes_padron(recuentos.groupby(recuentos.index.str[:2]).sum())
    out = gdf.merge(por_seccion[COLUMNAS_EDAD], left_on="seccion", right_index=True, how="left")
    out["origen_edad"] = out["pct_hombres"].notna().map({True: "seccion", False: None})
    for nivel, tabla, clave in (("municipio", municipios, out["seccion"].str[:5]), ("provincia", provincias, out["seccion"].str[:2])):
        faltan = out["origen_edad"].isna()
        if not faltan.any():
            break
        relleno = tabla[COLUMNAS_EDAD].reindex(clave[faltan]).set_axis(out.index[faltan])
        ok = relleno["pct_hombres"].notna()
        out.loc[relleno.index[ok], COLUMNAS_EDAD] = relleno[ok].values
        out.loc[relleno.index[ok], "origen_edad"] = nivel
    return out


def hay_datos_nuevos(anyo_renta_actual: int, anyo_padron_actual: int) -> tuple[bool, bool]:
    """¿Ha publicado el INE un año del ADRH o del padrón por sección posterior al que usamos?
    Para el ADRH basta con leer una tabla (la primera de renta por sección)."""
    import red
    tablas = ine.tablas_adrh()
    renta = tablas[tablas["tipo"] == "renta"].sort_values("Id")
    df = ine.descargar_adrh(int(renta["Id"].iloc[0]))
    nuevo_adrh = max(df.attrs.get("anyos", {"x": 0}).values()) > (anyo_renta_actual or 0)
    siguiente = (anyo_padron_actual or 0) + 1
    r = red.get(PADRON_URL.format(ano=siguiente, prov="28"), headers=ine.HEADERS, timeout=300)
    nuevo_padron = bool(anyo_padron_actual) and r.status_code == 200 and len(r.content) > 1000
    return nuevo_adrh, nuevo_padron


def descargar_adrh_espana() -> tuple[pd.DataFrame, dict]:
    """Todas las tablas ADRH por sección (renta y demografía de cada provincia), unidas."""
    tablas = ine.tablas_adrh().sort_values("Id", ascending=False)
    log(f"{len(tablas)} tablas ADRH a nivel de sección")
    por_tipo: dict[str, list[pd.DataFrame]] = {"renta": [], "demografia": []}
    anyos: dict[str, int] = {}
    vistas: set[tuple[str, str]] = set()  # (provincia, tipo): nos quedamos con la tabla más reciente
    for i, t in enumerate(tablas.itertuples(), 1):
        df = ine.descargar_adrh(int(t.Id))
        if df.empty:
            log(f"  tabla {t.Id}: vacía, se ignora")
            continue
        provincias = set(df["seccion"].str[:2])
        clave = (min(provincias), t.tipo)
        if clave in vistas:
            log(f"  tabla {t.Id}: duplicada para provincia {clave[0]} ({t.tipo}), se ignora")
            continue
        vistas.add(clave)
        por_tipo[t.tipo].append(df)
        for k, v in df.attrs.get("anyos", {}).items():
            anyos[k] = max(anyos.get(k, 0), v)
        log(f"  {i}/{len(tablas)} tabla {t.Id} ({t.tipo}) provincia {clave[0]}: {len(df)} secciones")
    renta = pd.concat(por_tipo["renta"], ignore_index=True).drop_duplicates("seccion")
    demo = pd.concat(por_tipo["demografia"], ignore_index=True).drop_duplicates("seccion")
    datos = renta.merge(demo, on="seccion", how="outer", suffixes=("", "_dup"))
    datos = datos[[c for c in datos.columns if not c.endswith("_dup")]]
    return datos, anyos


# España (con Canarias, Baleares, Ceuta y Melilla) en cuadrados de 1° × 1°: el INE no
# aguanta una única petición con todas las secciones, pero sí peticiones por zona.
EXTENSION = (-18.5, 27.5, 4.5, 44.0)
LADO = 1.0


def descargar_contornos(coleccion: str, extension=EXTENSION, lado=LADO, rondas: int = 3) -> gpd.GeoDataFrame:
    import math
    x0, y0, x1, y1 = extension
    celdas = [(x0 + i * lado, y0 + j * lado, x0 + (i + 1) * lado, y0 + (j + 1) * lado)
              for i in range(math.ceil((x1 - x0) / lado)) for j in range(math.ceil((y1 - y0) / lado))]
    partes, pendientes = [], celdas
    for ronda in range(1, rondas + 1):
        fallidas = []
        for k, c in enumerate(pendientes, 1):
            try:
                g = ine.secciones_en_bbox(coleccion, c, limite=500, vacio_ok=True)
            except Exception as e:  # noqa: BLE001
                log(f"  celda {c}: {e}")
                fallidas.append(c)
                continue
            if len(g):
                partes.append(g)
            if k % 50 == 0:
                log(f"  ronda {ronda}: {k}/{len(pendientes)} celdas, {sum(len(p) for p in partes):,} secciones (con repetidas)")
        if not fallidas:
            break
        log(f"  {len(fallidas)} celdas fallidas; se reintentan tras una pausa")
        time.sleep(60)
        pendientes = fallidas
    else:
        sys.exit(f"No se pudieron descargar {len(fallidas)} celdas de secciones del INE")
    # una sección que cruza el borde de una celda aparece en las dos: nos quedamos con una
    return gpd.GeoDataFrame(pd.concat(partes, ignore_index=True), crs="EPSG:4326").drop_duplicates("seccion")


def main(carpeta: str) -> None:
    salida = Path(carpeta)
    salida.mkdir(parents=True, exist_ok=True)

    log("Descargando Atlas de Renta (ADRH) de todas las provincias…")
    datos, anyos = descargar_adrh_espana()
    anyo_renta = max(anyos.values())
    log(f"ADRH: {len(datos):,} secciones, años por indicador {anyos}")

    log("Descargando contornos de secciones censales…")
    colecciones = ine.listar_colecciones()
    coleccion = ine.elegir_coleccion(colecciones, anyo_renta + 1)  # padrón a 1 de enero del año siguiente
    log(f"Capa elegida: {coleccion} (de {len(colecciones)} disponibles)")
    secciones = descargar_contornos(coleccion)
    log(f"Contornos: {len(secciones):,} secciones")

    gdf = secciones.merge(datos[[c for c in COLUMNAS if c in datos.columns]], on="seccion", how="left")
    cobertura = gdf["poblacion"].notna().mean()
    log(f"Secciones con datos del ADRH: {cobertura:.1%}")
    if cobertura < 0.9:
        sys.exit(f"Cobertura demasiado baja ({cobertura:.1%}): capa {coleccion} y ADRH {anyo_renta} no casan.")

    log("Descargando padrón por sección, sexo y edad…")
    recuentos, ano_padron = descargar_padron_espana()
    gdf = anadir_sexo_edad(gdf, recuentos)
    origen = gdf["origen_edad"].value_counts(dropna=False).to_dict()
    log(f"Sexo y edad por sección: {origen}")
    if gdf["origen_edad"].eq("seccion").mean() < 0.8:
        sys.exit(f"Demasiadas secciones sin padrón propio: {origen}")

    gdf["provincia"] = gdf["seccion"].str[:2]
    provincias = {}
    for prov, sub in gdf.groupby("provincia"):
        sub = sub.drop(columns="provincia").reset_index(drop=True)
        sub.to_parquet(salida / f"censo_{prov}.parquet", compression="zstd", index=False)
        provincias[prov] = {
            "bbox": [round(float(v), 6) for v in sub.total_bounds],
            "secciones": int(len(sub)),
            "poblacion": int(sub["poblacion"].fillna(0).sum()),
        }
    indice = {
        "version": dt.date.today().isoformat(),
        "anyo_renta": int(anyo_renta),
        "anyos_indicadores": {k: int(v) for k, v in anyos.items()},
        "capa_secciones": coleccion,
        "anyo_padron_sexo_edad": int(ano_padron),
        "origen_sexo_edad": {str(k): int(v) for k, v in origen.items()},
        "cobertura": round(float(cobertura), 4),
        "fuente": "INE: Atlas de Distribución de Renta de los Hogares y cartografía de secciones censales",
        "provincias": provincias,
    }
    (salida / "censo_indice.json").write_text(json.dumps(indice, ensure_ascii=False, indent=1))
    log(f"Listo: {len(provincias)} provincias, {len(gdf):,} secciones, "
        f"{sum(p['poblacion'] for p in provincias.values()):,} habitantes")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
