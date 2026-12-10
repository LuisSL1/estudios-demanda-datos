"""Extracción del Anuario sobre un texto con el formato real del PDF (sin internet)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "procesar"))
import anuario  # noqa: E402

CCAA = ["Andalucía", "Aragón", "Asturias, Principado de", "Balears, Illes", "Canarias", "Cantabria", "Castilla y León",
        "Castilla-La Mancha", "Cataluña", "Comunitat Valenciana", "Extremadura", "Galicia", "Madrid, Comunidad de",
        "Murcia, Region de", "Navarra, Comunidad Foral de", "País Vasco", "Rioja, La", "Ceuta y Melilla"]
EDADES = ["De 15 a 24 años", "De 25 a 34 años", "De 35 a 44 años", "De 45 a 54 años", "De 55 años en adelante"]


def fila(nombre, n, base=50.0):
    return nombre + " " + " ".join(f"{base + i / 10:.1f}".replace(".", ",") for i in range(n))


def texto():
    t = ["11.1. Personas que practican deporte semanalmente ........ 167",  # línea del índice: se ignora
         "11.1. Personas que practican deporte semanalmente por características personales",
         "2010 2015 2020 2022 2024/25", fila("TOTAL", 5), fila("Hombres", 5), fila("Mujeres", 5),
         fila("De 15 a 24 años", 5), fila("De 25 a 54 años", 5), fila("De 55 años en adelante", 5), "Fuente: MEFD",
         "11.2. Personas que practican deporte semanalmente según sexo por comunidad autónoma", fila("TOTAL", 9)]
    t += [fila(c, 9) for c in CCAA] + ["Fuente: MEFD", "11.5. Personas según frecuencia", fila("TOTAL", 12),
                                       fila("Hombres", 12), fila("Mujeres", 12)]
    t += [fila(e, 12, 60 - k) for k, e in enumerate(EDADES)] + [fila("Parado", 12).replace("50,0", "-"), "Fuente: MEFD"]
    t += ["11.6. Personas por comunidad autónoma", fila("TOTAL", 12)] + [fila(c, 12) for c in CCAA] + ["Fuente: MEFD"]
    t += ["11.18. Personas por lugar e instalaciones", fila("TOTAL PRACTICARON", 12), fila("En espacios cerrados", 12),
          fila("Instalaciones deportivas específicas", 12), fila("Otras instalaciones o clubs deportivos privados", 12),
          "Fuente: MEFD", "11.22. Modalidades por edad", fila("TOTAL", 12), fila("Gimnasia intensa", 12),
          fila("Musculación, halterofilia", 12), "Fuente: MEFD"]
    t += ["11.33. Socios por características", fila("TOTAL", 8, 40), fila("Hombres", 8, 40), fila("Mujeres", 8, 40)]
    t += [fila(e, 8, 40) for e in EDADES] + ["Fuente: MEFD", "11.34. Socios por CCAA", fila("TOTAL", 8, 40)]
    t += [fila(c, 8, 40) for c in CCAA] + ["Fuente: MEFD"]
    return "\n".join(t)


def test_extrae_ultima_columna():
    d = anuario.extraer(texto())
    assert d["encuesta"] == "2024/25" and d["encuesta_anterior"] == "2022"
    assert d["practica"]["ccaa"]["13"]["anual_anterior"] == 50.1 and d["practica"]["ccaa"]["13"]["semanal_hombres_anterior"] == 50.4
    assert d["practica"]["semanal_11_1"]["total"] == 50.4  # última de 5 columnas
    assert d["practica"]["ccaa"]["13"]["anual"] == 50.2 and d["practica"]["ccaa"]["13"]["semanal_mujeres"] == 50.8
    assert d["practica"]["personas"]["55+"]["semanal"] == 56.5  # 60 - 4 + 0,5
    assert d["socios"]["ccaa"]["18-19"] == {"total": 40.1, "publicos": 40.2, "privados": 40.3}
    assert d["instalaciones"]["clubs_privados"]["25-54"] == 50.8
    assert d["instalaciones"]["clubs_privados"]["total_anterior"] == 50.1
    assert d["modalidades"]["Gimnasia intensa"]["55+"] == 51.1


def test_formato_inesperado_falla():
    with pytest.raises(ValueError, match="formato esperado|No se encuentra"):
        anuario.extraer(texto().replace("Madrid, Comunidad de", "Madrid"))


@pytest.mark.skipif(not Path("/home/claude/scratch/anuario/aed-2026.pdf").exists(), reason="PDF real no disponible")
def test_pdf_real_2026(tmp_path):
    anuario.main(str(tmp_path), "/home/claude/scratch/anuario/aed-2026.pdf")
    import json
    d = json.loads((tmp_path / "habitos.json").read_text())
    assert d["anuario"] == 2026 and d["encuesta"] == "2024/25"
    assert d["practica"]["ccaa"]["13"]["semanal"] == 56.8 and d["socios"]["ccaa"]["13"]["privados"] == 33.9
    assert d["socios"]["personas"]["25-34"]["total"] == 56.9
    assert d["instalaciones"]["instalaciones_especificas"]["total"] == 66.0
    assert d["instalaciones"]["instalaciones_especificas"]["total_anterior"] == 52.8
    m = d["practica"]["ccaa"]["13"]
    assert (m["anual_anterior"], m["semanal_anterior"], m["semanal_hombres_anterior"], m["semanal_mujeres_anterior"]) == (62.0, 56.8, 64.1, 50.2)
    assert d["practica"]["ccaa"]["total"]["anual_anterior"] == 57.3 and d["encuesta_anterior"] == "2022"
