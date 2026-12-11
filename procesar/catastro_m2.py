"""m² del local de cada competidor (cadenas, gimnasios y centros deportivos) según el Catastro, para toda España.

La consulta es lenta (unos 13 s por competidor, a ritmo pausado para que el Catastro no bloquee), así que se
hace por tandas en GitHub Actions y de forma incremental: solo se consultan los competidores que aún no
tienen resultado. Prioridad: cadenas, después gimnasios y después centros deportivos.

Uso:
    python procesar/catastro_m2.py pendientes                       # cuántos quedan
    python procesar/catastro_m2.py tanda I N SEGUNDOS SALIDA.parquet  # parte I de N, con límite de tiempo
    python procesar/catastro_m2.py unir TANDA1.parquet …            # añade las tandas a datos/catastro_m2.parquet
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import geopandas as gpd
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import catastro  # noqa: E402

COMPETIDORES = Path("datos/competidores.parquet")
RESULTADO = Path("datos/catastro_m2.parquet")
TIPOS = ["Gimnasio", "Centro deportivo"]  # las cadenas son gimnasios o centros con nombre de cadena
CADENAS = re.compile(r"viva ?gym|basic ?fit|synergym|planet fitness|fitness park|anytime|alta ?fit|dream ?fit|\benjoy\b|"
                     r"metropolitan\b|david lloyd|viding|go ?fit|\bbe ?one\b|forus|\bsupera\b", re.IGNORECASE)
COLUMNAS = ["id", "m2", "fiabilidad", "uso", "motivo", "candidatos", "parcela", "fecha"]


def pendientes() -> gpd.GeoDataFrame:
    comp = gpd.read_parquet(COMPETIDORES)
    comp = comp[comp["tipo"].isin(TIPOS)].copy()
    hechos = set(pd.read_parquet(RESULTADO)["id"]) if RESULTADO.exists() else set()
    comp = comp[~comp["id"].isin(hechos)]
    comp["prioridad"] = [0 if CADENAS.search(f"{n} {m}") else (1 if t == "Gimnasio" else 2)
                         for n, m, t in zip(comp["nombre"].fillna(""), comp["marca"].fillna(""), comp["tipo"])]
    return comp.sort_values(["prioridad", "id"])


def direccion(f) -> str:
    return " ".join(x for x in (f["calle"], f["numero"]) if x)


def tanda(i: int, n: int, segundos: float, salida: str):
    pend = pendientes()
    mia = pend.iloc[i::n]
    print(f"Tanda {i + 1}/{n}: {len(mia)} de {len(pend)} pendientes")
    fin = time.time() + segundos
    filas, fallos = [], 0
    with ThreadPoolExecutor(max_workers=2) as ex:
        it = iter(mia.iterrows())
        en_curso = {}

        def lanzar():
            if time.time() > fin:
                return False
            try:
                _, f = next(it)
            except StopIteration:
                return False
            en_curso[ex.submit(catastro.estimar, f.geometry.x, f.geometry.y, direccion(f))] = f["id"]
            return True

        for _ in range(2):
            lanzar()
        while en_curso:
            fut = next(as_completed(en_curso))
            k = en_curso.pop(fut)
            try:
                r = fut.result()
            except Exception as e:  # noqa: BLE001
                r = {"fiabilidad": "Sin dato", "motivo": f"Catastro no responde: {e}"}
            if str(r.get("motivo", "")).startswith("Catastro no responde"):
                fallos += 1  # no se guarda: se reintentará en la siguiente tanda
            else:
                filas.append({"id": k, **{c: r.get(c) for c in COLUMNAS[1:-1]}, "fecha": dt.date.today().isoformat()})
            if len(filas) % 200 == 0 and filas:
                print(f"  {len(filas)} hechos, {fallos} sin respuesta")
            lanzar()
    df = pd.DataFrame(filas, columns=COLUMNAS)
    df["m2"] = pd.to_numeric(df["m2"], errors="coerce")
    for c in COLUMNAS[2:]:
        df[c] = df[c].fillna("").astype(str)
    df.to_parquet(salida, index=False)
    print(f"Tanda {i + 1}: {len(df)} con resultado, {fallos} sin respuesta del Catastro")


def unir(tandas: list[str]):
    partes = [pd.read_parquet(t) for t in tandas if Path(t).exists()]
    if RESULTADO.exists():
        partes.insert(0, pd.read_parquet(RESULTADO))
    total = pd.concat(partes, ignore_index=True).drop_duplicates("id", keep="last")
    # Reglas actuales también para lo ya guardado (p. ej. edificios enteros enormes → sin dato)
    revisados = [catastro.revisar({k: (None if (isinstance(v, float) and v != v) else v) for k, v in f.items()})
                 for f in total.to_dict("records")]
    total = pd.DataFrame(revisados, columns=COLUMNAS)
    total["m2"] = pd.to_numeric(total["m2"], errors="coerce")
    RESULTADO.parent.mkdir(exist_ok=True)
    total.to_parquet(RESULTADO, index=False, compression="zstd")
    quedan = len(pendientes())
    resumen = {"version": dt.date.today().isoformat(), "con_resultado": int(len(total)),
               "por_fiabilidad": {k: int(v) for k, v in total["fiabilidad"].value_counts().items()}, "pendientes": int(quedan)}
    Path("datos/catastro_m2.json").write_text(json.dumps(resumen, ensure_ascii=False, indent=1))
    print(json.dumps(resumen, ensure_ascii=False))


if __name__ == "__main__":
    accion = sys.argv[1] if len(sys.argv) > 1 else ""
    if accion == "pendientes":
        print(len(pendientes()))
    elif accion == "tanda":
        tanda(int(sys.argv[2]), int(sys.argv[3]), float(sys.argv[4]), sys.argv[5])
    elif accion == "unir":
        unir(sys.argv[2:])
    else:
        raise SystemExit(__doc__)
