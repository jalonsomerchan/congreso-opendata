"""Conexiones prudentes a las fuentes oficiales de datos abiertos."""
from __future__ import annotations

import csv
import json
import sys
import time
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen
from xml.etree import ElementTree

DEFAULT_USER_AGENT = "CongresoOpenData/1.0 (+https://github.com/jalonsomerchan/congreso-opendata)"
RETRYABLE = {408, 429, 500, 502, 503, 504}
# Un código reservado y tipado: no se confunde un 403 con errores del programa.
SOURCE_FORBIDDEN = 77


def source_exit_code(exc):
    return SOURCE_FORBIDDEN if isinstance(exc, HTTPError) and exc.code == 403 else 1


class InvalidSource(ValueError):
    """Respuesta sin datos válidos: conservar el último dato conocido."""


def fetch(request, *, timeout):
    """Tres intentos como máximo, solo para errores transitorios.

    No reintentar 401/403/404 ni intentar eludir restricciones del proveedor.
    Un Retry-After largo se respeta dejando la descarga para otra ejecución.
    """
    for attempt in range(3):
        try:
            with urlopen(request, timeout=timeout) as response:
                raw = response.read()
                charset = response.headers.get_content_charset() or "utf-8"
                return raw.decode(charset, errors="replace")
        except HTTPError as exc:
            if exc.code not in RETRYABLE or attempt == 2:
                raise
            delay = 2 ** (attempt + 1)
            retry_after = (exc.headers or {}).get("Retry-After")
            if retry_after:
                if not retry_after.isdigit() or int(retry_after) > 60:
                    raise
                delay = max(delay, int(retry_after))
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
            delay = 2 ** (attempt + 1)
        print(f"Error transitorio. Reintento en {delay}s: {request.full_url}", file=sys.stderr)
        time.sleep(delay)
    raise AssertionError("Reintentos agotados")


def stop_downloads(exc):
    return isinstance(exc, HTTPError) and exc.code in {401, 403, 429}


class LinksParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)


def official_links(html, source_page):
    """Solo vínculos de descarga publicados en la página, del mismo origen."""
    parser = LinksParser()
    parser.feed(html)
    source = urlsplit(source_page)
    for href in parser.links:
        url = urljoin(source_page, href)
        parsed = urlsplit(url)
        if parsed.scheme == "https" and parsed.netloc == source.netloc:
            yield url


def validate_json(text):
    payload = json.loads(text)
    if not isinstance(payload, (dict, list)):
        raise InvalidSource("El JSON no contiene un objeto ni una lista de datos")
    if isinstance(payload, dict) and (not payload or (
        set(payload) <= {"error", "errors", "message", "status", "code", "detail", "success"}
        and any(key in payload for key in ("error", "errors", "message", "detail"))
    )):
        raise InvalidSource("El JSON parece una respuesta de error, no un dataset")
    return payload


def validate_resource(text, extension):
    if not text.strip() or text.lstrip().lower().startswith(("<!doctype html", "<html")):
        raise InvalidSource("El recurso está vacío o contiene HTML, no datos")
    if extension == "json":
        return validate_json(text)
    if extension == "xml":
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError as exc:
            raise InvalidSource("XML no válido") from exc
        if root.tag.rsplit("}", 1)[-1].lower() in {"html", "error"}:
            raise InvalidSource("Respuesta de error en vez de XML de datos")
    if extension == "csv":
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
            if len(next(csv.reader(text.splitlines(), dialect))) < 2:
                raise InvalidSource("CSV sin columnas de datos")
        except (csv.Error, StopIteration) as exc:
            raise InvalidSource("CSV no válido") from exc
    return text
