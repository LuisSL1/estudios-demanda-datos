import importlib.util
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("competencia_datos", RAIZ / "procesar" / "competencia.py")
comp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(comp)

TS = 'version="1" timestamp="2026-12-01T10:00:00Z"'


def nodo(i, lon, lat, tags=None):
    t = "".join(f'<tag k="{k}" v="{v}"/>' for k, v in (tags or {}).items())
    return f'<node id="{i}" {TS} lat="{lat}" lon="{lon}">{t}</node>'


def via(i, nodos, tags):
    nd = "".join(f'<nd ref="{n}"/>' for n in nodos)
    t = "".join(f'<tag k="{k}" v="{v}"/>' for k, v in tags.items())
    return f'<way id="{i}" {TS}>{nd}{t}</way>'


def cuadrado(base_id, lon, lat, lado):
    """4 nodos de un cuadrado; devuelve (xml, ids cerrados)."""
    pts = [(lon, lat), (lon + lado, lat), (lon + lado, lat + lado), (lon, lat + lado)]
    xml = "".join(nodo(base_id + k, x, y) for k, (x, y) in enumerate(pts))
    ids = [base_id + k for k in range(4)] + [base_id]
    return xml, ids


@pytest.fixture
def osm(tmp_path):
    partes, vias = [], []
    # Polideportivo municipal (polígono grande) con 2 pistas de pádel, una piscina con nombre, una cafetería
    # y un gimnasio sin nombre dentro
    x, ids = cuadrado(100, -3.70, 40.40, 0.004)
    partes.append(x)
    vias.append(via(1, ids, {"leisure": "sports_centre", "name": "Polideportivo Municipal Norte",
                             "operator": "Ayuntamiento de Madrid", "addr:street": "Calle Mayor",
                             "addr:housenumber": "5", "sport": "multi"}))
    x, ids = cuadrado(200, -3.6995, 40.4005, 0.0003)
    partes.append(x)
    vias.append(via(2, ids, {"leisure": "pitch", "sport": "padel"}))
    x, ids = cuadrado(300, -3.6985, 40.4005, 0.0003)
    partes.append(x)
    vias.append(via(3, ids, {"leisure": "swimming_pool", "name": "Piscina Norte"}))
    partes.append(nodo(400, -3.698, 40.402, {"amenity": "cafe"}))
    partes.append(nodo(401, -3.697, 40.402, {"leisure": "fitness_centre"}))
    # Gimnasio comercial con nombre dentro del polideportivo: competidor aparte
    partes.append(nodo(402, -3.6975, 40.4025, {"leisure": "fitness_centre", "name": "FitPlus",
                                                "website": "https://fitplus.example", "sport": "yoga;crossfit"}))
    # Gimnasio de barrio (nodo) + el mismo gimnasio dibujado como polígono a 20 m
    partes.append(nodo(500, -3.6900, 40.4100, {"leisure": "fitness_centre", "name": "Gym Barrio",
                                                "addr:street": "Calle Luna", "phone": "+34 600"}))
    x, ids = cuadrado(510, -3.6901, 40.4099, 0.0002)
    partes.append(x)
    vias.append(via(5, ids, {"leisure": "fitness_centre", "name": "Gym Barrio"}))
    # Piscina de urbanización sin nombre: fuera; gimnasio privado: fuera
    x, ids = cuadrado(600, -3.68, 40.42, 0.0002)
    partes.append(x)
    vias.append(via(6, ids, {"leisure": "swimming_pool"}))
    partes.append(nodo(700, -3.67, 40.43, {"leisure": "fitness_centre", "name": "Gym Hotel", "access": "private"}))
    # Mismo sitio con dos nombres y la misma dirección: uno solo
    partes.append(nodo(900, -3.65, 40.45, {"leisure": "sports_centre", "name": "Sputnik", "sport": "climbing",
                                            "addr:street": "Calle de Vallehermoso", "addr:housenumber": "87"}))
    partes.append(nodo(901, -3.6501, 40.4501, {"leisure": "sports_centre", "name": "Sputnik Climbing",
                                                "addr:street": "Calle de Vallehermoso", "addr:housenumber": "87"}))
    # Pabellón con nombre suelto: dentro
    partes.append(nodo(800, -3.66, 40.44, {"leisure": "sports_hall", "name": "Pabellón Sur", "sport": "basketball"}))
    xml = '<?xml version="1.0" encoding="UTF-8"?><osm version="0.6" generator="test">' + "".join(partes) + "".join(vias) + "</osm>"
    p = tmp_path / "prueba.osm"
    p.write_text(xml)
    return p


def test_procesar(osm):
    gdf, info = comp.procesar(osm)
    nombres = sorted(gdf["nombre"])
    assert len([n for n in nombres if n.startswith("Sputnik")]) == 1
    nombres = [n for n in nombres if not n.startswith("Sputnik")]
    assert nombres == ["FitPlus", "Gym Barrio", "Pabellón Sur", "Polideportivo Municipal Norte"]

    poli = gdf[gdf["nombre"] == "Polideportivo Municipal Norte"].iloc[0]
    assert poli["tipo"] == "Centro deportivo"
    assert poli["titularidad"] == "Pública"
    assert poli["calle"] == "Calle Mayor" and poli["numero"] == "5"
    for s in ("Sala fitness", "Piscina", "Pistas de pádel", "Pista polideportiva", "Cafetería / restaurante"):
        assert s in poli["servicios"], s
    assert poli["superficie_m2"] > 100_000

    gym = gdf[gdf["nombre"] == "Gym Barrio"].iloc[0]
    assert gym["calle"] == "Calle Luna" and gym["telefono"] == "+34 600"  # datos del nodo pasan al polígono
    assert gym["superficie_m2"] > 0

    fit = gdf[gdf["nombre"] == "FitPlus"].iloc[0]
    assert fit["servicios"] == "Sala fitness, Salas de actividades, Crossfit"
    assert fit["web"] == "https://fitplus.example"

    assert gdf[gdf["nombre"] == "Pabellón Sur"].iloc[0]["servicios"] == "Pabellón deportivo, Baloncesto"
    assert info["fecha_osm"] == "2026-12-01"
    assert info["competidores"] == 5
    assert gdf.crs.to_epsg() == 4326 and (gdf.geom_type == "Point").all()


def test_main_escribe(osm, tmp_path):
    comp.main(str(osm), str(tmp_path / "salida"))
    import geopandas as gpd
    g = gpd.read_parquet(tmp_path / "salida" / "competidores.parquet")
    assert len(g) == 5 and (tmp_path / "salida" / "competidores.json").exists()


def test_servicios_de_deporte():
    assert comp.servicios_de_deporte("padel; tennis;desconocido") == {"Pistas de pádel", "Pistas de tenis"}
    assert comp.titularidad({"operator": "Concello de Vigo"}) == "Pública"
    assert comp.normalizar("Gimnásio  Ñ-1") == "gimnasio n 1"
