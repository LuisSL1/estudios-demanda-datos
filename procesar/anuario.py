"""Extrae del Anuario de Estadísticas Deportivas (MEFD) los indicadores de hábitos deportivos.

Uso:
    python procesar/anuario.py CARPETA_SALIDA [PDF_LOCAL]

Sin PDF_LOCAL, busca en la web del Ministerio la edición más reciente (aed-AAAA.pdf) y la
descarga. Busca las tablas del capítulo «Hábitos deportivos» por su número y título (no por
página, que cambia entre ediciones) y se queda con la columna del año más reciente de la
Encuesta de Hábitos Deportivos (EHD).

Salida: CARPETA_SALIDA/habitos.json con
- practica: % que practica deporte (anual y semanal) por sexo, edad y comunidad autónoma.
- socios: % de abonados o socios de gimnasios, asociaciones o clubs (total, públicos,
  privados) por sexo, edad y comunidad autónoma.
- instalaciones: % de practicantes que usan instalaciones deportivas (específicas, clubs
  públicos, clubs privados) y espacios cerrados, por edad.
- modalidades: % de practicantes de cada modalidad por edad.
Los códigos de comunidad autónoma son los del INE (01 Andalucía … 19 Melilla).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
import unicodedata
from pathlib import Path

import requests

PAGINA_ANUARIO = "https://www.educacionfpydeportes.gob.es/servicios-al-ciudadano/estadisticas/deportes/anuario.html"
WEB = "https://www.educacionfpydeportes.gob.es"
HEADERS = {"User-Agent": "Mozilla/5.0 (estudios-demanda-centros-deportivos)"}

# Nombres del Anuario → código INE de comunidad autónoma
CCAA = {
    "andalucia": "01", "aragon": "02", "asturias principado de": "03", "balears illes": "04", "canarias": "05",
    "cantabria": "06", "castilla y leon": "07", "castilla-la mancha": "08", "cataluna": "09",
    "comunitat valenciana": "10", "extremadura": "11", "galicia": "12", "madrid comunidad de": "13",
    "murcia region de": "14", "navarra comunidad foral de": "15", "pais vasco": "16", "rioja la": "17",
    "ceuta y melilla": "18-19",
}
EDADES = {"de 15 a 24 anos": "15-24", "de 25 a 34 anos": "25-34", "de 35 a 44 anos": "35-44",
          "de 45 a 54 anos": "45-54", "de 25 a 54 anos": "25-54", "de 55 anos en adelante": "55+"}
SEXOS = {"hombres": "hombres", "mujeres": "mujeres"}

RE_NUM = r"(?:-?\d{1,3}(?:\.\d{3})*,\d|-)"


def normalizar(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"[,.()]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def a_num(x: str) -> float | None:
    return None if x == "-" else float(x.replace(".", "").replace(",", "."))


def filas(texto: str) -> list[tuple[str, list[float | None]]]:
    """Cada línea «Etiqueta 1,2 3,4 …» como (etiqueta, [números])."""
    salida = []
    for linea in texto.splitlines():
        m = re.match(rf"^(.*?[^\d\s,-])\s+((?:{RE_NUM}\s*)+)$", linea.strip())
        if m:
            nums = re.findall(RE_NUM, m.group(2))
            salida.append((m.group(1).strip(), [a_num(n) for n in nums]))
    return salida


def bloque(texto: str, numero: str) -> str:
    """Texto de la tabla `numero` (p. ej. "11.2") hasta su línea «Fuente:»."""
    for m in re.finditer(rf"^\s*{re.escape(numero)}\.\s?\S.*$", texto, re.M):
        if re.search(r"\.{5,}", m.group(0)):  # línea del índice («11.1. Personas … ....... 167»)
            continue
        resto = texto[m.start():]
        fin = resto.find("Fuente:")
        if 0 < fin < 6000:  # la tabla de verdad termina en su «Fuente:» poco después
            return resto[:fin]
    raise ValueError(f"No se encuentra la tabla {numero}")


def por_etiqueta(texto: str, n_columnas: int, indices: dict[str, int], mapa: dict[str, str]) -> dict:
    """{código: {nombre: valor}} para las filas cuyo nombre está en `mapa` y tienen n_columnas números."""
    salida = {}
    for etiqueta, nums in filas(texto):
        clave = mapa.get(normalizar(etiqueta))
        if clave and len(nums) == n_columnas:
            salida[clave] = {k: nums[i] for k, i in indices.items()}
    return salida


def anos_encuesta(texto_11_1: str) -> tuple[str, str]:
    """Últimas dos columnas de años de la tabla 11.1 (p. ej. ("2024/25", "2022"))."""
    for linea in texto_11_1.splitlines():
        anos = re.findall(r"20\d\d(?:/\d\d)?", linea)
        if len(anos) >= 3:
            return anos[-1], anos[-2]
    raise ValueError("No se identifica el año de la encuesta en la tabla 11.1")


def extraer(texto: str) -> dict:
    t = {n: bloque(texto, n) for n in ["11.1", "11.2", "11.5", "11.6", "11.18", "11.22", "11.33", "11.34"]}
    ultimo = {"total": 0}

    # 11.1 práctica semanal (5 años: nos quedamos con el último)
    semanal = {}
    for etiqueta, nums in filas(t["11.1"]):
        e = normalizar(etiqueta)
        if len(nums) == 5:
            clave = "total" if e == "total" else SEXOS.get(e) or EDADES.get(e)
            if clave:
                semanal[clave] = nums[-1]

    # 11.5 / 11.6: [anual ×3, semanal ×3, 100 ×3, semanal sobre practicantes ×3]
    # (el penúltimo de cada bloque es la edición anterior de la encuesta)
    idx = {"anual": 2, "semanal": 5, "semanal_sobre_practicantes": 11,
           "anual_anterior": 1, "semanal_anterior": 4}
    edad_5 = por_etiqueta(t["11.5"], 12, idx, {**EDADES, **SEXOS, "total": "total"})
    ccaa_5 = por_etiqueta(t["11.6"], 12, idx, {**CCAA, "total": "total"})
    # 11.2: semanal por sexo y CCAA [total ×3, hombres ×3, mujeres ×3]
    ccaa_2 = por_etiqueta(t["11.2"], 9, {"semanal": 2, "semanal_hombres": 5, "semanal_mujeres": 8,
                                         "semanal_hombres_anterior": 4, "semanal_mujeres_anterior": 7},
                          {**CCAA, "total": "total"})
    for c, v in ccaa_2.items():
        ccaa_5.setdefault(c, {}).update({k: v[k] for k in v if k != "semanal"})

    # 11.33 / 11.34: [100, total socios, públicos, privados] sobre la población (los 4 primeros)
    idx_s = {"total": 1, "publicos": 2, "privados": 3}
    socios_pers = por_etiqueta(t["11.33"], 8, idx_s, {**EDADES, **SEXOS, "total": "total"})
    socios_ccaa = por_etiqueta(t["11.34"], 8, idx_s, {**CCAA, "total": "total"})

    # 11.18 instalaciones por edad: [total ×3, 15-24 ×3, 25-54 ×3, 55+ ×3]
    idx_e = {"total": 2, "15-24": 5, "25-54": 8, "55+": 11}
    inst_map = {"instalaciones deportivas especificas": "instalaciones_especificas",
                "otras instalaciones o clubs deportivos publicos": "clubs_publicos",
                "otras instalaciones o clubs deportivos privados": "clubs_privados",
                "en espacios cerrados": "espacios_cerrados", "al aire libre": "aire_libre"}
    # también la edición anterior de la encuesta (penúltima columna de cada bloque)
    idx_inst = {**idx_e, "total_anterior": 1, "15-24_anterior": 4, "25-54_anterior": 7, "55+_anterior": 10}
    instalaciones = por_etiqueta(t["11.18"], 12, idx_inst, inst_map)

    # 11.22 modalidades por edad (mismo formato que 11.18)
    modalidades = {}
    for etiqueta, nums in filas(t["11.22"]):
        if len(nums) == 12 and normalizar(etiqueta) != "total":
            modalidades[etiqueta] = {k: nums[i] for k, i in idx_e.items()}

    actual, anterior = anos_encuesta(t["11.1"])
    datos = {
        "encuesta": actual,
        "encuesta_anterior": anterior,  # solo para práctica (11.2, 11.5, 11.6); socios (11.33-11.34) es de un único año
        "practica": {"semanal_11_1": semanal, "personas": edad_5, "ccaa": ccaa_5},
        "socios": {"personas": socios_pers, "ccaa": socios_ccaa},
        "instalaciones": instalaciones,
        "modalidades": modalidades,
    }
    validar(datos)
    return datos


def validar(d: dict) -> None:
    """Comprobaciones de coherencia: si algo no cuadra, mejor fallar que publicar datos raros."""
    errores = []
    for seccion, esperadas in [("practica", 18), ("socios", 18)]:
        ccaa = {k for k in d[seccion]["ccaa"] if k != "total"}
        if len(ccaa) != esperadas:
            errores.append(f"{seccion}: {len(ccaa)} comunidades en lugar de {esperadas}")
    if set(d["practica"]["personas"]) < {"total", "15-24", "25-34", "35-44", "45-54", "55+"}:
        errores.append(f"practica por edad incompleta: {sorted(d['practica']['personas'])}")
    if set(d["socios"]["personas"]) < {"total", "15-24", "25-34", "35-44", "45-54", "55+"}:
        errores.append(f"socios por edad incompletos: {sorted(d['socios']['personas'])}")
    for clave in ["instalaciones_especificas", "clubs_privados"]:
        if clave not in d["instalaciones"]:
            errores.append(f"falta instalaciones/{clave}")
    for m in ["Gimnasia intensa", "Musculación, halterofilia"]:
        if m not in d["modalidades"]:
            errores.append(f"falta la modalidad {m}")
    p = d["practica"]["personas"].get("total", {})
    if not (30 < (p.get("anual") or 0) < 90 and 20 < (p.get("semanal") or 0) < 90):
        errores.append(f"porcentajes de práctica fuera de rango: {p}")
    s = d["socios"]["personas"].get("total", {})
    if not (10 < (s.get("total") or 0) < 90):
        errores.append(f"porcentaje de socios fuera de rango: {s}")
    if errores:
        raise ValueError("El Anuario no tiene el formato esperado:\n- " + "\n- ".join(errores))


def edicion_mas_reciente() -> tuple[int, str]:
    html = requests.get(PAGINA_ANUARIO, headers=HEADERS, timeout=60).text
    pdfs = [(int(a), u) for u, a in re.findall(r'href="([^"]*/aed-(20\d\d)\.pdf)"', html)]
    if not pdfs:
        raise RuntimeError("No se encuentra ningún aed-AAAA.pdf en la página del Anuario")
    ano, url = max(pdfs)
    return ano, url if url.startswith("http") else WEB + url


def texto_pdf(ruta: str) -> str:
    import pdfplumber
    with pdfplumber.open(ruta) as doc:
        return "\n".join(p.extract_text() or "" for p in doc.pages)


def main(carpeta: str, pdf_local: str | None = None) -> None:
    salida = Path(carpeta)
    salida.mkdir(parents=True, exist_ok=True)
    if pdf_local:
        ano, url, ruta = int(re.search(r"(20\d\d)", Path(pdf_local).name).group(1)), None, pdf_local
    else:
        ano, url = edicion_mas_reciente()
        print(f"Edición más reciente: {ano} → {url}")
        ruta = str(salida / f"aed-{ano}.pdf")
        r = requests.get(url, headers=HEADERS, timeout=300)
        r.raise_for_status()
        Path(ruta).write_bytes(r.content)
    datos = extraer(texto_pdf(ruta))
    datos.update({
        "version": dt.date.today().isoformat(), "anuario": ano, "url_pdf": url,
        "fuente": f"Ministerio de Educación, Formación Profesional y Deportes. Anuario de Estadísticas Deportivas {ano} "
                  f"(Encuesta de Hábitos Deportivos en España {datos['encuesta']})",
    })
    (salida / "habitos.json").write_text(json.dumps(datos, ensure_ascii=False, indent=1))
    print(f"Anuario {ano}, encuesta {datos['encuesta']}: {len(datos['practica']['ccaa'])} filas de CCAA, "
          f"{len(datos['modalidades'])} modalidades")


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    main(*sys.argv[1:])
