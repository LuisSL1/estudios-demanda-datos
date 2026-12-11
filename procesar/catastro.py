"""(Copia de demanda/catastro.py de la app.) Superficie (m²) del local de un competidor según el Catastro (datos no protegidos, servicio gratuito).

Pasos para cada competidor:
1. Parcelas a menos de 50 m de sus coordenadas; se elige la que coincide con su dirección (calle y número)
   y, si ninguna coincide, la más cercana.
2. Inmuebles de la parcela (cada vivienda, local o garaje tiene su referencia catastral). Se consulta el
   detalle (uso y construcciones) de los de planta baja y sótanos, y de la primera planta si hace falta.
3. Se elige el local: uso deportivo si lo hay; si no, el único local no residencial; si hay varios,
   el más grande (estimación).
4. Los m² son la suma de sus construcciones sin «elementos comunes».

Resultado: {"m2", "fiabilidad" («Fiable», «Estimado», «Sin dato»), "uso", "rc", "motivo", "candidatos"}.
El Catastro no cubre País Vasco ni Navarra (tienen catastro foral).
"""
from __future__ import annotations

import re
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET

import requests

BASE = "https://ovc.catastro.meh.es/ovcservweb/OVCSWLocalizacionRC"
HEADERS = {"User-Agent": "estudios-demanda-centros-deportivos/0.1"}

PLANTAS_BAJAS = re.compile(r"^(-\d+|00|0|EN|OD|UE|BJ|SM|SS|PB|LO|BA)$")
NO_LOCAL = ("residencial", "almac", "estacionamiento", "suelo", "urbaniz")
USOS_LOCAL = ("deport", "comercial", "ocio", "industrial", "espect")  # usos típicos del local de un gimnasio
PRIORIDAD_USO = ["deport", "ocio", "comercial", "industrial", "espect", "oficina"]
MAX_INMUEBLES_PARCELA = 150   # más: gran complejo (centro comercial, manzana entera): no se estima
MAX_CONSULTAS = 12            # detalles de inmuebles por competidor (el Catastro es lento y limita las consultas)
MAX_M2_RECINTO = 30000        # un «deportivo» mayor suele ser un recinto compartido (parque deportivo, ciudad deportiva)
PAUSA_S = 0.4                 # pausa mínima entre consultas (todas las hebras juntas)
ENFRIAMIENTO_S = 60           # pausa general cuando el Catastro corta o responde 403
MAX_M2_EDIFICIO = 3000        # un edificio entero no deportivo mayor: centro comercial, hotel u oficinas
_candado = threading.Lock()
_ultima = [0.0]
MAX_M2_ESTIMADO = 5000        # un local «estimado» mayor que esto es casi seguro otra cosa (oficinas, galería…)


class ErrorCatastro(RuntimeError):
    pass


def _xml(servicio: str, params: dict, reintentos: int = 3) -> ET.Element:
    err = None
    for i in range(reintentos):
        with _candado:  # ritmo pausado: con muchas consultas seguidas el Catastro corta o responde 403
            espera = _ultima[0] + PAUSA_S - time.time()
            if espera > 0:
                time.sleep(espera)
            _ultima[0] = time.time()
        try:
            r = requests.get(f"{BASE}/{servicio}", params=params, headers=HEADERS, timeout=30)
            r.raise_for_status()
            return ET.fromstring(re.sub(r'\sxmlns="[^"]+"', "", r.text).encode("utf-8"))
        except Exception as e:  # noqa: BLE001
            err = e
            if "403" in str(e) or "aborted" in str(e).lower():
                with _candado:  # el Catastro está limitando: pausa general para todas las hebras
                    _ultima[0] = max(_ultima[0], time.time() + ENFRIAMIENTO_S * (i + 1))
            else:
                time.sleep(3 * (i + 1))
    raise ErrorCatastro(f"Catastro no responde: {err}")


def _t(n, ruta) -> str:
    x = n.find(ruta) if n is not None else None
    return (x.text or "").strip() if x is not None and x.text else ""


def _norm(texto) -> str:
    t = unicodedata.normalize("NFKD", str(texto or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in t if not unicodedata.combining(c))).strip()


VIA = {"calle", "c", "cl", "avenida", "av", "avda", "paseo", "ps", "plaza", "pl", "pz", "de", "del", "la", "las", "el", "los",
       "carretera", "ctra", "cr", "camino", "cm", "ronda", "rd", "travesia", "tr", "glorieta", "gl", "madrid", "barcelona"}


def _calle_numero(direccion: str) -> tuple[set[str], str]:
    """Palabras distintivas de la calle y primer número de una dirección."""
    n = _norm(direccion)
    numero = re.search(r"\b(\d{1,4})\b", n)
    palabras = {w for w in re.sub(r"\b\d+\b", " ", n).split() if w not in VIA and len(w) > 2}
    return palabras, numero.group(1) if numero else ""


def coincide(direccion_competidor: str, direccion_catastro: str) -> bool:
    pa, na = _calle_numero(direccion_competidor)
    pb, nb = _calle_numero(direccion_catastro)
    return bool(pa & pb) and bool(na) and na == nb


def parcelas_cerca(lon: float, lat: float) -> list[tuple[str, float, str]]:
    """[(referencia de parcela de 14 caracteres, distancia en m, dirección)] ordenadas por distancia."""
    r = _xml("OVCCoordenadas.asmx/Consulta_RCCOOR_Distancia", {"SRS": "EPSG:4326", "Coordenada_X": lon, "Coordenada_Y": lat})
    salida = []
    for c in r.iter("pcd"):
        rc = _t(c, "geo/pc/pc1") + _t(c, "geo/pc/pc2") or _t(c, "pc/pc1") + _t(c, "pc/pc2")
        if rc:
            salida.append((rc, float(_t(c, "dis") or 0), _t(c, "ldt")))
    if not salida:
        r = _xml("OVCCoordenadas.asmx/Consulta_RCCOOR", {"SRS": "EPSG:4326", "Coordenada_X": lon, "Coordenada_Y": lat})
        for c in r.iter("coord"):
            rc = _t(c, "pc/pc1") + _t(c, "pc/pc2")
            if rc:
                salida.append((rc, 0.0, _t(c, "ldt")))
    return sorted(salida, key=lambda x: x[1])


def inmuebles_parcela(rc14: str) -> list[dict]:
    """Inmuebles de una parcela: referencia completa y planta (sin uso: hay que pedir el detalle de cada uno)."""
    r = _xml("OVCCallejero.asmx/Consulta_DNPRC", {"Provincia": "", "Municipio": "", "RC": rc14})
    salida = []
    for n in r.iter("rcdnp"):
        rc = "".join(_t(n, f"rc/{k}") for k in ("pc1", "pc2", "car", "cc1", "cc2"))
        salida.append({"rc": rc, "planta": _t(n, "dt/locs/lous/lourb/loint/pt")})
    for b in r.iter("bico"):  # parcela con un único inmueble: ya viene el detalle
        salida.append({"rc": "".join(_t(b, f"bi/idbi/rc/{k}") for k in ("pc1", "pc2", "car", "cc1", "cc2")),
                       "planta": "", **_detalle_de(b)})
    if not salida and _t(r, "lerr/err/des"):
        raise ErrorCatastro(_t(r, "lerr/err/des"))
    return salida


def _detalle_de(bico) -> dict:
    bi = bico.find("bi")
    cons = [(_t(c, "lcd"), float(_t(c, "dfcons/stl") or 0), _t(c, "dt/lourb/loint/pt")) for c in bico.iter("cons")]
    m2_sin_comunes = sum(m for tipo, m, _ in cons if "comun" not in tipo.lower())
    return {"uso": _t(bi, "debi/luso"), "m2_total": float(_t(bi, "debi/sfc") or 0),
            "m2": m2_sin_comunes or float(_t(bi, "debi/sfc") or 0), "anyo": _t(bi, "debi/ant"),
            "construcciones": "; ".join(f"{t.capitalize()} {m:,.0f} m² (pl. {p})".replace(",", ".") for t, m, p in cons)}


def detalle(rc20: str) -> dict:
    r = _xml("OVCCallejero.asmx/Consulta_DNPRC", {"Provincia": "", "Municipio": "", "RC": rc20})
    b = r.find(".//bico")
    return _detalle_de(b) if b is not None else {}


def _es_local(u: dict) -> bool:
    uso = (u.get("uso") or "").lower()
    return bool(uso) and not any(p in uso for p in NO_LOCAL) and (u.get("m2") or 0) > 0


def _prioridad(u: dict) -> int:
    uso = (u.get("uso") or "").lower()
    return next((i for i, p in enumerate(PRIORIDAD_USO) if p in uso), len(PRIORIDAD_USO))


def elegir(units: list[dict], total: int | None = None) -> dict:
    """Elige el local del competidor entre los inmuebles consultados de la parcela."""
    locales = [u for u in units if _es_local(u)]
    candidatos = "; ".join(f"{u['uso']} {u['m2']:,.0f} m² pl. {u.get('planta') or '—'}".replace(",", ".")
                           for u in sorted(locales, key=lambda u: -u["m2"])[:8])
    base = {"candidatos": candidatos}
    deportivos = [u for u in locales if "deport" in u["uso"].lower()]
    if deportivos:
        u = max(deportivos, key=lambda u: u["m2"])
        if u["m2"] > MAX_M2_RECINTO:
            return {**base, "m2": None, "fiabilidad": "Sin dato", "uso": u["uso"], "rc": u["rc"],
                    "motivo": f"Recinto deportivo de {u['m2']:,.0f} m² (probablemente compartido con otras instalaciones)".replace(",", ".")}
        return {**base, **_res(u, "Fiable", "Uso deportivo en el Catastro")}
    if len(locales) == 1:
        u = locales[0]
        if u["m2"] > MAX_M2_ESTIMADO:
            return {**base, "m2": None, "fiabilidad": "Sin dato", "uso": u["uso"], "rc": u["rc"],
                    "motivo": (f"Edificio de {u['m2']:,.0f} m² de uso {u['uso'].lower()} (centro comercial, hotel u oficinas): "
                               "el gimnasio es solo una parte").replace(",", ".")}
        tipico = any(p in u["uso"].lower() for p in USOS_LOCAL) and u["m2"] <= MAX_M2_EDIFICIO
        motivo = "Edificio con un único inmueble" if (total or len(units)) == 1 else "Único local no residencial del edificio"
        if not tipico:
            motivo += (f", pero de uso {u['uso'].lower()}" if not any(p in u["uso"].lower() for p in USOS_LOCAL)
                       else ": puede incluir otras actividades")
        return {**base, **_res(u, "Fiable" if tipico else "Estimado", motivo)}
    if locales:
        bajos = [u for u in locales if PLANTAS_BAJAS.match(u.get("planta") or "")] or locales
        u = max(bajos, key=lambda u: (u["m2"], -_prioridad(u)))
        if u["m2"] > MAX_M2_ESTIMADO:
            return {**base, "m2": None, "fiabilidad": "Sin dato", "uso": u["uso"], "rc": u["rc"],
                    "motivo": "Local demasiado grande para ser solo el gimnasio (complejo de oficinas o comercial)"}
        return {**base, **_res(u, "Estimado", f"{len(locales)} locales en el edificio: se toma el mayor en planta baja o sótano")}
    return {**base, "m2": None, "fiabilidad": "Sin dato", "uso": "", "rc": "", "motivo": "En la parcela solo hay viviendas o garajes"}


def revisar(r: dict) -> dict:
    """Vuelve a aplicar las reglas a un resultado ya guardado (por si han cambiado los límites)."""
    m2, uso, motivo = r.get("m2"), (r.get("uso") or ""), (r.get("motivo") or "")
    if m2 is None or m2 != m2 or r.get("fiabilidad") != "Fiable" and r.get("fiabilidad") != "Estimado":
        return r
    deportivo = "deport" in uso.lower()
    if (deportivo and m2 > MAX_M2_RECINTO) or (not deportivo and m2 > MAX_M2_ESTIMADO):
        return {**r, "m2": None, "fiabilidad": "Sin dato",
                "motivo": f"Edificio o recinto de {m2:,.0f} m² de uso {uso.lower()}: el gimnasio es solo una parte".replace(",", ".")}
    if r.get("fiabilidad") == "Fiable" and not deportivo and m2 > MAX_M2_EDIFICIO:
        return {**r, "fiabilidad": "Estimado", "motivo": motivo + ": puede incluir otras actividades"}
    return r


def _res(u: dict, fiabilidad: str, motivo: str) -> dict:
    return {"m2": round(u["m2"]), "fiabilidad": fiabilidad, "uso": u["uso"], "rc": u["rc"], "motivo": motivo,
            "construcciones": u.get("construcciones", "")}


def estimar(lon: float, lat: float, direccion: str = "") -> dict:
    """m² del local del competidor situado en (lon, lat) con dirección `direccion`."""
    try:
        parcelas = parcelas_cerca(lon, lat)
    except ErrorCatastro as e:
        return {"m2": None, "fiabilidad": "Sin dato", "motivo": str(e)}
    if not parcelas:
        return {"m2": None, "fiabilidad": "Sin dato", "motivo": "Sin parcela catastral cerca (o País Vasco/Navarra, con catastro foral)"}
    elegida = next((p for p in parcelas if direccion and coincide(direccion, p[2])), parcelas[0])
    rc14, _, ldt = elegida
    try:
        units = inmuebles_parcela(rc14)
    except ErrorCatastro as e:
        return {"m2": None, "fiabilidad": "Sin dato", "motivo": str(e), "parcela": ldt}
    if len(units) > MAX_INMUEBLES_PARCELA:
        return {"m2": None, "fiabilidad": "Sin dato", "parcela": ldt,
                "motivo": f"Parcela con {len(units)} inmuebles (gran complejo): no se puede identificar el local"}
    pendientes = [u for u in units if "uso" not in u]
    def rango(u):
        pt = u["planta"] or ""
        if pt in ("00", "0", "BJ", "PB", "LO", "EN", "BA", "OD", "UE"):
            return 0
        if pt.startswith("-") or pt in ("SM", "SS"):
            return 1
        return 2 if pt == "01" else 3
    orden = sorted(pendientes, key=rango)
    hay_deportivo = False
    for u in orden[:MAX_CONSULTAS]:
        if hay_deportivo and rango(u) > 1:
            break  # ya hay un local deportivo y se han mirado todos los bajos y sótanos
        try:
            u.update(detalle(u["rc"]))
        except ErrorCatastro:
            continue
        hay_deportivo = hay_deportivo or "deport" in (u.get("uso") or "").lower()
    consultados = [u for u in units if u.get("uso")]
    return {**elegir(consultados, total=len(units)), "parcela": ldt}
