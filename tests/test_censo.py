"""Prueba de censo.py con respuestas del INE simuladas (sin internet)."""
import json
import sys
from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely.geometry import box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "procesar"))
import censo  # noqa: E402
import ine  # noqa: E402

RENTA = """Municipios;Distritos;Secciones;Indicadores de renta media y mediana;Periodo;Total
47186 Valladolid;4718601 Valladolid distrito 01;4718601001 Valladolid sección 01001;Renta neta media por persona;2024;18.250
47186 Valladolid;4718601 Valladolid distrito 01;4718601002 Valladolid sección 01002;Renta neta media por persona;2024;12.000
28079 Madrid;2807901 Madrid distrito 01;2807901001 Madrid sección 01001;Renta neta media por persona;2024;25.000
"""
DEMO = """Municipios;Distritos;Secciones;Indicadores demográficos;Periodo;Total
47186 Valladolid;4718601 Valladolid distrito 01;4718601001 Valladolid sección 01001;Población;2024;1.000
47186 Valladolid;4718601 Valladolid distrito 01;4718601002 Valladolid sección 01002;Población;2024;3.000
28079 Madrid;2807901 Madrid distrito 01;2807901001 Madrid sección 01001;Población;2024;2.000
"""


def test_censo(tmp_path, monkeypatch):
    monkeypatch.setattr(ine, "tablas_adrh", lambda: pd.DataFrame({"Id": [2, 1], "Nombre": ["r", "d"], "tipo": ["renta", "demografia"]}))
    monkeypatch.setattr(ine, "descargar_adrh", lambda i: ine.parsear_adrh(ine._leer_csv_ine((RENTA if i == 2 else DEMO).encode())))
    monkeypatch.setattr(ine, "listar_colecciones", lambda: [{"id": "x:S25", "titulo": "Secciones_2025"}, {"id": "x:S26", "titulo": "Secciones_2026"}])
    elegidas = []

    def secciones(coleccion, bbox, progreso=None, limite=1000, vacio_ok=False):
        elegidas.append(coleccion)
        if not (bbox[0] <= -4.7 <= bbox[2] and bbox[1] <= 41.65 <= bbox[3]) and not (bbox[0] <= -3.7 <= bbox[2] and bbox[1] <= 40.41 <= bbox[3]):
            return gpd.GeoDataFrame({"seccion": []}, geometry=[], crs="EPSG:4326")
        return gpd.GeoDataFrame({"seccion": ["4718601001", "4718601002", "2807901001"]},
                                geometry=[box(-4.73, 41.65, -4.72, 41.66), box(-4.72, 41.65, -4.71, 41.66), box(-3.71, 40.41, -3.70, 40.42)],
                                crs="EPSG:4326")
    monkeypatch.setattr(ine, "secciones_en_bbox", secciones)
    pad = PADRON + "Hombres\t4718601002\tTotal\t10\nMujeres\t4718601002\tTotal\t10\nHombres\t2807901001\tTotal\t1000\nHombres\t2807901001\t40-44\t1000\nMujeres\t2807901001\tTotal\t1000\nMujeres\t2807901001\t40-44\t1000\n"
    monkeypatch.setattr(censo, "descargar_padron_espana", lambda: (censo.leer_padron(pad), 2022))
    censo.main(str(tmp_path))
    assert set(elegidas) == {"x:S25"}  # capa del padrón siguiente al año de renta (2024 → 2025)
    indice = json.loads((tmp_path / "censo_indice.json").read_text())
    assert indice["anyo_renta"] == 2024 and set(indice["provincias"]) == {"47", "28"}
    assert indice["provincias"]["47"]["poblacion"] == 4000
    va = gpd.read_parquet(tmp_path / "censo_47.parquet")
    assert va.crs.to_epsg() == 4326 and set(va["seccion"]) == {"4718601001", "4718601002"}
    assert va.set_index("seccion").loc["4718601001", "renta_persona"] == 18250
    assert va.set_index("seccion").loc["4718601001", "pct_hombres"] == 40 and indice["anyo_padron_sexo_edad"] == 2022


PADRON = """Sexo\tSección\tEdad (grupos quinquenales)\tTotal
Ambos Sexos\tTOTAL\tTotal\t9.999
Hombres\t4718601001\tTotal\t400
Hombres\t4718601001\t10-14\t40
Hombres\t4718601001\t15-19\t60
Hombres\t4718601001\t30-34\t100
Hombres\t4718601001\t60-64\t200
Mujeres\t4718601001\tTotal\t600
Mujeres\t4718601001\t5-9\t60
Mujeres\t4718601001\t25-29\t540
Hombres\t4718601999\tTotal\t100
Hombres\t4718601999\t20-24\t100
Mujeres\t4718601999\tTotal\t100
Mujeres\t4718601999\t100 y más\t100
"""


def test_porcentajes_padron():
    p = censo.porcentajes_padron(censo.leer_padron(PADRON)).loc["4718601001"]
    assert p["pct_hombres"] == 40 and p["pct_15_mas_hombres"] == 90 and p["pct_15_mas_mujeres"] == 90
    assert p["pct_hombres_15_24"] == 6 and p["pct_hombres_55_mas"] == 20 and p["pct_mujeres_25_34"] == 54


def test_secciones_nuevas_usan_el_municipio():
    import pandas as pd
    gdf = pd.DataFrame({"seccion": ["4718601001", "4718601002", "4200101001"]})
    out = censo.anadir_sexo_edad(gdf, censo.leer_padron(PADRON)).set_index("seccion")
    assert out.loc["4718601001", "origen_edad"] == "seccion"
    assert out.loc["4718601002", "origen_edad"] == "municipio"  # 47186: suma de 001 y 999
    assert abs(out.loc["4718601002", "pct_hombres"] - 500 / 1200 * 100) < 1e-9
    assert pd.isna(out.loc["4200101001", "origen_edad"])  # otra provincia sin datos


def test_hay_datos_nuevos(monkeypatch):
    import red

    monkeypatch.setattr(ine, "tablas_adrh", lambda: pd.DataFrame({"Id": [2, 1], "Nombre": ["r", "d"], "tipo": ["renta", "demografia"]}))
    monkeypatch.setattr(ine, "descargar_adrh", lambda i: ine.parsear_adrh(ine._leer_csv_ine(RENTA.encode())))

    class R:
        def __init__(self, n):
            self.status_code, self.content = 200, b"x" * n

    monkeypatch.setattr(red, "get", lambda url, **k: R(5000 if "a2023" in url else 0))
    assert censo.hay_datos_nuevos(2023, 2022) == (True, True)   # ADRH 2024 > 2023; padrón 2023 publicado
    assert censo.hay_datos_nuevos(2024, 2023) == (False, False)
