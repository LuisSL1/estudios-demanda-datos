"""Descargas HTTPS robustas frente a servidores con la cadena de certificados incompleta.

Algunos servidores públicos (p. ej. www.ine.es) no envían el certificado intermedio.
Los navegadores lo descargan solos (extensión AIA del certificado); Python no.
Aquí hacemos lo mismo que el navegador: descargamos los intermedios indicados en
el propio certificado y los añadimos a los raíces de confianza de certifi.
La verificación sigue siendo completa: la cadena debe terminar en una raíz de confianza.
"""
from __future__ import annotations

import functools
import os
import socket
import ssl
import tempfile
import time
import urllib.request
from urllib.parse import urlsplit

import certifi
import requests
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID
from cryptography.x509.verification import PolicyBuilder, Store

MAX_INTERMEDIOS = 4


def certificado_servidor(host: str, puerto: int = 443) -> x509.Certificate:
    """Certificado que presenta el servidor (solo para leer de dónde sale su intermedio)."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, puerto), timeout=20) as sock, ctx.wrap_socket(sock, server_hostname=host) as tls:
        return x509.load_der_x509_certificate(tls.getpeercert(binary_form=True))


def url_emisor(cert: x509.Certificate) -> str | None:
    try:
        aia = cert.extensions.get_extension_for_oid(ExtensionOID.AUTHORITY_INFORMATION_ACCESS).value
    except x509.ExtensionNotFound:
        return None
    for d in aia:
        if d.access_method == AuthorityInformationAccessOID.CA_ISSUERS:
            return d.access_location.value
    return None


def _descargar_cert(url: str) -> x509.Certificate:
    with urllib.request.urlopen(url, timeout=20) as r:  # noqa: S310 — URL tomada del propio certificado
        datos = r.read()
    try:
        return x509.load_der_x509_certificate(datos)
    except ValueError:
        return x509.load_pem_x509_certificate(datos)


def intermedios(cert: x509.Certificate, descargar=_descargar_cert) -> list[x509.Certificate]:
    """Sigue la cadena de emisores hasta llegar a un certificado autofirmado (raíz)."""
    cadena = []
    actual = cert
    for _ in range(MAX_INTERMEDIOS):
        url = url_emisor(actual)
        if not url:
            break
        emisor = descargar(url)
        if emisor.subject == emisor.issuer:  # raíz: debe estar ya en certifi
            break
        cadena.append(emisor)
        actual = emisor
    return cadena


def crear_bundle(certs: list[x509.Certificate]) -> str:
    """Fichero con las raíces de certifi + los intermedios descargados."""
    with open(certifi.where(), "rb") as f:
        base = f.read()
    extra = b"".join(c.public_bytes(Encoding.PEM) for c in certs)
    fd, ruta = tempfile.mkstemp(suffix=".pem", prefix="ca_")
    with os.fdopen(fd, "wb") as f:
        f.write(base + b"\n" + extra)
    return ruta


def raices_confianza() -> list[x509.Certificate]:
    with open(certifi.where(), "rb") as f:
        return x509.load_pem_x509_certificates(f.read())


def validar_cadena(host: str, hoja: x509.Certificate, cadena: list[x509.Certificate]) -> None:
    """Comprueba que hoja + intermedios descargados llegan a una raíz de confianza y valen
    para este dominio. Sin esto, un intermedio falso podría colarse como de confianza."""
    verificador = PolicyBuilder().store(Store(raices_confianza())).build_server_verifier(x509.DNSName(host))
    verificador.verify(hoja, cadena)  # lanza excepción si no es válida


@functools.lru_cache(maxsize=16)
def bundle_para(host: str) -> str:
    hoja = certificado_servidor(host)
    cadena = intermedios(hoja)
    try:
        validar_cadena(host, hoja, cadena)
    except Exception as e:  # noqa: BLE001
        raise requests.exceptions.SSLError(f"No se pudo verificar el certificado de {host}: {e}") from e
    return crear_bundle(cadena)


REINTENTOS = 4          # intentos en total
ESPERA_INICIAL = 3      # segundos; se duplica en cada reintento (3, 6, 12)
CODIGOS_TEMPORALES = {429, 500, 502, 503, 504}


class ServicioNoDisponible(RuntimeError):
    """El servidor no responde o devuelve un error temporal tras varios intentos."""


def _get_tls(url: str, **kwargs) -> requests.Response:
    try:
        return requests.get(url, **kwargs)
    except requests.exceptions.SSLError:
        host = urlsplit(url).hostname
        return requests.get(url, verify=bundle_para(host), **kwargs)


def get(url: str, espera_inicial: float = ESPERA_INICIAL, **kwargs) -> requests.Response:
    """Como requests.get, pero:
    - si falla la verificación TLS, completa la cadena de certificados y reintenta;
    - si el servidor da un error temporal (503, 429…) o no responde, reintenta con esperas crecientes.
    Los errores definitivos (404, 403…) se devuelven tal cual para que los trate quien llama.
    """
    host = urlsplit(url).hostname
    ultimo = ""
    for intento in range(REINTENTOS):
        if intento:
            time.sleep(espera_inicial * 2 ** (intento - 1))
        try:
            r = _get_tls(url, **kwargs)
        except requests.exceptions.SSLError:
            raise  # un certificado no válido no se arregla reintentando
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            ultimo = type(e).__name__
            continue
        if r.status_code not in CODIGOS_TEMPORALES:
            return r
        ultimo = f"error {r.status_code}"
        r.close()
    raise ServicioNoDisponible(
        f"{host} no responde ahora mismo ({ultimo}, {REINTENTOS} intentos). "
        "Suele ser temporal: vuelve a intentarlo en unos minutos."
    )
