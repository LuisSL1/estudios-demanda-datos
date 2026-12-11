"""Extrae de OpenStreetMap las instalaciones deportivas de España (la competencia) y sus servicios.

Uso:
    python procesar/competencia.py ENTRADA.osm.pbf CARPETA_SALIDA

Entrada: extracto de OpenStreetMap, idealmente prefiltrado con
    osmium tags-filter spain-latest.osm.pbf nwr/leisure nwr/amenity nwr/sport -o deporte.osm.pbf

Salida, en CARPETA_SALIDA:
- competidores.parquet (GeoParquet, puntos en EPSG:4326). Una fila por competidor con
  nombre, tipo, dirección, web, teléfono, operador, titularidad, superficie y servicios.
- competidores.json: versión, fecha de los datos y recuentos.

Qué se considera competidor:
- leisure=fitness_centre (gimnasios) y leisure=sports_centre (centros/polideportivos), con o sin nombre.
- leisure=swimming_pool y leisure=sports_hall solo si tienen nombre y no están dentro de un
  centro deportivo (así se descartan las piscinas de las urbanizaciones y las piscinas o
  pabellones que forman parte de un centro, que pasan a ser servicios de ese centro).
- Se descartan los de acceso privado (access=private/no).

Servicios: se deducen de las etiquetas del propio competidor (sport=padel;tennis…) y de lo
que hay dibujado dentro de su parcela (pistas por deporte, piscinas, pabellones, gimnasio,
sauna o spa, cafetería, bar o restaurante).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
import unicodedata
from pathlib import Path

import geopandas as gpd
import osmium
import pandas as pd
import shapely
from shapely import wkb

TIPOS = {
    "fitness_centre": "Gimnasio",  # «Estudio» si solo ofrece actividades dirigidas (yoga, pilates, baile, artes marciales…)
    "sports_centre": "Centro deportivo",
    "swimming_pool": "Piscina",
    "sports_hall": "Pabellón",
}
SIEMPRE = {"fitness_centre", "sports_centre"}   # se incluyen aunque no tengan nombre
CON_NOMBRE = {"swimming_pool", "sports_hall"}   # solo si tienen nombre
ACCESO_EXCLUIDO = {"private", "no"}

# Servicio por valor de sport=* (en el orden en que se muestran)
SERVICIOS_DEPORTE = {
    "fitness": "Sala fitness", "weightlifting": "Sala fitness", "bodybuilding": "Sala fitness",
    "crossfit": "Crossfit",
    "yoga": "Salas de actividades", "pilates": "Salas de actividades", "dance": "Salas de actividades",
    "aerobics": "Salas de actividades", "gymnastics": "Salas de actividades", "martial_arts": "Salas de actividades",
    "karate": "Salas de actividades", "judo": "Salas de actividades", "taekwondo": "Salas de actividades",
    "aikido": "Salas de actividades", "boxing": "Salas de actividades", "kickboxing": "Salas de actividades",
    "spinning": "Salas de actividades", "cycling_indoor": "Salas de actividades",
    "swimming": "Piscina", "water_polo": "Piscina", "diving": "Piscina",
    "padel": "Pistas de pádel",
    "tennis": "Pistas de tenis",
    "squash": "Squash",
    "badminton": "Bádminton",
    "table_tennis": "Tenis de mesa",
    "soccer": "Campo de fútbol",
    "futsal": "Fútbol sala",
    "basketball": "Baloncesto",
    "volleyball": "Voleibol", "beachvolleyball": "Vóley playa",
    "handball": "Balonmano",
    "multi": "Pista polideportiva",
    "athletics": "Pista de atletismo",
    "pelota": "Frontón", "basque_pelota": "Frontón", "fronton": "Frontón",
    "climbing": "Escalada", "climbing_adventure": "Escalada",
    "rugby": "Rugby", "rugby_union": "Rugby",
    "baseball": "Béisbol",
    "hockey": "Hockey", "field_hockey": "Hockey", "roller_hockey": "Hockey",
    "golf": "Golf",
    "equestrian": "Hípica",
    "skateboard": "Skatepark",
}
ORDEN_SERVICIOS = [
    "Sala fitness", "Salas de actividades", "Crossfit", "Piscina", "Pabellón deportivo",
    "Pistas de pádel", "Pistas de tenis", "Squash", "Bádminton", "Tenis de mesa", "Frontón",
    "Campo de fútbol", "Fútbol sala", "Baloncesto", "Voleibol", "Vóley playa", "Balonmano",
    "Pista polideportiva", "Pista de atletismo", "Rugby", "Béisbol", "Hockey", "Escalada",
    "Golf", "Hípica", "Skatepark", "Spa / sauna", "Cafetería / restaurante",
]
RESTAURACION = {"cafe", "bar", "restaurant", "fast_food", "pub"}


ACTIVIDADES_ESTUDIO = {"yoga", "pilates", "dance", "aerobics", "martial_arts", "karate", "judo", "taekwondo", "aikido",
                       "boxing", "kickboxing", "spinning", "cycling_indoor", "gymnastics"}


def tipo_de(tags) -> str:
    leisure = tags.get("leisure")
    if leisure == "fitness_centre":
        sports = {s.strip() for s in (tags.get("sport") or "").split(";") if s.strip()}
        if sports and sports <= ACTIVIDADES_ESTUDIO:
            return "Estudio"
    return TIPOS[leisure]


def servicios_de_deporte(valor: str | None) -> set[str]:
    if not valor:
        return set()
    return {SERVICIOS_DEPORTE[s.strip()] for s in valor.split(";") if s.strip() in SERVICIOS_DEPORTE}


def servicios_de_componente(tags) -> set[str]:
    """Servicio que aporta un elemento dibujado dentro de un centro (pista, piscina, cafetería…)."""
    leisure, amenity = tags.get("leisure"), tags.get("amenity")
    sport = servicios_de_deporte(tags.get("sport"))
    if leisure == "pitch":
        return sport or {"Pista polideportiva"}
    if leisure == "track":
        return sport or {"Pista de atletismo"}
    if leisure == "swimming_pool":
        return {"Piscina"}
    if leisure == "sports_hall":
        return {"Pabellón deportivo"} | sport
    if leisure == "fitness_centre":
        return {"Sala fitness"} | sport
    if leisure in ("sauna", "spa") or amenity in ("sauna", "public_bath", "spa"):
        return {"Spa / sauna"}
    if amenity in RESTAURACION:
        return {"Cafetería / restaurante"}
    return set()


def servicios_propios(tags) -> set[str]:
    """Servicios que se deducen de las etiquetas del propio competidor."""
    s = servicios_de_deporte(tags.get("sport"))
    leisure = tags.get("leisure")
    if leisure == "fitness_centre":
        s.add("Sala fitness")
    elif leisure == "swimming_pool":
        s.add("Piscina")
    elif leisure == "sports_hall":
        s.add("Pabellón deportivo")
    if tags.get("sauna") in ("yes", "customers") or tags.get("spa") == "yes":
        s.add("Spa / sauna")
    return s


def ordenar(servicios) -> str:
    return ", ".join(sorted(servicios, key=lambda x: ORDEN_SERVICIOS.index(x) if x in ORDEN_SERVICIOS else 99))


def normalizar(nombre: str | None) -> str:
    if not nombre:
        return ""
    t = unicodedata.normalize("NFKD", nombre.lower())
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in t if not unicodedata.combining(c))).strip()


def titularidad(tags) -> str:
    tipo = (tags.get("operator:type") or tags.get("ownership") or "").lower()
    operador = (tags.get("operator") or "").lower()
    if tipo in ("public", "government", "municipal", "national", "state", "regional") or any(
            p in operador for p in ("ayuntamiento", "concello", "ajuntament", "municipal", "diputaci", "patronato",
                                    "comunidad de madrid", "junta de", "generalitat", "instituto municipal")):
        return "Pública"
    if tipo in ("private", "commercial", "business"):
        return "Privada"
    return ""


def es_competidor(tags) -> bool:
    leisure = tags.get("leisure")
    if leisure not in TIPOS:
        return False
    if (tags.get("access") or "") in ACCESO_EXCLUIDO:
        return False
    return leisure in SIEMPRE or bool(tags.get("name"))


def es_componente(tags) -> bool:
    return bool(servicios_de_componente(tags))


class Recolector(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.fab = osmium.geom.WKBFactory()
        self.competidores: list[dict] = []
        self.componentes: list[tuple[float, float, str]] = []  # lon, lat, servicios separados por "|"
        self.fecha = None

    def _fecha(self, o):
        t = o.timestamp
        if t and (self.fecha is None or t > self.fecha):
            self.fecha = t

    def _guardar(self, tags, geom_wkb: bytes, osm_id: str):
        competidor = es_competidor(tags)
        servicios = servicios_de_componente(tags)
        if not competidor and not servicios:
            return
        g = wkb.loads(geom_wkb, hex=True)
        if g.is_empty:
            return
        if competidor:
            t = dict(tags)
            calle = t.get("addr:street") or t.get("addr:place") or ""
            self.competidores.append({
                "osm_id": osm_id,
                "nombre": t.get("name") or "",
                "leisure": t["leisure"],
                "tipo": tipo_de(t),
                "calle": calle,
                "numero": t.get("addr:housenumber") or "",
                "cp": t.get("addr:postcode") or "",
                "municipio": t.get("addr:city") or "",
                "web": t.get("website") or t.get("contact:website") or t.get("url") or "",
                "telefono": t.get("phone") or t.get("contact:phone") or "",
                "operador": t.get("operator") or "",
                "titularidad": titularidad(t),
                "marca": t.get("brand") or "",
                "servicios_set": servicios_propios(t),
                "geom": g,
            })
        # Un competidor también puede ser componente de otro (gimnasio dentro de un polideportivo)
        if servicios:
            p = g.representative_point() if g.geom_type != "Point" else g
            self.componentes.append((p.x, p.y, "|".join(sorted(servicios))))

    def node(self, n):
        self._fecha(n)
        if not n.tags:
            return
        tags = n.tags
        if es_competidor(tags) or es_componente(tags):
            self._guardar(tags, self.fab.create_point(n), f"n{n.id}")

    def area(self, a):
        tags = a.tags
        if not (es_competidor(tags) or es_componente(tags)):
            return
        try:
            g = self.fab.create_multipolygon(a)
        except RuntimeError:
            return
        osm_id = f"w{a.orig_id()}" if a.from_way() else f"r{a.orig_id()}"
        self._guardar(tags, g, osm_id)

    def way(self, w):
        self._fecha(w)


def procesar(entrada: str | Path) -> tuple[gpd.GeoDataFrame, dict]:
    r = Recolector()
    r.apply_file(str(entrada), locations=True)
    if not r.competidores:
        raise SystemExit("No se ha encontrado ninguna instalación deportiva")

    comp = gpd.GeoDataFrame(pd.DataFrame(r.competidores).drop(columns="geom"),
                            geometry=[c["geom"] for c in r.competidores], crs=4326)
    es_poligono = comp.geom_type.isin(["Polygon", "MultiPolygon"])
    comp["superficie_m2"] = 0.0
    comp.loc[es_poligono, "superficie_m2"] = comp.loc[es_poligono].to_crs(3035).area.round(0)
    comp["punto"] = comp.geometry.representative_point()
    comp["nombre_norm"] = comp["nombre"].map(normalizar)

    # 1) Servicios por lo que hay dibujado dentro de cada parcela
    polis = comp[es_poligono]
    if len(r.componentes) and len(polis):
        cp = gpd.GeoDataFrame({"servicios": [c[2] for c in r.componentes]},
                              geometry=gpd.points_from_xy([c[0] for c in r.componentes], [c[1] for c in r.componentes]),
                              crs=4326)
        pp = gpd.GeoDataFrame({"id_poli": polis.index}, geometry=polis.geometry.values, crs=4326)
        dentro = gpd.sjoin(cp, pp, predicate="within", how="inner")
        for idx, grupo in dentro.groupby("id_poli"):
            extra = set()
            for s in grupo["servicios"]:
                extra.update(s.split("|"))
            comp.at[idx, "servicios_set"] = comp.at[idx, "servicios_set"] | extra

    # 2) Quitar duplicados y piscinas/pabellones que forman parte de un centro
    puntos = gpd.GeoDataFrame({"hijo": comp.index, "leisure_hijo": comp["leisure"].values,
                               "nombre_norm_hijo": comp["nombre_norm"].values}, geometry=comp["punto"].values, crs=4326)
    padres = gpd.GeoDataFrame({"padre": polis.index, "leisure_padre": polis["leisure"].values,
                               "nombre_norm_padre": polis["nombre_norm"].values}, geometry=polis.geometry.values, crs=4326)
    pares = gpd.sjoin(puntos, padres, predicate="within", how="inner")
    pares = pares[pares["hijo"] != pares["padre"]]
    quitar = set()
    for _, fila in pares.iterrows():
        hijo, padre = fila["hijo"], fila["padre"]
        if hijo in quitar or padre in quitar:
            continue
        mismo_nombre = fila["nombre_norm_hijo"] and fila["nombre_norm_hijo"] == fila["nombre_norm_padre"]
        sin_nombre_dentro = not fila["nombre_norm_hijo"]
        parte_de_centro = fila["leisure_padre"] == "sports_centre" and fila["leisure_hijo"] in CON_NOMBRE
        if not (mismo_nombre or sin_nombre_dentro or parte_de_centro):
            continue  # p. ej. un gimnasio con nombre propio dentro de un polideportivo: es otro competidor
        if mismo_nombre and comp.at[hijo, "superficie_m2"] > comp.at[padre, "superficie_m2"]:
            hijo, padre = padre, hijo
        for col in ("calle", "numero", "cp", "municipio", "web", "telefono", "operador", "titularidad", "marca"):
            if not comp.at[padre, col] and comp.at[hijo, col]:
                comp.at[padre, col] = comp.at[hijo, col]
        comp.at[padre, "servicios_set"] = comp.at[padre, "servicios_set"] | comp.at[hijo, "servicios_set"]
        quitar.add(hijo)
    comp = comp.drop(index=list(quitar))

    # 3) Duplicados a menos de 100 m: mismo nombre (un nodo y un polígono del mismo gimnasio) o misma
    #    dirección con número de portal (p. ej. «Sputnik» y «Sputnik Climbing» en Vallehermoso 87)
    comp["dir_norm"] = [normalizar(f"{c} {n}") if c and n else "" for c, n in zip(comp["calle"], comp["numero"])]
    m = comp.set_geometry("punto").to_crs(3035)
    m = m[(m["nombre_norm"] != "") | (m["dir_norm"] != "")]
    izq = gpd.GeoDataFrame({"a": m.index, "n_a": m["nombre_norm"].values, "d_a": m["dir_norm"].values},
                           geometry=m["punto"].values, crs=3035)
    der = gpd.GeoDataFrame({"b": m.index, "n_b": m["nombre_norm"].values, "d_b": m["dir_norm"].values},
                           geometry=m["punto"].values, crs=3035)
    cerca = gpd.sjoin(izq, der, predicate="dwithin", distance=100, how="inner")
    mismo = ((cerca["n_a"] != "") & (cerca["n_a"] == cerca["n_b"])) | ((cerca["d_a"] != "") & (cerca["d_a"] == cerca["d_b"]))
    cerca = cerca[(cerca["a"] < cerca["b"]) & mismo]
    quitar = set()
    for _, fila in cerca.iterrows():
        a, b = fila["a"], fila["b"]
        if a in quitar or b in quitar:
            continue
        queda, sobra = (a, b) if comp.at[a, "superficie_m2"] >= comp.at[b, "superficie_m2"] else (b, a)
        comp.at[queda, "servicios_set"] = comp.at[queda, "servicios_set"] | comp.at[sobra, "servicios_set"]
        for col in ("calle", "numero", "cp", "municipio", "web", "telefono", "operador", "titularidad", "marca"):
            if not comp.at[queda, col] and comp.at[sobra, col]:
                comp.at[queda, col] = comp.at[sobra, col]
        quitar.add(sobra)
    comp = comp.drop(index=list(quitar))

    comp["servicios"] = comp["servicios_set"].map(ordenar)
    salida = gpd.GeoDataFrame(
        comp.drop(columns=["servicios_set", "nombre_norm", "dir_norm", "geometry", "punto"]),
        geometry=comp["punto"].values, crs=4326).reset_index(drop=True)
    salida["lon"] = salida.geometry.x.round(6)
    salida["lat"] = salida.geometry.y.round(6)

    fecha = r.fecha.strftime("%Y-%m-%d") if r.fecha else ""
    info = {
        "version": dt.date.today().isoformat(),
        "fecha_osm": fecha,
        "competidores": int(len(salida)),
        "por_tipo": {k: int(v) for k, v in salida["tipo"].value_counts().items()},
        "con_nombre": int((salida["nombre"] != "").sum()),
        "con_direccion": int((salida["calle"] != "").sum()),
        "con_web": int((salida["web"] != "").sum()),
        "con_servicios": int((salida["servicios"] != "").sum()),
    }
    return salida, info


def main(entrada: str, carpeta: str, overture_parquet: str | None = None, overture_release: str = ""):
    out = Path(carpeta)
    out.mkdir(parents=True, exist_ok=True)
    gdf, info = procesar(entrada)
    info["osm"] = info["competidores"]
    if overture_parquet:
        import overture
        ov = overture.preparar(pd.read_parquet(overture_parquet))
        gdf, resumen = overture.cruzar(gdf, ov)
        info.update(resumen, overture_release=overture_release, competidores=int(len(gdf)),
                    por_tipo={k: int(v) for k, v in gdf["tipo"].value_counts().items()},
                    con_direccion=int((gdf["calle"] != "").sum()), con_web=int((gdf["web"] != "").sum()),
                    con_servicios=int((gdf["servicios"] != "").sum()))
    else:
        gdf["id"] = gdf["osm_id"]
        gdf["fuente"] = "OpenStreetMap"
    gdf.to_parquet(out / "competidores.parquet", index=False, compression="zstd")
    (out / "competidores.json").write_text(json.dumps(info, ensure_ascii=False, indent=1))
    print(json.dumps(info, ensure_ascii=False))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("entrada")
    ap.add_argument("carpeta")
    ap.add_argument("--overture", help="parquet de lugares de Overture (procesar/overture.py descargar)")
    ap.add_argument("--overture-release", default="")
    a = ap.parse_args()
    main(a.entrada, a.carpeta, a.overture, a.overture_release)
