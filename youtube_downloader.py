#!/usr/bin/env python3
"""Search YouTube and extract structured metadata with yt-dlp.

This replaces the former Bash youtubesearch/listadeprogramasyt pipeline with
one Python command. Search results selectively recover missing descriptions and
channel identity by default. Channel /videos listings inherit channel identity
from their parent listing and tolerate missing per-video descriptions without
opening thousands of watch pages. Use --complete-metadata to explicitly recover
missing duration/date/views even for channel listings, --no-metadata-fallback to
disable selective recovery, or --full to extract every result individually.
Results are written incrementally
in relevance order: the output file is created immediately and each completed
search target is appended after its missing metadata has been hydrated. It never
downloads media files.

Examples:
    python3 youtubesearch.py 'intitle:"Jornal Nacional"' > results.tsv
    python3 youtubesearch.py 'intitle:"Fantástico" --extractyear:90-99'
    python3 youtubesearch.py 'intitle:"Hebe" --extractyear:"90-99"'
    python3 youtubesearch.py --search-page 'lost television'  # search page first; selective metadata recovery
    python3 youtubesearch.py --full --pt-br --scroll 500 'lost television'  # visit each video
    python3 youtubesearch.py --original-titles --scroll 500 'lost television'  # title-only watch-page recovery
    python3 youtubesearch.py --search-language en 'lost television'  # prefer English-translated metadata
    python3 youtubesearch.py --source-language pt 'Jornal Nacional'  # use the primary/original Portuguese titles
    python3 youtubesearch.py --json 'old Brazilian commercials' > results.json
    python3 youtubesearch.py https://www.youtube.com/@channelhandle
    python3 youtubesearch.py --batch-file urls.txt --output videos.tsv
    python3 youtubesearch.py --no-metadata-fallback 'lost television'  # disable watch-page recovery

Cookie fallback (only for explicit sign-in, age, consent, or access gates):
    python3 youtubesearch.py
    # With no query, the script interactively asks what to search for.
    python3 youtubesearch.py QUERY
    # If YouTube requires a signed-in session, the script asks permission,
    # lets you choose Firefox/Google, and remembers the profile path.
    python3 youtubesearch.py --browser firefox QUERY

Explicit profile settings can also be supplied with --browser-profile,
YOUTUBESEARCH_BROWSER_PROFILE, or the existing exported `browservariable`.
If no browser is configured, the script asks after an extraction failure.
A profile path entered interactively is saved in the platform config directory;
cookie values are never saved by this script.

Requires Python 3.11+ and yt-dlp[default]. YouTube full extraction also needs a supported
JavaScript runtime (Deno is yt-dlp's default). Results are saved to UNIXTIME.tsv by default (or --output); use --output - for stdout.
Diagnostics and progress are written to stderr.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import inspect
import json
import os
import re
import shlex
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any, Iterable, Iterator
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit, urlunsplit

# ---------------------------------------------------------------------------
# Interface language
# ---------------------------------------------------------------------------
# Choose the language used for the terminal guide, interactive prompts, and
# common interface messages. This does NOT change YouTube search/metadata
# language; use --search-language, --source-language, or --pt-br for that separate purpose.
# Supported values: "en" (English) and "pt-BR" (Brazilian Portuguese).
# ---------------------------------------------------------------------------
# YouTube title language (used only with --original-titles)
# ---------------------------------------------------------------------------
# Optional translated-metadata preference for the watch-page title-recovery pass.
# Leave this as None to use the video's primary/original title field.
# A value such as "pt" or "ja" requests translated metadata in that language.
# The command-line option --title-language overrides this setting.
INTERFACE_LANGUAGE = "pt-BR"  # Change to "pt-BR" to use the Brazilian Portuguese interface.
TITLE_LANGUAGE = None

VERSION = "2.5.17"

# ---------------------------------------------------------------------------
# Interface translations
# ---------------------------------------------------------------------------

_UI_PT_BR = {
    "search / file / python command: ": "pesquisa / arquivo / comando python: ",
    "Allow one authenticated retry using browser cookies? [y/N]: ": "Permitir uma tentativa autenticada usando os cookies do navegador? [s/N]: ",
    "Browser for the retry [firefox/google] (default firefox, 'skip' to cancel): ": "Navegador para a nova tentativa [firefox/google] (padrão firefox, 'skip' para cancelar): ",
    "Browser profile name/path (leave blank for yt-dlp auto-detection): ": "Nome/caminho do perfil do navegador (deixe vazio para detecção automática do yt-dlp): ",
    "Choose firefox or google, or type 'skip' to cancel.": "Escolha firefox ou google, ou digite 'skip' para cancelar.",
    "Cancelled.": "Cancelado.",
    "Please enter a search query, file path, or Python command.": "Digite uma pesquisa, o caminho de um arquivo ou um comando Python.",
    "Please try again.": "Tente novamente.",
    "Could not parse those options. Paste a complete Python command or enter a search query.": "Não foi possível interpretar essas opções. Cole um comando Python completo ou digite uma pesquisa.",
    "No input received (input closed).": "Nenhuma entrada recebida (a entrada foi encerrada).",
    "[cookie fallback cancelled]": "[tentativa com cookies cancelada]",
    "[cookie fallback declined] Continuing without browser cookies.": "[tentativa com cookies recusada] Continuando sem os cookies do navegador.",
    "[cookie fallback skipped] YouTube rejected anonymous extraction, but this run has no interactive terminal for cookie-access approval. Re-run with --yes-cookies and a configured --browser, or run interactively.": "[tentativa com cookies ignorada] O YouTube recusou a extração anônima, mas esta execução não tem um terminal interativo para aprovar o acesso aos cookies. Execute novamente com --yes-cookies e --browser configurado, ou execute em modo interativo.",
    "[authorization required] YouTube reported an explicit access restriction.\nReason: {reason}\nUsing browser cookies lets yt-dlp read your local browser session for this retry.\nCookie values are not written to the youtubesearch config file.\n": "[autorização necessária] O YouTube informou uma restrição explícita de acesso.\nMotivo: {reason}\nO uso de cookies permite que o yt-dlp leia a sessão local do seu navegador nesta tentativa.\nOs valores dos cookies não são gravados no arquivo de configuração do youtubesearch.\n",
    "[cookie fallback skipped] No browser is configured. Specify --browser firefox|google and --yes-cookies for a non-interactive run.": "[tentativa com cookies ignorada] Nenhum navegador foi configurado. Informe --browser firefox|google e --yes-cookies para uma execução não interativa.",
    "[cookie fallback] Approved {browser} browser-cookie retry.": "[tentativa com cookies] Tentativa autorizada usando os cookies do navegador {browser}.",
    "[cookie config] Saved browser selection/profile path to: {path}": "[configuração de cookies] Navegador/perfil salvo em: {path}",
    "[cookie config warning] Could not save browser settings: {error}": "[aviso de configuração de cookies] Não foi possível salvar as configurações do navegador: {error}",
    "Error: no valid search term, file, or command was supplied and stdin is not interactive.\nProvide a query/URL, a batch file, or a complete youtubesearch.py command.": "Erro: nenhum termo de pesquisa, arquivo ou comando válido foi informado e a entrada não é interativa.\nInforme uma pesquisa/URL, um arquivo em lote ou um comando youtubesearch.py completo.",
    "usage: ": "uso: ",
    "options": "opções",
    "options:": "opções:",
    "positional arguments": "argumentos posicionais",
    "positional arguments:": "argumentos posicionais:",
    "optional arguments": "argumentos opcionais",
    "optional arguments:": "argumentos opcionais:",
    "show this help message and exit": "mostra esta mensagem de ajuda e encerra",
    "Search YouTube and return video/channel/playlist metadata as JSON or TSV. Direct playlists use lazy per-video extraction so records can be saved while the playlist is enumerated. Browser cookies are requested only after an explicit access gate.": "Pesquisa no YouTube e retorna metadados de vídeos/canais/playlists em JSON ou TSV. Playlists diretas usam extração sob demanda de cada vídeo, permitindo salvar os registros durante a enumeração. Cookies do navegador só são solicitados após uma restrição explícita de acesso.",
    "Use flat-first search listings; direct playlists still stream full entries lazily when metadata recovery is enabled": "Usa primeiro as listagens da pesquisa; playlists diretas ainda transmitem entradas completas sob demanda quando a recuperação de metadados está ativada.",
    "Open individual videos for richer metadata and more precise publication dates": "Abre vídeos individualmente para obter metadados mais completos e datas de publicação mais precisas.",
    "Maximum number of results per search target": "Número máximo de resultados por pesquisa.",
    "Read one YouTube URL or search query per line; each line may have its own --extractyear range": "Lê uma URL do YouTube ou pesquisa por linha; cada linha pode ter seu próprio intervalo --extractyear.",
    "Output format (default: tsv)": "Formato de saída (padrão: tsv).",
    "JSON array output": "Saída como lista JSON.",
    "Tab-separated output": "Saída separada por tabulações (TSV).",
    "Output filename (default: current Unix timestamp with .tsv/.json); use - for stdout": "Nome do arquivo de saída (padrão: timestamp Unix atual com .tsv/.json); use - para stdout.",
    "Filter result types (default: all)": "Filtra os tipos de resultado (padrão: todos).",
    "Minimum length in seconds or H:MM:SS": "Duração mínima em segundos ou H:MM:SS.",
    "Maximum length in seconds or H:MM:SS": "Duração máxima em segundos ou H:MM:SS.",
    "Only titles containing this text": "Somente títulos que contenham este texto.",
    "Only channel/uploader names containing this text": "Somente canais ou nomes de usuários que contenham este texto.",
    "Minimum views (supports K, M, B)": "Número mínimo de visualizações (aceita K, M, B).",
    "Maximum views (supports K, M, B)": "Número máximo de visualizações (aceita K, M, B).",
    "Only results on/after YYYY-MM-DD, YYYYMMDD, 7d, 2w, 3mo, 1y": "Somente resultados em/depois de YYYY-MM-DD, YYYYMMDD, 7d, 2w, 3mo ou 1y.",
    "Sort order (default: relevance)": "Ordem de classificação (padrão: relevance).",
    "Prefer Brazilian Portuguese translated metadata": "Prefere metadados traduzidos para português brasileiro.",
    "YouTube/InnerTube translated-metadata language (default: video's primary language; --pt-br selects pt unless overridden)": "Idioma dos metadados traduzidos do YouTube/InnerTube (padrão: idioma principal do vídeo; --pt-br seleciona pt, salvo substituição).",
    "Known source language of the videos. Prefers this language in search and automatically recovers each video's primary/original title": "Idioma original conhecido dos vídeos. Prioriza esse idioma na pesquisa e recupera automaticamente o título principal/original de cada vídeo.",
    "(Default) Recover search videos missing description/channel identity; channel listings inherit identity and tolerate missing descriptions": "(Padrão) Recupera vídeos da pesquisa sem descrição/identidade do canal; listagens de canais herdam a identidade e toleram descrições ausentes.",
    "Also recover videos missing duration, upload date, or view count; on channel listings this explicitly enables per-video hydration": "Também recupera vídeos sem duração, data de envio ou visualizações; em listagens de canais, ativa explicitamente a consulta individual de cada vídeo.",
    "Fetch each result's watch page only to replace YouTube's auto-translated flat-search title": "Acessa a página de cada resultado apenas para substituir o título traduzido automaticamente pelo YouTube na pesquisa simplificada.",
    "Optional yt-dlp YouTube language preference for --original-titles (e.g. hu); asks for translations in that language, not a guaranteed original-title switch": "Preferência opcional de idioma do YouTube/yt-dlp para --original-titles (ex.: hu); solicita traduções nesse idioma, mas não garante a troca para o título original.",
    "Skip individual watch-page recovery; keep search-page metadata only": "Ignora a recuperação individual nas páginas dos vídeos; mantém somente os metadados da página de pesquisa.",
    "Keep playlist results as links; do not expand or enumerate their videos during a search": "Mantém os resultados de playlists como links; não abre nem enumera os vídeos dessas playlists durante a pesquisa.",
    "Suppress the startup example-command list": "Oculta a lista inicial de exemplos de comandos.",
    "Retry failed extraction using browser cookies: firefox[:PROFILE] or google[:PROFILE] (google maps to Chrome)": "Tenta novamente extrações com falha usando cookies: firefox[:PROFILE] ou google[:PROFILE] (google equivale ao Chrome).",
    "Browser for cookie fallback; alias for --cookies-from-browser": "Navegador para a tentativa com cookies; alias de --cookies-from-browser.",
    "Browser profile name/path used only for the cookie retry; Windows and WSL paths are translated": "Nome/caminho do perfil usado apenas na tentativa com cookies; caminhos do Windows e WSL são convertidos.",
    "Path for saved interactive browser/profile settings (default: platform config directory)": "Caminho para salvar as configurações interativas de navegador/perfil (padrão: diretório de configuração da plataforma).",
    "Explicitly approve browser-cookie access without a prompt; required for non-interactive authenticated retries": "Autoriza explicitamente o acesso aos cookies sem perguntar; necessário para tentativas autenticadas não interativas.",
    "Disable interactive approval prompts; authenticated retries require --yes-cookies": "Desativa perguntas de autorização; tentativas autenticadas exigem --yes-cookies.",
    "Enable a JS runtime (repeatable): deno, node, quickjs, or bun; optional executable path": "Ativa um runtime JavaScript (repetível): deno, node, quickjs ou bun; caminho do executável opcional.",
    "Show yt-dlp diagnostics on stderr": "Mostra diagnósticos do yt-dlp no stderr.",
    "Run offline tests for parsing/normalization and exit": "Executa testes offline de análise/normalização e encerra.",
    "A quoted YouTube search query or YouTube URL; use -- before a query beginning with '-'": "Uma pesquisa do YouTube entre aspas ou URL do YouTube; use -- antes de uma pesquisa iniciada com '-'.",
}


def ui_text(message: str, **values: Any) -> str:
    """Translate a terminal-interface message using INTERFACE_LANGUAGE."""
    language = str(INTERFACE_LANGUAGE or "en").strip().casefold().replace("_", "-")
    translated = _UI_PT_BR.get(message, message) if language in {"pt-br", "pt"} else message
    try:
        return translated.format(**values) if values else translated
    except (KeyError, IndexError, ValueError):
        # Keep diagnostics usable even if a translated template is incomplete.
        return translated


# ---------------------------------------------------------------------------
# Genuser value helpers
# ---------------------------------------------------------------------------

def first(mapping: Any, *keys: str) -> Any:
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        value = mapping.get(key)
        if value is not None and value != "":
            return value
    return None


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def clean_tsv_field(value: Any) -> str:
    """Keep non-synopsis TSV cells on one physical line."""
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return re.sub(r"[\t\r\n]+", " ", str(value)).strip()


def is_empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def normalize_text(value: Any) -> str:
    text = html.unescape(str(value or "")).replace("\xa0", " ")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"\s+", " ", text).strip().casefold()


def yt_dlp_version_tuple(version: Any) -> tuple[int, int, int] | None:
    """Parse the date portion of stable/nightly yt-dlp version strings."""
    match = re.search(r"(20\d{2})\.(\d{1,2})\.(\d{1,2})", str(version or ""))
    return tuple(int(part) for part in match.groups()) if match else None


# ---------------------------------------------------------------------------
# Dates: absolute dates plus localized YouTube relative dates
# ---------------------------------------------------------------------------

NUMBER_WORDS = {
    "um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3,
    "quatro": 4, "cinco": 5, "seis": 6, "sete": 7,
    "oito": 8, "nove": 9, "dez": 10,
}

UNIT_PATTERN = (
    r"seconds?|secs?|segundos?|seg|s|"
    r"minutes?|mins?|minutos?|min|"
    r"hours?|hrs?|horas?|h|"
    r"days?|dias?|d|"
    r"weeks?|wks?|semanas?|sem|wk|"
    r"months?|mos?|meses?|mes|mo|"
    r"years?|yrs?|anos?|ano|yr|y"
)

DATE_PATTERN = re.compile(
    r"""
    (?<!\w)
    (?:(?:ha|hace)\s+)?
    (?:(?:mais|cerca)\s+de\s+|(?:more\s+than|over)\s+)?
    (?P<number>\d+(?:[.,]\d+)?|um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez)
    \s*
    (?P<unit>""" + UNIT_PATTERN + r""")
    (?!\w)
    (?:\s+(?:ago|atras))?
    """,
    re.IGNORECASE | re.VERBOSE,
)


# yt-dlp can return relative publication labels in Lao when that locale was
# explicitly requested (or supplied by an older configuration). Keep parsing
# support for values such as "3 ປີກ່ອນ" and "໓ ປີກ່ອນ".
LAO_DIGIT_TRANSLATION = str.maketrans("໐໑໒໓໔໕໖໗໘໙", "0123456789")
LAO_RELATIVE_DATE_PATTERN = re.compile(
    r"(?P<number>\d+(?:[.,]\d+)?)\s*"
    r"(?P<unit>ວິນາທີ|ວິ\.?|ນາທີ|ນທ\.?|ຊົ່ວໂມງ|ຊມ\.?|"
    r"ມື້|ອາທິດ|ອທ\.?|ເດືອນ|ດ\.?|ໄຕຣມາດ|ຕມ\.?|ປີ)"
    r"\s*ກ່ອນ"
)
LAO_RELATIVE_UNIT_SECONDS = {
    "ວິນາທີ": 1,
    "ວິ": 1,
    "ນາທີ": 60,
    "ນທ": 60,
    "ຊົ່ວໂມງ": 3600,
    "ຊມ": 3600,
    "ມື້": 86400,
    "ອາທິດ": 7 * 86400,
    "ອທ": 7 * 86400,
    "ເດືອນ": 30.436875 * 86400,
    "ດ": 30.436875 * 86400,
    "ໄຕຣມາດ": 3 * 30.436875 * 86400,
    "ຕມ": 3 * 30.436875 * 86400,
    "ປີ": 365.2425 * 86400,
}


def raw_locale_text(text: Any) -> str:
    """Normalize whitespace/entities without stripping script-specific marks."""
    value = html.unescape(str(text or "")).replace("\xa0", " ")
    return re.sub(r"\s+", " ", value).strip()


def is_estimated_date_text(text: Any) -> bool:
    if not text:
        return False
    raw_value = raw_locale_text(text)
    value = normalize_text(text).translate(LAO_DIGIT_TRANSLATION)
    if LAO_RELATIVE_DATE_PATTERN.search(raw_value.translate(LAO_DIGIT_TRANSLATION)):
        return True
    if re.search(r"(?:ມື້ນີ້|ມື້ວານ|ຕອນນີ້)", raw_value):
        return True
    if re.search(r"(?<!\d)\d{4}-\d{1,2}-\d{1,2}(?!\d)", value):
        return False
    if re.search(r"(?<!\d)\d{1,2}/\d{1,2}/(?:19\d{2}|20\d{2})(?!\d)", value):
        return False
    if re.fullmatch(r"(?:19|20)\d{2}", value):
        return True
    if re.search(r"\b(today|now|hoje|agora|yesterday|ontem)\b", value):
        return True
    return (
        DATE_PATTERN.search(value) is not None
        or LAO_RELATIVE_DATE_PATTERN.search(value) is not None
    )


def parse_relative_timestamp(text: Any, *, now: dt.datetime | None = None) -> int | None:
    """Parse text used by YouTube for approximate publication dates."""
    if not text:
        return None
    raw_value = raw_locale_text(text)
    value = normalize_text(text).translate(LAO_DIGIT_TRANSLATION)
    current = now or dt.datetime.now(dt.timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    else:
        current = current.astimezone(dt.timezone.utc)

    if re.search(r"\b(today|now|hoje|agora)\b", value) or re.search(r"(?:ມື້ນີ້|ຕອນນີ້)", raw_value):
        return int(current.timestamp())
    if re.search(r"\b(yesterday|ontem)\b", value) or "ມື້ວານ" in raw_value:
        return int((current - dt.timedelta(days=1)).timestamp())

    year_match = re.fullmatch(r"((?:19|20)\d{2})", value)
    if year_match:
        year = int(year_match.group(1))
        return int(dt.datetime(year, 1, 1, tzinfo=dt.timezone.utc).timestamp())

    match = re.search(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)", value)
    if match:
        try:
            value_date = dt.datetime(*(int(part) for part in match.groups()), tzinfo=dt.timezone.utc)
            return int(value_date.timestamp())
        except ValueError:
            return None

    match = re.search(r"(?<!\d)(\d{1,2})/(\d{1,2})/((?:19|20)\d{2})(?!\d)", value)
    if match:
        try:
            day, month, year = (int(part) for part in match.groups())
            return int(dt.datetime(year, month, day, tzinfo=dt.timezone.utc).timestamp())
        except ValueError:
            return None

    # normalize_text removes combining marks for Latin accent-insensitive
    # matching. Lao uses those marks as letters, so match the original Unicode
    # spelling here instead of the accent-stripped form.
    lao_value = raw_locale_text(text).translate(LAO_DIGIT_TRANSLATION)
    lao_match = LAO_RELATIVE_DATE_PATTERN.search(lao_value)
    if lao_match:
        try:
            amount = float(lao_match.group("number").replace(",", "."))
        except ValueError:
            return None
        unit = lao_match.group("unit").rstrip(".")
        seconds = amount * LAO_RELATIVE_UNIT_SECONDS[unit]
        try:
            return int((current - dt.timedelta(seconds=seconds)).timestamp())
        except (ValueError, OverflowError, OSError):
            return None

    match = DATE_PATTERN.search(value)
    if not match:
        return None
    number_text = match.group("number")
    amount = float(NUMBER_WORDS[number_text]) if number_text in NUMBER_WORDS else None
    if amount is None:
        try:
            amount = float(number_text.replace(",", "."))
        except ValueError:
            return None
    unit = match.group("unit").casefold()
    if unit.startswith(("second", "sec", "seg")) or unit == "s":
        seconds = amount
    elif unit.startswith(("minute", "min")):
        seconds = amount * 60
    elif unit.startswith(("hour", "hr", "hora")) or unit == "h":
        seconds = amount * 3600
    elif unit.startswith(("day", "dia")) or unit == "d":
        seconds = amount * 86400
    elif unit.startswith(("week", "wk", "sem")):
        seconds = amount * 7 * 86400
    elif unit.startswith(("month", "mo", "mes")):
        seconds = amount * 30.436875 * 86400
    elif unit.startswith(("year", "yr", "ano")) or unit == "y":
        seconds = amount * 365.2425 * 86400
    else:
        return None
    try:
        return int((current - dt.timedelta(seconds=seconds)).timestamp())
    except (ValueError, OverflowError, OSError):
        return None


def parse_date(value: Any, *, now: dt.date | None = None) -> dt.date | None:
    """Parse ISO dates, yt-dlp dates, year-only values, and relative filters."""
    if value is None or value == "":
        return None
    text = str(value).strip().rstrip("*").casefold()
    today = now or dt.datetime.now(dt.timezone.utc).date()

    relative = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(d|day|days|dias?|w|wk|weeks?|semanas?|mo|mos|months?|meses?|y|yr|years?|anos?)", text)
    if relative:
        amount = float(relative.group(1).replace(",", "."))
        unit = relative.group(2)
        if unit in {"d", "day", "days", "dia", "dias"}:
            delta = dt.timedelta(days=amount)
        elif unit in {"w", "wk", "week", "weeks", "semana", "semanas"}:
            delta = dt.timedelta(weeks=amount)
        elif unit in {"mo", "mos", "month", "months", "meses"}:
            delta = dt.timedelta(days=amount * 30.436875)
        else:
            delta = dt.timedelta(days=amount * 365.2425)
        return today - delta

    if re.fullmatch(r"(?:19|20)\d{2}", text):
        return dt.date(int(text), 1, 1)
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%Y/%m/%d", "%Y-%m"):
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    # Also accept localized relative text, useful when users pass "há 3 anos".
    timestamp = parse_relative_timestamp(text)
    if timestamp is not None:
        return dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).date()
    return None


def get_upload_date(data: dict[str, Any]) -> dt.date | None:
    raw = first(data, "upload_date", "release_date", "_upload_date_text")
    if raw:
        parsed = parse_date(raw)
        if parsed:
            return parsed
        relative_timestamp = parse_relative_timestamp(raw)
        if relative_timestamp is not None:
            return dt.datetime.fromtimestamp(relative_timestamp, dt.timezone.utc).date()
    timestamp = first(data, "timestamp", "release_timestamp")
    if timestamp is not None:
        try:
            return dt.datetime.fromtimestamp(float(timestamp), dt.timezone.utc).date()
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    year = first(data, "release_year")
    if year is not None:
        try:
            year = int(year)
            if 1000 <= year <= 9999:
                return dt.date(year, 1, 1)
        except (ValueError, TypeError):
            pass
    return None


def date_fields(data: dict[str, Any]) -> tuple[str, str, bool]:
    # Preserve YouTube's original relative label when the search-page renderer
    # exposes it. The ISO/compact values remain calculated estimates and carry
    # an asterisk so they cannot be mistaken for exact publication dates.
    raw = clean_text(first(data, "_upload_date_text", "upload_date", "release_date"))
    estimated = (
        bool(data.get("_upload_date_estimated"))
        or raw.endswith("*")
        or bool(raw and is_estimated_date_text(raw))
        or (not raw and first(data, "release_year") is not None)
    )
    date_value = get_upload_date(data)
    if date_value is None:
        # Keep an unknown/unparseable source value rather than silently erasing it.
        return raw, raw, estimated
    iso = date_value.isoformat() + ("*" if estimated else "")
    compact = date_value.strftime("%Y%m%d") + ("*" if estimated else "")
    return iso, compact, estimated


def upload_date_display(data: dict[str, Any], compact_date: str, estimated: bool) -> str:
    """Return the source's human-readable date, marking relative estimates with *."""
    relative_text = clean_text(data.get("_upload_date_text"))
    if relative_text:
        if estimated and not relative_text.endswith("*"):
            return relative_text + "*"
        return relative_text
    if estimated and compact_date and not compact_date.endswith("*"):
        return compact_date + "*"
    return compact_date


# ---------------------------------------------------------------------------
# yt-dlp's YouTube tab date patch
# ---------------------------------------------------------------------------

def _collect_strings(value: Any, depth: int = 0) -> Iterator[str]:
    if depth > 10:
        return
    if isinstance(value, str):
        if value:
            yield value
    elif isinstance(value, list):
        for item in value:
            yield from _collect_strings(item, depth + 1)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _collect_strings(item, depth + 1)


def install_ytdlp_date_patch(debug: bool = False) -> None:
    """Keep the existing localized date recovery, adapted to yt-dlp's API."""
    try:
        from yt_dlp.extractor.youtube._tab import YoutubeTabBaseInfoExtractor
    except ImportError as exc:
        raise RuntimeError(
            "This yt-dlp build does not expose YoutubeTabBaseInfoExtractor; "
            "update yt-dlp to a current release."
        ) from exc

    cls = YoutubeTabBaseInfoExtractor
    if getattr(cls, "_youtubesearch_date_patch_installed", False):
        return

    required_methods = ("_parse_time_text", "_extract_video")
    missing_methods = [name for name in required_methods if not callable(getattr(cls, name, None))]
    if missing_methods:
        raise RuntimeError(
            "Installed yt-dlp has an incompatible YouTube tab API "
            f"(missing {', '.join(missing_methods)}); update yt-dlp."
        )

    original_parse = cls._parse_time_text
    original_extract_video = cls._extract_video
    original_extract_lockup = getattr(cls, "_extract_lockup_view_model", None)
    try:
        parse_supports_report_failure = "report_failure" in inspect.signature(original_parse).parameters
    except (TypeError, ValueError):
        parse_supports_report_failure = False

    def mark_parsed_estimated_date(self: Any, entry: Any) -> None:
        if not isinstance(entry, dict) or entry.get("timestamp") is None:
            return
        try:
            seen = getattr(self, "_youtubesearch_approximate_timestamps", set())
            if int(float(entry["timestamp"])) in seen:
                entry["_upload_date_estimated"] = True
        except (ValueError, TypeError, OverflowError):
            pass

    def attach_date(entry: Any, candidates: Iterable[Any], source: str) -> bool:
        if not isinstance(entry, dict):
            return False
        unique_candidates = list(dict.fromkeys(str(x) for x in candidates if x))
        for candidate in unique_candidates:
            timestamp = parse_relative_timestamp(candidate)
            if timestamp is None:
                continue
            estimated = is_estimated_date_text(candidate)
            if estimated:
                entry["_upload_date_text"] = candidate.strip()
                entry["_upload_date_estimated"] = True
            if entry.get("timestamp") is not None:
                return True
            date_value = dt.datetime.fromtimestamp(timestamp, dt.timezone.utc)
            entry["timestamp"] = timestamp
            entry["upload_date"] = date_value.strftime("%Y%m%d")
            entry["_upload_date_estimated"] = estimated
            if debug:
                print(
                    f"[DATE FOUND] ID={entry.get('id', '')} SOURCE={source} "
                    f"TEXT={candidate!r} DATE={entry['upload_date']} "
                    f"ESTIMATED={entry['_upload_date_estimated']}",
                    file=sys.stderr,
                )
            return True
        if debug:
            print(f"[DATE MISSING] ID={entry.get('id', '')} SOURCE={source} CANDIDATES={unique_candidates!r}", file=sys.stderr)
        return False

    def patched_parse_time_text(self: Any, text: Any, *args: Any, **kwargs: Any) -> Any:
        timestamp = parse_relative_timestamp(text)
        if timestamp is not None:
            if is_estimated_date_text(text):
                seen = getattr(self, "_youtubesearch_approximate_timestamps", None)
                if seen is not None:
                    seen.add(int(timestamp))
            if debug:
                print(f"[DATE PARSED] {text!r} -> {timestamp}", file=sys.stderr)
            return timestamp
        try:
            if parse_supports_report_failure:
                return original_parse(self, text, *args, **kwargs)
            return original_parse(self, text)
        except Exception as exc:  # preserve yt-dlp's recovery behavior on odd text
            if debug:
                print(f"[DATE PARSE ERROR] {text!r}: {exc!r}", file=sys.stderr)
            return None

    def patched_extract_video(self: Any, renderer: dict[str, Any]) -> Any:
        self._youtubesearch_approximate_timestamps = set()
        entry = original_extract_video(self, renderer)
        mark_parsed_estimated_date(self, entry)
        if not isinstance(entry, dict):
            return entry
        candidates: list[str] = []
        for key in ("publishedTimeText", "videoInfo", "timestampText"):
            candidates.extend(_collect_strings(renderer.get(key)))
        navigation = renderer.get("navigationEndpoint")
        if isinstance(navigation, dict):
            reel_header = (
                navigation.get("reelWatchEndpoint", {}).get("overlay", {})
                .get("reelPlayerOverlayRenderer", {})
                .get("reelPlayerHeaderSupportedRenderers", {})
                .get("reelPlayerHeaderRenderer", {})
            )
            if isinstance(reel_header, dict):
                candidates.extend(_collect_strings(reel_header.get("timestampText")))
        # Capture the visible source label even when yt-dlp already parsed its
        # approximate timestamp. This lets output retain e.g. "3 years ago*".
        attach_date(entry, candidates, "videoRenderer")
        mark_parsed_estimated_date(self, entry)
        return entry

    def patched_extract_lockup(self: Any, view_model: dict[str, Any]) -> Any:
        self._youtubesearch_approximate_timestamps = set()
        entry = original_extract_lockup(self, view_model)
        mark_parsed_estimated_date(self, entry)
        if not isinstance(entry, dict):
            return entry
        metadata = view_model.get("metadata") or {}
        lockup_metadata = metadata.get("lockupMetadataViewModel") or {}
        content_metadata = (lockup_metadata.get("metadata") or {}).get("contentMetadataViewModel") or {}
        candidates: list[str] = []
        rows = content_metadata.get("metadataRows") or []
        for row in rows:
            if not isinstance(row, dict):
                continue
            for part in row.get("metadataParts") or []:
                if isinstance(part, dict):
                    candidates.extend(_collect_strings(part.get("text")))
                    candidates.extend(_collect_strings(part.get("accessibilityLabel")))
                    candidates.extend(_collect_strings(part.get("accessibilityData")))
        candidates.extend(_collect_strings(view_model.get("publishedTimeText")))
        candidates.extend(_collect_strings(view_model.get("timestampText")))
        attach_date(entry, candidates, "lockup-metadataRows")
        mark_parsed_estimated_date(self, entry)
        return entry

    cls._parse_time_text = patched_parse_time_text
    cls._extract_video = patched_extract_video
    if original_extract_lockup is not None:
        cls._extract_lockup_view_model = patched_extract_lockup
    cls._youtubesearch_date_patch_installed = True


# ---------------------------------------------------------------------------
# Input parsing and extractyear expansion
# ---------------------------------------------------------------------------

def parse_year_range(value: str) -> tuple[int, int]:
    """Accept common year-range spellings while keeping 90-99 as 1990-1999."""
    normalized = str(value).strip().replace("–", "-").replace("—", "-")
    normalized = re.sub(r"\s+to\s+", "-", normalized, flags=re.IGNORECASE)
    match = re.fullmatch(r"\s*(\d{2}|(?:19|20)\d{2})\s*-\s*(\d{2}|(?:19|20)\d{2})\s*", normalized)
    if not match:
        raise ValueError(
            "Invalid --extractyear range. Use --extractyear:90-99, --extractyear:1990-1999, "
            "or --extractyear:2000-2005."
        )

    def expand_year(part: str) -> int:
        number = int(part)
        return number + 1900 if len(part) == 2 else number

    start, end = (expand_year(part) for part in match.groups())
    if start > end:
        raise ValueError("The extractyear start year must not exceed the end year.")
    return start, end


def is_youtube_channel_id(value: str) -> bool:
    """Recognize a bare YouTube channel ID (UC followed by 22 ID characters)."""
    return bool(re.fullmatch(r"UC[A-Za-z0-9_-]{22}", str(value).strip()))


def normalize_channel_id(value: str) -> str:
    """Convert a bare channel ID into its uploads/videos page URL."""
    channel_id = str(value).strip()
    if is_youtube_channel_id(channel_id):
        return f"https://www.youtube.com/channel/{channel_id}/videos"
    return value


def is_youtube_channel_target(value: str) -> bool:
    """Return True for direct YouTube channel-page URLs, including /videos tabs."""
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").casefold()
        if parsed.scheme not in {"http", "https"} or not (host == "youtube.com" or host.endswith(".youtube.com")):
            return False
        parts = [part for part in parsed.path.split("/") if part]
        if not parts:
            return False
        return parts[0].startswith("@") or (
            parts[0].casefold() in {"channel", "c", "user"} and len(parts) >= 2
        )
    except ValueError:
        return False


def channel_context_from_info(info: Any, target: str) -> dict[str, Any]:
    """Get channel identity from the channel listing, not from every video row."""
    if not is_youtube_channel_target(target) or not isinstance(info, dict):
        return {}

    channel_name = first(info, "channel", "uploader", "creator")
    channel_id = first(info, "channel_id", "uploader_id")
    if not channel_id:
        root_id = first(info, "id")
        if isinstance(root_id, str):
            if root_id.startswith("UC"):
                channel_id = root_id
            elif root_id.startswith("UU"):
                # YouTube's uploads-playlist ID keeps the channel ID suffix:
                # UUxxxxxxxx... maps deterministically to UCxxxxxxxx...
                channel_id = "UC" + root_id[2:]

    # yt-dlp commonly names a channel's videos-tab playlist as
    # "<channel display name> - Videos". Reuse that parent title as the
    # identity for every child entry instead of hydrating thousands of rows.
    if not channel_name:
        parent_title = clean_text(first(info, "title"))
        if parent_title:
            channel_name = re.sub(
                r"\s*(?:[-–—|]\s*)?(?:videos|uploads)\s*$",
                "",
                parent_title,
                flags=re.IGNORECASE,
            ).strip() or parent_title

    parsed = urlsplit(target)
    parts = [part for part in parsed.path.split("/") if part]
    handle = parts[0] if parts and parts[0].startswith("@") else None
    if not channel_name and handle:
        channel_name = unquote(handle.lstrip("@"))

    channel_url = first(info, "channel_url", "uploader_url")
    if not channel_url:
        if handle:
            channel_url = urlunsplit((parsed.scheme, parsed.netloc, "/" + handle, "", ""))
        elif len(parts) >= 2:
            channel_url = urlunsplit((parsed.scheme, parsed.netloc, "/" + "/".join(parts[:2]), "", ""))

    context: dict[str, Any] = {}
    if channel_name:
        context["channel"] = channel_name
        context["uploader"] = channel_name
    if channel_id:
        context["channel_id"] = channel_id
        context["uploader_id"] = channel_id
    if channel_url:
        context["channel_url"] = channel_url
        context["uploader_url"] = channel_url
    return context


def apply_channel_context(item: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Fill channel identity holes on a video using its enclosing channel page."""
    for key, value in context.items():
        if is_empty(item.get(key)) and not is_empty(value):
            item[key] = value
    return item


def is_youtube_playlist_target(value: str) -> bool:
    """Return True for direct playlist URLs (including watch URLs with list=)."""
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").casefold()
        if parsed.scheme not in {"http", "https"} or not (host == "youtube.com" or host.endswith(".youtube.com")):
            return False
        return parsed.path.rstrip("/").casefold() == "/playlist" or any(
            key == "list" and bool(item)
            for key, item in parse_qsl(parsed.query, keep_blank_values=True)
        )
    except ValueError:
        return False


def is_youtube_search_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower()
        return (
            parsed.scheme in {"http", "https"}
            and (host == "youtube.com" or host.endswith(".youtube.com"))
            and parsed.path.rstrip("/") == "/results"
            and any(key == "search_query" for key, _ in parse_qsl(parsed.query, keep_blank_values=True))
        )
    except ValueError:
        return False


def normalize_channel_url(value: str) -> str:
    """Point channel URLs at the Videos tab so yt-dlp enumerates uploads.

    YouTube channel roots can resolve to a featured/home tab, which does not
    necessarily enumerate the channel's video library.  We deliberately use
    the channel's /videos tab; explicit playlist and video URLs are untouched.
    """
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").casefold()
        if parsed.scheme not in {"http", "https"} or not (host == "youtube.com" or host.endswith(".youtube.com")):
            return value
        path = parsed.path.rstrip("/") or "/"
        parts = [part for part in path.split("/") if part]
        if not parts:
            return value

        is_channel = parts[0].startswith("@") or (
            parts[0].casefold() in {"channel", "c", "user"} and len(parts) >= 2
        )
        if not is_channel:
            return value

        # Keep the URL when it already points to the complete videos tab.
        if len(parts) >= 2 and parts[1].casefold() == "videos":
            return value

        normalized_path = "/" + "/".join(parts[:1] if parts[0].startswith("@") else parts[:2]) + "/videos"
        return urlunsplit((parsed.scheme, parsed.netloc, normalized_path, parsed.query, parsed.fragment))
    except ValueError:
        return value


def make_search_url(query: str) -> str:
    return "https://www.youtube.com/results?" + urlencode({"search_query": query})


def append_search_query(target: str, extra: str) -> str:
    if not is_youtube_search_url(target):
        raise ValueError("extractyear can only be used with a search query or a YouTube /results URL.")
    parsed = urlsplit(target)
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    updated: list[tuple[str, str]] = []
    replaced = False
    for key, value in pairs:
        if key == "search_query":
            if not replaced:
                updated.append((key, f"{value} {extra}".strip()))
                replaced = True
        else:
            updated.append((key, value))
    if not replaced:
        updated.append(("search_query", extra))
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(updated, doseq=True), parsed.fragment))


def expand_query_alternatives(query: str) -> list[str]:
    """Expand a pipe-separated alternative inside a quoted title operator."""
    match = re.search(r'(?i)\bintitle\s*:\s*"([^"\n]*\|[^"\n]*)"', query)
    if not match:
        return [query]
    alternatives = [part.strip() for part in match.group(1).split("|") if part.strip()]
    if len(alternatives) < 2:
        return [query]
    return [
        query[:match.start()] + 'intitle:"' + alternative + '"' + query[match.end():]
        for alternative in alternatives
    ]


def normalize_results_url(value: str) -> tuple[list[str], str | None]:
    """Normalize YouTube /results URL search text without losing its filters."""
    if not is_youtube_search_url(value):
        return [value], None
    parsed = urlsplit(value)
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    normalized_queries: list[str] = []
    line_year: str | None = None
    for key, query in pairs:
        if key != "search_query":
            continue
        query, inline_year, _ = _extractyear_from_query(query)
        query, _ = _normalize_search_query(query)
        # Fix a single accidental trailing quote in a pasted search expression.
        # The supplied Hey Arnold URL had five quotes and ended in a quote.
        if query.endswith('"') and query.count('"') % 2:
            query = query[:-1]
        if inline_year:
            if line_year and parse_year_range(line_year) != parse_year_range(inline_year):
                raise ValueError("Conflicting --extractyear directives in one YouTube results URL.")
            line_year = inline_year
        normalized_queries.extend(expand_query_alternatives(query))
    if not normalized_queries:
        return [value], line_year

    output: list[str] = []
    for normalized_query in normalized_queries:
        updated: list[tuple[str, str]] = []
        replaced = False
        for key, item in pairs:
            if key == "search_query" and not replaced:
                updated.append((key, normalized_query))
                replaced = True
            elif key != "search_query":
                updated.append((key, item))
        output.append(urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(updated, doseq=True), parsed.fragment)))
    return output, line_year


def build_targets(inputs: Iterable[str], year_range: str | None) -> list[str]:
    """Build targets while allowing each batch-file line to own its year range."""
    targets: list[str] = []
    global_bounds = parse_year_range(year_range) if year_range else None
    for raw in inputs:
        value = str(raw).strip()
        if not value:
            continue

        # A bare UC… channel ID is unambiguous: treat it as a channel uploads
        # target rather than a search query. This also works in --batch-file.
        value = normalize_channel_id(value)
        is_url = bool(re.match(r"^https?://", value, re.I))
        line_year = None
        if not is_url:
            value, line_year, _ = _extractyear_from_query(value)
            value, _ = _normalize_search_query(value)
        else:
            url_variants, line_year = normalize_results_url(value)
            if not is_youtube_search_url(value):
                url_variants = [normalize_channel_url(value)]

        if not value:
            continue
        if line_year and global_bounds and parse_year_range(line_year) != global_bounds:
            raise ValueError("Conflicting global and per-line --extractyear ranges.")
        year_bounds = parse_year_range(line_year) if line_year else global_bounds

        if not is_url:
            query_variants = expand_query_alternatives(value)
            if year_bounds is None:
                targets.extend(make_search_url(query) for query in query_variants)
                continue
            for query_base in query_variants:
                for year in range(year_bounds[0], year_bounds[1] + 1):
                    yy = f"{year % 100:02d}"
                    targets.append(make_search_url(f"{query_base} intitle:({yy})"))
                    targets.append(make_search_url(f"{query_base} intitle:({year})"))
            continue

        if year_bounds is None:
            targets.extend(url_variants)
            continue
        if not all(is_youtube_search_url(url) for url in url_variants):
            raise ValueError(
                "A year range can only be applied to a search query or a YouTube /results URL; "
                f"it cannot be applied to this video, playlist, or channel URL: {value}"
            )
        for base in url_variants:
            for year in range(year_bounds[0], year_bounds[1] + 1):
                yy = f"{year % 100:02d}"
                targets.append(append_search_query(base, f"intitle:({yy})"))
                targets.append(append_search_query(base, f"intitle:({year})"))
    return targets


def read_batch_file(path: str) -> list[str]:
    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise ValueError(f"Batch file does not exist: {file_path}")
    try:
        lines = file_path.read_text(encoding="utf-8-sig").splitlines()
    except OSError as exc:
        raise ValueError(f"Could not read batch file {file_path}: {exc}") from exc
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


# ---------------------------------------------------------------------------
# yt-dlp extraction
# ---------------------------------------------------------------------------

class YtDlpLogger:
    """Keep yt-dlp diagnostics away from output and retain per-target errors."""
    def __init__(self) -> None:
        self.errors: list[str] = []

    def debug(self, message: str) -> None:
        # yt-dlp only calls debug for verbose diagnostics and extractor traces.
        print(message, file=sys.stderr)

    def info(self, message: str) -> None:
        print(message, file=sys.stderr)

    def warning(self, message: str) -> None:
        print(f"[yt-dlp warning] {message}", file=sys.stderr)

    def error(self, message: str) -> None:
        self.errors.append(str(message))
        print(f"[yt-dlp error] {message}", file=sys.stderr)


# Cookie authentication is a targeted recovery mechanism, not a genuser
# retry for every failed video. yt-dlp commonly reports deleted, unavailable,
# or otherwise inaccessible videos while walking public search/channel pages;
# those are normal per-item misses and must never trigger a browser-cookie prompt.
_AUTH_REQUIRED_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\bsign[ -]?in\b",
    r"\blog[ -]?in\b",
    r"\bauthentication (?:is )?required\b",
    r"\brequires? authentication\b",
    r"\bauthorization required\b",
    r"\bnot authorized to (?:access|view|watch)\b",
    r"\bconfirm (?:that )?you(?:'|’)re not a bot\b",
    r"\bverify (?:that )?you(?:'|’)re not a bot\b",
    r"\bconfirm your age\b",
    r"\bage[- ]restricted\b",
    r"\bverify your age\b",
    r"\bmembers?[- ]only\b",
    r"\bjoin this channel to (?:watch|access)\b",
    r"\bcookies? (?:are )?required to (?:access|view|watch)\b",
    r"\bconsent (?:is )?required\b",
    r"\bcaptcha\b",
))

# Only classify a video as definitively unavailable when YouTube explicitly
# says it was removed/deleted. Genuser messages such as "Video unavailable",
# "This video is not available" and "This content isn't available" are NOT
# conclusive: yt-dlp has had YouTube player-client regressions that emitted the
# same text for videos that still play in a browser.
_UNAVAILABLE_VIDEO_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\bhas been removed by the uploader\b",
    r"\bvideo has been removed\b",
    r"\bvideo has been deleted\b",
    r"\bthis video was deleted\b",
    r"\bthis video was removed\b",
))

_AMBIGUOUS_VIDEO_AVAILABILITY_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\bvideo unavailable\b",
    r"\bvideo is unavailable\b",
    r"\bvideo is not available\b",
    r"\bthis video is not available\b",
    r"\bthis video is unavailable\b",
    r"\bthis content is not available\b",
    r"\bcontent is unavailable\b",
    r"\bno longer available\b",
))


def _as_error_messages(messages: str | Iterable[str]) -> list[str]:
    if isinstance(messages, str):
        return [messages]
    return [str(message) for message in messages if message]


def authentication_required_reason(messages: str | Iterable[str]) -> str | None:
    """Return a diagnostic only when it explicitly indicates an auth gate.

    Do not infer authentication requirements from genuser extraction failures
    such as ``yt-dlp returned no information``; use yt-dlp's underlying error
    text whenever it is available.
    """
    for message in _as_error_messages(messages):
        if any(pattern.search(message) for pattern in _AUTH_REQUIRED_PATTERNS):
            return message
    return None


def is_unavailable_video_error(messages: str | Iterable[str]) -> bool:
    """Return True only for explicit removal/deletion notices.

    Bare "Video unavailable" errors are deliberately not conclusive. They are
    retained as extraction failures so callers can keep the video ID/URL for
    debugging instead of silently treating the item as deleted.
    """
    values = _as_error_messages(messages)
    if authentication_required_reason(values):
        return False
    return any(
        pattern.search(message)
        for message in values
        for pattern in _UNAVAILABLE_VIDEO_PATTERNS
    )


def is_ambiguous_video_availability_error(messages: str | Iterable[str]) -> bool:
    """Detect yt-dlp availability wording without claiming the video is dead."""
    values = _as_error_messages(messages)
    return any(
        pattern.search(message)
        for message in values
        for pattern in _AMBIGUOUS_VIDEO_AVAILABILITY_PATTERNS
    )


def youtube_video_id(value: str | None) -> str | None:
    """Extract a YouTube video ID from a watch, short, embed, or bare-ID input."""
    if not value:
        return None
    candidate = str(value).strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate):
        return candidate
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    path_parts = [part for part in parsed.path.split("/") if part]
    if host in {"youtu.be", "www.youtu.be"} and path_parts:
        found = path_parts[0]
        return found if re.fullmatch(r"[A-Za-z0-9_-]{11}", found) else None
    if host.endswith("youtube.com") or host.endswith("youtube-nocookie.com"):
        query_id = parse_qs(parsed.query).get("v", [None])[0]
        if query_id and re.fullmatch(r"[A-Za-z0-9_-]{11}", query_id):
            return query_id
        if len(path_parts) >= 2 and path_parts[0].lower() in {"shorts", "embed", "live", "v"}:
            found = path_parts[1]
            return found if re.fullmatch(r"[A-Za-z0-9_-]{11}", found) else None
    return None


def mark_extraction_unverified(record: dict[str, Any], messages: str | Iterable[str]) -> None:
    """Attach a non-definitive yt-dlp failure to the record for export/debugging."""
    values = _as_error_messages(messages)
    record["_youtubesearch_availability_status"] = "unverified"
    record["_youtubesearch_extraction_error"] = "; ".join(values[-3:])[:2000]


def failed_video_debug_records(
    target: str,
    messages: str | Iterable[str],
    *,
    existing_records: Iterable[dict[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Create exportable ID/URL rows for video failures yt-dlp skipped entirely."""
    values = _as_error_messages(messages)
    errors_by_id: dict[str, str] = {}
    diagnostic_id = re.compile(
        r"\[(?:youtube|youtube:tab)\]\s*([A-Za-z0-9_-]{11})(?=\s*:)",
        re.IGNORECASE,
    )
    for message in values:
        for match in diagnostic_id.finditer(message):
            errors_by_id[match.group(1)] = message

    direct_id = youtube_video_id(target)
    if direct_id:
        errors_by_id.setdefault(direct_id, "; ".join(values[-3:]) or "yt-dlp returned no video metadata")

    existing_ids = {
        str(first(record, "id", "display_id"))
        for record in existing_records
        if first(record, "id", "display_id")
    }
    results: list[dict[str, Any]] = []
    for video_id, error in errors_by_id.items():
        if video_id in existing_ids:
            continue
        results.append({
            "id": video_id,
            "title": "[UNVERIFIED: yt-dlp extraction failed]",
            "description": f"yt-dlp extraction error: {error[:1800]}",
            "extractor_key": "Youtube",
            "webpage_url": f"https://www.youtube.com/watch?v={video_id}",
            "_youtubesearch_availability_status": "unverified",
            "_youtubesearch_extraction_error": error[:2000],
        })
    return results


def make_ytdlp_options(
    args: argparse.Namespace,
    *,
    full: bool,
    stream_playlist_entries: bool = False,
) -> dict[str, Any]:
    extractor_args: dict[str, dict[str, list[str]]] = {
        "youtubetab": {"approximate_date": [""]},
    }
    # Do not force a language by default. yt-dlp documents youtube:lang as a
    # preference for translated metadata, not an anti-translation switch. With
    # no lang argument it prefers the video's primary-language metadata and
    # falls back to English translations. --pt-br and --search-language remain
    # explicit language preferences for users who want them.
    # --source-language means the caller knows the videos' source language.
    # Prefer that language during search, then the dedicated title-recovery
    # pass reads the primary title field (without requesting a translation).
    requested_language = getattr(args, "source_language", None) or getattr(args, "search_language", None)
    search_language = requested_language or ("pt" if args.pt_br else None)
    # On a flat search page, request the known source locale. For full video
    # extraction (including lazy playlist entries), omit youtube:lang so yt-dlp
    # selects videoDetails.title instead of a translated microformat title.
    if search_language and not (
        getattr(args, "source_language", None) and (full or stream_playlist_entries)
    ):
        extractor_args["youtube"] = {"lang": [search_language]}
    options: dict[str, Any] = {
        "skip_download": True,
        "quiet": True,
        "no_warnings": not args.verbose,
        # Continue through unavailable/private items in channel playlists.
        # Logged diagnostics are classified below; only explicit sign-in,
        # age, consent, or access gates can trigger the cookie retry.
        "ignoreerrors": True,
        "noprogress": True,
        "extractor_retries": 3,
        "socket_timeout": 30,
        "extractor_args": extractor_args,
        "logger": YtDlpLogger(),
        # Search pages remain flat by default. For direct playlist targets,
        # stream_playlist_entries resolves each video as the playlist iterator
        # yields it, so the output callback can flush that entry immediately.
        # This avoids collecting flat entries and then starting a second,
        # target-level hydration pass after the playlist has finished.
        "extract_flat": False if (full or stream_playlist_entries) else True,
        # Keep playlist/channel entries lazy in every extraction mode. With
        # lazy_playlist=False, yt-dlp can enumerate an entire channel or
        # playlist before extract_info() returns; our per-entry callback would
        # then run too late to persist progress during a long listing. The
        # ResultSink flushes each yielded video before the iterator advances.
        "lazy_playlist": True,
    }
    if args.js_runtime:
        runtime_options: dict[str, dict[str, str]] = {}
        for specification in args.js_runtime:
            runtime, separator, runtime_path = specification.partition(":")
            runtime = runtime.strip().lower()
            if runtime not in {"deno", "node", "quickjs", "bun"}:
                raise ValueError(
                    f"Unsupported JavaScript runtime '{runtime}'. "
                    "Choose deno, node, quickjs, or bun."
                )
            runtime_options[runtime] = {"path": runtime_path} if separator and runtime_path else {}
        options["js_runtimes"] = runtime_options
    if args.scroll:
        # playlistend is deprecated in current yt-dlp; playlist_items is the
        # supported API equivalent and caps each generated search target.
        options["playlist_items"] = f"1:{args.scroll}"
    if args.verbose:
        options["verbose"] = True
    return options


def iter_leaf_entries(
    info: Any,
    *,
    preserve_nested_playlists: bool = False,
    _root: bool = True,
) -> Iterator[dict[str, Any]]:
    """Walk listing entries, optionally keeping nested playlists intact.

    The root search result is still traversed. With --noplaylist, a playlist
    encountered *inside* that search result is emitted once as a link/name
    record and its ``entries`` iterator is never requested or enumerated.
    Direct playlist and channel targets retain their normal traversal behavior.
    """
    if info is None:
        return
    if isinstance(info, list):
        for item in info:
            yield from iter_leaf_entries(
                item, preserve_nested_playlists=preserve_nested_playlists, _root=_root
            )
        return
    if not isinstance(info, dict):
        return
    entries = info.get("entries")
    if entries is not None:
        if preserve_nested_playlists and not _root and classify_result(info) == "playlist":
            # Do not retain the potentially lazy/large playlist contents in
            # the exported metadata object either.
            playlist_record = dict(info)
            playlist_record.pop("entries", None)
            yield playlist_record
            return
        # Do not swallow continuation errors. An interrupted channel/search
        # listing must be visible to the caller so cookie fallback can retry it.
        for item in entries:
            yield from iter_leaf_entries(
                item, preserve_nested_playlists=preserve_nested_playlists, _root=False
            )
        return
    yield info


def extract_target(
    ydl: Any,
    target: str,
    *,
    on_item: Any | None = None,
    noplaylist: bool = False,
) -> list[dict[str, Any]]:
    """Extract a target and optionally publish each leaf while it is yielded.

    For lazy playlists this callback runs *inside* yt-dlp's entry iterator,
    before the extractor is asked for the next playlist item. This is the
    important distinction from target-level streaming: a long playlist starts
    growing the output file while the playlist is still being enumerated.
    """
    info = ydl.extract_info(target, download=False)
    if info is None:
        raise RuntimeError("yt-dlp returned no information for this URL")
    output: list[dict[str, Any]] = []
    # A /@handle/videos (or /channel/UC.../videos) extraction is one channel
    # listing. yt-dlp may omit identity from every flat child even though the
    # enclosing playlist has it. Capture that once and propagate it to entries.
    channel_context = channel_context_from_info(info, target)
    for item in iter_leaf_entries(
        info,
        preserve_nested_playlists=bool(noplaylist and is_youtube_search_url(target)),
    ):
        try:
            safe = ydl.sanitize_info(item)
        except Exception:
            safe = item
        if isinstance(safe, dict):
            if is_youtube_channel_target(target):
                safe = apply_channel_context(dict(safe), channel_context)
                safe["_youtubesearch_channel_source"] = True
            output.append(safe)
            if on_item is not None:
                on_item(safe)
    return output


def normalize_browser_profile_path(profile: str | None, *, platform_name: str | None = None) -> str | None:
    """Translate Windows drive paths <-> WSL-mounted paths for yt-dlp.

    Profile names such as ``default-release`` are left alone. Only absolute
    paths are converted so yt-dlp retains its native profile discovery.
    """
    if profile is None:
        return None
    value = os.path.expandvars(os.path.expanduser(str(profile).strip().strip('"').strip("'")))
    if not value:
        return None
    platform_name = platform_name or os.name

    # Windows path supplied to WSL/Linux Python: C:\\Users\\... -> /mnt/c/Users/...
    win_match = re.match(r"^([A-Za-z]):[\\/](.*)$", value)
    if platform_name != "nt" and win_match:
        drive, tail = win_match.groups()
        return "/mnt/" + drive.lower() + ("/" + tail.replace("\\\\", "/").replace("\\", "/") if tail else "")

    # WSL automount path supplied to native Windows Python: /mnt/c/... -> C:\\...
    wsl_match = re.match(r"^/mnt/([A-Za-z])(?:/(.*))?$", value.replace("\\\\", "/"))
    if platform_name == "nt" and wsl_match:
        drive, tail = wsl_match.groups()
        return drive.upper() + ":\\" + (tail or "").replace("/", "\\")

    # WSL UNC paths are useful when a native Windows process needs a Linux profile.
    if platform_name != "nt":
        unc_match = re.match(r"^\\\\wsl(?:\.localhost|\$)\\[^\\]+\\(.*)$", value, re.I)
        if unc_match:
            return "/" + unc_match.group(1).replace("\\", "/")
    return value


def parse_cookie_browser_spec(
    specification: str | None,
    profile_override: str | None = None,
    *,
    platform_name: str | None = None,
) -> tuple[str, str | None, str | None, str | None] | None:
    """Parse ``firefox[:PROFILE]`` / ``google[:PROFILE]`` for yt-dlp's API."""
    if not specification:
        return None
    browser, separator, inline_profile = specification.strip().partition(":")
    browser = browser.strip().casefold()
    aliases = {"google": "chrome", "google-chrome": "chrome", "chrome": "chrome", "firefox": "firefox"}
    if browser not in aliases:
        raise ValueError("Cookie fallback browser must be 'google' (Chrome) or 'firefox'.")
    profile = profile_override if profile_override is not None else (inline_profile if separator else None)
    profile = normalize_browser_profile_path(profile, platform_name=platform_name)
    return (aliases[browser], profile, None, None)


def cookie_config_path(args: argparse.Namespace | None = None) -> Path:
    """Return the persistent settings file used for interactive cookie setup."""
    override = getattr(args, "config_file", None) if args is not None else None
    override = override or os.environ.get("YOUTUBESEARCH_CONFIG_FILE")
    if override:
        return Path(os.path.expandvars(os.path.expanduser(str(override))))

    if os.name == "nt":
        root = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return root / "youtubesearch" / "config.json"


def load_cookie_config(args: argparse.Namespace | None = None) -> dict[str, Any]:
    """Load remembered browser/profile settings; never stores cookie data."""
    path = cookie_config_path(args)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"[cookie config warning] Could not read {path}: {exc}", file=sys.stderr)
        return {}
    if not isinstance(payload, dict):
        return {}
    browser = str(payload.get("browser") or "").strip().casefold()
    if browser not in {"google", "chrome", "firefox"}:
        return {}
    profile = payload.get("profile")
    return {"browser": browser, "profile": str(profile).strip() if profile else None}


def save_cookie_config(
    browser: str,
    profile: str | None,
    args: argparse.Namespace | None = None,
) -> Path:
    """Atomically persist browser choice/profile path with owner-only permissions."""
    path = cookie_config_path(args)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "browser": "google" if browser == "chrome" else browser,
        "profile": profile or None,
        "note": "Browser profile settings only; cookies are never stored in this file.",
    }
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as stream:
            temp_name = stream.name
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            os.chmod(temp_name, 0o600)
        os.replace(temp_name, path)
        if os.name != "nt":
            os.chmod(path, 0o600)
    finally:
        if temp_name and os.path.exists(temp_name):
            try:
                os.unlink(temp_name)
            except OSError:
                pass
    return path


def cookie_config_source(args: argparse.Namespace) -> str | None:
    """Describe where the active browser choice came from."""
    if args.cookies_from_browser or args.browser:
        return "command line"
    if (
        os.environ.get("YOUTUBESEARCH_COOKIES_FROM_BROWSER")
        or os.environ.get("YOUTUBESEARCH_BROWSER")
    ):
        return "environment"
    return "saved config" if load_cookie_config(args).get("browser") else None


def configured_cookie_browser(args: argparse.Namespace) -> tuple[str, str | None, str | None, str | None] | None:
    """Resolve CLI/environment/saved settings without enabling cookies on pass one."""
    specification = args.cookies_from_browser
    if args.browser:
        if specification:
            raise ValueError("use either --browser or --cookies-from-browser, not both")
        specification = args.browser
    if not specification:
        specification = os.environ.get("YOUTUBESEARCH_COOKIES_FROM_BROWSER")
    if not specification:
        specification = os.environ.get("YOUTUBESEARCH_BROWSER")

    saved = load_cookie_config(args) if not specification else {}
    if not specification:
        specification = saved.get("browser")

    # Explicit command-line and environment paths override a saved profile.
    profile = args.browser_profile
    has_inline_profile = bool(specification and ":" in specification and specification.partition(":")[2])
    if not profile and not has_inline_profile:
        profile = (
            os.environ.get("YOUTUBESEARCH_BROWSER_PROFILE")
            or os.environ.get("browservariable")
            or os.environ.get("BROWSERVARIABLE")
            or saved.get("profile")
        )
    return parse_cookie_browser_spec(specification, profile)


class CookieFallbackSession:
    """Per-run consent and interactive setup for the authenticated retry."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.spec = configured_cookie_browser(args)
        self.source = cookie_config_source(args)
        # A browser option chooses the source, but does not silently authorize
        # reading its cookie database. Require per-run consent unless the user
        # explicitly supplies --yes-cookies for non-interactive operation.
        self.authorized = bool(getattr(args, "yes_cookies", False) and self.spec)
        self.declined = False
        self.prompted = False

    @staticmethod
    def _yes(answer: str) -> bool:
        return answer.strip().casefold() in {"y", "yes", "s", "sim"}

    def _interactive(self) -> bool:
        return not getattr(self.args, "no_cookie_prompt", False) and bool(
            getattr(sys.stdin, "isatty", lambda: False)()
        )

    def authorize(self, reason: str) -> tuple[str, str | None, str | None, str | None] | None:
        """Ask before reading browser cookies; prompt/setup only once per run."""
        if self.spec and self.authorized:
            return self.spec
        if self.declined:
            return None
        if self.prompted:
            return self.spec if self.authorized else None
        self.prompted = True

        interactive = self._interactive()
        if not getattr(self.args, "yes_cookies", False):
            if not interactive:
                print(ui_text(
                    "[cookie fallback skipped] YouTube rejected anonymous extraction, but this run has no interactive terminal for cookie-access approval. Re-run with --yes-cookies and a configured --browser, or run interactively."
                ), file=sys.stderr)
                self.declined = True
                return None
            short_reason = re.sub(r"\s+", " ", str(reason or "authorization may be required")).strip()
            print(ui_text(
                "[authorization required] YouTube reported an explicit access restriction.\nReason: {reason}\nUsing browser cookies lets yt-dlp read your local browser session for this retry.\nCookie values are not written to the youtubesearch config file.\n",
                reason=short_reason[:400],
            ), file=sys.stderr)
            try:
                consent = input(ui_text("Allow one authenticated retry using browser cookies? [y/N]: "))
            except (EOFError, KeyboardInterrupt):
                print("\n" + ui_text("[cookie fallback cancelled]"), file=sys.stderr)
                self.declined = True
                return None
            if not self._yes(consent):
                print(ui_text("[cookie fallback declined] Continuing without browser cookies."), file=sys.stderr)
                self.declined = True
                return None

        # A remembered profile has already been selected; only per-run consent
        # was missing. Don't ask the user to enter it again.
        if self.spec:
            self.authorized = True
            print(ui_text("[cookie fallback] Approved {browser} browser-cookie retry.", browser=self.spec[0]), file=sys.stderr)
            return self.spec

        if not interactive:
            print(ui_text(
                "[cookie fallback skipped] No browser is configured. Specify --browser firefox|google and --yes-cookies for a non-interactive run."
            ), file=sys.stderr)
            self.declined = True
            return None

        while True:
            try:
                browser_input = input(ui_text("Browser for the retry [firefox/google] (default firefox, 'skip' to cancel): ")).strip().casefold()
            except (EOFError, KeyboardInterrupt):
                print("\n" + ui_text("[cookie fallback cancelled]"), file=sys.stderr)
                self.declined = True
                return None
            if not browser_input:
                browser_input = "firefox"
            if browser_input in {"skip", "cancel", "none"}:
                self.declined = True
                return None
            if browser_input in {"firefox", "google", "chrome"}:
                break
            print(ui_text("Choose firefox or google, or type 'skip' to cancel."), file=sys.stderr)

        # A shell variable is respected and never copied into the config file.
        supplied_profile = (
            self.args.browser_profile
            or os.environ.get("YOUTUBESEARCH_BROWSER_PROFILE")
            or os.environ.get("browservariable")
            or os.environ.get("BROWSERVARIABLE")
        )
        profile_to_save: str | None = None
        profile = supplied_profile
        if not profile:
            try:
                entered_profile = input(
                    ui_text("Browser profile name/path (leave blank for yt-dlp auto-detection): ")
                ).strip()
            except (EOFError, KeyboardInterrupt):
                print("\n" + ui_text("[cookie fallback cancelled]"), file=sys.stderr)
                self.declined = True
                return None
            if entered_profile:
                profile = entered_profile
                profile_to_save = entered_profile

        try:
            self.spec = parse_cookie_browser_spec(browser_input, profile)
            if self.spec is None:
                raise ValueError("no browser selected")
        except ValueError as exc:
            print(f"[cookie fallback skipped] {exc}", file=sys.stderr)
            self.declined = True
            return None

        try:
            saved_path = save_cookie_config(self.spec[0], profile_to_save, self.args)
            print(ui_text("[cookie config] Saved browser selection/profile path to: {path}", path=saved_path), file=sys.stderr)
        except OSError as exc:
            print(ui_text("[cookie config warning] Could not save browser settings: {error}", error=exc), file=sys.stderr)

        self.authorized = True
        print(ui_text("[cookie fallback] Approved {browser} browser-cookie retry.", browser=self.spec[0]), file=sys.stderr)
        return self.spec

def make_cookie_retry_options(base_options: dict[str, Any], browser_spec: tuple[str, str | None, str | None, str | None]) -> dict[str, Any]:
    options = dict(base_options)
    options["logger"] = YtDlpLogger()
    options["cookiesfrombrowser"] = browser_spec
    return options


def retry_target_with_browser_cookies(
    yt_dlp_module: Any,
    target: str,
    base_options: dict[str, Any],
    browser_spec: tuple[str, str | None, str | None, str | None],
    *,
    on_item: Any | None = None,
    noplaylist: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Retry one failed target with browser cookies, and only on that path.

    A channel can contain private/deleted uploads. Keep entries yt-dlp did
    recover and return the logged errors separately instead of throwing away
    all successful results from a partially accessible channel.
    """
    retry_options = make_cookie_retry_options(base_options, browser_spec)
    logger = retry_options["logger"]
    with yt_dlp_module.YoutubeDL(retry_options) as cookie_ydl:
        records = extract_target(cookie_ydl, target, on_item=on_item, noplaylist=noplaylist)
    return records, list(logger.errors)


def retry_and_merge_with_browser_cookies(
    yt_dlp_module: Any,
    target: str,
    base_options: dict[str, Any],
    browser_spec: tuple[str, str | None, str | None, str | None],
    existing_records: list[dict[str, Any]],
    failure_reason: str,
    *,
    on_item: Any | None = None,
    noplaylist: bool = False,
) -> tuple[list[dict[str, Any]], str | None]:
    """Retry an already-failed anonymous extraction and merge partial results."""
    print(f"[cookie fallback] Retrying with {browser_spec[0]} browser cookies: {target}", file=sys.stderr)
    try:
        recovered, retry_errors = retry_target_with_browser_cookies(
            yt_dlp_module, target, base_options, browser_spec, on_item=on_item,
            noplaylist=noplaylist,
        )
        combined = deduplicate([*existing_records, *recovered])
        if retry_errors:
            return combined, f"{failure_reason}; cookie retry was partial: {'; '.join(retry_errors[-3:])}"
        if not recovered:
            return combined, f"{failure_reason}; cookie retry returned no entries"
        return combined, None
    except Exception as exc:
        return existing_records, f"{failure_reason}; cookie retry failed: {exc}"


def extract_target_with_fallback(
    yt_dlp_module: Any,
    target: str,
    primary_ydl: Any,
    primary_logger: YtDlpLogger,
    base_options: dict[str, Any],
    browser_spec: tuple[str, str | None, str | None, str | None] | None,
    *,
    on_item: Any | None = None,
    noplaylist: bool = False,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """Try anonymously first; use cookies only for explicit authentication gates.

    Unavailable/deleted videos and genuser extractor/network errors are not
    treated as evidence that anonymous access failed.

    Returns ``(records, failure_message, cookie_retry_attempted)``. Any partial
    anonymous results are retained and merged with a successful cookie retry.
    """
    errors_before = len(primary_logger.errors)
    primary_partial: list[dict[str, Any]] = []

    def publish_primary(item: dict[str, Any]) -> None:
        primary_partial.append(item)
        if on_item is not None:
            on_item(item)

    try:
        records = extract_target(
            primary_ydl, target, on_item=publish_primary, noplaylist=noplaylist
        )
        extraction_error = None
    except Exception as exc:
        records = primary_partial
        extraction_error = str(exc)

    logged_errors = primary_logger.errors[errors_before:]
    if extraction_error is None and not logged_errors:
        return records, None, False

    # Prefer yt-dlp's real extractor diagnostic over the genuser None-result
    # wrapper. For example, an unavailable video commonly produces both
    # ``This video is not available`` and ``yt-dlp returned no information``.
    # The former is the meaningful cause and is not an authentication failure.
    failure_messages = [*logged_errors]
    if extraction_error:
        failure_messages.append(extraction_error)
    failure_reason = "; ".join(failure_messages[-3:]) or "yt-dlp extraction failed"

    auth_reason = authentication_required_reason(failure_messages)
    if auth_reason is None:
        # Do not silently discard "Video unavailable". That text can be caused
        # by a broken YouTube player client rather than a deleted video. Keep
        # the diagnostic visible and let run_search export the affected ID/URL
        # with availability_status="unverified". Cookie retry remains limited
        # to explicit authentication/access gates below.
        return records, failure_reason, False

    # Only an explicit YouTube authentication/age/consent gate can reach the
    # cookie-retry path. A configured browser does not change this rule.
    failure_reason = auth_reason
    if browser_spec is None:
        return records, failure_reason, False

    print(f"[cookie fallback] Retrying failed target with {browser_spec[0]} browser cookies: {target}", file=sys.stderr)
    cookie_partial: list[dict[str, Any]] = []

    def publish_cookie(item: dict[str, Any]) -> None:
        cookie_partial.append(item)
        if on_item is not None:
            on_item(item)

    try:
        recovered, retry_errors = retry_target_with_browser_cookies(
            yt_dlp_module, target, base_options, browser_spec, on_item=publish_cookie,
            noplaylist=noplaylist,
        )
        combined = deduplicate([*records, *recovered])
        if retry_errors:
            details = "; ".join(retry_errors[-3:])
            return combined, f"{failure_reason}; cookie retry was partial: {details}", True
        if not recovered:
            return combined, f"{failure_reason}; cookie retry returned no entries", True
        return combined, None, True
    except Exception as exc:
        combined = deduplicate([*records, *cookie_partial])
        return combined, f"{failure_reason}; cookie retry failed: {exc}", True


# ---------------------------------------------------------------------------
# Result normalization, filtering, enrichment, and deduplication
# ---------------------------------------------------------------------------

def parse_number(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().lower().replace(",", "").replace(" ", "")
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([kmb]?)", text)
    if not match:
        return None
    multiplier = {"": 1, "k": 1_000, "m": 1_000_000, "b": 1_000_000_000}[match.group(2)]
    return int(float(match.group(1)) * multiplier)


def parse_duration(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value).strip().lower()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if re.fullmatch(r"\d+(?::\d+){1,2}", text):
        try:
            parts = [int(part) for part in text.split(":")]
        except ValueError:
            return None
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    matches = re.findall(
        r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)", text
    )
    if not matches:
        return None
    total = 0.0
    for number, unit in matches:
        unit = unit.lower()
        factor = 3600 if unit.startswith(("h",)) else 60 if unit.startswith("m") else 1
        total += float(number) * factor
    return int(total)


def format_duration(data: dict[str, Any]) -> str:
    existing = first(data, "duration_string", "length")
    if existing:
        return clean_text(existing)
    seconds = parse_duration(first(data, "duration"))
    if seconds is None:
        return ""
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def result_url(data: dict[str, Any]) -> str:
    url = first(data, "webpage_url", "original_url")
    if url:
        return str(url)
    candidate = first(data, "url")
    if isinstance(candidate, str) and candidate.startswith(("http://", "https://")):
        return candidate

    extractor = str(first(data, "extractor_key", "ie_key") or "").casefold()
    explicit_type = str(first(data, "_type", "media_type") or "").casefold()
    if explicit_type in {"playlist", "multi_video"} or "youtubetab" in extractor:
        playlist_id = first(data, "playlist_id", "id", "display_id")
        if playlist_id:
            return "https://www.youtube.com/playlist?" + urlencode({"list": str(playlist_id)})

    video_id = first(data, "id", "display_id")
    if video_id and ("youtube" in extractor or not extractor):
        return f"https://www.youtube.com/watch?v={video_id}"
    return str(candidate or "")


def classify_result(data: dict[str, Any]) -> str:
    explicit = str(first(data, "_type", "media_type") or "").lower()
    if explicit in {"playlist", "multi_video"}:
        return "playlist"
    if explicit in {"channel", "channel_listing"}:
        return "channel"
    url = result_url(data).lower()
    if "/shorts/" in url or "watch?v=" in url or "youtu.be/" in url:
        return "video"
    if "/playlist" in url or "list=" in url:
        return "playlist"
    if any(marker in url for marker in ("/channel/", "/@", "/c/", "/user/", "/feed/")):
        return "channel"
    if first(data, "duration", "duration_string") is not None:
        return "video"
    if first(data, "id", "display_id") and str(first(data, "extractor_key", "ie_key") or "").lower().startswith("youtube"):
        return "video"
    return "unknown"


def normalize_record(data: dict[str, Any], ydl: Any | None = None) -> dict[str, Any]:
    metadata: Any = data
    if ydl is not None:
        try:
            metadata = ydl.sanitize_info(data)
        except Exception:
            metadata = data
    if not isinstance(metadata, dict):
        metadata = data

    video_id = first(data, "id", "display_id") or first(metadata, "id", "display_id")
    title = first(data, "title", "fulltitle") or first(metadata, "title", "fulltitle")
    synopsis = (
        first(data, "description", "description_snippet", "descriptionSnippet", "synopsis")
        or first(metadata, "description", "description_snippet", "descriptionSnippet", "synopsis")
    )
    duration_seconds = parse_duration(first(data, "duration", "duration_string") or first(metadata, "duration", "duration_string"))
    duration_label = format_duration(data) or format_duration(metadata)
    date_iso, date_compact, date_estimated = date_fields(data)
    date_display = upload_date_display(data, date_compact, date_estimated)
    author = (
        first(data, "uploader", "channel", "creator", "artist")
        or first(metadata, "uploader", "channel", "creator", "artist")
    )
    channel_name = (
        first(data, "channel", "uploader", "creator")
        or first(metadata, "channel", "uploader", "creator")
    )
    channel_id = first(data, "channel_id", "uploader_id") or first(metadata, "channel_id", "uploader_id")
    channel_url = first(data, "channel_url", "uploader_url") or first(metadata, "channel_url", "uploader_url")
    if not channel_name and channel_url:
        handle_match = re.search(r"/(\@[^/?#]+)(?:/|$)", str(channel_url))
        if handle_match:
            channel_name = handle_match.group(1)
    if not channel_id and channel_url:
        channel_id_match = re.search(r"/channel/([^/?#]+)", str(channel_url))
        if channel_id_match:
            channel_id = channel_id_match.group(1)
    views = (
        first(data, "view_count", "concurrent_view_count", "view_count_text")
        or first(metadata, "view_count", "concurrent_view_count", "view_count_text")
    )
    url = result_url(data) or result_url(metadata)

    return {
        "title": title,
        "synopsis": synopsis,
        "video_length": duration_label,
        "duration": duration_seconds,
        "duration_string": duration_label,
        "date": date_iso,
        "upload_date": date_display,
        "upload_date_iso": date_iso,
        "date_is_estimated": date_estimated,
        "author": author,
        "author_channel": channel_name,
        "author_channel_id": channel_id,
        "channel_name": channel_name,
        "channel_id": channel_id,
        "view": views,
        "descripition": synopsis,
        "author_channel_url": channel_url,
        "views": views,
        "id": video_id,
        "url": url,
        "type_of_content": classify_result(data),
        # Keep the complete sanitized yt-dlp record available to later tools.
        "metadata": metadata,
        # Compatibility alias for consumers that still call this description.
        "description": synopsis,
    }


def record_key(data: dict[str, Any]) -> str | None:
    video_id = first(data, "id", "display_id")
    if video_id:
        return "id:" + str(video_id)
    url = result_url(data)
    if url:
        return "url:" + url.split("#", 1)[0]
    return None


def _has_exact_upload_date(data: dict[str, Any]) -> bool:
    """Whether a record contains an explicit calendar date, not relative text."""
    raw = first(data, "upload_date", "release_date")
    if raw is None or bool(data.get("_upload_date_estimated")):
        return False
    text = clean_text(raw).strip().rstrip("*").strip()
    if not text or is_estimated_date_text(text):
        return False
    return bool(
        re.fullmatch(r"\d{8}", text)
        or re.fullmatch(r"(?:19|20)\d{2}-\d{2}-\d{2}", text)
    )


def merge_duplicate(existing: dict[str, Any], newer: dict[str, Any]) -> None:
    """Fill holes, while allowing an exact watch-page date to replace an estimate."""
    # Listing pages often expose only relative dates. A later watch-page result
    # may contain YYYYMMDD; promote it and remove the stale relative-date marker
    # so date_fields() displays the exact date rather than the old estimate.
    if _has_exact_upload_date(newer) and not _has_exact_upload_date(existing):
        for date_key in (
            "upload_date", "release_date", "timestamp", "release_timestamp",
            "upload_date_iso", "release_date_iso",
        ):
            if date_key in newer and not is_empty(newer.get(date_key)):
                existing[date_key] = newer[date_key]
        existing.pop("_upload_date_text", None)
        existing.pop("_upload_date_estimated", None)

    for key, value in newer.items():
        if key == "metadata" and isinstance(value, dict):
            current = existing.get("metadata")
            if not isinstance(current, dict):
                existing["metadata"] = dict(value)
            else:
                for meta_key, meta_value in value.items():
                    if is_empty(current.get(meta_key)) and not is_empty(meta_value):
                        current[meta_key] = meta_value
        elif is_empty(existing.get(key)) and not is_empty(value):
            existing[key] = value


def deduplicate(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    for item in items:
        key = record_key(item)
        if key is None:
            results.append(item)
        elif key in by_key:
            merge_duplicate(by_key[key], item)
        else:
            by_key[key] = item
            results.append(item)
    return results


def matches_type(data: dict[str, Any], wanted: str) -> bool:
    aliases = {"videos": "video", "video": "video", "channels": "channel", "channel": "channel", "playlists": "playlist", "playlist": "playlist", "all": "all"}
    normalized = aliases.get(wanted.lower(), wanted.lower())
    return normalized == "all" or classify_result(data) == normalized


def matches_filters(data: dict[str, Any], args: argparse.Namespace) -> bool:
    title = str(first(data, "title", "fulltitle") or "")
    author = str(first(data, "uploader", "channel", "creator") or "")
    if args.title and args.title.casefold() not in title.casefold():
        return False
    if args.channel and args.channel.casefold() not in author.casefold():
        return False

    duration = parse_duration(first(data, "duration", "duration_string"))
    if args.min_duration:
        minimum = parse_duration(args.min_duration)
        if minimum is None:
            raise ValueError(f"Invalid --min-duration value: {args.min_duration}")
        if duration is None or duration < minimum:
            return False
    if args.max_duration:
        maximum = parse_duration(args.max_duration)
        if maximum is None:
            raise ValueError(f"Invalid --max-duration value: {args.max_duration}")
        if duration is None or duration > maximum:
            return False

    views = parse_number(first(data, "view_count", "concurrent_view_count", "view_count_text"))
    if args.min_views:
        minimum_views = parse_number(args.min_views)
        if minimum_views is None:
            raise ValueError(f"Invalid --min-views value: {args.min_views}")
        if views is None or views < minimum_views:
            return False
    if args.max_views:
        maximum_views = parse_number(args.max_views)
        if maximum_views is None:
            raise ValueError(f"Invalid --max-views value: {args.max_views}")
        if views is None or views > maximum_views:
            return False

    if args.after:
        cutoff = parse_date(args.after)
        if cutoff is None:
            raise ValueError(f"Invalid --after date: {args.after}")
        published = get_upload_date(data)
        if published is None or published < cutoff:
            return False
    return True


def sort_records(records: list[dict[str, Any]], order: str) -> list[dict[str, Any]]:
    if order == "relevance":
        return records
    if order in {"date", "newest"}:
        return sorted(records, key=lambda x: parse_date(x.get("date")) or dt.date.min, reverse=True)
    if order == "oldest":
        return sorted(records, key=lambda x: parse_date(x.get("date")) or dt.date.max)
    if order == "views":
        return sorted(records, key=lambda x: parse_number(x.get("views")) if parse_number(x.get("views")) is not None else -1, reverse=True)
    if order == "title":
        return sorted(records, key=lambda x: clean_text(x.get("title")).casefold())
    return records


def needs_metadata_fallback(
    data: dict[str, Any],
    *,
    complete: bool = False,
    channel_source: bool = False,
) -> bool:
    """Decide whether a video needs an individual watch-page lookup.

    Search results selectively recover missing description/channel fields.
    Channel /videos listings are different: the parent supplies channel
    identity, and missing descriptions are tolerated to avoid one watch-page
    request per upload. --complete-metadata remains an explicit override for
    missing duration/date/view-count fields.
    """
    if classify_result(data) != "video":
        return False
    channel_source = channel_source or bool(data.get("_youtubesearch_channel_source"))
    if channel_source:
        if not complete:
            return False
        has_duration = first(data, "duration", "duration_string") is not None
        has_date = get_upload_date(data) is not None
        has_views = first(data, "view_count", "concurrent_view_count", "view_count_text") is not None
        return not (has_duration and has_date and has_views)

    has_author = bool(first(data, "uploader", "channel", "creator"))
    has_synopsis = bool(first(data, "description", "description_snippet", "descriptionSnippet", "synopsis"))
    has_channel_id = bool(first(data, "channel_id", "uploader_id"))
    if not (has_author and has_synopsis and has_channel_id):
        return True
    if complete:
        has_duration = first(data, "duration", "duration_string") is not None
        has_date = get_upload_date(data) is not None
        has_views = first(data, "view_count", "concurrent_view_count", "view_count_text") is not None
        return not (has_duration and has_date and has_views)
    return False


def missing_metadata_fields(data: dict[str, Any], *, complete: bool = False) -> list[str]:
    """Return human-readable reasons why an individual watch-page lookup is needed."""
    missing: list[str] = []
    if not first(data, "description", "description_snippet", "descriptionSnippet", "synopsis"):
        missing.append("description")
    if not first(data, "uploader", "channel", "creator"):
        missing.append("channel_name")
    if not first(data, "channel_id", "uploader_id"):
        missing.append("channel_id")
    if complete:
        if first(data, "duration", "duration_string") is None:
            missing.append("duration")
        if get_upload_date(data) is None:
            missing.append("upload_date")
        if first(data, "view_count", "concurrent_view_count", "view_count_text") is None:
            missing.append("view_count")
    return missing


def metadata_fallback_enabled(args: argparse.Namespace) -> bool:
    """Metadata recovery is on by default; callers can explicitly disable it."""
    return bool(
        not getattr(args, "no_metadata_fallback", False)
        and (getattr(args, "metadata_fallback", True) or getattr(args, "complete_metadata", False))
    )


class MetadataRecoverySession:
    """Reuse one watch-page yt-dlp session while playlist entries stream in.

    The session is lazy: it does not construct a second YoutubeDL instance
    unless an extracted video actually lacks metadata. A single instance is
    reused for every incomplete entry in the current search run.
    """

    def __init__(
        self,
        args: argparse.Namespace,
        cookie_session: CookieFallbackSession | None = None,
        *,
        yt_dlp_module: Any | None = None,
    ) -> None:
        self.args = args
        self.cookie_session = cookie_session
        self.yt_dlp_module = yt_dlp_module
        self.context: Any | None = None
        self.ydl: Any | None = None
        self.logger: Any | None = None
        self.unavailable = False
        self.fallback_index = 0

    def _ensure_ydl(self) -> bool:
        if self.ydl is not None:
            return True
        if self.unavailable:
            return False
        try:
            if self.yt_dlp_module is None:
                import yt_dlp as module
                self.yt_dlp_module = module
            options = make_ytdlp_options(self.args, full=True)
            options.pop("playlist_items", None)
            self.logger = options["logger"]
            self.context = self.yt_dlp_module.YoutubeDL(options)
            self.ydl = self.context.__enter__()
            if self.ydl is None:
                self.ydl = self.context
            return True
        except Exception as exc:
            self.unavailable = True
            print(f"[metadata fallback unavailable] Could not initialize watch-page extractor: {exc}", file=sys.stderr)
            return False

    def process(
        self,
        item: dict[str, Any],
        *,
        on_record: Any | None = None,
        channel_source: bool = False,
    ) -> None:
        """Recover one extracted item and emit it before the next playlist item."""
        if not needs_metadata_fallback(
            item,
            complete=self.args.complete_metadata,
            channel_source=channel_source,
        ):
            if on_record is not None:
                on_record(item)
            return

        self.fallback_index += 1
        url = result_url(item)
        video_id = first(item, "id", "display_id") or "unknown"
        missing_fields = missing_metadata_fields(item, complete=self.args.complete_metadata)
        if not url:
            print(
                f"[metadata fallback skipped {self.fallback_index}] id={video_id} "
                f"missing={','.join(missing_fields)}; no video URL is available",
                file=sys.stderr,
            )
        elif self._ensure_ydl():
            print(
                f"[metadata fallback {self.fallback_index}] id={video_id} "
                f"missing={','.join(missing_fields)}; fetching watch-page metadata",
                file=sys.stderr,
            )
            errors_before = len(self.logger.errors)
            try:
                info = self.ydl.extract_info(url, download=False)
                if not isinstance(info, dict):
                    raise RuntimeError("yt-dlp returned no full metadata")
                if self.logger.errors[errors_before:]:
                    raise RuntimeError("; ".join(self.logger.errors[errors_before:][-3:]))
                safe = self.ydl.sanitize_info(info)
                if not isinstance(safe, dict):
                    raise RuntimeError("yt-dlp returned an invalid metadata record")
                merge_duplicate(item, safe)
                remaining = missing_metadata_fields(item, complete=self.args.complete_metadata)
                date_quality = (
                    "exact" if _has_exact_upload_date(item)
                    else "estimated" if get_upload_date(item) is not None
                    else "unavailable"
                )
                print(
                    f"[metadata recovered {self.fallback_index}] id={video_id} "
                    f"remaining={','.join(remaining) if remaining else 'none'} "
                    f"upload_date={date_quality}",
                    file=sys.stderr,
                )
            except Exception as exc:
                metadata_errors = [*self.logger.errors[errors_before:], str(exc)]
                mark_extraction_unverified(item, metadata_errors)
                auth_reason = authentication_required_reason(metadata_errors)
                if auth_reason is None:
                    print(f"[metadata fallback failed] {url}: {exc}", file=sys.stderr)
                elif self.cookie_session is not None:
                    cookie_browser = self.cookie_session.authorize(auth_reason)
                    if cookie_browser:
                        try:
                            recovered, retry_errors = retry_target_with_browser_cookies(
                                self.yt_dlp_module, url,
                                make_ytdlp_options(self.args, full=True), cookie_browser,
                            )
                            target_id = first(item, "id", "display_id")
                            match = next(
                                (entry for entry in recovered
                                 if target_id and str(first(entry, "id", "display_id")) == str(target_id)),
                                recovered[0] if recovered else None,
                            )
                            if match:
                                merge_duplicate(item, match)
                                item.pop("_youtubesearch_availability_status", None)
                                item.pop("_youtubesearch_extraction_error", None)
                                if retry_errors:
                                    print(
                                        f"[metadata cookie fallback partial] {url}: {'; '.join(retry_errors[-3:])}",
                                        file=sys.stderr,
                                    )
                                remaining = missing_metadata_fields(item, complete=self.args.complete_metadata)
                                date_quality = (
                                    "exact" if _has_exact_upload_date(item)
                                    else "estimated" if get_upload_date(item) is not None
                                    else "unavailable"
                                )
                                print(
                                    f"[metadata cookie recovered {self.fallback_index}] id={video_id} "
                                    f"remaining={','.join(remaining) if remaining else 'none'} "
                                    f"upload_date={date_quality}",
                                    file=sys.stderr,
                                )
                            else:
                                print(
                                    f"[metadata fallback failed] {url}: cookie retry returned no matching video metadata",
                                    file=sys.stderr,
                                )
                        except Exception as retry_exc:
                            print(
                                f"[metadata fallback failed] {url}: {exc}; cookie retry failed: {retry_exc}",
                                file=sys.stderr,
                            )
                    else:
                        print(
                            f"[metadata fallback failed: authorization required] {url}: {exc}",
                            file=sys.stderr,
                        )

        # Crucially, this callback runs before the playlist iterator advances.
        if on_record is not None:
            on_record(item)

    def close(self) -> None:
        if self.context is not None:
            try:
                self.context.__exit__(None, None, None)
            except Exception as exc:
                print(f"[metadata fallback close warning] {exc}", file=sys.stderr)
            finally:
                self.context = None
                self.ydl = None


def enrich_missing_metadata(
    records: list[dict[str, Any]],
    args: argparse.Namespace,
    cookie_session: CookieFallbackSession | None = None,
    *,
    on_record: Any | None = None,
) -> None:
    """Recover a buffered set of videos using one reusable yt-dlp session."""
    if not records:
        return
    missing_count = sum(
        1 for record in records
        if needs_metadata_fallback(record, complete=args.complete_metadata)
    )
    if missing_count:
        print(
            f"[metadata fallback] Hydrating {missing_count} incomplete video result(s); "
            "each row is emitted immediately after its own lookup.",
            file=sys.stderr,
        )
    session = MetadataRecoverySession(args, cookie_session)
    try:
        for item in records:
            session.process(item, on_record=on_record)
    finally:
        session.close()


def make_original_title_options(args: argparse.Namespace) -> dict[str, Any]:
    """Build watch-page options for title recovery only.

    yt-dlp prefers YouTube's translated ``microformat.title`` whenever
    ``youtube:lang`` is set. For --source-language we deliberately remove that
    preference in this pass, so yt-dlp selects ``videoDetails.title`` (the
    video's primary/original title). Without --source-language, an explicit
    --title-language or the legacy translated-metadata preferences are kept.
    """
    options = make_ytdlp_options(args, full=True)
    options.pop("playlist_items", None)
    extractor_args = options.setdefault("extractor_args", {})
    youtube_args = dict(extractor_args.get("youtube", {}))

    if getattr(args, "source_language", None):
        # Search uses the caller's known language, but watch-page recovery
        # must not set the preferred translated language: that would make
        # yt-dlp choose microformat.title instead of videoDetails.title.
        youtube_args.pop("lang", None)
    else:
        requested_language = getattr(args, "title_language", None)
        if not requested_language and not getattr(args, "pt_br", False) and not getattr(args, "search_language", None):
            requested_language = TITLE_LANGUAGE
        if requested_language:
            youtube_args["lang"] = [requested_language]

    if youtube_args:
        extractor_args["youtube"] = youtube_args
    else:
        extractor_args.pop("youtube", None)
    # Use a fresh logger so only this targeted pass is classified.
    options["logger"] = YtDlpLogger()
    return options


def recover_original_titles(
    records: list[dict[str, Any]],
    args: argparse.Namespace,
    cookie_session: CookieFallbackSession | None = None,
    *,
    yt_dlp_module: Any | None = None,
) -> int:
    """Replace flat-search titles with watch-page titles, without merging other fields.

    This is intentionally explicit because it visits each matching video's
    watch page. The normal search-page mode remains strictly flat.
    """
    if yt_dlp_module is None:
        try:
            import yt_dlp as yt_dlp_module
        except ImportError:
            print("[original-title fallback unavailable] yt-dlp is not installed.", file=sys.stderr)
            return 0

    videos: list[tuple[dict[str, Any], str]] = []
    seen_urls: set[str] = set()
    for record in records:
        if classify_result(record) != "video":
            continue
        url = result_url(record)
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        videos.append((record, url))

    if not videos:
        return 0

    source_language = getattr(args, "source_language", None)
    title_language = getattr(args, "title_language", None) or TITLE_LANGUAGE
    if source_language:
        language_note = f" (known source language: {source_language}; using each video's primary title)"
    else:
        language_note = f" (title language preference: {title_language})" if title_language else " (using each video's primary title)"
    print(
        f"[original-title fallback] Checking {len(videos)} video watch page(s) for original-language titles{language_note}...",
        file=sys.stderr,
    )

    options = make_original_title_options(args)
    logger = options["logger"]
    browser_spec = cookie_session.spec if cookie_session and cookie_session.authorized else None
    recovered_count = 0
    try:
        with yt_dlp_module.YoutubeDL(options) as ydl:
            for index, (record, url) in enumerate(videos, start=1):
                errors_before = len(logger.errors)
                try:
                    info = ydl.extract_info(url, download=False)
                    errors = logger.errors[errors_before:]
                    if not isinstance(info, dict):
                        raise RuntimeError("yt-dlp returned no watch-page metadata")
                    if errors:
                        raise RuntimeError("; ".join(errors[-3:]))
                    safe = ydl.sanitize_info(info)
                    if not isinstance(safe, dict):
                        raise RuntimeError("yt-dlp returned an invalid watch-page record")
                    recovered_title = clean_text(first(safe, "title", "fulltitle"))
                    if recovered_title:
                        old_title = clean_text(first(record, "title", "fulltitle"))
                        if recovered_title != old_title:
                            record["title"] = recovered_title
                            # Avoid retaining a stale fulltitle that can take
                            # precedence in downstream adapters.
                            record.pop("fulltitle", None)
                            recovered_count += 1
                            print(
                                f"[original-title recovered {index}/{len(videos)}] {old_title!r} -> {recovered_title!r}",
                                file=sys.stderr,
                            )
                        elif args.verbose:
                            print(f"[original-title unchanged {index}/{len(videos)}] {url}", file=sys.stderr)
                    continue
                except Exception as exc:
                    failure_messages = [*logger.errors[errors_before:], str(exc)]
                    if (
                        is_ambiguous_video_availability_error(failure_messages)
                        or is_unavailable_video_error(failure_messages)
                    ):
                        mark_extraction_unverified(record, failure_messages)
                    auth_reason = authentication_required_reason(failure_messages)
                    if auth_reason:
                        if cookie_session is not None:
                            browser_spec = cookie_session.authorize(auth_reason)
                        if browser_spec:
                            try:
                                recovered, retry_errors = retry_target_with_browser_cookies(
                                    yt_dlp_module, url, options, browser_spec
                                )
                                video_id = first(record, "id", "display_id")
                                match = next(
                                    (
                                        item for item in recovered
                                        if video_id and str(first(item, "id", "display_id")) == str(video_id)
                                    ),
                                    recovered[0] if recovered else None,
                                )
                                title = clean_text(first(match or {}, "title", "fulltitle"))
                                if title:
                                    old_title = clean_text(first(record, "title", "fulltitle"))
                                    if title != old_title:
                                        record["title"] = title
                                        record.pop("fulltitle", None)
                                        recovered_count += 1
                                    if retry_errors and args.verbose:
                                        print(f"[original-title cookie retry partial] {url}: {'; '.join(retry_errors[-3:])}", file=sys.stderr)
                                    continue
                            except Exception as retry_exc:
                                print(f"[original-title fallback failed] {url}: {retry_exc}", file=sys.stderr)
                        else:
                            print(f"[original-title fallback skipped: authorization required] {url}", file=sys.stderr)
                    elif not is_unavailable_video_error(failure_messages):
                        print(f"[original-title fallback failed] {url}: {exc}", file=sys.stderr)
    except Exception as exc:
        print(f"[original-title fallback unavailable] {exc}", file=sys.stderr)

    print(
        f"[original-title fallback] Recovered {recovered_count} of {len(videos)} title(s).",
        file=sys.stderr,
    )
    return recovered_count


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

# Public export schema shared by TSV and JSON. Internal normalized records retain
# source date/duration fields for merging, sorting, and metadata recovery, but those
# implementation fields are deliberately not exposed in the exported dataset.
TSV_FIELDS = [
    "id", "title", "descripition", "views", "duration",
    "upload_date", "channel_name", "channel_id", "type_of_content", "url",
]


def export_record(record: dict[str, Any]) -> dict[str, Any]:
    """Return only the stable public fields requested for exported records."""
    synopsis = record.get("descripition")
    if synopsis is None:
        synopsis = record.get("synopsis", record.get("description"))
    views = record.get("views")
    if views is None:
        views = record.get("view")
    return {
        "id": record.get("id"),
        "title": record.get("title"),
        "descripition": synopsis,
        "views": views,
        "duration": record.get("duration_string"),
        # Public upload_date is the normalized ISO date; internal records keep
        # upload_date for the original/relative display text and upload_date_iso
        # for the exact or estimated ISO representation.
        "upload_date": record.get("upload_date_iso"),
        "channel_name": record.get("channel_name"),
        "channel_id": record.get("channel_id"),
        "type_of_content": record.get("type_of_content"),
        "url": record.get("url"),
    }


def write_json(records: list[dict[str, Any]], stream: Any) -> None:
    json.dump([export_record(record) for record in records], stream, ensure_ascii=False, indent=2)
    stream.write("\n")


def write_tsv(records: list[dict[str, Any]], stream: Any) -> None:
    writer = csv.writer(stream, delimiter="\t", quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    writer.writerow(TSV_FIELDS)
    for record in records:
        exported = export_record(record)
        synopsis = exported.get("descripition")
        # The synopsis is JSON-wrapped so embedded quotes/newlines remain one TSV cell.
        synopsis_json = (
            json.dumps({"synopsis": synopsis}, ensure_ascii=False)
            if synopsis is not None else ""
        )
        writer.writerow([
            clean_tsv_field(exported.get("id")),
            clean_tsv_field(exported.get("title")),
            synopsis_json,
            clean_tsv_field(exported.get("views")),
            clean_tsv_field(exported.get("duration")),
            clean_tsv_field(exported.get("upload_date")),
            clean_tsv_field(exported.get("channel_name")),
            clean_tsv_field(exported.get("channel_id")),
            clean_tsv_field(exported.get("type_of_content")),
            clean_tsv_field(exported.get("url")),
        ])


def write_output(records: list[dict[str, Any]], output: str | None, output_format: str) -> None:
    writer = write_json if output_format == "json" else write_tsv
    if output is None:
        extension = "json" if output_format == "json" else "tsv"
        output = f"{int(time.time())}.{extension}"
    if output == "-":
        writer(records, sys.stdout)
        sys.stdout.flush()
        return
    path = Path(output).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as handle:
            temp_name = handle.name
            writer(records, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except Exception:
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
        raise
    print(f"[saved] {len(records)} result(s): {path}", file=sys.stderr)


class ResultSink:
    """Write search results to a destination as they are produced.

    Instead of buffering every result in memory and writing the file only
    after the whole search finishes, this opens the output destination up
    front, writes the format header once, then appends (and flushes) each
    accepted record from the extraction callback. For lazy playlist iterators,
    the callback runs before the next entry is requested, so progress is visible
    while yt-dlp is still enumerating the playlist.

    TSV output gets a single header row followed by one row per record.
    JSON output is a single array opened with ``[`` at start and closed
    with ``]`` on finish, with one record object per line. Records are
    written in extraction order while the run is active. When a file output
    uses an explicit global ``--order``, the growing file is atomically
    reordered at close; sorted stdout is buffered by the caller because it
    cannot be rewritten after emission.
    """

    def __init__(
        self,
        output: str | None,
        output_format: str,
        *,
        final_order: str = "relevance",
    ) -> None:
        self.output_format = output_format
        self.final_order = final_order
        if output is None:
            extension = "json" if output_format == "json" else "tsv"
            output = f"{int(time.time())}.{extension}"
        self.output = output
        if output == "-":
            self.stream = sys.stdout
            self.owns_stream = False
            self.path: Path | None = None
        else:
            self.path = Path(output).expanduser()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.stream = open(self.path, "w", encoding="utf-8", newline="")
            self.owns_stream = True
        self.seen_keys: set[str] = set()
        self.written = 0
        self.first_record = True
        # Non-default global ordering is applied only after extraction, but
        # records are still written/flushed immediately. Keep the normalized
        # rows needed to produce the final sorted snapshot when the run closes.
        self.records_for_sort: list[dict[str, Any]] | None = (
            [] if final_order != "relevance" and self.path is not None else None
        )
        if output_format == "json":
            self.stream.write("[\n")
        else:
            self._write_tsv_header()
        self.stream.flush()

    def _write_tsv_header(self) -> None:
        writer = csv.writer(
            self.stream, delimiter="\t", quoting=csv.QUOTE_MINIMAL, lineterminator="\n"
        )
        writer.writerow(TSV_FIELDS)

    def _tsv_writer(self) -> csv.writer:
        return csv.writer(
            self.stream, delimiter="\t", quoting=csv.QUOTE_MINIMAL, lineterminator="\n"
        )

    def accept(self, record: dict[str, Any]) -> bool:
        """Return True if ``record`` should be written (incremental dedup)."""
        key = record_key(record)
        if key is None:
            return True
        if key in self.seen_keys:
            return False
        self.seen_keys.add(key)
        return True

    def write_record(self, record: dict[str, Any]) -> None:
        """Write one accepted record to the destination and flush it."""
        if not self.accept(record):
            return
        if self.records_for_sort is not None:
            self.records_for_sort.append(record)
        exported = export_record(record)
        if self.output_format == "json":
            if not self.first_record:
                self.stream.write(",\n")
            json.dump(exported, self.stream, ensure_ascii=False, indent=2)
            self.stream.write("\n")
            self.first_record = False
        else:
            writer = self._tsv_writer()
            synopsis = exported.get("descripition")
            synopsis_json = (
                json.dumps({"synopsis": synopsis}, ensure_ascii=False)
                if synopsis is not None else ""
            )
            writer.writerow([
                clean_tsv_field(exported.get("id")),
                clean_tsv_field(exported.get("title")),
                synopsis_json,
                clean_tsv_field(exported.get("views")),
                clean_tsv_field(exported.get("duration")),
                clean_tsv_field(exported.get("upload_date")),
                clean_tsv_field(exported.get("channel_name")),
                clean_tsv_field(exported.get("channel_id")),
                clean_tsv_field(exported.get("type_of_content")),
                clean_tsv_field(exported.get("url")),
            ])
        self.written += 1
        self.stream.flush()

    def close(self) -> int:
        """Close the destination, finalize the format, and report the count."""
        if self.output_format == "json":
            self.stream.write("]\n")
        self.stream.flush()
        if self.owns_stream:
            self.stream.close()
        if self.records_for_sort is not None:
            # The live file above is a valid, incrementally growing extraction-
            # order snapshot. Replace it atomically with the requested global
            # order only after all available records have been collected.
            ordered = sort_records(self.records_for_sort, self.final_order)
            write_output(ordered, self.output, self.output_format)
        elif self.path is not None:
            print(f"[saved] {self.written} result(s): {self.path}", file=sys.stderr)
        return self.written


# ---------------------------------------------------------------------------
# CLI and application entry point
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    # argparse uses this gettext hook for built-in labels such as "options:".
    argparse._ = ui_text
    parser = argparse.ArgumentParser(
        prog="youtubesearch.py",
        description=ui_text("Search YouTube and return video/channel/playlist metadata as JSON or TSV. Direct playlists use lazy per-video extraction so records can be saved while the playlist is enumerated. Browser cookies are requested only after an explicit access gate."),
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python3 youtubesearch.py  # show examples, then ask for a search term\n"
            "  python3 youtubesearch.py 'intitle:\"Globo Repórter\"'  # flat search first; selectively recover missing metadata\n"
            "  python3 youtubesearch.py --search-page 'retro television'  # flat search first; selective recovery remains enabled\n"
            "  python3 youtubesearch.py --full 'retro television'  # visit videos for richer/precise metadata\n"
            "  python3 youtubesearch.py --original-titles 'retro television'  # uses the primary/original title by default\n"
            "  python3 youtubesearch.py --original-titles --title-language ja 'retro television'  # prefer Japanese-translated metadata\n"
            "  python3 youtubesearch.py --search-language en 'retro television'  # prefer English-translated metadata\n"
            "  python3 youtubesearch.py --source-language pt 'Jornal Nacional'  # recover the primary/original Portuguese titles\n"
            "  python3 youtubesearch.py 'intitle:\"Jornal Nacional\"' --noplaylist  # keep playlist links; do not expand playlist videos\n"
            "  python3 youtubesearch.py 'intitle:\"Fantástico\" --extractyear:90-99'\n"
            "  python3 youtubesearch.py 'intitle:\"Hebe\" --extractyear:\"90-99\"'\n"
            "  python3 youtubesearch.py --metadata-fallback 'retro television'  # explicitly retain the default selective recovery\n"
            "  python3 youtubesearch.py --json 'old Brazilian commercials' -o results.json\n"
            "  python3 youtubesearch.py --batch-file urls.txt --output results.tsv\n"
            "  python3 youtubesearch.py --browser firefox QUERY  # asks before reading cookies if needed\n"
            "  python3 youtubesearch.py --no-examples QUERY  # suppress startup examples\n"
        ),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--fast", "--search-page", "--force-search-page",
        dest="mode", action="store_const", const="fast",
        help=ui_text("Use flat-first search listings; direct playlists still stream full entries lazily when metadata recovery is enabled"),
    )
    mode.add_argument(
        "--full", "--force-video-extraction",
        dest="mode", action="store_const", const="full",
        help=ui_text("Open individual videos for richer metadata and more precise publication dates"),
    )
    parser.set_defaults(mode="fast")
    parser.add_argument("--scroll", type=int, help=ui_text("Maximum number of results per search target"))
    parser.add_argument("--batch-file", help=ui_text("Read one YouTube URL or search query per line; each line may have its own --extractyear range"))
    parser.set_defaults(extractyear=None)
    parser.add_argument("--format", "--output-format", choices=("json", "tsv"), default="tsv", help=ui_text("Output format (default: tsv)"))
    parser.add_argument("--json", dest="format", action="store_const", const="json", help=ui_text("JSON array output"))
    parser.add_argument("--tsv", dest="format", action="store_const", const="tsv", help=ui_text("Tab-separated output"))
    parser.add_argument("--output", "-o", "--o", dest="output", help=ui_text("Output filename (default: current Unix timestamp with .tsv/.json); use - for stdout"))
    parser.add_argument("--type", choices=("all", "video", "videos", "channel", "channels", "playlist", "playlists"), default="all", help=ui_text("Filter result types (default: all)"))
    parser.add_argument("--min-duration", help=ui_text("Minimum length in seconds or H:MM:SS"))
    parser.add_argument("--max-duration", help=ui_text("Maximum length in seconds or H:MM:SS"))
    parser.add_argument("--title", help=ui_text("Only titles containing this text"))
    parser.add_argument("--channel", help=ui_text("Only channel/uploader names containing this text"))
    parser.add_argument("--min-views", help=ui_text("Minimum views (supports K, M, B)"))
    parser.add_argument("--max-views", help=ui_text("Maximum views (supports K, M, B)"))
    parser.add_argument("--after", help=ui_text("Only results on/after YYYY-MM-DD, YYYYMMDD, 7d, 2w, 3mo, 1y"))
    parser.add_argument("--order", "--sort", choices=("relevance", "date", "newest", "oldest", "views", "title"), default="relevance", help=ui_text("Sort order (default: relevance)"))
    parser.add_argument("--pt", "--pt-br", dest="pt_br", action="store_true", help=ui_text("Prefer Brazilian Portuguese translated metadata"))
    parser.add_argument(
        "--search-language",
        metavar="LANG",
        default=None,
        help=ui_text("YouTube/InnerTube translated-metadata language (default: video's primary language; --pt-br selects pt unless overridden)"),
    )
    parser.add_argument(
        "--source-language", "--force-language",
        dest="source_language",
        metavar="LANG",
        default=None,
        help=ui_text("Known source language of the videos. Prefers this language in search and automatically recovers each video's primary/original title"),
    )
    parser.add_argument("--metadata-fallback", action="store_true", help=ui_text("(Default) Recover search videos missing description/channel identity; channel listings inherit identity and tolerate missing descriptions"))
    parser.add_argument("--complete-metadata", action="store_true", help=ui_text("Also recover videos missing duration, upload date, or view count; on channel listings this explicitly enables per-video hydration"))
    parser.add_argument("--original-titles", "--original-title-fallback", action="store_true", help=ui_text("Fetch each result's watch page only to replace YouTube's auto-translated flat-search title"))
    parser.add_argument("--title-language", metavar="LANG", help=ui_text("Optional yt-dlp YouTube language preference for --original-titles (e.g. hu); asks for translations in that language, not a guaranteed original-title switch"))
    parser.add_argument("--no-metadata-fallback", action="store_true", help=ui_text("Skip individual watch-page recovery; keep search-page metadata only"))
    parser.add_argument("--noplaylist", action="store_true", help=ui_text("Keep playlist results as links; do not expand or enumerate their videos during a search"))
    parser.set_defaults(metadata_fallback=True)
    parser.add_argument("--no-examples", action="store_true", help=ui_text("Suppress the startup example-command list"))
    parser.add_argument("--cookies-from-browser", metavar="BROWSER[:PROFILE]", help=ui_text("Retry failed extraction using browser cookies: firefox[:PROFILE] or google[:PROFILE] (google maps to Chrome)"))
    parser.add_argument("--browser", choices=("google", "chrome", "firefox"), help=ui_text("Browser for cookie fallback; alias for --cookies-from-browser"))
    parser.add_argument("--browser-profile", metavar="PROFILE_OR_PATH", help=ui_text("Browser profile name/path used only for the cookie retry; Windows and WSL paths are translated"))
    parser.add_argument("--config-file", metavar="PATH", help=ui_text("Path for saved interactive browser/profile settings (default: platform config directory)"))
    parser.add_argument("--yes-cookies", action="store_true", help=ui_text("Explicitly approve browser-cookie access without a prompt; required for non-interactive authenticated retries"))
    parser.add_argument("--no-cookie-prompt", action="store_true", help=ui_text("Disable interactive approval prompts; authenticated retries require --yes-cookies"))
    parser.add_argument("--js-runtime", action="append", metavar="RUNTIME[:PATH]", help=ui_text("Enable a JS runtime (repeatable): deno, node, quickjs, or bun; optional executable path"))
    parser.add_argument("--verbose", "-v", action="store_true", help=ui_text("Show yt-dlp diagnostics on stderr"))
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("--self-test", action="store_true", help=ui_text("Run offline tests for parsing/normalization and exit"))
    parser.add_argument("input", nargs="*", help=ui_text("A quoted YouTube search query or YouTube URL; use -- before a query beginning with '-'"))
    return parser


def validate_args(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if args.scroll is not None and args.scroll < 1:
        parser.error("--scroll must be a positive integer")
    if args.batch_file and args.input:
        parser.error("provide either a query/URL or --batch-file, not both")
    if args.batch_file and not Path(args.batch_file).expanduser().is_file():
        parser.error(f"batch file does not exist: {args.batch_file}")
    if not args.batch_file and not args.input and not args.self_test:
        parser.error("provide a search query, YouTube URL, or --batch-file")
    if args.min_duration and parse_duration(args.min_duration) is None:
        parser.error(f"invalid --min-duration: {args.min_duration}")
    if args.max_duration and parse_duration(args.max_duration) is None:
        parser.error(f"invalid --max-duration: {args.max_duration}")
    if args.min_views and parse_number(args.min_views) is None:
        parser.error(f"invalid --min-views: {args.min_views}")
    if args.max_views and parse_number(args.max_views) is None:
        parser.error(f"invalid --max-views: {args.max_views}")
    if args.after and parse_date(args.after) is None:
        parser.error(f"invalid --after date: {args.after}")
    if args.title_language and not args.original_titles and not args.source_language:
        parser.error("--title-language requires --original-titles")
    if args.search_language is not None and not args.search_language.strip():
        parser.error("--search-language cannot be empty")
    if args.source_language is not None and not args.source_language.strip():
        parser.error("--source-language cannot be empty")
    if args.source_language and args.search_language:
        parser.error("--source-language and --search-language are mutually exclusive")
    if args.source_language and args.title_language:
        parser.error("--source-language cannot be combined with --title-language; source-language mode always uses the primary/original title")
    if args.source_language:
        # Native-title recovery is essential: flat search results can still
        # contain titles translated to the search/session language.
        args.original_titles = True
    for specification in args.js_runtime or []:
        runtime, separator, runtime_path = specification.partition(":")
        if runtime.strip().lower() not in {"deno", "node", "quickjs", "bun"}:
            parser.error(
                f"invalid --js-runtime '{specification}'; choose deno, node, quickjs, or bun"
            )
        if separator and not runtime_path.strip():
            parser.error(f"--js-runtime path is empty: {specification}")
    try:
        configured_cookie_browser(args)
    except ValueError as exc:
        parser.error(str(exc))
    if args.extractyear:
        try:
            parse_year_range(args.extractyear)
        except ValueError as exc:
            parser.error(str(exc))


def is_wsl_environment() -> bool:
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    try:
        return "microsoft" in Path("/proc/sys/kernel/osrelease").read_text(encoding="utf-8").casefold()
    except OSError:
        return False


def run_search(args: argparse.Namespace) -> int:
    try:
        import yt_dlp
    except ImportError:
        print("Error: yt-dlp is not installed in this Python environment.", file=sys.stderr)
        print('Install it with: python3 -m pip install -U "yt-dlp[default]"', file=sys.stderr)
        return 127

    installed_ytdlp_version = getattr(
        getattr(yt_dlp, "version", None), "__version__", None
    ) or getattr(yt_dlp, "__version__", None)
    parsed_ytdlp_version = yt_dlp_version_tuple(installed_ytdlp_version)
    if parsed_ytdlp_version and parsed_ytdlp_version < (2026, 10, 21):
        print(
            f"[yt-dlp warning] Installed version {installed_ytdlp_version} predates "
            "the October 2026 YouTube player-client fix. Update this same Python "
            'environment with: python -m pip install -U "yt-dlp[default]"',
            file=sys.stderr,
        )

    if args.noplaylist:
        print(
            "[noplaylist] Playlist search results will be kept as links; their videos will not be expanded.",
            file=sys.stderr,
        )

    if args.mode == "fast":
        if metadata_fallback_enabled(args):
            print(
                "[mode] Search results use flat-first extraction; direct playlist URLs use lazy full per-entry extraction. "
                "Only entries still missing description/channel fields need separate watch-page recovery.",
                file=sys.stderr,
            )
        else:
            print(
                "[mode] Search/listing-page extraction only; individual video pages are not opened.",
                file=sys.stderr,
            )
        if args.original_titles:
            print(
                "[mode] Original-title recovery is enabled; each video watch page will be opened for its title only.",
                file=sys.stderr,
            )
    else:
        print(
            "[mode] Full extraction enabled; individual video pages will be opened for richer metadata.",
            file=sys.stderr,
        )

    try:
        install_ytdlp_date_patch(debug=args.verbose)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 127

    try:
        raw_inputs = read_batch_file(args.batch_file) if args.batch_file else [" ".join(args.input).strip()]
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    try:
        targets = build_targets(raw_inputs, args.extractyear)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if not targets:
        print("Error: no usable search targets were provided.", file=sys.stderr)
        return 2

    options = make_ytdlp_options(args, full=args.mode == "full")
    try:
        cookie_session = CookieFallbackSession(args)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if cookie_session.spec and cookie_session.spec[0] == "chrome" and is_wsl_environment():
        print(
            "[cookie note] WSL can access Windows profile paths, but Windows-protected Chrome cookies may not decrypt inside Linux. For Google Chrome, use native Windows Python; Firefox is usually the more portable WSL option.",
            file=sys.stderr,
        )

    # Stream every file output from the beginning of extraction, regardless
    # of result ordering. For non-default global orders, the live file grows in
    # extraction order and is atomically reordered when the run closes. Sorted
    # stdout cannot be rewritten, so that one case still needs buffering.
    sink: ResultSink | None = None
    seen_streamed: dict[str, dict[str, Any]] = {}
    metadata_stream_session: MetadataRecoverySession | None = None
    can_stream_file = args.output != "-"
    if args.order == "relevance" or can_stream_file:
        try:
            sink = ResultSink(args.output, args.format, final_order=args.order)
            if sink.path is not None:
                print(f"[output] streaming to {sink.path}", file=sys.stderr)
                if args.order != "relevance":
                    print(
                        f"[output] records are saved immediately; final file order will be {args.order}",
                        file=sys.stderr,
                    )
            else:
                print("[output] streaming to stdout", file=sys.stderr)
        except OSError as exc:
            print(f"Error opening output: {exc}", file=sys.stderr)
            return 1
    else:
        print(
            f"[output] buffering stdout until extraction finishes because --order {args.order} "
            "requires a global sort.",
            file=sys.stderr,
        )

    raw_results: list[dict[str, Any]] = []
    cookie_retry_failures = 0
    primary_logger = options["logger"]

    def stream_extracted_item(item: dict[str, Any], *, channel_source: bool = False) -> None:
        """Filter, selectively recover and flush one entry before the next yield."""
        nonlocal metadata_stream_session
        key = record_key(item)
        if key and key in seen_streamed:
            # Keep the in-memory first occurrence up to date for diagnostics;
            # the already-written output row remains first-seen/deduplicated.
            merge_duplicate(seen_streamed[key], item)
            return
        if key:
            seen_streamed[key] = item
        if not matches_type(item, args.type) or not matches_filters(item, args):
            return

        def write_ready(record: dict[str, Any]) -> None:
            sink.write_record(normalize_record(record))

        if args.mode == "fast" and args.original_titles:
            recover_original_titles([item], args, cookie_session, yt_dlp_module=yt_dlp)

        if args.mode == "fast" and metadata_fallback_enabled(args):
            if metadata_stream_session is None:
                metadata_stream_session = MetadataRecoverySession(args, cookie_session, yt_dlp_module=yt_dlp)
            metadata_stream_session.process(
                item,
                on_record=write_ready,
                channel_source=channel_source,
            )
        else:
            write_ready(item)

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            for index, target in enumerate(targets, start=1):
                if args.extractyear:
                    print(f"[extractyear {index:02d}/{len(targets):02d}] {target}", file=sys.stderr)
                active_browser = cookie_session.spec if cookie_session.authorized else None
                before_target_written = sink.written if sink is not None else 0
                channel_source = is_youtube_channel_target(target)
                if channel_source:
                    print(
                        "[channel listing] Channel identity is inherited from the listing; "
                        "missing descriptions are tolerated and will not trigger per-video hydration. "
                        "Use --complete-metadata to explicitly request additional watch-page lookups.",
                        file=sys.stderr,
                    )

                def target_item_callback(item: dict[str, Any]) -> None:
                    stream_extracted_item(item, channel_source=channel_source)

                # A direct playlist is processed in yt-dlp's lazy iterator with
                # extract_flat=False when metadata recovery is enabled. Each
                # video is therefore fully extracted as it is encountered and
                # the callback flushes it before yt-dlp requests the next entry.
                # Search-result pages keep their existing flat-first behavior.
                stream_playlist = bool(
                    sink is not None
                    and args.mode == "fast"
                    and metadata_fallback_enabled(args)
                    and is_youtube_playlist_target(target)
                )
                target_options = (
                    make_ytdlp_options(args, full=False, stream_playlist_entries=True)
                    if stream_playlist else options
                )
                target_logger = target_options["logger"]
                target_errors_before = len(target_logger.errors)
                if stream_playlist:
                    with yt_dlp.YoutubeDL(target_options) as target_ydl:
                        extracted, failure, retry_attempted = extract_target_with_fallback(
                            yt_dlp, target, target_ydl, target_logger, target_options, active_browser,
                            on_item=target_item_callback,
                            noplaylist=args.noplaylist,
                        )
                else:
                    extracted, failure, retry_attempted = extract_target_with_fallback(
                        yt_dlp, target, ydl, target_logger, target_options, active_browser,
                        on_item=target_item_callback if sink is not None else None,
                        noplaylist=args.noplaylist,
                    )
                if failure and not retry_attempted and authentication_required_reason(failure):
                    approved_browser = cookie_session.authorize(failure)
                    if approved_browser:
                        extracted, failure = retry_and_merge_with_browser_cookies(
                            yt_dlp, target, target_options, approved_browser, extracted, failure,
                            on_item=target_item_callback if sink is not None else None,
                            noplaylist=args.noplaylist,
                        )
                target_diagnostics = target_logger.errors[target_errors_before:]
                if failure:
                    if authentication_required_reason(failure):
                        cookie_retry_failures += 1
                        print(f"[authorization-gated extraction] {target}: {failure}", file=sys.stderr)
                    else:
                        print(f"[extract warning] {target}: {failure}", file=sys.stderr)

                # yt-dlp may skip an unavailable-looking item and return no
                # record at all. Keep its ID, canonical URL and raw error in
                # the output so the caller can revisit/debug it later. A
                # returned listing record already contains that ID/URL; the
                # metadata fallback marks it in-place before it is written.
                debug_records = failed_video_debug_records(
                    target, [*target_diagnostics, failure or ""],
                    existing_records=extracted,
                )
                if debug_records:
                    if sink is not None:
                        for debug_record in debug_records:
                            sink.write_record(normalize_record(debug_record))
                    else:
                        extracted.extend(debug_records)

                if args.verbose:
                    print(f"[results] {len(extracted)} item(s) from target {index}", file=sys.stderr)

                if sink is not None:
                    appended = sink.written - before_target_written
                    if appended:
                        print(
                            f"[output] appended {appended} result(s) while extracting target "
                            f"{index}/{len(targets)}; total={sink.written}",
                            file=sys.stderr,
                        )
                    elif args.verbose:
                        print(
                            f"[output] no new matching results while extracting target {index}/{len(targets)}",
                            file=sys.stderr,
                        )
                else:
                    raw_results.extend(extracted)

        if cookie_retry_failures and not cookie_session.authorized:
            print(
                f"[cookie fallback skipped] {cookie_retry_failures} target(s) explicitly required authentication, but browser-cookie access was not approved/configured.",
                file=sys.stderr,
            )

        if sink is None:
            raw_results = deduplicate(raw_results)
            filtered: list[dict[str, Any]] = []
            for item in raw_results:
                if matches_type(item, args.type) and matches_filters(item, args):
                    filtered.append(item)

            if args.mode == "fast" and args.original_titles:
                recover_original_titles(filtered, args, cookie_session, yt_dlp_module=yt_dlp)
            if args.mode == "fast" and metadata_fallback_enabled(args):
                enrich_missing_metadata(filtered, args, cookie_session)

            records = [normalize_record(item) for item in filtered]
            records = sort_records(records, args.order)
            write_output(records, args.output, args.format)
    except Exception as exc:
        print(f"Error: yt-dlp could not initialize or complete extraction: {exc}", file=sys.stderr)
        return 1
    finally:
        if metadata_stream_session is not None:
            metadata_stream_session.close()
        if sink is not None:
            try:
                sink.close()
            except OSError as exc:
                print(f"Error closing output: {exc}", file=sys.stderr)
                return 1
    return 0


# ---------------------------------------------------------------------------
# Offline regression tests (no yt-dlp package or network required)
# ---------------------------------------------------------------------------

def run_self_tests() -> int:
    import unittest

    class CoreTests(unittest.TestCase):
        def test_duration_formats(self) -> None:
            self.assertEqual(parse_duration("2:03:04"), 7384)
            self.assertEqual(parse_duration("03:25"), 205)
            self.assertEqual(parse_duration("1h 2m 3s"), 3723)
            self.assertEqual(parse_duration(91), 91)

        def test_ytdlp_version_date_parsing(self) -> None:
            self.assertEqual(yt_dlp_version_tuple("2026.10.21"), (2026, 10, 21))
            self.assertEqual(yt_dlp_version_tuple("nightly@2026.12.08.041200"), (2026, 12, 8))
            self.assertIsNone(yt_dlp_version_tuple("unknown"))

        def test_number_suffixes(self) -> None:
            self.assertEqual(parse_number("1.2M"), 1_200_000)
            self.assertEqual(parse_number("100k"), 100_000)

        def test_relative_date_languages(self) -> None:
            fixed_now = dt.datetime(2026, 12, 6, tzinfo=dt.timezone.utc)
            for localized in (
                "3 years ago", "hace 3 años", "há 3 anos", "há mais de 3 anos",
                "3 ປີກ່ອນ", "໓ ປີກ່ອນ", "2 ເດືອນກ່ອນ",
            ):
                self.assertIsNotNone(parse_relative_timestamp(localized, now=fixed_now), localized)

        def test_localized_relative_dates(self) -> None:
            fixed_now = dt.datetime(2026, 12, 6, tzinfo=dt.timezone.utc)
            timestamp = parse_relative_timestamp("há 3 anos", now=fixed_now)
            expected = int((fixed_now - dt.timedelta(days=3 * 365.2425)).timestamp())
            self.assertIsNotNone(timestamp)
            self.assertAlmostEqual(timestamp, expected, delta=1)
            self.assertTrue(is_estimated_date_text("há 3 anos"))
            lao_timestamp = parse_relative_timestamp("໓ ປີກ່ອນ", now=fixed_now)
            lao_expected = int((fixed_now - dt.timedelta(days=3 * 365.2425)).timestamp())
            self.assertIsNotNone(lao_timestamp)
            self.assertAlmostEqual(lao_timestamp, lao_expected, delta=1)
            self.assertTrue(is_estimated_date_text("໓ ປີກ່ອນ"))
            self.assertTrue(is_estimated_date_text("ມື້ນີ້"))
            self.assertFalse(is_estimated_date_text("2024-01-31"))

        def test_exact_and_estimated_date_fields(self) -> None:
            exact = {"upload_date": "20240131"}
            estimated = {"upload_date": "20240101", "_upload_date_estimated": True}
            year_only = {"upload_date": "2023"}
            release_year = {"release_year": 2022}
            self.assertEqual(date_fields(exact)[0], "2024-01-31")
            self.assertEqual(date_fields(estimated)[0], "2024-01-01*")
            self.assertEqual(date_fields(year_only)[0], "2023-01-01*")
            self.assertEqual(date_fields(release_year)[0], "2022-01-01*")

        def test_exact_watch_page_date_replaces_relative_search_estimate(self) -> None:
            listing = {
                "id": "date-test", "upload_date": "20260608",
                "_upload_date_text": "6 ດ. ກ່ອນ", "_upload_date_estimated": True,
                "timestamp": 1780876800,
            }
            watch_page = {
                "id": "date-test", "upload_date": "20200615",
                "timestamp": 1592179200,
            }
            merge_duplicate(listing, watch_page)
            self.assertEqual(listing["upload_date"], "20200615")
            self.assertNotIn("_upload_date_text", listing)
            self.assertNotIn("_upload_date_estimated", listing)
            normalized = normalize_record(listing)
            self.assertEqual(normalized["upload_date"], "20200615")
            self.assertEqual(normalized["upload_date_iso"], "2020-06-15")

        def test_metadata_fallback_keeps_ambiguous_unavailable_error_on_record(self) -> None:
            from types import SimpleNamespace

            class FakeYDL:
                def __init__(self, options):
                    self.logger = options["logger"]
                def __enter__(self):
                    return self
                def __exit__(self, *exc):
                    return False
                def extract_info(self, url, download=False):
                    self.logger.error("ERROR: [youtube] R2t755TYjbk: Video unavailable")
                    return None
                def sanitize_info(self, item):
                    return item

            class FakeModule:
                YoutubeDL = FakeYDL

            args = build_parser().parse_args(["query"])
            item = {
                "id": "R2t755TYjbk", "title": "Video from search page",
                "extractor_key": "Youtube",
                "webpage_url": "https://www.youtube.com/watch?v=R2t755TYjbk",
            }
            session = MetadataRecoverySession(args, yt_dlp_module=FakeModule)
            emitted = []
            try:
                session.process(item, on_record=emitted.append)
            finally:
                session.close()
            self.assertEqual(emitted, [item])
            self.assertEqual(item["_youtubesearch_availability_status"], "unverified")
            self.assertIn("Video unavailable", item["_youtubesearch_extraction_error"])
            exported = export_record(normalize_record(item))
            self.assertEqual(exported["id"], "R2t755TYjbk")
            self.assertEqual(exported["url"], item["webpage_url"])

        def test_metadata_fallback_reasons_are_explained_by_field(self) -> None:
            item = {
                "id": "missing-fields", "extractor_key": "Youtube",
                "webpage_url": "https://www.youtube.com/watch?v=missing-fields",
                "title": "Example", "duration": 100,
            }
            self.assertEqual(
                missing_metadata_fields(item),
                ["description", "channel_name", "channel_id"],
            )

        def test_metadata_fallback_emits_each_row_before_the_next_watch_lookup(self) -> None:
            from types import SimpleNamespace
            from unittest.mock import patch

            emitted = []
            calls = []

            class FakeYDL:
                def __init__(self, options):
                    self.options = options
                def __enter__(self):
                    return self
                def __exit__(self, *exc):
                    return False
                def extract_info(self, url, download=False):
                    calls.append(url)
                    if len(calls) == 2 and len(emitted) != 1:
                        raise AssertionError("first result was not emitted before the second lookup")
                    video_id = url.rsplit("=", 1)[-1]
                    return {
                        "id": video_id, "description": f"Description {video_id}",
                        "uploader": f"Channel {video_id}", "channel_id": f"UC{video_id}",
                        "upload_date": "20200102",
                    }
                def sanitize_info(self, info):
                    return info

            class FakeYtDlp:
                YoutubeDL = FakeYDL

            records = [
                {
                    "id": video_id, "title": video_id, "extractor_key": "Youtube",
                    "webpage_url": f"https://www.youtube.com/watch?v={video_id}",
                }
                for video_id in ("one", "two")
            ]
            args = build_parser().parse_args(["query"])
            with patch.dict(sys.modules, {"yt_dlp": FakeYtDlp}):
                enrich_missing_metadata(records, args, on_record=emitted.append)

            self.assertEqual(len(calls), 2)
            self.assertEqual([item["id"] for item in emitted], ["one", "two"])
            self.assertEqual(emitted[0]["upload_date"], "20200102")

        def test_year_range_expansion(self) -> None:
            targets = build_targets(['intitle:"Jornal Nacional"'], "90-91")
            self.assertEqual(len(targets), 4)
            queries = [dict(parse_qsl(urlsplit(target).query))["search_query"] for target in targets]
            self.assertTrue(queries[0].endswith("intitle:(90)"))
            self.assertTrue(queries[1].endswith("intitle:(1990)"))
            self.assertTrue(queries[2].endswith("intitle:(91)"))
            self.assertTrue(queries[3].endswith("intitle:(1991)"))

        def test_year_range_full_century(self) -> None:
            self.assertEqual(parse_year_range("2000-2005"), (2000, 2005))
            self.assertEqual(parse_year_range("90 – 99"), (1990, 1999))
            self.assertEqual(parse_year_range("90 to 99"), (1990, 1999))
            self.assertEqual(parse_year_range("90-2000"), (1990, 2000))
            with self.assertRaises(ValueError):
                parse_year_range("99-90")

        def test_extractyear_accepts_only_two_query_first_forms(self) -> None:
            from types import SimpleNamespace
            for directive in ('--extractyear:90-99', '--extractyear:"90-99"'):
                args = SimpleNamespace(input=[f'intitle:"Hebe" {directive}'], extractyear=None)
                apply_query_directives(args)
                self.assertEqual(args.input, ['intitle:"Hebe"'])
                self.assertEqual(args.extractyear, "90-99")

        def test_extractyear_is_parsed_when_positional_query_is_split(self) -> None:
            from types import SimpleNamespace
            args = SimpleNamespace(
                input=['intitle:"Hebe"', '--extractyear:"90-99"'],
                extractyear=None,
            )
            apply_query_directives(args)
            self.assertEqual(args.input, ['intitle:"Hebe"'])
            self.assertEqual(args.extractyear, "90-99")

        def test_extractyear_rejects_other_spellings_and_order(self) -> None:
            from types import SimpleNamespace
            for query in (
                'intitle:"Hebe" extractyear:90-99',
                'intitle:"Hebe" --extractyear 90-99',
                'intitle:"Hebe" --extrairano:90-99',
                '--extractyear:90-99 intitle:"Hebe"',
            ):
                args = SimpleNamespace(input=[query], extractyear=None)
                with self.assertRaises(ValueError):
                    apply_query_directives(args)

        def test_inline_extractyear_errors_are_actionable(self) -> None:
            from types import SimpleNamespace
            args = SimpleNamespace(input=['intitle:"Hebe" --extractyear:'], extractyear=None)
            with self.assertRaisesRegex(ValueError, "extractyear needs a range"):
                apply_query_directives(args)
            args = SimpleNamespace(input=['--extractyear:90-99'], extractyear=None)
            with self.assertRaisesRegex(ValueError, "Put the YouTube search query before"):
                apply_query_directives(args)

        def test_year_range_url_keeps_filters(self) -> None:
            base = "https://www.youtube.com/results?search_query=Globo+Reporter&sp=EgIYAg%3D%3D"
            targets = build_targets([base], "90-90")
            self.assertEqual(len(targets), 2)
            self.assertIn("sp=EgIYAg%3D%3D", targets[0])
            self.assertIn("search_query=Globo+Reporter+intitle%3A%2890%29", targets[0])

        def test_channel_root_is_rewritten_to_videos_tab(self) -> None:
            self.assertEqual(
                normalize_channel_url("https://www.youtube.com/@example"),
                "https://www.youtube.com/@example/videos",
            )
            self.assertEqual(
                normalize_channel_url("https://www.youtube.com/channel/UC123?view=0"),
                "https://www.youtube.com/channel/UC123/videos?view=0",
            )
            self.assertEqual(
                normalize_channel_url("https://www.youtube.com/@example/videos"),
                "https://www.youtube.com/@example/videos",
            )
            self.assertEqual(
                normalize_channel_url("https://www.youtube.com/watch?v=abc"),
                "https://www.youtube.com/watch?v=abc",
            )

        def test_channel_input_builds_upload_target(self) -> None:
            self.assertEqual(
                build_targets(["https://youtube.com/@retro"], None),
                ["https://youtube.com/@retro/videos"],
            )

        def test_noplaylist_keeps_search_playlist_as_one_link_without_walking_entries(self) -> None:
            class NeverEnumerate:
                def __iter__(self):
                    raise AssertionError("nested playlist entries must not be enumerated")

            class FakeYDL:
                def extract_info(self, target, download=False):
                    return {
                        "_type": "playlist",
                        "entries": [
                            {
                                "_type": "url", "id": "video-one", "title": "A video",
                                "url": "https://www.youtube.com/watch?v=video-one",
                                "extractor_key": "Youtube",
                            },
                            {
                                "_type": "playlist", "id": "PL1234567890",
                                "title": "A search-result playlist",
                                "extractor_key": "YoutubeTab",
                                "entries": NeverEnumerate(),
                            },
                        ],
                    }
                def sanitize_info(self, item):
                    return item

            search_url = "https://www.youtube.com/results?search_query=Jornal+Nacional"
            entries = extract_target(FakeYDL(), search_url, noplaylist=True)
            self.assertEqual([entry["id"] for entry in entries], ["video-one", "PL1234567890"])
            playlist = entries[1]
            self.assertNotIn("entries", playlist)
            self.assertEqual(classify_result(playlist), "playlist")
            self.assertEqual(
                result_url(playlist),
                "https://www.youtube.com/playlist?list=PL1234567890",
            )
            exported = normalize_record(playlist)
            self.assertEqual(exported["title"], "A search-result playlist")
            self.assertEqual(exported["url"], "https://www.youtube.com/playlist?list=PL1234567890")
            self.assertEqual(exported["type_of_content"], "playlist")

        def test_noplaylist_does_not_change_direct_channel_listing_behavior(self) -> None:
            class FakeYDL:
                def extract_info(self, target, download=False):
                    return {
                        "_type": "playlist", "entries": [
                            {"_type": "playlist", "id": "PLnested", "title": "Nested playlist",
                             "extractor_key": "YoutubeTab", "entries": [
                                 {"id": "inside", "title": "Video inside", "extractor_key": "Youtube"}
                             ]}
                        ]
                    }
                def sanitize_info(self, item):
                    return item

            entries = extract_target(
                FakeYDL(), "https://www.youtube.com/@retro/videos", noplaylist=True
            )
            self.assertEqual([entry["id"] for entry in entries], ["inside"])

        def test_noplaylist_does_not_suppress_direct_playlist_target(self) -> None:
            class FakeYDL:
                def extract_info(self, target, download=False):
                    return {
                        "_type": "playlist", "id": "PLdirect", "title": "Direct playlist",
                        "entries": [
                            {"id": "direct-video", "title": "Playlist video", "extractor_key": "Youtube"}
                        ],
                    }
                def sanitize_info(self, item):
                    return item

            entries = extract_target(
                FakeYDL(), "https://www.youtube.com/playlist?list=PLdirect", noplaylist=True
            )
            self.assertEqual([entry["id"] for entry in entries], ["direct-video"])

        def test_noplaylist_option_parses_after_search_query(self) -> None:
            args = build_parser().parse_args(['intitle:"Jornal Nacional"', "--noplaylist"])
            self.assertTrue(args.noplaylist)

        def test_channel_uploads_tab_iterates_video_entries(self) -> None:
            class FakeYDL:
                def extract_info(self, target, download=False):
                    self.assert_target = target
                    return {
                        "_type": "playlist",
                        "entries": [
                            {"id": "one", "title": "First", "url": "one", "ie_key": "Youtube", "extractor_key": "Youtube"},
                            {"id": "two", "title": "Second", "url": "two", "ie_key": "Youtube", "extractor_key": "Youtube"},
                        ],
                    }
                def sanitize_info(self, item):
                    return item
            target = build_targets(["https://www.youtube.com/@retro"], None)[0]
            entries = extract_target(FakeYDL(), target)
            self.assertEqual([entry["id"] for entry in entries], ["one", "two"])
            self.assertTrue(all(classify_result(entry) == "video" for entry in entries))

        def test_channel_listing_inherits_identity_and_marks_channel_source(self) -> None:
            class FakeYDL:
                def extract_info(self, target, download=False):
                    return {
                        "_type": "playlist",
                        "title": "Pedro Janov e seu Arquivo de Vídeos - Videos",
                        "id": "UU_PARENT_123",
                        "entries": [
                            {
                                "_type": "url", "id": "video-1", "title": "Upload one",
                                "url": "https://www.youtube.com/watch?v=video-1",
                                "extractor_key": "Youtube", "duration": 60,
                            },
                        ],
                    }
                def sanitize_info(self, item):
                    return item

            target = "https://www.youtube.com/@PedroJanoveseuArquivodeV%C3%ADdeos/videos"
            entries = extract_target(FakeYDL(), target)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["channel"], "Pedro Janov e seu Arquivo de Vídeos")
            self.assertEqual(entries[0]["uploader"], "Pedro Janov e seu Arquivo de Vídeos")
            self.assertEqual(entries[0]["channel_id"], "UC_PARENT_123")
            exported = normalize_record(entries[0])
            self.assertEqual(exported["channel_name"], "Pedro Janov e seu Arquivo de Vídeos")
            self.assertEqual(exported["channel_id"], "UC_PARENT_123")
            self.assertTrue(entries[0]["_youtubesearch_channel_source"])

        def test_channel_listing_does_not_hydrate_missing_descriptions(self) -> None:
            from types import SimpleNamespace
            item = {
                "_type": "url", "id": "channel-video", "extractor_key": "Youtube",
                "webpage_url": "https://www.youtube.com/watch?v=channel-video",
                "uploader": "Pedro Janov e seu Arquivo de Vídeos",
                "channel_id": "UC_PARENT_123",
                "_youtubesearch_channel_source": True,
            }
            self.assertFalse(needs_metadata_fallback(item))
            self.assertFalse(needs_metadata_fallback(item, complete=False))
            self.assertTrue(needs_metadata_fallback(item, complete=True))

            # Selective recovery must not even initialize yt-dlp for channel
            # rows just because their descriptions are missing.
            args = build_parser().parse_args(["channel query"])
            session = MetadataRecoverySession(args, yt_dlp_module=object())
            emitted = []
            session.process(item, on_record=emitted.append)
            self.assertEqual(emitted, [item])
            self.assertIsNone(session.ydl)

        def test_browser_spec_google_alias_and_firefox(self) -> None:
            self.assertEqual(parse_cookie_browser_spec("google"), ("chrome", None, None, None))
            self.assertEqual(parse_cookie_browser_spec("firefox:default-release"), ("firefox", "default-release", None, None))
            self.assertEqual(parse_cookie_browser_spec("chrome", r"C:\Users\User\Firefox\Profiles\abc", platform_name="posix"), ("chrome", "/mnt/c/Users/User/Firefox/Profiles/abc", None, None))

        def test_browser_path_wsl_to_windows(self) -> None:
            self.assertEqual(
                normalize_browser_profile_path("/mnt/c/Users/User/Chrome/User Data", platform_name="nt"),
                "C:\\Users\\User\\Chrome\\User Data",
            )

        def test_wsl_unc_browser_path(self) -> None:
            self.assertEqual(
                normalize_browser_profile_path(r"\\wsl.localhost\Ubuntu\home\user\.mozilla\firefox\abc", platform_name="posix"),
                "/home/user/.mozilla/firefox/abc",
            )

        def test_browser_environment_configuration_and_legacy_profile_variable(self) -> None:
            from unittest.mock import patch
            with patch.dict(os.environ, {
                "YOUTUBESEARCH_BROWSER": "firefox",
                "browservariable": r"C:\Users\User\AppData\Roaming\Mozilla\Firefox\Profiles\abc.default-release",
                "YOUTUBESEARCH_COOKIES_FROM_BROWSER": "",
            }, clear=False):
                args = build_parser().parse_args(["query"])
                browser = configured_cookie_browser(args)
            self.assertEqual(browser, ("firefox", "/mnt/c/Users/User/AppData/Roaming/Mozilla/Firefox/Profiles/abc.default-release", None, None))

        def test_inline_browser_profile_beats_environment_default(self) -> None:
            from unittest.mock import patch
            with patch.dict(os.environ, {"browservariable": "environment-profile"}, clear=False):
                args = build_parser().parse_args(["--cookies-from-browser", "firefox:cli-profile", "query"])
                browser = configured_cookie_browser(args)
            self.assertEqual(browser, ("firefox", "cli-profile", None, None))

        def test_cookie_options_are_only_added_to_retry(self) -> None:
            args = build_parser().parse_args(["--browser", "firefox", "query"])
            primary = make_ytdlp_options(args, full=False)
            self.assertNotIn("cookiesfrombrowser", primary)
            retry = make_cookie_retry_options(primary, configured_cookie_browser(args))
            self.assertEqual(retry["cookiesfrombrowser"], ("firefox", None, None, None))
            self.assertTrue(primary["ignoreerrors"])

        def test_successful_anonymous_extract_does_not_use_cookies(self) -> None:
            class FakePrimary:
                def extract_info(self, target, download=False):
                    return {"id": "plain", "title": "Anonymous result"}
                def sanitize_info(self, item):
                    return item
            class ForbiddenRetryModule:
                def YoutubeDL(self, options):
                    raise AssertionError("Cookie retry must not happen on a successful first pass")
            args = build_parser().parse_args(["--browser", "firefox", "query"])
            base = make_ytdlp_options(args, full=False)
            records, failure, attempted = extract_target_with_fallback(
                ForbiddenRetryModule, "https://www.youtube.com/watch?v=plain",
                FakePrimary(), base["logger"], base, configured_cookie_browser(args),
            )
            self.assertEqual(records[0]["title"], "Anonymous result")
            self.assertIsNone(failure)
            self.assertFalse(attempted)

        def test_failed_anonymous_extract_retries_with_cookies(self) -> None:
            class FakePrimary:
                def extract_info(self, target, download=False):
                    raise RuntimeError("Sign in to confirm you are not a bot")
            class FakeCookieYDL:
                def __init__(self, options):
                    self.options = options
                def __enter__(self):
                    return self
                def __exit__(self, *exc):
                    return False
                def extract_info(self, target, download=False):
                    return {"id": "cookie", "title": "Recovered with cookies"}
                def sanitize_info(self, item):
                    return item
            class FakeModule:
                YoutubeDL = FakeCookieYDL
            args = build_parser().parse_args(["--browser", "firefox", "query"])
            base = make_ytdlp_options(args, full=False)
            records, failure, attempted = extract_target_with_fallback(
                FakeModule, "https://www.youtube.com/watch?v=cookie",
                FakePrimary(), base["logger"], base, configured_cookie_browser(args),
            )
            self.assertEqual(records[0]["title"], "Recovered with cookies")
            self.assertIsNone(failure)
            self.assertTrue(attempted)

        def test_authentication_error_classifier_requires_explicit_auth_signal(self) -> None:
            self.assertTrue(authentication_required_reason("Sign in to confirm you are not a bot"))
            self.assertTrue(authentication_required_reason("This video is age-restricted; sign in to view"))
            self.assertIsNone(authentication_required_reason("This video is not available"))
            self.assertIsNone(authentication_required_reason("yt-dlp returned no information for this URL"))
            self.assertIsNone(authentication_required_reason("Private video skipped"))

        def test_genuser_unavailable_wording_is_not_treated_as_conclusive(self) -> None:
            for message in (
                "ERROR: [youtube] WSQ2tVvRP6Q: Video unavailable",
                "ERROR: [youtube] WSQ2tVvRP6Q: This video is not available",
                "ERROR: [youtube] WSQ2tVvRP6Q: This content is not available",
            ):
                self.assertFalse(is_unavailable_video_error(message))
                self.assertTrue(is_ambiguous_video_availability_error(message))
            self.assertTrue(is_unavailable_video_error(
                "ERROR: [youtube] WSQ2tVvRP6Q: This video has been removed by the uploader"
            ))
            self.assertFalse(is_unavailable_video_error(
                "Sign in to confirm you are not a bot; video unavailable"
            ))

        def test_failed_video_debug_record_keeps_id_url_and_error(self) -> None:
            message = "ERROR: [youtube] R2t755TYjbk: Video unavailable"
            records = failed_video_debug_records(
                "https://www.youtube.com/results?search_query=example", [message]
            )
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["id"], "R2t755TYjbk")
            self.assertEqual(
                records[0]["webpage_url"],
                "https://www.youtube.com/watch?v=R2t755TYjbk",
            )
            normalized = normalize_record(records[0])
            exported = export_record(normalized)
            self.assertIn("UNVERIFIED", exported["title"])
            self.assertIn("Video unavailable", exported["descripition"])
            self.assertEqual(exported["url"], "https://www.youtube.com/watch?v=R2t755TYjbk")

        def test_failed_direct_video_target_is_kept_for_debug(self) -> None:
            records = failed_video_debug_records(
                "https://www.youtube.com/watch?v=R2t755TYjbk",
                ["yt-dlp returned no information for this URL"],
            )
            self.assertEqual(records[0]["id"], "R2t755TYjbk")
            self.assertIn("R2t755TYjbk", records[0]["webpage_url"])

        def test_unavailable_video_does_not_trigger_cookie_retry(self) -> None:
            class FakePrimary:
                def __init__(self, logger):
                    self.logger = logger
                def extract_info(self, target, download=False):
                    self.logger.error("ERROR: [youtube] WSQ2tVvRP6Q: Video unavailable")
                    return None
                def sanitize_info(self, item):
                    return item

            class ForbiddenRetryModule:
                def YoutubeDL(self, options):
                    raise AssertionError("Unavailable videos must not trigger cookie retry")

            args = build_parser().parse_args(["--browser", "firefox", "query"])
            options = make_ytdlp_options(args, full=False)
            logger = options["logger"]
            records, failure, attempted = extract_target_with_fallback(
                ForbiddenRetryModule,
                "https://www.youtube.com/watch?v=WSQ2tVvRP6Q",
                FakePrimary(logger), logger, options,
                configured_cookie_browser(args),
            )
            self.assertEqual(records, [])
            self.assertIn("Video unavailable", failure or "")
            self.assertFalse(attempted)

        def test_genuser_non_auth_extraction_error_does_not_retry_with_cookies(self) -> None:
            class FakePrimary:
                def extract_info(self, target, download=False):
                    raise RuntimeError("HTTP Error 503: Service Unavailable")

            class ForbiddenRetryModule:
                def YoutubeDL(self, options):
                    raise AssertionError("Genuser network failures must not trigger cookie retry")

            args = build_parser().parse_args(["--browser", "firefox", "query"])
            options = make_ytdlp_options(args, full=False)
            records, failure, attempted = extract_target_with_fallback(
                ForbiddenRetryModule,
                "https://www.youtube.com/results?search_query=test",
                FakePrimary(), options["logger"], options,
                configured_cookie_browser(args),
            )
            self.assertEqual(records, [])
            self.assertIn("503", failure or "")
            self.assertFalse(attempted)

        def test_non_auth_playlist_item_error_keeps_public_entries_without_cookie_retry(self) -> None:
            class FakePrimary:
                def __init__(self, logger):
                    self.logger = logger
                def extract_info(self, target, download=False):
                    self.logger.error("Private video skipped")
                    return {"_type": "playlist", "entries": [
                        {"id": "public", "title": "Public upload", "extractor_key": "Youtube"},
                    ]}
                def sanitize_info(self, item):
                    return item
            class ForbiddenRetryModule:
                def YoutubeDL(self, options):
                    raise AssertionError("A skipped private playlist item is not an auth gate")

            args = build_parser().parse_args(["--browser", "firefox", "query"])
            options = make_ytdlp_options(args, full=False)
            primary_logger = options["logger"]
            records, failure, attempted = extract_target_with_fallback(
                ForbiddenRetryModule, "https://www.youtube.com/@retro/videos",
                FakePrimary(primary_logger), primary_logger, options,
                configured_cookie_browser(args),
            )
            self.assertEqual({record["id"] for record in records}, {"public"})
            self.assertIn("Private video skipped", failure or "")
            self.assertFalse(attempted)

        def test_cookie_retry_uses_authenticated_ytdlp_instance(self) -> None:
            class FakeYDL:
                def __init__(self, options):
                    self.options = options
                def __enter__(self):
                    return self
                def __exit__(self, *exc):
                    return False
                def extract_info(self, target, download=False):
                    self.target = target
                    return {"id": "abc", "title": "Cookie recovered", "duration": 42}
                def sanitize_info(self, item):
                    return item

            class FakeModule:
                YoutubeDL = FakeYDL

            args = build_parser().parse_args(["--browser", "google", "query"])
            base = make_ytdlp_options(args, full=False)
            recovered, retry_errors = retry_target_with_browser_cookies(
                FakeModule, "https://www.youtube.com/watch?v=abc", base,
                configured_cookie_browser(args),
            )
            self.assertEqual(recovered[0]["title"], "Cookie recovered")
            self.assertEqual(retry_errors, [])
            self.assertNotIn("cookiesfrombrowser", base)

        def test_cookie_config_save_load_and_private_permissions(self) -> None:
            import tempfile
            from pathlib import Path
            args = build_parser().parse_args(["--config-file", str(Path(tempfile.mkdtemp()) / "settings.json"), "query"])
            saved = save_cookie_config("chrome", r"C:\Users\User\Chrome\Profile 1", args)
            config = load_cookie_config(args)
            self.assertEqual(config["browser"], "google")
            self.assertEqual(config["profile"], r"C:\Users\User\Chrome\Profile 1")
            if os.name != "nt":
                self.assertEqual(saved.stat().st_mode & 0o777, 0o600)

        def test_interactive_setup_saves_manually_entered_profile_path(self) -> None:
            import tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from unittest.mock import patch
            config_path = Path(tempfile.mkdtemp()) / "config.json"
            args = build_parser().parse_args(["--config-file", str(config_path), "query"])
            with patch.dict(os.environ, {}, clear=True), \
                 patch("sys.stdin", SimpleNamespace(isatty=lambda: True)), \
                 patch("builtins.input", side_effect=["y", "google", r"C:\Users\User\Chrome\User Data\Default"]):
                session = CookieFallbackSession(args)
                spec = session.authorize("Sign in to confirm you are not a bot")
            self.assertEqual(spec[0], "chrome")
            self.assertEqual(spec[1], "/mnt/c/Users/User/Chrome/User Data/Default")
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["browser"], "google")
            self.assertEqual(saved["profile"], r"C:\Users\User\Chrome\User Data\Default")
            self.assertNotIn("cookie", saved)

        def test_interactive_setup_uses_profile_environment_variable_without_saving_it(self) -> None:
            import tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from unittest.mock import patch
            config_path = Path(tempfile.mkdtemp()) / "config.json"
            args = build_parser().parse_args(["--config-file", str(config_path), "query"])
            with patch.dict(os.environ, {"browservariable": r"C:\Users\User\Firefox\Profiles\abc"}, clear=True), \
                 patch("sys.stdin", SimpleNamespace(isatty=lambda: True)), \
                 patch("builtins.input", side_effect=["y", "firefox"]):
                session = CookieFallbackSession(args)
                spec = session.authorize("Sign in required")
            self.assertEqual(spec[0], "firefox")
            self.assertEqual(spec[1], "/mnt/c/Users/User/Firefox/Profiles/abc")
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["browser"], "firefox")
            self.assertIsNone(saved["profile"])

        def test_saved_profile_requires_per_run_approval(self) -> None:
            import tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from unittest.mock import patch
            config_path = Path(tempfile.mkdtemp()) / "config.json"
            args = build_parser().parse_args(["--config-file", str(config_path), "query"])
            save_cookie_config("firefox", "default-release", args)
            with patch.dict(os.environ, {}, clear=True), \
                 patch("sys.stdin", SimpleNamespace(isatty=lambda: True)), \
                 patch("builtins.input", return_value="yes"):
                session = CookieFallbackSession(args)
                self.assertFalse(session.authorized)
                self.assertEqual(session.authorize("authentication required")[0], "firefox")
                self.assertTrue(session.authorized)

        def test_user_can_decline_saved_profile_cookie_access(self) -> None:
            import tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from unittest.mock import patch
            config_path = Path(tempfile.mkdtemp()) / "config.json"
            args = build_parser().parse_args(["--config-file", str(config_path), "query"])
            save_cookie_config("firefox", "default-release", args)
            with patch.dict(os.environ, {}, clear=True), \
                 patch("sys.stdin", SimpleNamespace(isatty=lambda: True)), \
                 patch("builtins.input", return_value="n"):
                session = CookieFallbackSession(args)
                self.assertIsNone(session.authorize("sign in required"))
                self.assertFalse(session.authorized)

        def test_noninteractive_saved_profile_is_not_used_without_approval(self) -> None:
            import tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from unittest.mock import patch
            config_path = Path(tempfile.mkdtemp()) / "config.json"
            args = build_parser().parse_args(["--config-file", str(config_path), "query"])
            save_cookie_config("firefox", "default-release", args)
            with patch.dict(os.environ, {}, clear=True), \
                 patch("sys.stdin", SimpleNamespace(isatty=lambda: False)):
                session = CookieFallbackSession(args)
                self.assertIsNone(session.authorize("sign in required"))
                self.assertFalse(session.authorized)

        def test_browser_parameter_selects_source_but_still_requires_consent(self) -> None:
            from types import SimpleNamespace
            from unittest.mock import patch
            args = build_parser().parse_args(["--browser", "firefox", "query"])
            with patch.dict(os.environ, {}, clear=True), \
                 patch("sys.stdin", SimpleNamespace(isatty=lambda: True)), \
                 patch("builtins.input", return_value="yes"):
                session = CookieFallbackSession(args)
                self.assertFalse(session.authorized)
                self.assertEqual(session.authorize("authentication required")[0], "firefox")
                self.assertTrue(session.authorized)

        def test_yes_cookies_is_explicit_noninteractive_approval(self) -> None:
            args = build_parser().parse_args(["--browser", "firefox", "--yes-cookies", "query"])
            session = CookieFallbackSession(args)
            self.assertTrue(session.authorized)
            self.assertEqual(session.authorize("authentication required")[0], "firefox")

        def test_default_search_uses_only_flat_listing_extraction(self) -> None:
            import contextlib
            import io
            from types import SimpleNamespace
            from unittest.mock import patch

            args = build_parser().parse_args(["--no-examples", "--no-metadata-fallback", "--output", "-", "flat mode query"])
            calls = []

            class FakeYDL:
                def __init__(self, options):
                    self.options = options
                    self.logger = options["logger"]
                    self.assert_flat = options.get("extract_flat") is True
                def __enter__(self):
                    return self
                def __exit__(self, *exc):
                    return False
                def extract_info(self, target, download=False):
                    calls.append(target)
                    # A YouTube search page exposes these fields without
                    # requiring a follow-up request to each watch URL.
                    return {
                        "_type": "playlist", "entries": [
                            {
                                "_type": "url", "id": "flat1", "url": "https://www.youtube.com/watch?v=flat1",
                                "title": "Search-page title", "duration": 80,
                                # Both author and synopsis are absent: the old
                                # default policy would have opened this watch URL.
                                "extractor_key": "Youtube", "webpage_url": "https://www.youtube.com/watch?v=flat1",
                            },
                        ],
                    }
                def sanitize_info(self, item):
                    return item

            class FakeYtDlp:
                YoutubeDL = FakeYDL

            stdout, stderr = io.StringIO(), io.StringIO()
            with patch.dict(os.environ, {}, clear=True), \
                 patch.dict(sys.modules, {"yt_dlp": FakeYtDlp}), \
                 patch.object(sys.modules[__name__], "install_ytdlp_date_patch", return_value=None), \
                 contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                result = run_search(args)

            self.assertEqual(result, 0)
            self.assertEqual(len(calls), 1, "default mode must not request individual video URLs")
            self.assertIn("Search-page title", stdout.getvalue())
            self.assertIn("individual video pages are not opened", stderr.getvalue())

        def test_run_search_interactively_prompts_saves_profile_and_retries(self) -> None:
            import io
            import tempfile
            import contextlib
            from pathlib import Path
            from types import SimpleNamespace
            from unittest.mock import patch

            config_path = Path(tempfile.mkdtemp()) / "cookie-settings.json"
            args = build_parser().parse_args([
                "--no-metadata-fallback", "--output", "-", "--config-file", str(config_path), "test query"
            ])
            seen_cookie_options = []

            class FakeYDL:
                def __init__(self, options):
                    self.options = options
                    if "cookiesfrombrowser" in options:
                        seen_cookie_options.append(options["cookiesfrombrowser"])
                def __enter__(self):
                    return self
                def __exit__(self, *exc):
                    return False
                def extract_info(self, target, download=False):
                    if "cookiesfrombrowser" not in self.options:
                        raise RuntimeError("Sign in to confirm you are not a bot")
                    return {
                        "id": "authorized-video", "title": "Recovered after consent",
                        "duration": 75, "extractor_key": "Youtube",
                        "webpage_url": "https://www.youtube.com/watch?v=authorized-video",
                    }
                def sanitize_info(self, item):
                    return item

            class FakeYtDlp:
                YoutubeDL = FakeYDL

            stdout = io.StringIO()
            stderr = io.StringIO()
            with patch.dict(os.environ, {}, clear=True), \
                 patch.dict(sys.modules, {"yt_dlp": FakeYtDlp}), \
                 patch.object(sys.modules[__name__], "install_ytdlp_date_patch", return_value=None), \
                 patch("sys.stdin", SimpleNamespace(isatty=lambda: True)), \
                 patch("builtins.input", side_effect=["y", "firefox", r"C:\Users\User\Firefox\Profiles\default-release"]), \
                 contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = run_search(args)

            self.assertEqual(exit_code, 0)
            self.assertIn("Recovered after consent", stdout.getvalue())
            self.assertEqual(seen_cookie_options, [("firefox", "/mnt/c/Users/User/Firefox/Profiles/default-release", None, None)])
            saved = load_cookie_config(args)
            self.assertEqual(saved["browser"], "firefox")
            self.assertEqual(saved["profile"], r"C:\Users\User\Firefox\Profiles\default-release")

        def test_output_without_filename_uses_unix_timestamp(self) -> None:
            import contextlib
            import io
            import os
            import tempfile
            from pathlib import Path
            from unittest.mock import patch

            original_cwd = Path.cwd()
            with tempfile.TemporaryDirectory() as folder:
                os.chdir(folder)
                try:
                    with patch("time.time", return_value=1_700_000_123), contextlib.redirect_stderr(io.StringIO()):
                        write_output([], None, "tsv")
                    self.assertTrue(Path("1700000123.tsv").is_file())

                    with patch("time.time", return_value=1_700_000_124), contextlib.redirect_stderr(io.StringIO()):
                        write_output([], None, "json")
                    self.assertTrue(Path("1700000124.json").is_file())
                finally:
                    os.chdir(original_cwd)

        def test_output_option_aliases_and_timestamp_default(self) -> None:
            parser = build_parser()
            default_args = parser.parse_args(["some query"])
            self.assertIsNone(default_args.output)
            self.assertEqual(default_args.format, "tsv")

            for option in ("-o", "--o", "--output"):
                with self.subTest(option=option):
                    args = parser.parse_args([option, "example.tsv", "some query"])
                    self.assertEqual(args.output, "example.tsv")

        def test_explicit_output_and_stdout_modes_are_preserved(self) -> None:
            import contextlib
            import io
            import tempfile
            from pathlib import Path
            with tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / "chosen.tsv"
                with contextlib.redirect_stderr(io.StringIO()):
                    write_output([], str(target), "tsv")
                self.assertTrue(target.is_file())

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                write_output([], "-", "tsv")
            self.assertTrue(stdout.getvalue().startswith("id\ttitle\t"))

        def test_bare_youtube_channel_id_is_treated_as_channel_uploads_url(self) -> None:
            channel_id = "UC" + "aB3_xYz0123456789ABCDE"
            self.assertEqual(len(channel_id), 24)
            self.assertEqual(
                build_targets([channel_id], None),
                [f"https://www.youtube.com/channel/{channel_id}/videos"],
            )
            self.assertEqual(
                build_targets([f"  {channel_id}  "], None),
                [f"https://www.youtube.com/channel/{channel_id}/videos"],
            )

        def test_batch_file_inline_years_and_pipe_alternatives(self) -> None:
            entries = [
                'intitle:"Jornal da Band" --extractyear:"90-99"',
                'title:"MTV Brasil|Brasil MTV" --extractyear:"90-99"',
                'intitle:"Maria do bairro capítulo" "divas Mexicanas"',
                'https://www.youtube.com/watch?v=abc123',
                'https://www.youtube.com/playlist?list=PL123',
            ]
            targets = build_targets(entries, None)
            self.assertEqual(len(targets), 20 + 40 + 1 + 1 + 1)
            self.assertIn('intitle%3A%22Jornal+da+Band%22+intitle%3A%2890%29', targets[0])
            self.assertTrue(any('intitle%3A%22Brasil+MTV%22' in target for target in targets))
            self.assertIn('https://www.youtube.com/watch?v=abc123', targets)
            self.assertIn('https://www.youtube.com/playlist?list=PL123', targets)

        def test_results_url_title_alias_is_normalized_and_filters_preserved(self) -> None:
            source = 'https://www.youtube.com/results?search_query=title%3A%22hey+arnold%22+%22pluto+tv+%22%22&td_type=video&td_duration=long'
            target = build_targets([source], None)[0]
            query = parse_qs(urlsplit(target).query)
            self.assertEqual(query['search_query'][0], 'intitle:"hey arnold" "pluto tv "')
            self.assertEqual(query['td_type'], ['video'])
            self.assertEqual(query['td_duration'], ['long'])

        def test_batch_year_directive_must_be_query_first_and_valid(self) -> None:
            with self.assertRaisesRegex(ValueError, "Put the YouTube search query before"):
                build_targets(['--extractyear:90-99'], None)
            with self.assertRaisesRegex(ValueError, "Invalid --extractyear range"):
                build_targets(['intitle:"Band" --extractyear:90-xx'], None)

        def test_relative_display_date_keeps_source_label_and_marks_estimate(self) -> None:
            item = {
                "id": "abc123", "title": "Example", "uploader": "Canal",
                "timestamp": 1700000000, "upload_date": "20231114",
                "_upload_date_text": "3 years ago", "_upload_date_estimated": True,
            }
            record = normalize_record(item)
            self.assertEqual(record["upload_date"], "3 years ago*")
            self.assertTrue(record["upload_date_iso"].endswith("*"))

        def test_normalized_export_aliases_include_channel_name_and_id(self) -> None:
            item = {
                "id": "abc123", "title": "Example", "uploader": "Canal Exemplo",
                "channel_id": "UC123", "description": "Synopsis", "view_count": 1234,
                "duration": 65, "upload_date": "20240102",
            }
            record = normalize_record(item)
            self.assertEqual(record["channel_name"], "Canal Exemplo")
            self.assertEqual(record["channel_id"], "UC123")
            self.assertEqual(record["view"], 1234)
            self.assertEqual(record["descripition"], "Synopsis")
            self.assertEqual(record["upload_date_iso"], "2024-01-02")

        def test_output_normalization_and_synopsis(self) -> None:
            item = {
                "id": "abc123", "title": "Título", "description": "Linha 1\\nLinha 2",
                "duration": 125, "upload_date": "20240102", "uploader": "Canal",
                "channel_id": "UC123", "channel_url": "https://www.youtube.com/channel/UC123",
                "webpage_url": "https://www.youtube.com/watch?v=abc123",
            }
            record = normalize_record(item)
            self.assertEqual(record["title"], "Título")
            self.assertEqual(record["synopsis"], "Linha 1\\nLinha 2")
            self.assertEqual(record["video_length"], "2:05")
            self.assertEqual(record["author"], "Canal")
            self.assertEqual(record["author_channel_id"], "UC123")
            encoded = json.dumps(record, ensure_ascii=False)
            self.assertIn("Título", encoded)
            self.assertIn("synopsis", encoded)

        def test_incremental_tsv_writer_uses_same_schema(self) -> None:
            import csv
            import tempfile
            from pathlib import Path
            item = normalize_record({
                "id": "abc", "title": "Test", "uploader": "Channel",
                "channel_id": "UC123", "upload_date": "20240101",
            })
            with tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / "incremental.tsv"
                writer = ResultSink(str(target), "tsv")
                # The destination exists and has its header before any record
                # is written, so progress is visible while extraction runs.
                initial_text = target.read_text(encoding="utf-8")
                self.assertIn("\t".join(TSV_FIELDS), initial_text)
                self.assertEqual(len(initial_text.splitlines()), 1)
                writer.write_record(item)
                appended_text = target.read_text(encoding="utf-8")
                self.assertEqual(len(appended_text.splitlines()), 2)
                self.assertIn("Test", appended_text)
                writer.close()
                rows = list(csv.reader(target.open(encoding="utf-8", newline=""), delimiter="\t"))
            self.assertEqual(rows[0], TSV_FIELDS)
            self.assertEqual(len(rows[1]), len(TSV_FIELDS))
            self.assertEqual(rows[1][TSV_FIELDS.index("channel_name")], "Channel")
            self.assertEqual(rows[1][TSV_FIELDS.index("channel_id")], "UC123")

        def test_export_schema_uses_requested_names_and_omits_redundant_fields(self) -> None:
            import csv
            import io
            import json
            item = normalize_record({
                "id": "schema1", "title": "Schema test", "description": "Description",
                "view_count": 1234, "duration": 65, "upload_date": "20240102",
                "uploader": "Channel", "channel_id": "UC123",
                "webpage_url": "https://www.youtube.com/watch?v=schema1",
            })
            expected = [
                "id", "title", "descripition", "views", "duration",
                "upload_date", "channel_name", "channel_id", "type_of_content", "url",
            ]
            self.assertEqual(TSV_FIELDS, expected)
            exported = export_record(item)
            self.assertEqual(list(exported), expected)
            self.assertEqual(exported["views"], 1234)
            self.assertEqual(exported["duration"], "1:05")
            self.assertEqual(exported["upload_date"], "2024-01-02")
            for removed in ("view", "duration_string", "upload_date_iso"):
                self.assertNotIn(removed, exported)

            tsv = io.StringIO(newline="")
            write_tsv([item], tsv)
            rows = list(csv.reader(io.StringIO(tsv.getvalue()), delimiter="\t"))
            self.assertEqual(rows[0], expected)
            self.assertEqual(len(rows[1]), len(expected))

            json_stream = io.StringIO()
            write_json([item], json_stream)
            json_records = json.loads(json_stream.getvalue())
            self.assertEqual(list(json_records[0]), expected)
            for removed in ("view", "duration_string", "upload_date_iso"):
                self.assertNotIn(removed, json_records[0])

        def test_incremental_json_writer_is_visible_before_close_and_valid_after(self) -> None:
            import json
            import tempfile
            from pathlib import Path
            with tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / "incremental.json"
                writer = ResultSink(str(target), "json")
                self.assertEqual(target.read_text(encoding="utf-8"), "[\n")
                writer.write_record({"id": "json1", "title": "First result"})
                visible = target.read_text(encoding="utf-8")
                self.assertIn("First result", visible)
                self.assertFalse(visible.rstrip().endswith("]"))
                writer.close()
                parsed = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(list(parsed[0]), TSV_FIELDS)
            self.assertEqual(parsed[0]["id"], "json1")
            self.assertEqual(parsed[0]["title"], "First result")
            self.assertNotIn("view", parsed[0])
            self.assertNotIn("duration_string", parsed[0])
            self.assertNotIn("upload_date_iso", parsed[0])

        def test_run_search_appends_results_after_each_target(self) -> None:
            import contextlib
            import io
            import tempfile
            from pathlib import Path
            from unittest.mock import patch

            with tempfile.TemporaryDirectory() as folder:
                batch = Path(folder) / "urls.txt"
                output = Path(folder) / "results.tsv"
                batch.write_text('first query\nsecond query\n', encoding="utf-8")
                args = build_parser().parse_args([
                    "--no-examples", "--no-metadata-fallback", "--batch-file", str(batch),
                    "--output", str(output),
                ])
                calls = []

                class FakeYDL:
                    def __init__(self, options):
                        self.options = options
                    def __enter__(self):
                        return self
                    def __exit__(self, *exc):
                        return False
                    def extract_info(self, target, download=False):
                        calls.append(target)
                        if len(calls) == 2:
                            # The first target's row must already be flushed
                            # while the second target is only just starting.
                            current = output.read_text(encoding="utf-8").splitlines()
                            self_count = len(current)
                            if self_count != 2:
                                raise AssertionError(
                                    f"expected header + first row before second target; got {self_count} lines"
                                )
                        return {
                            "_type": "playlist", "entries": [{
                                "_type": "url", "id": f"stream{len(calls)}",
                                "url": f"https://www.youtube.com/watch?v=stream{len(calls)}",
                                "webpage_url": f"https://www.youtube.com/watch?v=stream{len(calls)}",
                                "extractor_key": "Youtube", "title": f"Result {len(calls)}",
                                "duration": 60,
                            }],
                        }
                    def sanitize_info(self, item):
                        return item

                class FakeYtDlp:
                    YoutubeDL = FakeYDL

                stderr = io.StringIO()
                with patch.dict(os.environ, {}, clear=True), \
                     patch.dict(sys.modules, {"yt_dlp": FakeYtDlp}), \
                     patch.object(sys.modules[__name__], "install_ytdlp_date_patch", return_value=None), \
                     contextlib.redirect_stderr(stderr):
                    status = run_search(args)

                self.assertEqual(status, 0)
                lines = output.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(lines), 3)
                self.assertIn("[output] appended 1 result(s) while extracting target 1/2", stderr.getvalue())
                self.assertIn("[output] appended 1 result(s) while extracting target 2/2", stderr.getvalue())

        def test_run_search_writes_failed_direct_video_id_and_url_for_debug(self) -> None:
            import contextlib
            import csv
            import io
            import tempfile
            from pathlib import Path
            from unittest.mock import patch

            with tempfile.TemporaryDirectory() as folder:
                batch = Path(folder) / "urls.txt"
                output = Path(folder) / "failed.tsv"
                batch.write_text(
                    "https://www.youtube.com/watch?v=R2t755TYjbk\n",
                    encoding="utf-8",
                )
                args = build_parser().parse_args([
                    "--no-examples", "--no-metadata-fallback", "--batch-file", str(batch),
                    "--output", str(output),
                ])

                class FakeYDL:
                    def __init__(self, options):
                        self.logger = options["logger"]
                    def __enter__(self):
                        return self
                    def __exit__(self, *exc):
                        return False
                    def extract_info(self, target, download=False):
                        self.logger.error(
                            "ERROR: [youtube] R2t755TYjbk: Video unavailable"
                        )
                        return None
                    def sanitize_info(self, item):
                        return item

                class FakeYtDlp:
                    YoutubeDL = FakeYDL

                with patch.dict(os.environ, {}, clear=True), \
                     patch.dict(sys.modules, {"yt_dlp": FakeYtDlp}), \
                     patch.object(sys.modules[__name__], "install_ytdlp_date_patch", return_value=None), \
                     contextlib.redirect_stderr(io.StringIO()):
                    status = run_search(args)

                self.assertEqual(status, 0)
                with output.open(encoding="utf-8", newline="") as handle:
                    rows = list(csv.DictReader(handle, delimiter="\t"))
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["id"], "R2t755TYjbk")
                self.assertEqual(
                    rows[0]["url"],
                    "https://www.youtube.com/watch?v=R2t755TYjbk",
                )
                self.assertIn("UNVERIFIED", rows[0]["title"])
                self.assertEqual(rows[0]["type_of_content"], "video")
                self.assertIn("Video unavailable", rows[0]["descripition"])
                self.assertEqual(len(rows[0]), len(TSV_FIELDS))

        def test_playlist_entries_are_written_before_next_entry_is_yielded(self) -> None:
            import contextlib
            import io
            import tempfile
            from pathlib import Path
            from unittest.mock import patch

            with tempfile.TemporaryDirectory() as folder:
                batch = Path(folder) / "urls.txt"
                output = Path(folder) / "playlist.tsv"
                batch.write_text("https://www.youtube.com/playlist?list=PL_STREAM_TEST\n", encoding="utf-8")
                args = build_parser().parse_args([
                    "--batch-file", str(batch), "--output", str(output),
                ])
                yielded = []
                playlist_options_seen = []

                class FakeYDL:
                    def __init__(self, options):
                        self.options = options
                        playlist_options_seen.append((options.get("extract_flat"), options.get("lazy_playlist")))
                    def __enter__(self):
                        return self
                    def __exit__(self, *exc):
                        return False
                    def sanitize_info(self, item):
                        return item
                    def extract_info(self, target, download=False):
                        def playlist_entries():
                            first_item = {
                                "_type": "url", "id": "playlist-first", "title": "First playlist item",
                                "url": "https://www.youtube.com/watch?v=playlist-first",
                                "webpage_url": "https://www.youtube.com/watch?v=playlist-first",
                                "extractor_key": "Youtube", "duration": 61,
                                "description": "First description", "uploader": "First channel",
                                "channel_id": "UC_FIRST",
                            }
                            yielded.append("first")
                            yield first_item

                            # This check runs while yt-dlp is advancing the
                            # playlist generator, not after extract_info ends.
                            current = output.read_text(encoding="utf-8").splitlines()
                            if len(current) != 2 or "First playlist item" not in current[1]:
                                raise AssertionError(
                                    "first playlist item was not flushed before the second item was yielded"
                                )
                            yielded.append("second")
                            yield {
                                "_type": "url", "id": "playlist-second", "title": "Second playlist item",
                                "url": "https://www.youtube.com/watch?v=playlist-second",
                                "webpage_url": "https://www.youtube.com/watch?v=playlist-second",
                                "extractor_key": "Youtube", "duration": 62,
                                "description": "Second description", "uploader": "Second channel",
                                "channel_id": "UC_SECOND",
                            }
                        return {"_type": "playlist", "entries": playlist_entries()}

                class FakeYtDlp:
                    YoutubeDL = FakeYDL

                with patch.dict(os.environ, {}, clear=True), \
                     patch.dict(sys.modules, {"yt_dlp": FakeYtDlp}), \
                     patch.object(sys.modules[__name__], "install_ytdlp_date_patch", return_value=None), \
                     contextlib.redirect_stderr(io.StringIO()):
                    status = run_search(args)

                self.assertEqual(status, 0)
                self.assertEqual(yielded, ["first", "second"])
                self.assertIn((False, True), playlist_options_seen)
                lines = output.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(lines), 3)  # header + two entries
                self.assertIn("First playlist item", lines[1])
                self.assertIn("Second playlist item", lines[2])

        def test_sorted_file_output_is_written_during_extraction_then_sorted(self) -> None:
            import contextlib
            import io
            import tempfile
            from pathlib import Path
            from unittest.mock import patch

            with tempfile.TemporaryDirectory() as folder:
                batch = Path(folder) / "queries.txt"
                output = Path(folder) / "sorted.tsv"
                batch.write_text("first query\n", encoding="utf-8")
                args = build_parser().parse_args([
                    "--no-metadata-fallback", "--order", "title", "--batch-file", str(batch),
                    "--output", str(output),
                ])

                class FakeYDL:
                    def __init__(self, options):
                        pass
                    def __enter__(self):
                        return self
                    def __exit__(self, *exc):
                        return False
                    def sanitize_info(self, item):
                        return item
                    def extract_info(self, target, download=False):
                        def entries():
                            yield {
                                "_type": "url", "id": "z-video", "title": "Zulu",
                                "url": "https://www.youtube.com/watch?v=z-video",
                                "webpage_url": "https://www.youtube.com/watch?v=z-video",
                                "extractor_key": "Youtube", "duration": 60,
                                "description": "desc", "uploader": "Channel", "channel_id": "UC_SORT",
                            }
                            # This row must be visible before the second item
                            # is yielded, even though the final order is title.
                            partial = output.read_text(encoding="utf-8").splitlines()
                            if len(partial) != 2 or "Zulu" not in partial[1]:
                                raise AssertionError("sorted output was buffered until extraction ended")
                            yield {
                                "_type": "url", "id": "a-video", "title": "Alpha",
                                "url": "https://www.youtube.com/watch?v=a-video",
                                "webpage_url": "https://www.youtube.com/watch?v=a-video",
                                "extractor_key": "Youtube", "duration": 60,
                                "description": "desc", "uploader": "Channel", "channel_id": "UC_SORT",
                            }
                        return {"_type": "playlist", "entries": entries()}

                class FakeYtDlp:
                    YoutubeDL = FakeYDL

                with patch.dict(os.environ, {}, clear=True), \
                     patch.dict(sys.modules, {"yt_dlp": FakeYtDlp}), \
                     patch.object(sys.modules[__name__], "install_ytdlp_date_patch", return_value=None), \
                     contextlib.redirect_stderr(io.StringIO()):
                    status = run_search(args)

                self.assertEqual(status, 0)
                with output.open(encoding="utf-8", newline="") as handle:
                    rows = list(csv.DictReader(handle, delimiter="\t"))
                self.assertEqual([row["title"] for row in rows], ["Alpha", "Zulu"])

        def test_full_mode_streams_channel_and_playlist_entries_immediately(self) -> None:
            import contextlib
            import io
            import tempfile
            from pathlib import Path
            from unittest.mock import patch

            with tempfile.TemporaryDirectory() as folder:
                batch = Path(folder) / "targets.txt"
                output = Path(folder) / "full-stream.tsv"
                batch.write_text(
                    "https://www.youtube.com/@Channel/videos\n"
                    "https://www.youtube.com/playlist?list=PL_FULL_STREAM\n",
                    encoding="utf-8",
                )
                args = build_parser().parse_args([
                    "--full", "--no-metadata-fallback", "--batch-file", str(batch),
                    "--output", str(output),
                ])
                yielded_targets = []
                lazy_values = []

                class FakeYDL:
                    def __init__(self, options):
                        self.options = options
                        lazy_values.append(options.get("lazy_playlist"))
                    def __enter__(self):
                        return self
                    def __exit__(self, *exc):
                        return False
                    def sanitize_info(self, item):
                        return item
                    def extract_info(self, target, download=False):
                        target_index = len(yielded_targets) + 1
                        yielded_targets.append(target)

                        def entries():
                            first_id = f"full-{target_index}-first"
                            yield {
                                "_type": "url", "id": first_id,
                                "title": f"Target {target_index} first video",
                                "url": f"https://www.youtube.com/watch?v={first_id}",
                                "webpage_url": f"https://www.youtube.com/watch?v={first_id}",
                                "extractor_key": "Youtube", "duration": 61,
                                "description": "Already available", "uploader": "Channel",
                                "channel_id": "UC_FULL_STREAM",
                            }
                            # The first row from this target must be present
                            # before yt-dlp yields the second item.
                            current = output.read_text(encoding="utf-8").splitlines()
                            expected_lines = 2 + (target_index - 1) * 2
                            if len(current) != expected_lines or f"Target {target_index} first video" not in current[-1]:
                                raise AssertionError(
                                    "full-mode output was not flushed before the next playlist item"
                                )
                            second_id = f"full-{target_index}-second"
                            yield {
                                "_type": "url", "id": second_id,
                                "title": f"Target {target_index} second video",
                                "url": f"https://www.youtube.com/watch?v={second_id}",
                                "webpage_url": f"https://www.youtube.com/watch?v={second_id}",
                                "extractor_key": "Youtube", "duration": 62,
                                "description": "Already available", "uploader": "Channel",
                                "channel_id": "UC_FULL_STREAM",
                            }

                        parent = {"_type": "playlist", "entries": entries()}
                        if is_youtube_channel_target(target):
                            parent.update({"channel": "Channel", "channel_id": "UC_FULL_STREAM"})
                        return parent

                class FakeYtDlp:
                    YoutubeDL = FakeYDL

                with patch.dict(os.environ, {}, clear=True), \
                     patch.dict(sys.modules, {"yt_dlp": FakeYtDlp}), \
                     patch.object(sys.modules[__name__], "install_ytdlp_date_patch", return_value=None), \
                     contextlib.redirect_stderr(io.StringIO()):
                    status = run_search(args)

                self.assertEqual(status, 0)
                self.assertEqual(len(yielded_targets), 2)
                self.assertTrue(all(lazy_values))
                lines = output.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(lines), 5)  # header + two videos per target
                self.assertIn("Target 1 first video", lines[1])
                self.assertIn("Target 2 first video", lines[3])

        def test_tsv_synopsis_is_json_wrapped_and_round_trips(self) -> None:
            import csv
            import io
            record = {"title": "Vídeo\tcom\nquebra", "id": "abc", "synopsis": 'Linha 1\nLinha 2\t"citação"'}
            output = io.StringIO(newline="")
            write_tsv([record], output)
            rows = list(csv.reader(io.StringIO(output.getvalue()), delimiter="\t"))
            synopsis_index = TSV_FIELDS.index("descripition")
            wrapped = json.loads(rows[1][synopsis_index])
            self.assertEqual(wrapped["synopsis"], record["synopsis"])
            self.assertEqual(rows[1][0], "abc")
            self.assertEqual(rows[1][1], "Vídeo com quebra")
            self.assertEqual(len(rows[1]), len(TSV_FIELDS))

        def test_deduplication_fills_metadata_gaps(self) -> None:
            first_item = {"id": "1", "title": "Example", "description": ""}
            second_item = {"id": "1", "description": "Recovered synopsis", "uploader": "Uploader"}
            result = deduplicate([first_item, second_item])
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["description"], "Recovered synopsis")
            self.assertEqual(result[0]["uploader"], "Uploader")

        def test_metadata_fallback_policy(self) -> None:
            complete_item = {
                "id": "abc", "extractor_key": "Youtube", "uploader": "Canal",
                "channel_id": "UC123", "description": "Synopsis", "duration": 120,
                "upload_date": "20240101", "view_count": 100,
            }
            self.assertFalse(needs_metadata_fallback(complete_item))
            self.assertFalse(needs_metadata_fallback(complete_item, complete=True))
            self.assertTrue(needs_metadata_fallback({"id": "abc", "extractor_key": "Youtube"}))
            self.assertTrue(needs_metadata_fallback({
                "id": "abc", "extractor_key": "Youtube", "uploader": "Canal",
                "channel_id": "UC123", "duration": 120, "upload_date": "20240101", "view_count": 100,
            }))
            self.assertTrue(needs_metadata_fallback({
                **complete_item, "duration": None,
            }, complete=True))

        def test_original_title_fallback_is_explicit_and_accepts_optional_language(self) -> None:
            default_args = build_parser().parse_args(["--original-titles", "query"])
            self.assertTrue(default_args.original_titles)
            self.assertIsNone(default_args.title_language)
            hu_args = build_parser().parse_args(["--original-titles", "--title-language", "hu", "query"])
            self.assertEqual(hu_args.title_language, "hu")
            self.assertFalse(build_parser().parse_args(["query"]).original_titles)

        def test_search_options_do_not_force_lao_and_allow_language_override(self) -> None:
            default_args = build_parser().parse_args(["query"])
            default_options = make_ytdlp_options(default_args, full=False)
            self.assertNotIn("youtube", default_options["extractor_args"])

            pt_args = build_parser().parse_args(["--pt-br", "query"])
            pt_options = make_ytdlp_options(pt_args, full=False)
            self.assertEqual(pt_options["extractor_args"]["youtube"]["lang"], ["pt"])

            explicit_args = build_parser().parse_args(["--pt-br", "--search-language", "lo", "query"])
            explicit_options = make_ytdlp_options(explicit_args, full=False)
            self.assertEqual(explicit_options["extractor_args"]["youtube"]["lang"], ["lo"])

            en_args = build_parser().parse_args(["--search-language", "en", "query"])
            en_options = make_ytdlp_options(en_args, full=False)
            self.assertEqual(en_options["extractor_args"]["youtube"]["lang"], ["en"])

        def test_source_language_enables_primary_title_recovery(self) -> None:
            parser = build_parser()
            args = parser.parse_args(["--source-language", "pt", "query"])
            validate_args(args, parser)
            self.assertTrue(args.original_titles)

            search_options = make_ytdlp_options(args, full=False)
            self.assertEqual(search_options["extractor_args"]["youtube"]["lang"], ["pt"])
            full_options = make_ytdlp_options(args, full=True)
            self.assertNotIn("youtube", full_options["extractor_args"])

            title_options = make_original_title_options(args)
            self.assertNotIn("youtube", title_options["extractor_args"])
            self.assertFalse(title_options["extract_flat"])

            alias_args = parser.parse_args(["--force-language", "ja", "query"])
            validate_args(alias_args, parser)
            self.assertEqual(alias_args.source_language, "ja")
            self.assertTrue(alias_args.original_titles)

        def test_source_language_rejects_conflicting_translation_preferences(self) -> None:
            parser = build_parser()
            for argv in (
                ["--source-language", "pt", "--search-language", "en", "query"],
                ["--source-language", "pt", "--title-language", "en", "query"],
            ):
                args = parser.parse_args(argv)
                with self.subTest(argv=argv), self.assertRaises(SystemExit):
                    validate_args(args, parser)

        def test_original_title_options_use_configured_language_and_respect_overrides(self) -> None:
            default_args = build_parser().parse_args(["--original-titles", "query"])
            default_options = make_original_title_options(default_args)
            self.assertIs(default_options["extract_flat"], False)
            self.assertNotIn("youtube", default_options["extractor_args"])
            self.assertIn("youtubetab", default_options["extractor_args"])
            self.assertNotIn("playlist_items", default_options)

            pt_args = build_parser().parse_args(["--pt-br", "--original-titles", "query"])
            options = make_original_title_options(pt_args)
            self.assertEqual(options["extractor_args"]["youtube"]["lang"], ["pt"])

            hu_args = build_parser().parse_args(["--original-titles", "--title-language", "hu", "query"])
            hu_options = make_original_title_options(hu_args)
            self.assertEqual(hu_options["extractor_args"]["youtube"]["lang"], ["hu"])

        def test_original_title_recovery_updates_only_title_from_watch_page(self) -> None:
            import io
            from types import SimpleNamespace
            from unittest.mock import patch

            calls = []
            class FakeYDL:
                def __init__(self, options):
                    self.options = options
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False
                def extract_info(self, url, download=False):
                    calls.append((url, download, self.options["extract_flat"]))
                    return {
                        "id": "abc123", "title": "Original-language watch-page title",
                        "description": "Watch page synopsis", "duration": 999,
                        "upload_date": "20200101", "uploader": "Watch page channel",
                    }
                def sanitize_info(self, info):
                    return info
            fake_module = SimpleNamespace(YoutubeDL=FakeYDL)
            args = build_parser().parse_args(["--original-titles", "query"])
            record = {
                "id": "abc123", "title": "YouTube auto-translated search title",
                "url": "https://www.youtube.com/watch?v=abc123", "duration": 120,
                "upload_date": "20231207", "uploader": "Search result channel",
                "description": "Search result synopsis", "extractor_key": "Youtube",
            }
            non_video = {"url": "https://www.youtube.com/@channel", "title": "Channel", "_type": "channel"}
            with patch("sys.stderr", new_callable=io.StringIO):
                recovered = recover_original_titles([record, non_video], args, yt_dlp_module=fake_module)
            self.assertEqual(recovered, 1)
            self.assertEqual(record["title"], "Original-language watch-page title")
            self.assertEqual(record["duration"], 120)
            self.assertEqual(record["upload_date"], "20231207")
            self.assertEqual(record["uploader"], "Search result channel")
            self.assertEqual(record["description"], "Search result synopsis")
            self.assertEqual(calls, [("https://www.youtube.com/watch?v=abc123", False, False)])

        def test_title_language_requires_original_title_mode(self) -> None:
            from unittest.mock import patch
            parser = build_parser()
            args = parser.parse_args(["--title-language", "hu", "query"])
            with patch.object(parser, "error", side_effect=ValueError):
                with self.assertRaises(ValueError):
                    validate_args(args, parser)

        def test_missing_search_term_prompts_and_preserves_complete_query(self) -> None:
            from types import SimpleNamespace
            from unittest.mock import patch
            args = build_parser().parse_args([])
            fake_stdin = SimpleNamespace(
                isatty=lambda: True,
                readline=lambda: 'intitle:"Fantástico" (1991|1992)\n',
            )
            with patch("sys.stdin", fake_stdin):
                self.assertTrue(prompt_for_search_input(args))
            self.assertEqual(args.input, ['intitle:"Fantástico" (1991|1992)'])

        def test_prompt_accepts_query_first_extractyear_directive(self) -> None:
            from types import SimpleNamespace
            from unittest.mock import patch
            args = build_parser().parse_args([])
            fake_stdin = SimpleNamespace(
                isatty=lambda: True,
                readline=lambda: 'intitle:"Hebe" --extractyear:"90-99"\n',
            )
            with patch("sys.stdin", fake_stdin):
                self.assertTrue(prompt_for_search_input(args))
            # main() applies directives once more after the prompt; the second
            # pass must be harmless and must preserve the parsed year range.
            apply_query_directives(args)
            self.assertEqual(args.input, ['intitle:"Hebe"'])
            self.assertEqual(args.extractyear, "90-99")

        def test_missing_search_term_reprompts_after_blank_line(self) -> None:
            from types import SimpleNamespace
            from unittest.mock import patch
            args = build_parser().parse_args([])
            answers = iter(["\n", "  retro television  \n"])
            fake_stdin = SimpleNamespace(isatty=lambda: True, readline=lambda: next(answers))
            with patch("sys.stdin", fake_stdin):
                self.assertTrue(prompt_for_search_input(args))
            self.assertEqual(args.input, ["retro television"])

        def test_search_prompt_can_be_cancelled(self) -> None:
            from types import SimpleNamespace
            from unittest.mock import patch
            args = build_parser().parse_args([])
            fake_stdin = SimpleNamespace(isatty=lambda: True, readline=lambda: "q\n")
            with patch("sys.stdin", fake_stdin):
                self.assertFalse(prompt_for_search_input(args))
            self.assertEqual(args.input, [])

        def test_noninteractive_stdin_can_supply_query_or_fails_cleanly(self) -> None:
            from types import SimpleNamespace
            from unittest.mock import patch
            args = build_parser().parse_args([])
            with patch("sys.stdin", SimpleNamespace(isatty=lambda: False, readline=lambda: "channel search\n")):
                self.assertTrue(prompt_for_search_input(args))
            self.assertEqual(args.input, ["channel search"])

            args = build_parser().parse_args([])
            with patch("sys.stdin", SimpleNamespace(isatty=lambda: False, readline=lambda: "")):
                self.assertFalse(prompt_for_search_input(args))
            self.assertEqual(args.input, [])

        def test_main_prints_examples_before_search_by_default(self) -> None:
            import contextlib
            import io
            from unittest.mock import patch
            stderr = io.StringIO()
            seen = {}
            def fake_run_search(args):
                seen["examples_printed"] = "YOUTUBE SEARCH — INSTRUCTIONS AND EXAMPLES" in stderr.getvalue()
                return 0
            with patch.object(sys.modules[__name__], "INTERFACE_LANGUAGE", "en"), patch.object(sys.modules[__name__], "run_search", side_effect=fake_run_search), contextlib.redirect_stderr(stderr):
                self.assertEqual(main(["search query"]), 0)
            self.assertTrue(seen["examples_printed"])
            self.assertIn("--search-page", stderr.getvalue())
            self.assertIn("--full", stderr.getvalue())
            self.assertIn("Examples:", stderr.getvalue())
            self.assertNotIn("search / file / python command:", stderr.getvalue())

        def test_main_no_examples_flag_suppresses_startup_list(self) -> None:
            import contextlib
            import io
            from unittest.mock import patch
            stderr = io.StringIO()
            with patch.object(sys.modules[__name__], "run_search", return_value=0), contextlib.redirect_stderr(stderr):
                self.assertEqual(main(["--no-examples", "search query"]), 0)
            self.assertNotIn("YouTube Search — example commands", stderr.getvalue())

        def test_main_prompts_before_starting_search(self) -> None:
            import contextlib
            import io
            from types import SimpleNamespace
            from unittest.mock import patch
            captured = {}
            def fake_run_search(args):
                captured["input"] = args.input
                return 23
            fake_stdin = SimpleNamespace(
                isatty=lambda: True,
                readline=lambda: 'channel query\n',
            )
            stderr = io.StringIO()
            with patch.object(sys.modules[__name__], "INTERFACE_LANGUAGE", "en"), patch("sys.stdin", fake_stdin), patch.object(sys.modules[__name__], "run_search", side_effect=fake_run_search), contextlib.redirect_stderr(stderr):
                self.assertEqual(main([]), 23)
            self.assertEqual(captured["input"], ["channel query"])
            self.assertIn("search / file / python command:", stderr.getvalue())

        def test_pasted_python_command_is_parsed_without_shell_execution(self) -> None:
            from unittest.mock import patch
            args = build_parser().parse_args([])
            command = "python3 youtubesearch.py --json 'old Brazilian commercials' > results.json"
            self.assertTrue(_apply_prompt_entry(args, command, build_parser()))
            self.assertEqual(args.input, ["old Brazilian commercials"])
            self.assertEqual(args.format, "json")
            self.assertEqual(args.output, "results.json")

        def test_pasted_command_keeps_windows_profile_backslashes(self) -> None:
            args = build_parser().parse_args([])
            command = 'python3 youtubesearch.py --browser firefox --browser-profile "C:\\Users\\User\\Firefox\\Profiles\\default" query'
            self.assertTrue(_apply_prompt_entry(args, command, build_parser()))
            self.assertEqual(args.browser_profile, "C:\\Users\\User\\Firefox\\Profiles\\default")

        def test_existing_file_entered_at_prompt_becomes_batch_file(self) -> None:
            from pathlib import Path
            from tempfile import TemporaryDirectory
            args = build_parser().parse_args([])
            with TemporaryDirectory() as folder:
                batch = Path(folder) / "urls.txt"
                batch.write_text("https://www.youtube.com/watch?v=abc\n", encoding="utf-8")
                self.assertTrue(_apply_prompt_entry(args, str(batch), build_parser()))
                self.assertEqual(args.batch_file, str(batch))
                self.assertEqual(args.input, [])

        def test_pasted_shell_pipeline_is_rejected(self) -> None:
            args = build_parser().parse_args([])
            with self.assertRaises(ValueError):
                _apply_prompt_entry(args, "python3 youtubesearch.py query | tee out.tsv", build_parser())

        def test_main_accepts_a_pasted_python_command_at_prompt(self) -> None:
            import contextlib
            import io
            from types import SimpleNamespace
            from unittest.mock import patch
            captured = {}
            def fake_run_search(args):
                captured["input"] = args.input
                captured["format"] = args.format
                captured["output"] = args.output
                return 0
            supplied = "python3 youtubesearch.py --json 'old Brazilian commercials' > results.json\n"
            fake_stdin = SimpleNamespace(isatty=lambda: True, readline=lambda: supplied)
            with patch("sys.stdin", fake_stdin), patch.object(sys.modules[__name__], "run_search", side_effect=fake_run_search), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main([]), 0)
            self.assertEqual(captured, {
                "input": ["old Brazilian commercials"],
                "format": "json",
                "output": "results.json",
            })

        def test_existing_query_and_batch_file_do_not_prompt(self) -> None:
            from types import SimpleNamespace
            from unittest.mock import patch
            args = build_parser().parse_args(["already supplied"])
            with patch("sys.stdin", SimpleNamespace(isatty=lambda: True, readline=lambda: (_ for _ in ()).throw(AssertionError("unexpected prompt")))):
                self.assertTrue(prompt_for_search_input(args))
            self.assertEqual(args.input, ["already supplied"])

        def test_default_output_format_remains_tsv(self) -> None:
            args = build_parser().parse_args(["consulta de teste"])
            self.assertEqual(args.format, "tsv")

        def test_search_page_is_default_and_explicit_aliases_work(self) -> None:
            default_args = build_parser().parse_args(["consulta"])
            self.assertEqual(default_args.mode, "fast")
            self.assertIs(make_ytdlp_options(default_args, full=False)["extract_flat"], True)
            self.assertEqual(build_parser().parse_args(["--search-page", "consulta"]).mode, "fast")
            self.assertEqual(build_parser().parse_args(["--force-search-page", "consulta"]).mode, "fast")
            self.assertEqual(build_parser().parse_args(["--full", "consulta"]).mode, "full")
            self.assertEqual(build_parser().parse_args(["--force-video-extraction", "consulta"]).mode, "full")

        def test_per_video_metadata_fallback_is_enabled_by_default_and_can_be_disabled(self) -> None:
            self.assertTrue(metadata_fallback_enabled(build_parser().parse_args(["consulta"])))
            self.assertTrue(metadata_fallback_enabled(build_parser().parse_args(["--metadata-fallback", "consulta"])))
            self.assertTrue(metadata_fallback_enabled(build_parser().parse_args(["--complete-metadata", "consulta"])))
            self.assertFalse(metadata_fallback_enabled(build_parser().parse_args(["--no-metadata-fallback", "consulta"])))

        def test_startup_examples_include_requested_commands_and_prompt_label(self) -> None:
            self.assertIn("    python3 youtubesearch.py 'intitle:\"Jornal Nacional\"' > results.tsv", STARTUP_EXAMPLES)
            self.assertIn("    python3 youtubesearch.py 'intitle:\"Fantástico\" --extractyear:90-99'", STARTUP_EXAMPLES)
            self.assertIn("    python3 youtubesearch.py --full --pt-br --scroll 500 'lost television'", STARTUP_EXAMPLES)
            self.assertIn("    python3 youtubesearch.py --original-titles --scroll 500 'lost television'", STARTUP_EXAMPLES)
            self.assertIn("    python3 youtubesearch.py --json 'old Brazilian commercials' > results.json", STARTUP_EXAMPLES)
            self.assertTrue(any("--search-page" in line for line in STARTUP_EXAMPLES))
            self.assertTrue(any("--no-metadata-fallback" in line for line in STARTUP_EXAMPLES))
            self.assertEqual(STARTUP_EXAMPLES[-1], "------------------")

        def test_ytdlp_api_options(self) -> None:
            args = build_parser().parse_args([
                "--scroll", "250", "--js-runtime", "node",
                "--js-runtime", "deno:/opt/deno", "consulta",
            ])
            options = make_ytdlp_options(args, full=False)
            self.assertIs(options["extract_flat"], True)
            self.assertEqual(options["playlist_items"], "1:250")
            self.assertEqual(options["js_runtimes"], {"node": {}, "deno": {"path": "/opt/deno"}})
            full_options = make_ytdlp_options(args, full=True)
            self.assertFalse(full_options["extract_flat"])
            self.assertTrue(full_options["lazy_playlist"])

        def test_channel_and_playlist_classification(self) -> None:
            self.assertEqual(classify_result({"_type": "playlist", "id": "PL123"}), "playlist")
            self.assertEqual(classify_result({"url": "https://www.youtube.com/@Canal"}), "channel")
            self.assertEqual(classify_result({"id": "abc", "extractor_key": "Youtube"}), "video")

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(CoreTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


STARTUP_EXAMPLES = (
    "YOUTUBE SEARCH — INSTRUCTIONS AND EXAMPLES",
    "",
    "DEFAULT BEHAVIOR",
    "  Starts with flat YouTube search/listing pages; it does NOT open every video.",
    "  By default, it selectively opens only videos missing description, channel name,",
    "  or channel ID. Each result is written to the output as soon as its lookup finishes.",
    "  Use --no-metadata-fallback to prevent all watch-page recovery, or --full to visit every video.",
    "",
    "Examples:",
    "    python3 youtubesearch.py 'intitle:\"Jornal Nacional\"' > results.tsv",
    "    python3 youtubesearch.py 'intitle:\"Jornal Nacional\"' --noplaylist",
    "    python3 youtubesearch.py 'intitle:\"Fantástico\" --extractyear:90-99'",
    "    python3 youtubesearch.py 'intitle:\"Hebe\" --extractyear:\"90-99\"'",
    "    python3 youtubesearch.py --full --pt-br --scroll 500 'lost television'",
    "    python3 youtubesearch.py --original-titles --scroll 500 'lost television'",
    "    python3 youtubesearch.py --source-language pt 'Jornal Nacional'  # original Portuguese titles",
    "    python3 youtubesearch.py --json 'old Brazilian commercials' > results.json",
    "    python3 youtubesearch.py https://www.youtube.com/@channelhandle",
    "    python3 youtubesearch.py --batch-file urls.txt --output videos.tsv",
    "",
    "MORE OPTIONS:",
    "  --noplaylist          Keep playlist search results as a name/URL only; do not expand their videos.",
    "  --search-page          Use flat search-page extraction; direct playlists still stream full per-entry data by default.",
    "  --full                 Visit individual video pages for richer metadata and dates.",
    "  --original-titles      Visit watch pages to replace auto-translated result titles with primary titles.",
    "  --source-language LANG / --force-language LANG",
    "                         Treat results as being in this known source language and use each video's",
    "                         primary/original title. Automatically enables --original-titles.",
    "  --title-language LANG  Prefer translated metadata in this language during --original-titles.",
    "  Metadata fallback is enabled by default for videos missing description/channel metadata.",
    "  --no-metadata-fallback  Keep strictly flat search-page results (faster, less complete).",
    "  --complete-metadata    Also recover entries missing duration, date, or view count (slower).",
    "  --extractyear:90-99    Append after the search query; quotes around the range are optional.",
    "  --scroll N             Maximum number of results per search target.",
    "  --pt-br                Prefer Brazilian Portuguese translated metadata.",
    "  --search-language LANG Request translated metadata in a specific language; no forced locale by default.",
    "  --json / --tsv         Select JSON array or TSV output (TSV is the default).",
    "  --output FILE, -o FILE Save to this filename; omitted output uses UNIXTIME.tsv/.json.",
    "  --output -             Write results to stdout instead of saving a file.",
    "  --order relevance      Streams results as each search target/video lookup completes (default).",
    "  --order date|newest|oldest|views|title  Saves as results arrive; sorts the final file when extraction ends.",
    "  --batch-file FILE      Read queries/YouTube URLs, one per line; each query can use --extractyear:90-99.",
    "  --type videos|channels|playlists  Filter result types.",
    "  --title TEXT           Keep results whose title contains TEXT.",
    "  --channel TEXT         Keep results whose channel contains TEXT.",
    "  --min-duration TIME    Minimum length in seconds or H:MM:SS.",
    "  --max-duration TIME    Maximum length in seconds or H:MM:SS.",
    "  --min-views N          Minimum views (supports K, M, B).",
    "  --max-views N          Maximum views (supports K, M, B).",
    "  --after DATE           Date filter: YYYY-MM-DD, YYYYMMDD, 7d, 2w, 3mo, or 1y.",
    "  --order ORDER          relevance, date, newest, oldest, views, or title.",
    "",
    "BROWSER COOKIE FALLBACK",
    "  Anonymous extraction is always attempted first. Browser cookies are requested",
    "  only for an explicit sign-in/age/consent/access restriction—not for ordinary",
    "  unavailable videos, deleted videos, network errors, or empty search results.",
    "  If needed, choose Firefox or Google Chrome and approve access. Only the browser",
    "  name/profile path is saved; cookie values are never stored in the config file.",
    "  --browser firefox|google and --browser-profile PATH configure the fallback.",
    "  --yes-cookies approves it for non-interactive execution; --no-cookie-prompt disables asking.",
    "  --cookies-from-browser firefox[:PROFILE] or google[:PROFILE] selects the browser directly.",
    "  --config-file PATH changes where the saved browser/profile settings are stored.",
    "  WSL note: Firefox is generally easier to use from WSL; Windows-protected Chrome",
    "  cookies may require running the script with native Windows Python.",
    "",
    "OTHER OPTIONS",
    "  --js-runtime deno|node|quickjs|bun  Select a supported JavaScript runtime (repeatable).",
    "  --verbose, -v                       Show detailed yt-dlp diagnostics on stderr.",
    "  --version                           Print the script version; --help prints CLI help.",
    "  --no-examples                       Suppress this startup guide.",
    "",
    "REQUIREMENTS",
    "  Python 3.11+, yt-dlp[default], and a supported JavaScript runtime (Deno recommended).",
    "  Run `python3 -m pip install -U \"yt-dlp[default]\"` to install/update yt-dlp.",
    "  At the prompt, enter a query, a path to an existing URL-list file, or paste one of",
    "  the complete `python3 youtubesearch.py ...` commands above. `> FILE` is treated as",
    "  --output FILE; the script parses the command but never executes a shell.",
    "",
    "------------------",
)


STARTUP_EXAMPLES_PT_BR = (
    "PESQUISA NO YOUTUBE — INSTRUÇÕES E EXEMPLOS",
    "",
    "COMPORTAMENTO PADRÃO",
    "  Começa pelas páginas de pesquisa/listagem do YouTube; NÃO abre todos os vídeos.",
    "  Por padrão, abre seletivamente apenas vídeos sem descrição, nome do canal ou ID do canal.",
    "  Cada resultado é gravado no arquivo assim que a consulta de metadados termina.",
    "  Use --no-metadata-fallback para impedir consultas adicionais ou --full para visitar todos os vídeos.",
    "",
    "Exemplos:",
    "    python3 youtubesearch.py 'intitle:\"Jornal Nacional\"' > results.tsv",
    "    python3 youtubesearch.py 'intitle:\"Fantástico\" --extractyear:90-99'",
    "    python3 youtubesearch.py 'intitle:\"Hebe\" --extractyear:\"90-99\"'",
    "    python3 youtubesearch.py --full --pt-br --scroll 500 'lost television'",
    "    python3 youtubesearch.py --original-titles --scroll 500 'lost television'",
    "    python3 youtubesearch.py --source-language pt 'Jornal Nacional'  # títulos originais em português",
    "    python3 youtubesearch.py --json 'old Brazilian commercials' > results.json",
    "    python3 youtubesearch.py https://www.youtube.com/@channelhandle",
    "    python3 youtubesearch.py --batch-file urls.txt --output videos.tsv",
    "",
    "MAIS OPÇÕES:",
    "  --search-page          Usa primeiro a extração da página de pesquisa; playlists diretas ainda são processadas item a item.",
    "  --full                 Abre páginas individuais dos vídeos para obter metadados mais completos e datas mais precisas.",
    "  --original-titles      Abre as páginas dos vídeos para substituir títulos traduzidos pelos títulos principais/originais.",
    "  --source-language LANG / --force-language LANG",
    "                         Considera esse o idioma original conhecido e usa o título principal/original do vídeo.",
    "                         Ativa automaticamente --original-titles.",
    "  --title-language LANG  Prefere metadados traduzidos nesse idioma durante --original-titles.",
    "  A recuperação de metadados é ativada por padrão para vídeos sem descrição ou dados do canal.",
    "  --no-metadata-fallback  Mantém somente os resultados da página de pesquisa (mais rápido, menos completo).",
    "  --complete-metadata    Também recupera duração, data ou visualizações ausentes (mais lento).",
    "  --extractyear:90-99    Adicione depois da pesquisa; as aspas em torno do intervalo são opcionais.",
    "  --scroll N             Número máximo de resultados por pesquisa.",
    "  --pt-br                Prefere metadados traduzidos para português brasileiro.",
    "  --search-language LANG Solicita metadados traduzidos em um idioma específico.",
    "  --json / --tsv         Escolhe saída em JSON ou TSV (TSV é o padrão).",
    "  --output FILE, -o FILE Salva neste arquivo; sem essa opção usa UNIXTIME.tsv/.json.",
    "  --output -             Envia os resultados para a saída padrão em vez de salvar em arquivo.",
    "  --order relevance      Processa os resultados conforme cada consulta termina (padrão).",
    "  --order date|newest|oldest|views|title  Salva conforme os resultados chegam e ordena o arquivo ao terminar.",
    "  --batch-file FILE      Lê pesquisas/URLs do YouTube, uma por linha; cada pesquisa pode usar --extractyear:90-99.",
    "  --type videos|channels|playlists  Filtra os tipos de resultado.",
    "  --title TEXT           Mantém resultados cujo título contém TEXT.",
    "  --channel TEXT         Mantém resultados cujo canal contém TEXT.",
    "  --min-duration TIME    Duração mínima em segundos ou H:MM:SS.",
    "  --max-duration TIME    Duração máxima em segundos ou H:MM:SS.",
    "  --min-views N          Número mínimo de visualizações (aceita K, M, B).",
    "  --max-views N          Número máximo de visualizações (aceita K, M, B).",
    "  --after DATE           Filtro de data: YYYY-MM-DD, YYYYMMDD, 7d, 2w, 3mo ou 1y.",
    "  --order ORDER          relevance, date, newest, oldest, views ou title.",
    "",
    "ACESSO A COOKIES DO NAVEGADOR",
    "  A extração anônima sempre é tentada primeiro. Cookies só são solicitados diante de uma restrição explícita de acesso.",
    "  Eles não são solicitados para vídeos indisponíveis, excluídos, erros de rede ou resultados vazios.",
    "  Se necessário, escolha Firefox ou Google Chrome e autorize o acesso. Apenas o navegador/perfil é salvo; os cookies não são armazenados.",
    "  --browser firefox|google e --browser-profile PATH configuram a tentativa autenticada.",
    "  --yes-cookies autoriza a execução não interativa; --no-cookie-prompt desativa as perguntas.",
    "  --cookies-from-browser firefox[:PROFILE] ou google[:PROFILE] seleciona diretamente o navegador.",
    "  --config-file PATH altera o local onde as configurações do navegador são salvas.",
    "  Nota para WSL: Firefox geralmente é mais simples no WSL; cookies protegidos do Chrome do Windows podem exigir o Python nativo do Windows.",
    "",
    "OUTRAS OPÇÕES",
    "  --js-runtime deno|node|quickjs|bun  Seleciona um runtime JavaScript compatível (pode ser repetido).",
    "  --verbose, -v                       Mostra diagnósticos detalhados do yt-dlp no stderr.",
    "  --version                           Mostra a versão do script; --help mostra a ajuda da linha de comando.",
    "  --no-examples                       Oculta este guia inicial.",
    "",
    "REQUISITOS",
    "  Python 3.11+, yt-dlp[default] e um runtime JavaScript compatível (Deno recomendado).",
    "  Execute `python3 -m pip install -U \"yt-dlp[default]\"` para instalar/atualizar o yt-dlp.",
    "  No prompt, digite uma pesquisa, o caminho de um arquivo com URLs ou um comando completo `python3 youtubesearch.py ...`.",
    "  `> FILE` é interpretado como --output FILE; o comando é analisado, nunca executado pelo shell.",
    "",
    "------------------",
)


def print_startup_examples() -> None:
    language = str(INTERFACE_LANGUAGE or "en").strip().casefold().replace("_", "-")
    examples = STARTUP_EXAMPLES_PT_BR if language in {"pt-br", "pt"} else STARTUP_EXAMPLES
    print("\n".join(examples), file=sys.stderr, flush=True)


def _replace_namespace(target: argparse.Namespace, replacement: argparse.Namespace) -> None:
    target.__dict__.clear()
    target.__dict__.update(vars(replacement))


def _parse_pasted_python_command(value: str, parser: argparse.ArgumentParser) -> argparse.Namespace | None:
    """Parse a pasted `python[3] youtubesearch.py ...` command without executing a shell.

    A trailing `> FILE`/`1> FILE` is translated to --output FILE. Shell execution,
    pipes, command substitution, append redirection and arbitrary Python are never run.
    """
    try:
        lexer = shlex.shlex(value, posix=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        lexer.escape = ""  # preserve Windows backslashes inside profile paths
        tokens = list(lexer)
    except ValueError as exc:
        raise ValueError(f"could not parse the pasted command: {exc}") from exc

    if not tokens:
        return None
    launcher = tokens[0].replace("\\", "/").rsplit("/", 1)[-1].casefold()
    if not re.fullmatch(r"(?:python(?:\d+(?:\.\d+)*)?(?:\.exe)?|py(?:\.exe)?)", launcher):
        return None

    script_index = next(
        (i for i, token in enumerate(tokens)
         if token.replace("\\", "/").rsplit("/", 1)[-1].casefold() == "youtubesearch.py"),
        None,
    )
    if script_index is None:
        return None

    command_args: list[str] = []
    output_path: str | None = None
    index = script_index + 1
    while index < len(tokens):
        token = tokens[index]
        if token in {">", "1>"}:
            if output_path is not None or index + 1 >= len(tokens):
                raise ValueError("shell output redirection must be written as `> FILE`")
            output_path = tokens[index + 1]
            index += 2
            continue
        if token in {">>", "1>>", "2>", "2>>", "|", "&&", ";"}:
            raise ValueError(
                f"'{token}' is a shell operator. Enter one youtubesearch.py command only; "
                "use --output FILE instead of shell redirection here."
            )
        command_args.append(token)
        index += 1

    if output_path:
        if "--output" in command_args or "-o" in command_args:
            raise ValueError("do not combine `> FILE` with --output/-o")
        command_args.extend(["--output", output_path])

    try:
        return parser.parse_args(command_args)
    except SystemExit as exc:
        if exc.code == 0:
            return argparse.Namespace(_prompt_command_help=True)
        raise ValueError("the pasted youtubesearch.py command has invalid arguments") from None


def _extractyear_from_query(query: str) -> tuple[str, str | None, bool]:
    """Accept only query-first `--extractyear:YY-YY` syntax, quoted or unquoted."""
    text_value = query.strip()
    pattern = re.compile(r"""(?ix)\s+--extractyear:\s*(?P<value>"[^"\n]*"|'[^'\n]*'|[^\s]+)\s*$""")
    match = pattern.search(text_value)
    if not match:
        if re.match(r"(?i)^--extractyear:", text_value):
            raise ValueError('Put the YouTube search query before --extractyear:90-99.')
        if re.search(r"(?i)\s+--extractyear:\s*$", text_value):
            raise ValueError('extractyear needs a range: use --extractyear:90-99 or --extractyear:\"90-99\".')
        if re.search(r"(?i)(?:extractyear|extrairano|extract-year|year-range)\s*[:=]?", text_value):
            raise ValueError('Use only: intitle:\"Hebe\" --extractyear:90-99')
        return text_value, None, False

    raw_value = match.group("value").strip().strip("\"'")
    search_query = text_value[:match.start()].strip()
    if not search_query:
        raise ValueError('Put the YouTube search query before --extractyear:90-99.')
    parse_year_range(raw_value)
    return search_query, raw_value, True


def _normalize_search_query(query: str) -> tuple[str, list[str]]:
    """Correct a few unambiguous, common search-operator typos."""
    corrections: list[str] = []
    corrected = re.sub(r"(?i)\bintile\s*:\s*", "intitle:", query)
    if corrected != query:
        corrections.append("intile: → intitle:")
    corrected_title = re.sub(r"(?i)\btitle\s*:\s*(?=[\"'])", "intitle:", corrected)
    if corrected_title != corrected:
        corrections.append("title: → intitle:")
    corrected = corrected_title
    # YouTube's advanced operator is written with no gap before its value.
    corrected2 = re.sub(r"(?i)\bintitle:\s+(?=[\"'])", "intitle:", corrected)
    if corrected2 != corrected:
        corrections.append("removed the space after intitle:")
    return corrected2, corrections


def apply_query_directives(args: argparse.Namespace) -> None:
    """Parse directives from the complete query, even when argv split it into tokens."""
    raw_inputs = getattr(args, "input", None)
    if not raw_inputs:
        return

    # argparse can deliver a query as several positional fragments, especially
    # when the caller did not quote the whole expression. Parse the same joined
    # expression that run_search() will ultimately send to YouTube.
    raw_query = " ".join(str(part) for part in raw_inputs).strip()
    query, inline_year, _ = _extractyear_from_query(raw_query)
    query, corrections = _normalize_search_query(query)
    if corrections:
        print(f"[input correction] {', '.join(corrections)}", file=sys.stderr)
    if not query:
        if inline_year:
            raise ValueError("Please include a YouTube search query before --extractyear:90-99.")
        raise ValueError("The search query is empty after parsing; enter a query such as intitle:\"Hebe\".")

    current_year = getattr(args, "extractyear", None)
    if inline_year and current_year:
        if parse_year_range(inline_year) != parse_year_range(current_year):
            raise ValueError("Conflicting extractyear ranges: use one --extractyear:YY-YY directive per search.")
    elif inline_year:
        args.extractyear = inline_year

    # Keep one normalized query because run_search() treats positional input as
    # a single search expression when no batch file is used.
    args.input = [query]


def _apply_prompt_entry(args: argparse.Namespace, supplied: str, parser: argparse.ArgumentParser) -> bool:
    """Interpret a prompt line as a query, existing URL-list file, or CLI command."""
    supplied = supplied.strip()
    if not supplied:
        return False

    # Accept a pasted full command (for example, one copied from the examples).
    if re.search(r"(?:^|[\s/\\])youtubesearch\.py(?:$|\s)", supplied, re.IGNORECASE):
        parsed = _parse_pasted_python_command(supplied, parser)
        if parsed is None:
            return False
        if getattr(parsed, "_prompt_command_help", False):
            return False
        _replace_namespace(args, parsed)
        return True

    # A raw existing file path is shorthand for --batch-file FILE. @FILE is
    # also accepted to disambiguate a filename from a search phrase.
    raw_path = supplied[1:] if supplied.startswith("@") else supplied
    candidate = Path(raw_path).expanduser()
    if candidate.is_file():
        args.batch_file = str(candidate)
        args.input = []
        print(f"[batch file] {candidate}", file=sys.stderr)
        return True

    # Allow entering CLI options such as --batch-file urls.txt at the prompt.
    if supplied.startswith("--batch-file ") or supplied.startswith("--"):
        try:
            parsed = parser.parse_args(shlex.split(supplied, posix=True))
        except (SystemExit, ValueError):
            print(ui_text("Could not parse those options. Paste a complete Python command or enter a search query."), file=sys.stderr)
            return False
        _replace_namespace(args, parsed)
        return True

    # Preserve the complete search expression, then extract the supported
    # query-first `--extractyear:YY-YY` directive.
    args.input = [supplied]
    apply_query_directives(args)
    return True


def prompt_for_search_input(args: argparse.Namespace, parser: argparse.ArgumentParser | None = None) -> bool:
    """Ask for a search, file, or pasted Python command if no query was supplied.

    Prompt/guide text goes to stderr so stdout remains safe for redirected TSV/JSON.
    Pasted commands are parsed as arguments only; they are never executed by a shell.
    """
    if args.self_test or args.batch_file or args.input:
        return True

    parser = parser or build_parser()
    stdin_is_tty = bool(getattr(sys.stdin, "isatty", lambda: False)())

    if not stdin_is_tty:
        print(ui_text("search / file / python command: "), end="", file=sys.stderr, flush=True)
        try:
            supplied = sys.stdin.readline()
        except (OSError, UnicodeError):
            supplied = ""
        if supplied.strip():
            try:
                accepted = _apply_prompt_entry(args, supplied, parser)
            except ValueError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return False
            if accepted:
                return True
        print(ui_text("Error: no valid search term, file, or command was supplied and stdin is not interactive.\nProvide a query/URL, a batch file, or a complete youtubesearch.py command."), file=sys.stderr)
        return False

    while True:
        print(ui_text("search / file / python command: "), end="", file=sys.stderr, flush=True)
        try:
            supplied = sys.stdin.readline()
        except KeyboardInterrupt:
            print("\n" + ui_text("Cancelled."), file=sys.stderr)
            return False
        except (OSError, UnicodeError) as exc:
            print(f"\nError reading input: {exc}", file=sys.stderr)
            return False

        if supplied == "":
            print(ui_text("No input received (input closed)."), file=sys.stderr)
            return False
        supplied = supplied.strip()
        if not supplied:
            print(ui_text("Please enter a search query, file path, or Python command."), file=sys.stderr)
            continue
        if supplied.casefold() in {"q", "quit", "exit"}:
            print(ui_text("Cancelled."), file=sys.stderr)
            return False
        try:
            if _apply_prompt_entry(args, supplied, parser):
                return True
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
        print(ui_text("Please try again."), file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_tests()
    if not args.no_examples:
        print_startup_examples()
    if not prompt_for_search_input(args, parser):
        return 2
    if args.self_test:
        return run_self_tests()
    try:
        apply_query_directives(args)
    except ValueError as exc:
        parser.error(str(exc))
    validate_args(args, parser)
    return run_search(args)


if __name__ == "__main__":
    raise SystemExit(main())
